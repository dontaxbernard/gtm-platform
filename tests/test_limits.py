"""Per-company limits: the daily send cap and the minimum sample before a guardrail can stop a test."""

from __future__ import annotations

from pathlib import Path

import pytest
from conftest import ARMS_AB, T0, ts

from gtm.core.config import DEFAULT_LIMITS
from gtm.core.util import read_frontmatter, read_json, write_json
from gtm.experiments import entries, prereg
from gtm.safety.validation import validate_repo
from gtm.setup import bootstrap


def _locked(floor: int, min_delivered: int = 500) -> dict:
    d = {
        "id": "dec-20261104-question-subjects-k2p9",
        "type": "ab_test",
        "status": "planned",
        "prereg": {
            "hypothesis": "Question subjects lift positive replies.",
            "primary_metric": "positive_reply_rate",
            "secondary_metrics": [],
            "arms": [{"id": "A", "role": "control"}, {"id": "B", "role": "treatment"}],
            "min_delivered_per_arm": min_delivered,
            "min_days": 7,
            "segment": {"vertical": "fintech"},
            "pattern_keys": ["subject_line.question"],
            "lessons_applied": [],
            "guardrail_min_delivered": floor,
            "locked_at": None,
            "prereg_hash": None,
        },
    }
    return prereg.lock(d, T0)


def test_small_sample_breach_is_a_warning_not_a_stop() -> None:
    d = _locked(100)
    counts = {"A": {"delivered": 50}, "B": {"delivered": 50, "bounces": 4, "spam_complaints": 1}}
    blockers, breach = prereg.conclude_blockers(d, counts, ts(1))
    assert not breach
    want = "warning: arm B is over a guardrail limit on 50 delivered, but that is not yet a clear breach"
    assert any(want in b and "an early stop needs 100" in b for b in blockers)
    assert prereg.early_conclusion_error(blockers, breach, "loss").startswith("peeking")


def test_breach_after_the_minimum_still_stops_as_a_loss() -> None:
    d = _locked(100)
    counts = {"A": {"delivered": 150}, "B": {"delivered": 150, "bounces": 20}}
    blockers, breach = prereg.conclude_blockers(d, counts, ts(1))
    assert breach and not any("warning" in b for b in blockers)
    assert prereg.early_conclusion_error(blockers, breach, "loss") is None


def test_one_complaint_past_the_minimum_is_no_early_stop() -> None:
    # 1 in 150 is over 0.1%, but chance gives that 14% of the time: a warning, never an early loss.
    d = _locked(100)
    counts = {"A": {"delivered": 150}, "B": {"delivered": 150, "spam_complaints": 1}}
    blockers, breach = prereg.conclude_blockers(d, counts, ts(1))
    assert not breach
    warning = next(b for b in blockers if "not yet a clear breach" in b)
    assert "too few events" in warning and "needs 100 delivered" not in warning
    assert prereg.early_conclusion_error(blockers, breach, "loss").startswith("peeking")


def test_extreme_bounces_stop_at_once() -> None:
    d = _locked(100)
    assert prereg.conclude_blockers(d, {"A": {"delivered": 40}, "B": {"delivered": 40, "bounces": 10}}, ts(1))[1]
    assert not prereg.conclude_blockers(d, {"A": {"delivered": 40}, "B": {"delivered": 40, "bounces": 3}}, ts(1))[1]


def test_extreme_spam_stops_at_once() -> None:
    d = _locked(100)
    counts = {"A": {"delivered": 40}, "B": {"delivered": 40, "spam_complaints": 3}}
    assert prereg.conclude_blockers(d, counts, ts(1))[1]
    two = {"A": {"delivered": 40}, "B": {"delivered": 40, "spam_complaints": 2}}
    assert not prereg.conclude_blockers(d, two, ts(1))[1]


def test_no_warning_when_nothing_blocks() -> None:
    d = _locked(1000)
    counts = {"A": {"delivered": 600}, "B": {"delivered": 600, "bounces": 25}}
    assert prereg.conclude_blockers(d, counts, ts(8)) == ([], False)


def test_onboarding_writes_the_defaults() -> None:
    doc = bootstrap.client_document("acme", "Acme", secret_ref="env:X", owners=["@a"], domains=["acme.test"])
    assert doc["limits"] == DEFAULT_LIMITS == {"daily_send_cap": 350, "guardrail_min_delivered": 100}


def _plan(repo: entries.ClientRepo, slug: str, daily: int | None, audience: str) -> str:
    path = entries.plan(
        repo,
        slug=slug,
        hypothesis="Question subjects lift replies.",
        arms=ARMS_AB,
        pattern_keys=["subject_line.question"],
        audience=audience,
        daily_sends=daily,
        planned_per_arm=1000,
        now=T0,
    )
    return read_frontmatter(path)[0]["id"]


def test_lock_refuses_going_over_the_daily_cap(repo: entries.ClientRepo) -> None:
    first = _plan(repo, "first", 200, "list one")
    entries.lock(repo, first, T0)
    second = _plan(repo, "second", 200, "list two")
    with pytest.raises(entries.EntryError, match=rf"\({first} 200/day\), 400 in all against a cap of 350"):
        entries.lock(repo, second, T0)
    with pytest.raises(entries.EntryError, match="--daily-sends is required"):
        _plan(repo, "undeclared", None, "list three")
    fits = _plan(repo, "fits", 150, "list four")
    assert entries.lock(repo, fits, T0)["status"] == "running"


def test_non_experiments_may_leave_daily_sends_out(repo: entries.ClientRepo) -> None:
    path = entries.plan(
        repo, slug="icp-shift", hypothesis="Focus on audit-season buyers.", arms=[], type_="strategy", now=T0
    )
    assert "daily_sends" not in read_frontmatter(path)[0]["prereg"]


def test_lock_refuses_while_a_running_experiment_states_no_daily_sends(repo: entries.ClientRepo) -> None:
    old = _plan(repo, "old", 100, "list one")
    path, d, body = repo.decision(old)
    del d["prereg"]["daily_sends"]  # an experiment planned before the cap existed
    repo.save_decision(path, d, body)
    entries.lock(repo, old, T0)
    with pytest.raises(entries.EntryError, match=rf"{old} state no daily sends"):
        entries.lock(repo, _plan(repo, "new", 100, "list two"), T0)


def test_validate_flags_running_campaigns_over_the_cap(client_repo: Path) -> None:
    repo = entries.ClientRepo(client_repo)
    entries.lock(repo, _plan(repo, "first", 300, "list one"), T0)
    doc = read_json(client_repo / "client.json")
    doc["limits"] = {"daily_send_cap": 200}
    write_json(client_repo / "client.json", doc)
    problems = [str(p) for p in validate_repo(client_repo)]
    assert any("state 300 daily sends, over the daily cap of 200" in p for p in problems)


def test_limits_are_per_company(client_repo: Path) -> None:
    doc = read_json(client_repo / "client.json")
    doc["limits"] = {"daily_send_cap": 500, "guardrail_min_delivered": 250}
    write_json(client_repo / "client.json", doc)
    repo = entries.ClientRepo(client_repo)
    assert repo.limits == {"daily_send_cap": 500, "guardrail_min_delivered": 250}
    entries.lock(repo, _plan(repo, "first", 300, "list one"), T0)
    d = entries.lock(repo, _plan(repo, "second", 200, "list two"), T0)
    assert d["prereg"]["daily_sends"] == 200 and d["prereg"]["guardrail_min_delivered"] == 250
    with pytest.raises(entries.EntryError, match="at most the daily cap of 500"):
        _plan(repo, "too-big", 501, "list three")
    with pytest.raises(entries.EntryError, match="more than 0"):
        _plan(repo, "zero", 0, "list three")


def test_cli_requires_daily_sends_for_experiments(client_repo: Path, capsys: pytest.CaptureFixture[str]) -> None:
    code = entries.main(
        ["--root", str(client_repo), "plan", "--slug", "x", "--hypothesis", "Short subjects lift replies.",
         "--arm", "A:control", "--arm", "B:treatment", "--pattern-key", "subject_line.statement"]
    )  # fmt: skip
    assert code == 1 and "--daily-sends is required" in capsys.readouterr().err
