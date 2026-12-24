"""Audit 2026-12-17, pull request 4 (T8): `gtm report`, one ledger of a company's tests. All names are fictional."""

from __future__ import annotations

import csv
import io
from pathlib import Path
from typing import Any

import pytest
from conftest import RunExperiment, ts

from gtm.core.util import write_frontmatter
from gtm.digest import report
from gtm.experiments import entries, stats


def edit(repo: entries.ClientRepo, dec_id: str, change: Any) -> None:
    path, d, body = repo.decision(dec_id)
    change(d)
    write_frontmatter(path, d, body)


def test_the_ledger_lists_every_test_with_its_recorded_result(
    repo: entries.ClientRepo, run_experiment: RunExperiment, capsys: pytest.CaptureFixture[str]
) -> None:
    won, d = run_experiment((1200, 12), (1200, 30), slug="question-subjects")
    run_experiment(slug="short-intros", conclude=False)
    name, rows = report.ledger(repo.root)
    assert [r["status"] for r in rows] == ["concluded", "running"]
    first, running = rows
    res = d["results"]
    assert first["id"] == won and first["outcome"] == "win" and first["compared"] == "B vs A"
    assert first["lift"] == f"{res['lift']['relative'] * 100:+.1f}%" and first["lift"].startswith("+")
    low, high = res["lift"]["ci95_relative"]
    assert first["lift_range"] == f"{low * 100:+.1f}% to {high * 100:+.1f}%"
    assert first["p_beat"] == "99.8%" and first["needed"] == "90.0%"
    assert first["counts"] == "A: 12 positive replies of 1,200 (1.0%); B: 30 positive replies of 1,200 (2.5%)"
    assert first["metric"] == "positive reply rate (an early signal, not meetings or revenue)"
    assert first["data"] == "Real: read from the sending tool" and first["guardrails"] == "ok"
    assert first["type"] == "ab test" and first["hypothesis"].startswith("Question subjects")
    assert running["outcome"] == "running: no result until it concludes"
    assert running["lift"] == running["p_beat"] == running["data"] == running["counts"] == ""
    assert report.summary(rows) == "2 tests: 1 concluded, 1 running. Results: 1 win"
    assert report.summary(rows[:1]) == "1 test: 1 concluded. Results: 1 win"
    assert report.summary(rows[1:]) == "1 test: 1 running"
    assert report.main([str(repo.root)]) == 0
    out = capsys.readouterr()
    assert out.out.startswith("<!DOCTYPE html>") and f"Tests: {name}" in out.out and won in out.out
    assert "<script" not in out.out and "http" not in out.out  # a self-contained page that loads nothing
    assert "SIMULATED" not in out.out and "keep it with the company" in out.err


def test_the_outcomes_are_the_engines_own() -> None:
    assert set(report.OUTCOMES) == set(stats.OUTCOMES)


def test_interim_results_on_a_running_test_are_not_shown(
    repo: entries.ClientRepo, run_experiment: RunExperiment
) -> None:
    dec_id, _ = run_experiment(conclude=False)
    edit(repo, dec_id, lambda d: d.update(results={"outcome": "win", "lift": {"relative": 0.5, "arm": "B"}}))
    row = report.ledger(repo.root)[1][0]
    assert row["outcome"].startswith("running") and row["lift"] == row["compared"] == ""


def test_a_loss_names_its_version_and_says_why(repo: entries.ClientRepo, run_experiment: RunExperiment) -> None:
    dec_id, d = run_experiment((1200, 12), (1200, 30))
    res = {**d["results"], "outcome": "loss", "guardrails_ok": False, "guardrails_not_measured": ["spam"],
           "warnings": ["arm B: bounce_rate over its limit"]}  # fmt: skip
    edit(repo, dec_id, lambda x: x.update(results=res))
    row = report.ledger(repo.root)[1][0]
    assert row["outcome"] == "loss (a guardrail was breached)" and row["compared"] == "B vs A"
    assert row["guardrails"] == "breached; some not measured"  # a breach is never hidden behind "not measured"
    assert row["notes"] == "arm B: bounce_rate over its limit"
    assert report.summary([row]) == "1 test: 1 concluded. Results: 1 loss"


def test_simulated_data_is_labelled(repo: entries.ClientRepo, run_experiment: RunExperiment, tmp_path: Path) -> None:
    run_experiment()
    out = tmp_path / "demo.html"
    assert report.main([str(repo.root), "--simulated", "--out", str(out)]) == 0
    page = out.read_text()
    assert "SIMULATED DATA: these are not real results." in page and "Simulated: read from the sending tool" in page
    assert "Real:" not in page


def test_free_text_is_escaped_and_cannot_run_as_a_formula(
    repo: entries.ClientRepo, run_experiment: RunExperiment
) -> None:
    dec_id, _ = run_experiment((1200, 30), (1200, 12))  # B is worse: a negative lift
    edit(repo, dec_id, lambda d: d["prereg"].update(hypothesis='=HYPERLINK("x") <b>bold</b> & more'))
    name, rows = report.ledger(repo.root)
    page = report.to_html(name, rows, "2026-12-18")
    assert "<b>bold</b>" not in page and "&lt;b&gt;bold&lt;/b&gt; &amp; more" in page
    table = list(csv.reader(io.StringIO(report.to_csv(rows))))
    assert table[0][:2] == ["Test", "What it tried"] and len(table) == 2
    cells = dict(zip(table[0], table[1], strict=True))
    assert cells["What it tried"].startswith("'=HYPERLINK") and cells["Lift"].startswith("'-")
    assert cells["Lift, 95% range"].startswith("'-")


@pytest.mark.parametrize(
    ("change", "column", "shown"),
    [
        (lambda d: d.update(provenance="manual", verified_by="@sam-reviewer"), "data",
         "Real: entered by hand, verified by @sam-reviewer"),
        (lambda d: d.update(provenance=None, verified_by=None), "data", "Real: entered by hand, not yet verified"),
        (lambda d: d.update(crm_outcomes={"opportunities": 2, "pipeline_usd": 48000}), "pipeline", "$48,000"),
        (lambda d: d["results"]["per_arm"]["A"].pop("positive_replies"), "counts", "A: not recorded"),
        (lambda d: d["results"]["per_arm"]["A"].update(delivered=0, positive_replies=0), "counts",
         "A: 0 positive replies of 0;"),
        (lambda d: d["results"].update(p_beat_control=0.0004), "p_beat", "<0.1%"),
        (lambda d: d["results"].update(p_beat_control=0.99996), "p_beat", ">99.9%"),  # never shown as certain
    ],
)  # fmt: skip
def test_cells_from_recorded_values(
    repo: entries.ClientRepo, run_experiment: RunExperiment, change: Any, column: str, shown: str
) -> None:
    dec_id, _ = run_experiment()
    edit(repo, dec_id, change)
    assert report.ledger(repo.root)[1][0][column].startswith(shown)


def test_what_was_done_about_a_test(repo: entries.ClientRepo, run_experiment: RunExperiment) -> None:
    won, _ = run_experiment((1200, 12), (1200, 30))
    entries.promote_winner(repo, won, mechanism="m" * 90, falsifier="f" * 20, boundary="b" * 20, now=ts(9))
    assert report.ledger(repo.root)[1][0]["follow_up"] == "rolled out as a winner"


@pytest.mark.parametrize(
    ("status", "shown"),
    [("planned", "not started"), ("abandoned", "abandoned: list too old"),
     ("concluded", "decided (not a measured test)")],
)  # fmt: skip
def test_tests_with_no_result(
    repo: entries.ClientRepo, run_experiment: RunExperiment, status: str, shown: str
) -> None:
    dec_id, _ = run_experiment(conclude=False)
    edit(repo, dec_id, lambda d: d.update(status=status, abandon_reason="list too old", type="strategy", results=None,
                                          prereg={"hypothesis": d["prereg"]["hypothesis"]}))  # no metric either
    row = report.ledger(repo.root)[1][0]
    assert row["outcome"] == shown and row["data"] == row["lift"] == ""  # no numbers: no source claimed


def test_a_workspace_with_no_tests(repo: entries.ClientRepo) -> None:
    name, rows = report.ledger(repo.root)
    assert rows == [] and report.summary(rows) == "No tests yet"
    assert "No tests yet." in report.to_html(name, rows, "2026-12-18")
    assert report.to_csv(rows).count("\n") == 1


@pytest.mark.parametrize(
    ("break_it", "message"),
    [
        (lambda d: d["results"]["lift"].update(relative="a lot"), "expected a number, found 'a lot'"),
        (lambda d: d["results"]["lift"].update(relative=True), "expected a number, found True"),
        (lambda d: d["results"]["lift"].update(ci95_relative=[0.1]), "ci95_relative must be two numbers"),
        (lambda d: d["results"].update(lift=["x"]), "results.lift must be a map"),
        (lambda d: d.update(results="won"), "results must be a map"),
        (lambda d: d.update(prereg="x"), "prereg must be a map"),
        (lambda d: d["results"]["per_arm"].update(A="?"), "results.per_arm.A must be a map"),
        (lambda d: d["results"]["per_arm"]["A"].update(delivered="1200"), "expected a number, found '1200'"),
        (lambda d: d.update(crm_outcomes={"pipeline_usd": "lots"}), "expected a number, found 'lots'"),
        (lambda d: d["results"].update(outcome="insufficient"), "unknown outcome 'insufficient'"),
        (lambda d: d["prereg"].update(arms=2), "prereg.arms must be a list"),
        (lambda d: d["results"].update(outcome=["win"]), "unknown outcome ['win']"),
        (lambda d: d["results"].update(guardrails_ok="yes"), "guardrails_ok must be true or false"),
        (lambda d: d["results"].update(warnings="careful"), "results.warnings must be a list"),
        (lambda d: d.update(status="paused"), "unknown status 'paused'"),
        (lambda d: d.update(provenance="simulator"), "unknown provenance 'simulator'"),
        (lambda d: d["prereg"].update(primary_metric="made_up_metric"), "unknown metric 'made_up_metric'"),
    ],
)
def test_a_recorded_value_of_the_wrong_kind_stops_the_report(
    repo: entries.ClientRepo, run_experiment: RunExperiment, capsys: pytest.CaptureFixture[str], break_it: Any,
    message: str,
) -> None:  # fmt: skip
    dec_id, _ = run_experiment()
    edit(repo, dec_id, break_it)
    assert report.main([str(repo.root)]) == 1
    err = capsys.readouterr().err
    assert message in err and "decisions/" in err and "Traceback" not in err


def test_a_damaged_decision_or_missing_workspace_stops_it(
    repo: entries.ClientRepo, run_experiment: RunExperiment, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    dec_id, _ = run_experiment()
    repo.decision(dec_id)[0].write_text("---\nid: [unclosed\n---\n")
    assert report.main([str(repo.root)]) == 1
    assert "can't read the company's tests" in capsys.readouterr().err
    assert report.main([str(tmp_path / "nowhere")]) == 1
    assert "is not a company workspace (no client.json)" in capsys.readouterr().err


def test_writing_it_to_a_file(
    repo: entries.ClientRepo, run_experiment: RunExperiment, tmp_path: Path, capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:  # fmt: skip
    run_experiment()
    home, outside = tmp_path / "gtm-home", tmp_path / "desktop"
    home.mkdir()
    outside.mkdir()
    monkeypatch.setenv("GTM_CLIENTS_DIR", str(tmp_path / "clients"))
    (tmp_path / "clients").mkdir()
    refused = [
        ([str(home / "tests.html")], "a gtm folder that must not hold a company's report"),
        ([str(tmp_path / "clients" / "tests.html")], "a gtm folder"),  # gtm's own folders, also run directly
        ([str(report.ENGINE_ROOT / "tests.html")], "a gtm folder"),  # refused even with no --forbid
        ([str(outside)], "is a folder"),
        ([str(outside / "missing" / "tests.html")], "does not exist"),
    ]
    for out, message in refused:
        assert report.main([str(repo.root), "--forbid", str(home), "--out", *out]) == 1
        assert message in capsys.readouterr().err
    assert not list(home.iterdir()) and not (report.ENGINE_ROOT / "tests.html").exists()

    def full_disk(*_: Any, **__: Any) -> None:
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(report, "write_text", full_disk)
    assert report.main([str(repo.root), "--out", str(outside / "tests.html")]) == 1
    err = capsys.readouterr().err
    assert "can't write" in err and "No space left on device" in err and "Traceback" not in err
    monkeypatch.undo()
    target = outside / "tests.csv"
    for _ in range(2):  # a second run replaces the file whole
        assert report.main([str(repo.root), "--csv", "--out", str(target), "--forbid", str(home)]) == 0
        assert "1 test: 1 concluded" in capsys.readouterr().out
    assert target.read_text().startswith("Test,What it tried,Status")


def test_options_take_no_abbreviation(repo: entries.ClientRepo, capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as exit_info:
        report.main([str(repo.root), "--cs"])
    assert exit_info.value.code == 2 and "unrecognized arguments" in capsys.readouterr().err
