"""The lead check on a 40,000-lead list the way a 7 to 15 year old company keeps it. Lead lists in stress tests are this
size (the owner's rule, 24 December 2026). Every row's right answer is known from what was planted there, and nothing
here shares code with the check. The DNS is a stand-in; people and companies are made up."""

from __future__ import annotations

import csv
import random
import time
from collections import Counter
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import dns.exception
import dns.resolver
import pytest

from gtm.sending import leads

LEADS = 40_000
TITLES = ("Account Executive", "SDR", "Buyer", "Estimator", "Dispatcher", "Sales Manager", "VP Sales", "CEO", "")


class Dns:
    """Most companies take mail; some are gone, have no mail record, or never answer. Each question takes a moment."""

    def __init__(self, kind: dict[str, str]) -> None:
        self.kind, self.asked = kind, Counter[str]()

    def resolve(self, name: str, rdtype: str) -> Any:
        if name == ".":
            return [SimpleNamespace()]
        self.asked[name] += rdtype == "MX"
        time.sleep(0.001)
        kind = self.kind[name]
        if kind == "silent":
            raise dns.exception.Timeout
        if kind == "gone":
            raise dns.resolver.NXDOMAIN
        if kind == "no mx" and rdtype != "A":
            raise dns.resolver.NoAnswer
        record = SimpleNamespace(address="8.8.8.8") if rdtype == "A" else SimpleNamespace(preference=1, exchange="m.")
        return [record]


def old_list(seed: int) -> tuple[list[list[str]], list[str], dict[str, str], list[str]]:
    """The rows, the right answer for each, what DNS says about each domain, and who asked for no email."""
    r = random.Random(seed)
    sites = [f"company{n}.example" for n in range(LEADS // 3)]
    kinds = r.choices(("ok", "gone", "no mx", "silent"), (88, 5, 4, 3), k=len(sites))
    dns_says = dict(zip(sites, kinds, strict=True))
    # A purchased list of one dead region: more companies in a row with no answer than a network failure would show.
    dns_says |= dict.fromkeys(sites[:20], "silent")
    rows: list[list[str]] = []
    want: list[str] = []
    said_no: list[str] = []
    seen: dict[str, str] = {}
    known: list[str] = []
    at_company: Counter[str] = Counter()
    for n in range(LEADS):
        planted = r.random()
        if planted < 0.05:
            email, answer = r.choice((("", "blank"), ("n/a", "bad format"), ("ask at front desk", "bad format"), ("x@", "bad format")))
        elif planted < 0.2 and known:
            email = r.choice(known)
            answer = "said no" if seen[email] == "said no" else "duplicate"
            email = r.choice((email, email.upper(), f" {email} "))
        else:
            site = sites[n] if n < 20 else r.choice(sites)
            email = f"person{n}@{site}"
            if planted > 0.97:
                answer = "said no"
                said_no.append(email)
            elif dns_says[site] == "gone":
                answer = "gone"
            else:
                at_company[site] += 1
                over = at_company[site]
                answer = ("over the hard limit" if over > 5 else dns_says[site] if dns_says[site] != "ok"
                          else "crowded" if over > 3 else "good")  # fmt: skip
            seen[email] = answer
            known.append(email)
        rows.append([r.choice(("Ana", "Bo", "Zoë", "J.R.")), email, r.choice(TITLES), "note\nof two lines" if n % 50 == 0 else ""])
        want.append(answer)
    return rows, want, dns_says, said_no


SAYS = {
    "": "good", leads.BLANK: "blank", leads.BAD_FORMAT: "bad format", leads.NO_MAIL: "gone", leads.NO_MX: "no mx",
    leads.UNCHECKED: "silent", leads.SUPPRESSED: "said no", "duplicate": "duplicate",
}  # fmt: skip


def answer(reason: str) -> str:
    if reason.startswith("more than"):
        return "over the hard limit" if "hard limit" in reason else "crowded"
    return SAYS["duplicate" if reason.startswith("duplicate") else reason]


def wrong_rows(seed: int, folder: Path) -> tuple[list[tuple[int, str, str]], leads.Report, Dns]:
    """The rows whose answer is not the planted one."""
    rows, want, dns_says, said_no = old_list(seed)
    path, no = folder / "leads.csv", folder / "no.csv"
    with path.open("w", encoding="utf-8", newline="") as f:
        csv.writer(f).writerows([["First Name", "Email", "Title", "Notes"], *rows])
    with no.open("w", encoding="utf-8", newline="") as f:
        customers = ([f"@customer{n}.example"] for n in range(10_000))  # an old company's own customers, none on the list
        csv.writer(f).writerows([["Email"], *([x] for x in said_no), *customers])
    assert len(rows) == LEADS and min(Counter(want).values()) > 20 and len(set(want)) == 10
    resolver = Dns(dns_says)
    report = leads.check(path, lookup=leads.make_lookup(resolver), suppress=leads.load_suppression([no]))
    got = {r.row: answer(r.reason) for r in report.rows}
    return [(n, x, got.get(n, "good")) for n, x in enumerate(want, 2) if got.get(n, "good") != x], report, resolver


@pytest.mark.parametrize("seed", [1, 2, 3])
def test_every_row_of_a_40000_lead_list_gets_the_right_answer(
    seed: int, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    wrong, report, resolver = wrong_rows(seed, tmp_path)
    assert not wrong, (len(wrong), wrong[:5])
    assert report.rows_checked == LEADS
    assert set(resolver.asked.values()) == {1}, "each domain is asked about once"
    # Nobody scrolls back over thousands of rows: the counts are the last thing on the screen too.
    assert "Checked 40,000 rows" in "\n".join(leads.render(report).splitlines()[-15:])
    assert "domains checked so far" in capsys.readouterr().err


@pytest.mark.parametrize("name, bad", [
    ("MAX_PER_DOMAIN", 4),
    ("HARD_PER_DOMAIN", 6),
    ("person_key", lambda e: e.normalized + "."),
    ("parse", lambda cell, real=leads.parse: real(cell) if cell.strip() else leads.BAD_FORMAT),
    ("parse", lambda cell, real=leads.parse: real(cell) if cell == cell.strip() else leads.BAD_FORMAT),
    ("NO_MX", leads.NO_MAIL),
])  # fmt: skip
def test_the_stress_test_notices_a_planted_mistake(
    name: str, bad: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(leads, name, bad)
    assert wrong_rows(1, tmp_path)[0]


def test_the_stress_test_notices_a_check_that_gives_up_on_a_dead_region(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(leads, "GIVE_UP", leads.MAX_SILENT)  # how it was before a 40,000-lead list was tried
    with pytest.raises(leads.LeadsError, match="in a row got no answer"):
        wrong_rows(1, tmp_path)
