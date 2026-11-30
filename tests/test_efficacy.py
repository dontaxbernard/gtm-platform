"""Lesson efficacy (spec §4; acceptance #13)."""

from __future__ import annotations

from typing import Any

import pytest

from gtm.experiments import efficacy

LESSON = {
    "id": "les-20261010-trigger-event-angle-q7d1",
    "status": "active",
    "channel": "email",
    "applies_to": {"verticals": ["fintech"], "personas": ["VP Engineering"]},
}


def rec(i: int, outcome: str, applied: bool, **over: Any) -> efficacy.TestRecord:
    base: dict[str, Any] = {
        "decision_id": f"dec-20261101-t{i}-0000",
        "channel": "email",
        "segment": {"vertical": "fintech", "persona": "VP Engineering"},
        "lessons_applied": (LESSON["id"],) if applied else (),
        "outcome": outcome,
    }
    base.update(over)
    return efficacy.TestRecord(**base)


def make_tests(applied_wins: int, applied_n: int, base_wins: int, base_n: int) -> list[efficacy.TestRecord]:
    out = [rec(i, "win" if i < applied_wins else "loss", True) for i in range(applied_n)]
    out += [rec(100 + i, "win" if i < base_wins else "inconclusive", False) for i in range(base_n)]
    return out


def test_hurting_lesson_triggers_deprecation_proposal() -> None:
    res = efficacy.evaluate_lesson(LESSON, make_tests(1, 8, 12, 20))
    assert res.efficacy["applications"] == 8
    assert res.efficacy["wins_when_applied"] == 1
    assert res.efficacy["baseline_win_rate"] == 0.6
    assert res.efficacy["status"] == "hurting"
    assert res.proposal is not None
    assert res.proposal["action"] == "deprecate"
    assert res.proposal["lesson_id"] == LESSON["id"]


def test_helping_and_neutral() -> None:
    assert efficacy.evaluate_lesson(LESSON, make_tests(7, 8, 4, 20)).efficacy["status"] == "helping"
    neutral = efficacy.evaluate_lesson(LESSON, make_tests(3, 8, 7, 20))
    assert neutral.efficacy["status"] == "neutral"
    assert neutral.proposal is None


def test_unmeasured_below_min_applications_or_without_baseline() -> None:
    res = efficacy.evaluate_lesson(LESSON, make_tests(0, 7, 10, 10))
    assert res.efficacy["status"] == "unmeasured"
    assert res.efficacy["p_better"] is None
    no_base = efficacy.evaluate_lesson(LESSON, make_tests(0, 8, 0, 0))
    assert no_base.efficacy == {
        "applications": 8, "wins_when_applied": 0, "baseline_win_rate": None,
        "baseline_tests": 0, "p_better": None, "status": "unmeasured",
    }  # fmt: skip
    assert (
        efficacy.evaluate_lesson(LESSON, make_tests(0, 8, 0, 4), {"efficacy_min_applications": 20}).efficacy["status"]
        == "unmeasured"
    )


def test_baseline_only_uses_comparable_tests() -> None:
    tests = [
        *make_tests(4, 8, 0, 0),
        rec(200, "win", False, channel="linkedin"),
        rec(201, "win", False, segment={"vertical": "healthtech"}),
        rec(202, "loss", False, segment={"geo": "US"}),  # unspecified vertical overlaps
    ]
    res = efficacy.evaluate_lesson(LESSON, tests)
    assert res.efficacy["baseline_tests"] == 1
    assert res.efficacy["baseline_win_rate"] == 0.0


def test_evaluate_all_skips_inactive() -> None:
    lessons = [LESSON, {**LESSON, "id": "les-x", "status": "deprecated"}, {**LESSON, "id": "les-y", "status": "seed"}]
    assert [r.lesson_id for r in efficacy.evaluate_all(lessons, [])] == [LESSON["id"], "les-y"]


def test_record_from_decision() -> None:
    d = {
        "id": "dec-1",
        "type": "ab_test",
        "status": "concluded",
        "channel": "email",
        "prereg": {"segment": {"vertical": "fintech"}, "lessons_applied": ["les-a"]},
        "results": {"outcome": "win", "confidence": "medium"},
    }
    r = efficacy.record_from_decision(d, client_ref="c-12345678")
    assert r is not None and r.lessons_applied == ("les-a",) and r.client_ref == "c-12345678"
    assert r.outcome == "win"
    thin = efficacy.record_from_decision({**d, "results": {"outcome": "win", "confidence": "insufficient"}})
    assert thin is not None and thin.outcome == "inconclusive"
    assert efficacy.record_from_decision({**d, "status": "running"}) is None
    assert efficacy.record_from_decision({**d, "type": "strategy"}) is None
    assert efficacy.record_from_decision({**d, "results": {"outcome": "???"}}) is None


def test_p_better_is_deterministic() -> None:
    assert efficacy.p_better(5, 8, 2, 8) == efficacy.p_better(5, 8, 2, 8)
    assert efficacy.p_better(5, 8, 2, 8) == pytest.approx(0.95, abs=0.03)
