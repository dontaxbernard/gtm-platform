"""`gtm leads check`: advise-only email checks on a lead list. Counts and row numbers, never addresses."""

from __future__ import annotations

import csv
import io
import json
import os
import re
import shutil
import subprocess
import threading
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import dns.exception
import dns.resolver
import pytest
from conftest import examples
from hook_helpers import REPO
from hypothesis import given, settings
from hypothesis import strategies as st
from hypothesis.provisional import domains

from gtm.sending import leads

# --- a stand-in DNS resolver --------------------------------------------------------------------


class FakeResolver:
    """Answers from a table: {(domain, rdtype): records or an exception class}. Unlisted queries get NoAnswer."""

    def __init__(self, table: dict[tuple[str, str], Any] | None = None, root: Any = None) -> None:
        self.table = dict(table or {})
        self.table.setdefault((".", "NS"), root or [SimpleNamespace()])
        self.calls: list[tuple[str, str]] = []

    def resolve(self, name: str, rdtype: str) -> Any:
        self.calls.append((name, rdtype))
        answer = self.table.get((name, rdtype), dns.resolver.NoAnswer)
        if isinstance(answer, type) and issubclass(answer, BaseException):
            raise answer()
        return answer


def mx(host: str, pref: int = 10) -> SimpleNamespace:
    return SimpleNamespace(preference=pref, exchange=host + ".")


def a(address: str) -> SimpleNamespace:
    return SimpleNamespace(address=address)


GOOD = {("good.example", "MX"): [mx("mail.good.example")]}


def write_csv(path: Path, rows: list[list[str]], delimiter: str = ",") -> Path:
    buf = io.StringIO()
    csv.writer(buf, delimiter=delimiter, lineterminator="\n").writerows(rows)
    path.write_text(buf.getvalue(), encoding="utf-8")
    return path


# --- the domain lookup ----------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("table", "expected"),
    [
        (GOOD, "ok"),
        ({("good.example", "MX"): [mx("", 0)]}, "no_mail"),  # RFC 7505 null MX
        ({("good.example", "MX"): dns.resolver.NXDOMAIN}, "no_mail"),
        ({("good.example", "A"): [a("93.184.215.14")]}, "no_mx"),  # A-record fallback
        ({("good.example", "A"): [a("10.0.0.1")]}, "no_mail"),  # private addresses don't count
        ({("good.example", "MX"): dns.resolver.NoNameservers}, "unknown"),
        ({("good.example", "MX"): dns.exception.Timeout}, "unknown"),
    ],
)
def test_lookup_maps_each_dns_answer(table: dict[tuple[str, str], Any], expected: str) -> None:
    assert leads.make_lookup(FakeResolver(table))("good.example", "good.example") == expected


def test_a_lookup_error_is_unchecked_not_invalid() -> None:
    class Broken(FakeResolver):
        def resolve(self, name: str, rdtype: str) -> Any:
            raise RuntimeError("resolver bug")

    assert leads.make_lookup(Broken())("good.example", "good.example") == "unknown"


def _silent(n: int) -> dict[tuple[str, str], Any]:
    return {(f"d{i}.example", "MX"): dns.exception.Timeout for i in range(n)}


def test_dns_that_stops_answering_stops_the_check() -> None:
    resolver = FakeResolver({**GOOD, **_silent(9)})
    lookup = leads.make_lookup(resolver)
    assert lookup("good.example", "good.example") == "ok"
    resolver.table[(".", "NS")] = dns.exception.Timeout  # the network goes away
    for i in range(leads.MAX_SILENT - 1):
        assert lookup(f"d{i}.example", f"d{i}.example") == "unknown"
    assert lookup("good.example", "good.example") == "ok"  # cached: doesn't reset or count
    with pytest.raises(leads.LeadsError, match=f"^{leads.MAX_SILENT} domains in a row got no answer"):
        lookup("d8.example", "d8.example")


def test_a_run_of_dead_companies_does_not_stop_the_check_while_dns_works(tmp_path: Path) -> None:
    n = leads.GIVE_UP - 1
    path = write_csv(tmp_path / "l.csv", [["Email"], *([f"p@d{i}.example"] for i in range(n)), ["ana@good.example"]])
    report = leads.check(path, lookup=leads.make_lookup(FakeResolver({**GOOD, **_silent(n)})))
    assert report.counts == {"valid": 1, "risky": n, "invalid": 0}
    assert {r.reason for r in report.rows} == {leads.UNCHECKED}


def test_dns_that_answers_only_for_itself_stops_the_check_without_asking_for_the_whole_list(tmp_path: Path) -> None:
    n = 10 * leads.PROGRESS_EVERY
    resolver = FakeResolver(_silent(n))
    path = write_csv(tmp_path / "l.csv", [["Email"], *([f"p@d{i}.example"] for i in range(n))])
    with pytest.raises(leads.LeadsError, match=f"^{leads.GIVE_UP} domains in a row got no answer"):
        leads.check(path, lookup=leads.make_lookup(resolver))
    assert len({name for name, _ in resolver.calls if name != "."}) <= leads.PROGRESS_EVERY


def test_domains_are_asked_about_many_at_a_time_and_only_the_ones_that_may_be(tmp_path: Path) -> None:
    together = threading.Barrier(leads.AT_ONCE, timeout=10)  # passes only when this many lookups are open at once

    class Slow(FakeResolver):
        def resolve(self, name: str, rdtype: str) -> Any:
            together.wait()
            return super().resolve(name, rdtype)

    resolver = Slow({(f"d{i}.example", "MX"): [mx("m.example")] for i in range(leads.AT_ONCE)})
    cells = [[f"p{i}@d{i}.example"] for i in range(leads.AT_ONCE)]
    path = write_csv(tmp_path / "l.csv", [["Email"], *cells, *cells, ["jo@no.example"], ["nope"], [" "]])
    no = leads.Suppression(domains=frozenset({"no.example"}))
    report = leads.check(path, lookup=leads.make_lookup(resolver), suppress=no)
    assert report.counts == {"valid": leads.AT_ONCE, "risky": leads.AT_ONCE, "invalid": 2}
    assert sorted(resolver.calls) == sorted((f"d{i}.example", "MX") for i in range(leads.AT_ONCE))


def test_long_runs_show_progress(capsys: pytest.CaptureFixture[str]) -> None:
    lookup = leads.make_lookup(FakeResolver({(f"d{i}.example", "MX"): [mx("m.example")] for i in range(400)}))
    for i in range(400):
        lookup(f"d{i}.example", f"d{i}.example")
    assert capsys.readouterr().err.splitlines() == [
        "gtm leads check: 200 domains checked so far",
        "gtm leads check: 400 domains checked so far",
    ]


def test_each_domain_is_looked_up_once() -> None:
    resolver = FakeResolver(GOOD)
    lookup = leads.make_lookup(resolver)
    assert [lookup("good.example", "good.example") for _ in range(5)] == ["ok"] * 5
    assert resolver.calls == [("good.example", "MX")]


def test_default_resolver_has_a_short_timeout() -> None:
    assert leads.default_resolver().lifetime == leads.DNS_TIMEOUT


def test_no_resolver_configured_is_a_clear_error(monkeypatch: pytest.MonkeyPatch) -> None:
    def broken() -> None:
        raise dns.resolver.NoResolverConfiguration

    monkeypatch.setattr(leads.dns.resolver, "Resolver", broken)
    with pytest.raises(leads.LeadsError, match="--offline"):
        leads.default_resolver()


def test_broken_dns_is_refused_instead_of_marking_everything_invalid() -> None:
    leads.check_resolver(FakeResolver())
    with pytest.raises(leads.LeadsError, match="--offline"):
        leads.check_resolver(FakeResolver(root=dns.resolver.NXDOMAIN))


# --- classifying cells ----------------------------------------------------------------------------


def _lookup(table: dict[str, str]) -> leads.Lookup:
    return lambda domain, _i18n: table.get(domain, "ok")


def test_every_reason() -> None:
    cells = [
        "ana@good.example",
        "  ",
        "not an address",
        "ANA@good.example",
        "info+leads@good.example",
        "bo@dead.example",
        "cy@nomx.example",
        "di@slow.example",
        "sales@dead.example",
    ]
    table = {"dead.example": "no_mail", "nomx.example": "no_mx", "slow.example": "unknown"}
    rows = list(leads.classify(enumerate(cells, start=2), _lookup(table)))
    assert [(r.row, r.status, r.reason) for r in rows] == [
        (2, "valid", ""),
        (3, "invalid", leads.BLANK),
        (4, "invalid", leads.BAD_FORMAT),
        (5, "risky", "duplicate of row 2"),
        (6, "risky", leads.ROLE),
        (7, "invalid", leads.NO_MAIL),
        (8, "risky", leads.NO_MX),
        (9, "risky", leads.UNCHECKED),
        (10, "invalid", leads.NO_MAIL),  # a dead domain outranks a role address
    ]


def test_offline_never_looks_anything_up() -> None:
    rows = list(leads.classify([(2, "x@nowhere.example")], None))
    assert rows == [leads.Row(2, "valid", "")]


# --- do-not-contact lists and crowded domains ---------------------------------------------------


def test_suppressed_addresses_and_domains_are_invalid_and_never_looked_up() -> None:
    suppress = leads.Suppression(frozenset({"gone@good.example"}), frozenset({"customer.example"}))
    looked: list[str] = []

    def lookup(domain: str, _i18n: str) -> str:
        looked.append(domain)
        return "ok"

    cells = ["GONE@good.example", "ana@CUSTOMER.example", "bo@good.example", "gone@good.example"]
    rows = list(leads.classify(enumerate(cells, start=2), lookup, suppress))
    assert [(r.status, r.reason) for r in rows] == [
        ("invalid", leads.SUPPRESSED),
        ("invalid", leads.SUPPRESSED),
        ("valid", ""),
        ("invalid", leads.SUPPRESSED),  # a later copy is still suppressed, not "duplicate"
    ]
    assert looked == ["good.example"]


def test_more_than_three_at_one_company_is_risky_but_free_mail_is_not() -> None:
    cells = [f"p{i}@acme.example" for i in range(4)] + [f"p{i}@gmail.com" for i in range(5)] + ["info@acme.example"]
    rows = list(leads.classify(enumerate(cells, start=2), None))
    crowded = leads.CROWDED.format(leads.MAX_PER_DOMAIN, 2)
    assert [r.reason for r in rows[:4]] == ["", "", "", crowded]
    assert all(r.status == "valid" for r in rows[4:9])
    # Below the hard limit, a role address keeps its own reason (past it, the limit wins: see below).
    assert (rows[9].status, rows[9].reason) == ("risky", leads.ROLE)


def test_a_dead_domain_outranks_crowding() -> None:
    cells = [f"p{i}@dead.example" for i in range(4)]
    rows = list(leads.classify(enumerate(cells, start=2), _lookup({"dead.example": "no_mail"})))
    assert {r.reason for r in rows} == {leads.NO_MAIL}


def test_a_mail_server_problem_is_not_hidden_by_crowding() -> None:
    cells = [f"p{i}@nomx.example" for i in range(4)]
    rows = list(leads.classify(enumerate(cells, start=2), _lookup({"nomx.example": "no_mx"})))
    assert {r.reason for r in rows} == {leads.NO_MX}


def test_plus_tags_and_subdomains_are_suppressed_too() -> None:
    suppress = leads.Suppression(frozenset({"jo@acme.example"}), frozenset({"customer.example"}))
    cells = ["Jo+News@acme.example", "ann@eu.customer.example", "ann@notcustomer.example", "jo.x@acme.example"]
    rows = list(leads.classify(enumerate(cells, start=2), None, suppress))
    assert [r.reason for r in rows] == [leads.SUPPRESSED, leads.SUPPRESSED, "", ""]


def test_load_suppression(tmp_path: Path) -> None:
    one = write_csv(
        tmp_path / "unsub.csv",
        [["Name", "Email"], ["A", " Gone+X@Good.example "], ["B", ""], ["C", "@Customer.EXAMPLE"], ["D", "Bob+y@Company."]],
    )
    two = write_csv(tmp_path / "bounced.csv", [["email"], ["x@other.example"]])
    got = leads.load_suppression([one, two])
    # A malformed address from a bounce export is kept as written (lowercase, no +tag) instead of stopping the check.
    assert got.addresses == {"gone@good.example", "x@other.example", "bob@company"}
    assert got.domains == {"customer.example"}
    assert got.loaded == (
        'gtm leads check: do-not-contact list unsub.csv: read column "Email", entries: 3, rows: 4, cells spanning lines: 0',
        'gtm leads check: do-not-contact list bounced.csv: read column "email", entries: 1, rows: 1, cells spanning lines: 0',
    )
    assert leads.load_suppression([]) == leads.Suppression()


@pytest.mark.parametrize(
    ("bad", "message"),
    [
        ("not an address", "row 3 is not an address; to block a whole company write @not an address"),
        ("customer.example", "write @customer.example"),
        ("@", "row 3 is not a usable @domain"),
        ("@bad domain.example", "row 3 is not a usable @domain"),
        ("Jane Doe <jane@acme.example>", "row 3 is not a single plain address"),
        ("mailto:bob@acme.example", "row 3 is not a single plain address"),
        ("carl@acme.example;", "row 3 is not a single plain address"),
        ("dan@acme.example, eve@acme.example", "row 3 is not a single plain address"),
    ],
)
def test_a_bad_suppression_entry_stops_the_check(tmp_path: Path, bad: str, message: str) -> None:
    path = write_csv(tmp_path / "dnc.csv", [["Email"], ["ok@good.example"], [bad]])
    with pytest.raises(leads.LeadsError, match=r"^do-not-contact list dnc\.csv: .*nothing was checked$") as err:
        leads.load_suppression([path])
    assert message in str(err.value)


def test_a_broken_suppression_file_is_named(tmp_path: Path) -> None:
    no_column = write_csv(tmp_path / "dnc.csv", [["Name"], ["A"]])
    with pytest.raises(leads.LeadsError, match=r"dnc\.csv: no email column found in the header \(its header must name"):
        leads.load_suppression([no_column])
    empty = tmp_path / "empty.csv"
    empty.write_text("")
    with pytest.raises(leads.LeadsError, match=r"do-not-contact list empty\.csv: the file is empty"):
        leads.load_suppression([empty])
    with pytest.raises(leads.LeadsError, match=r"do-not-contact list gone\.csv: No such file or directory"):
        leads.load_suppression([tmp_path / "gone.csv"])
    # A list that blocks nobody (header only, or a column of blanks) must not pass for a clean check.
    blank = write_csv(tmp_path / "blank.csv", [["Name", "Email"], ["A", ""]])
    with pytest.raises(leads.LeadsError, match=r'blank\.csv: column "Email" holds no entries; nothing was checked'):
        leads.load_suppression([blank])


def test_main_with_suppress(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    rows = [["Email"], ["gone@good.example"], *([f"p{i}@good.example"] for i in range(4))]
    path = write_csv(tmp_path / "l.csv", rows)
    dnc = write_csv(tmp_path / "dnc.csv", [["Email"], ["gone@good.example"]])
    assert leads.main([str(path), "--offline", "--suppress", str(dnc), "--suppress", str(dnc)]) == 1
    out = capsys.readouterr()
    assert out.err.count('dnc.csv: read column "Email", entries: 1') == 2
    text = out.out
    assert "Invalid:   1" in text and "Risky:     1" in text
    assert "1 on a do-not-contact list" in text and "1 more than 3 at one company" in text
    assert "delete them before upload" in text and "move them to a later send" in text
    assert "@" not in text
    # Without a do-not-contact hit the exit code stays 0, crowded rows or not.
    assert leads.main([str(path), "--offline"]) == 0
    capsys.readouterr()
    bad = write_csv(tmp_path / "bad.csv", [["Email"], ["nope"]])
    assert leads.main([str(path), "--offline", "--suppress", str(bad)]) == 2
    assert "do-not-contact list bad.csv: row 2" in capsys.readouterr().err


def test_suppressed_rows_do_not_count_as_dead_domains(tmp_path: Path) -> None:
    n = leads.MAX_SILENT
    rows = [["Email"], *([f"p{i}@d{i}.example"] for i in range(n)), ["ok@good.example"]]
    suppress = leads.Suppression(frozenset({"ok@good.example"}))
    table = {f"d{i}.example": "no_mail" for i in range(n)}
    with pytest.raises(leads.LeadsError, match="--offline"):
        leads.check(write_csv(tmp_path / "l.csv", rows), lookup=_lookup(table), suppress=suppress)


# --- reading the file ----------------------------------------------------------------------------


@pytest.mark.parametrize(("line", "expected"), [("a,b", ","), ("a;b;c", ";"), ("a\tb", "\t"), ("email", ",")])
def test_delimiter(line: str, expected: str) -> None:
    assert leads.pick_delimiter(line) == expected


def test_column_choice() -> None:
    assert leads.pick_column(["Name", " Work Email "], None) == 1
    assert leads.pick_column(["Email (old)", "Email"], None) == 1  # an exact name wins
    assert leads.pick_column(["Name", "Contact e-mail"], None) == 1
    assert leads.pick_column(["Name", "Addr"], " ADDR ") == 1
    assert leads.pick_column(["Email Status", "Primary Email"], None) == 1
    with pytest.raises(leads.LeadsError, match="--column"):
        leads.pick_column(["Name", "Phone"], None)
    with pytest.raises(leads.LeadsError, match="no column named"):
        leads.pick_column(["Name", "Email"], "Mail")


def test_rows_are_numbered_as_a_spreadsheet_shows_them(tmp_path: Path) -> None:
    path = tmp_path / "l.csv"
    path.write_text('﻿Name;Email\n"two\nlines";a@good.example\n;\nC\nD;\n', encoding="utf-8")
    name, cells = leads.read_cells(path, None)
    assert name == "Email"
    assert list(cells) == [(2, "a@good.example"), (4, ""), (5, "")]  # blank row 3 skipped; short row 4 is blank


@pytest.mark.parametrize(
    ("content", "message"),
    [(b"", "empty"), (b"Email\n\xff\xfe@x\n", "UTF-8"), (b"PK\x03\x04rest", "Excel")],
)
def test_unreadable_files(tmp_path: Path, content: bytes, message: str) -> None:
    path = tmp_path / "l.csv"
    path.write_bytes(content)
    with pytest.raises(leads.LeadsError, match=message):
        leads.check(path)


def test_malformed_csv_names_the_row(tmp_path: Path) -> None:
    big = "x" * (csv.field_size_limit() + 1)
    with pytest.raises(leads.LeadsError, match="header"):
        leads.check(write_csv(tmp_path / "h.csv", [[big]]))
    with pytest.raises(leads.LeadsError, match="row 3"):
        leads.check(write_csv(tmp_path / "b.csv", [["Email"], ["a@good.example"], [big]]))


# --- the report and the command -------------------------------------------------------------------


def test_report_and_render(tmp_path: Path) -> None:
    path = write_csv(tmp_path / "l.csv", [["Email"], ["ana@good.example"], ["bad"], ["di@slow.example"]])
    report = leads.check(path, lookup=_lookup({"slow.example": "unknown"}))
    assert report.counts == {"valid": 1, "risky": 1, "invalid": 1} and report.rows_checked == 3
    assert [r.row for r in report.rows] == [3, 4]
    text = leads.render(report)
    assert "format and domain checks" in text and "row 3" in text and "run the check again later" in text
    assert "@" not in text
    clean = leads.render(leads.check(write_csv(tmp_path / "c.csv", [["Email"], ["ana@good.example"]])))
    assert "Rows to look at" not in clean and "--offline" in clean


def test_a_long_report_says_its_counts_again_at_the_end(tmp_path: Path) -> None:
    def text(bad: int) -> str:
        return leads.render(leads.check(write_csv(tmp_path / "l.csv", [["Email"], ["a@good.example"], *([["x"]] * bad)])))

    short, long = text(leads.LONG), text(leads.LONG + 1)
    for line in ("Checked ", "  Invalid: ", "By reason: "):
        assert short.count(line) == 1 and long.count(line) == 2
    assert long.rindex("By reason: ") > long.rindex(f"row {leads.LONG + 2}")


def test_every_domain_dead_means_the_network_not_the_list(tmp_path: Path) -> None:
    n = leads.MAX_SILENT
    path = write_csv(tmp_path / "l.csv", [["Email"], *([f"p{i}@d{i}.example"] for i in range(n))])
    with pytest.raises(leads.LeadsError, match="--offline"):
        leads.check(path, lookup=_lookup({f"d{i}.example": "no_mail" for i in range(n)}))
    # One live domain is enough to trust the answers, but a high dead share is flagged.
    path = write_csv(tmp_path / "m.csv", [["Email"], *([f"p{i}@d{i}.example"] for i in range(n + 1))])
    report = leads.check(path, lookup=_lookup({f"d{i}.example": "no_mail" for i in range(n)}))
    assert report.counts["invalid"] == n
    text = leads.render(report)
    assert "unusually high share of dead domains" in text and "By reason: 5 domain does not accept email" in text


def test_a_column_of_non_addresses_gets_a_hint(tmp_path: Path) -> None:
    path = write_csv(tmp_path / "l.csv", [["Email"], ["yes"], ["no"], ["a@good.example"]])
    text = leads.render(leads.check(path))
    assert "Format OK:  1" not in text and "Format OK: 1" in text
    assert 'Is "Email" the right column?' in text


def test_main_prints_json_and_saves_nothing(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    path = write_csv(tmp_path / "l.csv", [["Email"], ["ana@good.example"], ["bo@dead.example"]])
    resolver = FakeResolver({**GOOD, ("dead.example", "MX"): dns.resolver.NXDOMAIN})
    assert leads.main([str(path), "--json"], resolver=resolver) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["counts"] == {"valid": 1, "risky": 0, "invalid": 1} and out["dns_checked"] is True
    assert out["rows"] == [{"row": 3, "status": "invalid", "reason": leads.NO_MAIL}]
    assert sorted(p.name for p in tmp_path.iterdir()) == ["l.csv"]


def test_main_uses_the_system_resolver(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: Any) -> None:
    monkeypatch.setattr(leads, "default_resolver", lambda: FakeResolver(GOOD))
    path = write_csv(tmp_path / "l.csv", [["Email"], ["ana@good.example"]])
    assert leads.main([str(path)]) == 0
    out = capsys.readouterr()
    assert "Valid:     1" in out.out and out.err.strip() == leads.NOTICE


def test_an_unexpected_error_never_prints_its_message(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: Any
) -> None:
    def boom(*_a: Any, **_k: Any) -> None:
        raise RuntimeError("ana@good.example")

    monkeypatch.setattr(leads, "check", boom)
    assert leads.main([str(tmp_path / "l.csv"), "--offline"]) == 2
    err = capsys.readouterr().err
    assert "RuntimeError" in err and "@" not in err


@pytest.mark.parametrize(
    ("args", "resolver", "message"),
    [
        (["missing.csv", "--offline"], None, "No such file"),
        (["l.csv"], FakeResolver(root=dns.resolver.NoNameservers), "DNS isn't answering"),
        (["l.csv", "--offline", "--column", "Mail"], None, "no column named"),
    ],
)
def test_main_errors(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: Any, args: list[str], resolver: Any, message: str
) -> None:
    monkeypatch.chdir(tmp_path)
    write_csv(tmp_path / "l.csv", [["Email"], ["ana@good.example"]])
    assert leads.main(args, resolver=resolver) == 2
    err = capsys.readouterr().err
    assert err.startswith("gtm leads check: ") and message in err


def test_cli(tmp_path: Path) -> None:
    path = write_csv(tmp_path / "l.csv", [["Name", "Email"], ["A", "ana@good.example"], ["B", "nope"]])
    cli = str(REPO / "cli" / "gtm")
    run = subprocess.run([cli, "leads", "check", str(path), "--offline"], capture_output=True, text=True, check=False)
    assert run.returncode == 0, run.stderr
    assert "Invalid:   1" in run.stdout and "row 3" in run.stdout and "@" not in run.stdout
    for bad in (["leads"], ["leads", "check"], ["leads", "list", "x.csv"]):
        proc = subprocess.run([cli, *bad], capture_output=True, text=True, check=False)
        assert proc.returncode != 0 and "usage: gtm leads check" in proc.stderr


def test_cli_says_how_to_install_the_library(tmp_path: Path) -> None:
    bindir = tmp_path / "bin"
    bindir.mkdir()
    real = shutil.which("python3")
    (bindir / "python3").write_text(f'#!/bin/sh\n[ "$2" = "import email_validator" ] && exit 1\nexec {real} "$@"\n')
    (bindir / "python3").chmod(0o755)
    env = {**os.environ, "PATH": f"{bindir}:{os.environ['PATH']}"}
    proc = subprocess.run(
        [str(REPO / "cli" / "gtm"), "leads", "check", "x.csv"], capture_output=True, text=True, env=env, check=False
    )
    assert proc.returncode == 1 and "--require-hashes" in proc.stderr and "requirements-runtime.txt" in proc.stderr


def _pins(name: str) -> dict[str, str]:
    text = (REPO / name).read_text(encoding="utf-8")
    return {m.group(1): m.group(0) for m in re.finditer(r"^([a-z0-9-]+)==\S+(?: \\\n\s+--hash=\S+)+", text, flags=re.M)}


def test_runtime_pins_are_the_full_pins_minus_test_tools() -> None:
    runtime, full = _pins("requirements-runtime.txt"), _pins("requirements.txt")
    assert {"email-validator", "dnspython", "idna", "jsonschema", "pyyaml"} <= runtime.keys()
    assert not runtime.keys() & {"hypothesis", "scipy", "numpy", "pytest", "pytest-cov", "ruff", "mypy"}
    assert all(full.get(name) == pin for name, pin in runtime.items())


# --- properties ---------------------------------------------------------------------------------

local_parts = st.from_regex(r"[a-z][a-z0-9._-]{0,15}[a-z0-9]", fullmatch=True).filter(lambda s: ".." not in s)
addresses = st.builds(lambda lp, d: f"{lp}@{d}", local_parts, domains())
cells = st.one_of(addresses, st.text(max_size=30), addresses.map(str.upper), addresses.map(lambda s: f"  {s} "))
outcomes = st.sampled_from(["ok", "no_mx", "unknown", "no_mail"])


@settings(max_examples=examples(60))
@given(st.lists(cells, max_size=25), st.dictionaries(domains(), outcomes, max_size=5), st.booleans())
def test_reports_never_contain_an_address(values: list[str], table: dict[str, str], offline: bool) -> None:
    lookup = None if offline else _lookup(table)
    rows = list(leads.classify(enumerate(values, start=2), lookup))
    assert [r.row for r in rows] == list(range(2, len(values) + 2))
    assert all(r.status in {"valid", "risky", "invalid"} for r in rows)
    assert all((r.status == "valid") == (r.reason == "") for r in rows)
    report = leads.Report("Email", not offline, len(rows), {"valid": 0, "risky": 0, "invalid": 0}, rows)
    text = leads.render(report) + json.dumps(report.to_json())
    for value in values:
        if "@" in value and value.strip():
            assert value.strip() not in text


@settings(max_examples=examples(60))
@given(st.lists(addresses, min_size=1, max_size=15), st.randoms(use_true_random=False))
def test_the_first_copy_is_kept_and_every_later_copy_is_flagged(values: list[str], rnd: Any) -> None:
    doubled = values + [rnd.choice([str.upper, str.lower, str.title])(rnd.choice(values)) for _ in values]
    rows = list(leads.classify(enumerate(doubled, start=2), None))
    firsts: dict[str, int] = {}
    for row, value in zip(rows, doubled, strict=True):
        key = value.lower()
        if key in firsts:
            assert row.reason == f"duplicate of row {firsts[key]}"
        else:
            firsts[key] = row.row
            assert not row.reason.startswith("duplicate")


header_names = st.from_regex(r"[A-Za-z][A-Za-z ]{0,10}", fullmatch=True).filter(lambda s: "mail" not in s.lower())
csv_cells = st.text(st.characters(exclude_categories=("Cs",), exclude_characters="\x00\r"), max_size=20)


@settings(max_examples=examples(60))
@given(
    st.lists(header_names, min_size=1, max_size=4, unique_by=str.lower),
    st.integers(0, 4),
    st.lists(st.lists(csv_cells, min_size=5, max_size=5), max_size=10),
    st.sampled_from(leads.DELIMITERS),
)
def test_any_csv_round_trips_its_email_column(
    tmp_path_factory: pytest.TempPathFactory, others: list[str], pos: int, body: list[list[str]], delimiter: str
) -> None:
    header = [*others]
    header.insert(min(pos, len(header)), "Email")
    rows = [r[: len(header)] for r in body]
    path = write_csv(tmp_path_factory.mktemp("csv") / "l.csv", [header, *rows], delimiter)
    name, got = leads.read_cells(path, None)
    want = [
        (n, r[header.index("Email")])
        for n, r in enumerate(rows, start=2)
        if any(c.strip() for c in r)
    ]
    assert name == "Email"
    assert list(got) == want


# --- the per-company hard limit and the list's age ----------------------------------------------

TODAY = leads.date(2026, 12, 5)


def test_past_the_hard_limit_at_one_company_rows_are_invalid_and_the_check_exits_1(tmp_path: Path) -> None:
    cells = [f"p{i}@acme.example" for i in range(7)] + [f"p{i}@gmail.com" for i in range(7)]
    rows = list(leads.classify(enumerate(cells, start=2), None))
    crowded = leads.CROWDED.format(leads.MAX_PER_DOMAIN, 2)
    over = leads.OVER_LIMIT.format(leads.HARD_PER_DOMAIN, 2)
    assert [(r.status, r.reason) for r in rows[3:7]] == [("risky", crowded)] * 2 + [("invalid", over)] * 2
    assert all(r.status == "valid" for r in rows[7:])  # free mail is never one company
    path = write_csv(tmp_path / "l.csv", [["Email"], *([c] for c in cells)])
    assert leads.main([str(path), "--offline", "--verified-on", "2026-12-01"], today=TODAY) == 1
    six = write_csv(tmp_path / "six.csv", [["Email"], *([c] for c in cells[:5])])
    assert leads.main([str(six), "--offline", "--verified-on", "2026-12-01"], today=TODAY) == 0


def test_the_hard_limit_is_named_in_the_report(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    path = write_csv(tmp_path / "l.csv", [["Email"], *([f"p{i}@acme.example"] for i in range(6))])
    leads.main([str(path), "--offline"], today=TODAY)
    text = capsys.readouterr().out
    assert "1 more than 5 at one company (hard limit)" in text and "2 more than 3 at one company" in text
    assert "take them out of this list" in text and "@" not in text


@pytest.mark.parametrize(
    ("verified", "age", "days"),
    [("2026-12-05", "fresh", 0), ("2026-09-06", "fresh", 90), ("2026-09-05", "old", 91),
     ("2026-06-08", "old", 180), ("2026-06-07", "too old", 181)],
)  # fmt: skip
def test_list_age_boundaries(tmp_path: Path, verified: str, age: str, days: int) -> None:
    path = write_csv(tmp_path / "l.csv", [["Email"], ["ana@good.example"]])
    report = leads.check(path, verified_on=leads.date.fromisoformat(verified), today=TODAY)
    assert (report.list_age, report.list_age_days) == (age, days)
    assert leads.blocking(report) is (age == "too old")


def test_list_age_comes_from_the_file_name_when_not_given(tmp_path: Path) -> None:
    path = write_csv(tmp_path / "pilot-leads-verified-2026-11-30.csv", [["Email"], ["ana@good.example"]])
    assert leads.list_age(path, None, TODAY) == ("fresh", 5, "the file name")
    # --verified-on wins over the name.
    assert leads.list_age(path, leads.date(2026, 1, 1), TODAY) == ("too old", 338, "--verified-on")
    assert leads.list_age(tmp_path / "leads.csv", None, TODAY) == ("unknown", None, "none")
    assert leads.list_age(tmp_path / "v12026-11-301.csv", None, TODAY) == ("unknown", None, "none")  # digits run on


@pytest.mark.parametrize(
    ("name", "verified", "message"),
    [("l.csv", "2026-12-06", "in the future"), ("l-2027-01-01.csv", None, "in the future"),
     ("l-2026-13-40.csv", None, "not a real date")],
)  # fmt: skip
def test_bad_list_dates_are_refused(tmp_path: Path, name: str, verified: str | None, message: str) -> None:
    path = write_csv(tmp_path / name, [["Email"], ["ana@good.example"]])
    with pytest.raises(leads.LeadsError, match=message):
        leads.check(path, verified_on=leads.date.fromisoformat(verified) if verified else None, today=TODAY)


@pytest.mark.parametrize(
    ("args", "code", "says"),
    [(["--verified-on", "2026-11-01"], 0, "List age: 34 days since it was verified."),
     (["--verified-on", "2026-08-01"], 0, "older than 90. Verify the addresses again"),
     (["--verified-on", "2026-05-01"], 1, "too old to send"),
     ([], 0, "List age: unknown. Pass --verified-on")],
)  # fmt: skip
def test_main_reports_the_list_age(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], args: list[str], code: int, says: str
) -> None:
    path = write_csv(tmp_path / "l.csv", [["Email"], ["ana@good.example"]])
    assert leads.main([str(path), "--offline", *args], today=TODAY) == code
    text = capsys.readouterr().out
    assert says in text and "taken from the file name" not in text


def test_a_date_from_the_file_name_is_named_as_such(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    path = write_csv(tmp_path / "leads-2026-01-01-to-2026-11-30.csv", [["Email"], ["ana@good.example"]])
    assert leads.main([str(path), "--offline"], today=TODAY) == 1  # the first date in the name: January 1
    assert "(date taken from the file name; pass --verified-on" in capsys.readouterr().out
    assert leads.main([str(path), "--offline", "--verified-on", "2026-11-30"], today=TODAY) == 0


@pytest.mark.parametrize(
    ("local", "lookup"),
    [("info", "ok"), ("p", "no_mx"), ("p", "unknown")],
)
def test_the_hard_limit_outranks_every_risky_reason(local: str, lookup: str) -> None:
    cells = [f"p{i}@acme.example" for i in range(5)] + [f"{local}@acme.example"]
    rows = list(leads.classify(enumerate(cells, start=2), lambda d, i: lookup))
    assert (rows[5].status, rows[5].reason) == ("invalid", leads.OVER_LIMIT.format(leads.HARD_PER_DOMAIN, 2))


def test_main_refuses_a_future_or_malformed_date(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    path = write_csv(tmp_path / "l.csv", [["Email"], ["ana@good.example"]])
    assert leads.main([str(path), "--offline", "--verified-on", "2027-01-01"], today=TODAY) == 2
    assert "in the future" in capsys.readouterr().err
    with pytest.raises(SystemExit) as exc:
        leads.main([str(path), "--offline", "--verified-on", "12/01/2026"], today=TODAY)
    assert exc.value.code == 2
    assert "invalid fromisoformat value" in capsys.readouterr().err


def test_json_report_carries_the_list_age(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    path = write_csv(tmp_path / "l.csv", [["Email"], ["ana@good.example"]])
    leads.main([str(path), "--offline", "--json", "--verified-on", "2026-11-05"], today=TODAY)
    out = json.loads(capsys.readouterr().out)
    assert (out["list_age"], out["list_age_days"]) == ("fresh", 30)


def test_partial_and_multiline_suppression(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """Ported from Ralu Onyiuke's branch; council 2026-12-17 turned the folded-list case into a refusal."""
    contacts, stop = tmp_path / "contacts.csv", tmp_path / "stop.csv"
    contacts.write_text("email\njo@example.org\n")
    args = [str(contacts), "--offline", "--suppress", str(stop)]
    # A plain note, a note spanning lines with no address (passes and is counted), an open quote, text after a quote.
    for note, expected in [('"old"', 1), ('"old\nnote"', 1), ('"old', 2), ('"old" note', 2)]:
        stop.write_text(f"email,note\nana@example.org,{note}\njo@example.org,recent\n")
        assert leads.main(args) == expected
    stop.write_text('email,note\nana@example.org,"old\nnote"\njo@example.org,recent\n')
    assert "entries: 2, rows: 2, cells spanning lines: 1" in leads.load_suppression([stop]).loaded[0]
    capsys.readouterr()
    # Negative: a stray quote closed further down folds jo@ into ana@'s note; it is refused, never read as absent.
    stop.write_text('email,note\nana@example.org,"old\njo@example.org,recent\nend"\n')
    assert leads.main(args) == 2
    assert "row 2 has a cell spanning several lines with an address after a line break" in capsys.readouterr().err
    with pytest.raises(leads.LeadsError, match="look for a lone or misplaced"):
        leads.load_suppression([stop])
    stop.write_text("email\nana@example.org\njo@example.org\njo@example.org\n")
    assert leads.main([*args, "--suppress-count", "3"]) == 1  # duplicates count as entries
    assert leads.main([*args, "--suppress-count", "2"]) == 2
    assert "--suppress-count says 2 entries, but the file has 3 (3 rows, 0 cells spanning lines)" in capsys.readouterr().err
    assert leads.main([*args, "--suppress-count", "3", "--suppress-count", "3"]) == 2
    assert leads.main([*args, "--suppress-count", "0"]) == 2
    assert "must be 1 or more" in capsys.readouterr().err


def test_a_lead_list_with_folded_or_misquoted_rows_stops_the_check(tmp_path: Path) -> None:
    """Negative: strict CSV and the line-break check apply to the lead list too, so a stray quote can't hide a
    suppressed contact inside another row's note (council 2026-12-17, reproduced exit 0 before the fix)."""
    contacts, stop = tmp_path / "contacts.csv", tmp_path / "stop.csv"
    stop.write_text("email\nbo@example.org\n")
    for body in (
        'email,note\nana@example.org,"old\nbo@example.org,x\nend"\ncy@example.org,y\n',  # folded, quote closed
        'email\n"jo@example.org\nana@example.org\n',  # quote left open to the end
        'email,note\nana@example.org,"x" y\n',  # text after a closing quote
    ):
        contacts.write_text(body)
        assert leads.main([str(contacts), "--offline", "--suppress", str(stop)]) == 2
    contacts.write_text('email,note\nana@example.org,"line one\nline two"\n')
    assert leads.main([str(contacts), "--offline"]) == 0  # a notes cell spanning lines, with no address, is fine
    assert leads.main([str(contacts), "--offline", "--suppress-count", "1"]) == 2  # a count with no --suppress
    with pytest.raises(leads.LeadsError, match="header row could not be read as CSV"):
        (tmp_path / "h.csv").write_text('"email" x\njo@example.org\n')
        leads.read_cells(tmp_path / "h.csv", None)
