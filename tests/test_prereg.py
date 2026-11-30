"""Pre-registration hashing, locking and peeking rules (spec §3.3, §3.8.1, §3.8.3)."""

from __future__ import annotations

import copy
from typing import Any

import pytest
from conftest import T0, ts

from gtm.experiments import prereg


def decision(**over: Any) -> dict[str, Any]:
    d: dict[str, Any] = {
        "id": "dec-20261104-question-subjects-k2p9",
        "type": "ab_test",
        "status": "planned",
        "prereg": {
            "hypothesis": "Question subjects lift positive replies.",
            "primary_metric": "positive_reply_rate",
            "secondary_metrics": ["meetings_per_1k"],
            "arms": [{"id": "A", "role": "control"}, {"id": "B", "role": "treatment"}],
            "min_delivered_per_arm": 500,
            "min_days": 7,
            "segment": {"vertical": "fintech"},
            "pattern_keys": ["subject_line.question"],
            "lessons_applied": [],
            "locked_at": None,
            "prereg_hash": None,
        },
    }
    d.update(over)
    return d


def test_hash_ignores_lock_fields_and_key_order() -> None:
    d = decision()
    p = d["prereg"]
    h = prereg.prereg_hash(d)
    assert prereg.prereg_hash({**d, "prereg": {**p, "locked_at": "2026-11-04T17:00:00Z", "prereg_hash": "x"}}) == h
    assert prereg.prereg_hash({**d, "prereg": dict(reversed(list(p.items())))}) == h
    assert prereg.prereg_hash({**d, "prereg": {**p, "min_days": 8}}) != h
    # The type and channel are part of the locked design.
    assert prereg.prereg_hash({**d, "type": "multivariate"}) != h
    assert prereg.prereg_hash({**d, "channel": "linkedin"}) != h


def test_non_experiment_with_experiment_fields_fails() -> None:
    d = decision(type="strategy")
    assert any("must not carry experiment fields" in e for e in prereg.check_design(d))


def test_lock_and_verify() -> None:
    locked = prereg.lock(decision(), T0)
    assert locked["status"] == "running"
    assert locked["started"] == "2026-11-04"
    assert locked["prereg"]["locked_at"] == "2026-11-04T17:00:00Z"
    assert prereg.verify(locked) == []
    for field, value in [("hypothesis", "Edited."), ("min_delivered_per_arm", 300), ("arms", [])]:
        tampered = copy.deepcopy(locked)
        tampered["prereg"][field] = value
        assert any("prereg_hash mismatch" in e or "required" in e for e in prereg.verify(tampered))
    # The original decision is not mutated.
    assert decision()["status"] == "planned"


@pytest.mark.parametrize(
    ("over", "msg"),
    [
        ({"hypothesis": ""}, "hypothesis is required"),
        ({"primary_metric": "open_rate"}, "measurement standard"),
        ({"secondary_metrics": ["open_rate"]}, "secondary_metrics"),
        ({"arms": [{"id": "A", "role": "control"}, {"id": "A", "role": "treatment"}]}, "unique ids"),
        ({"arms": [{"id": "A", "role": "treatment"}, {"id": "B", "role": "treatment"}]}, "exactly one control"),
        (
            {
                "arms": [
                    {"id": "A", "role": "control"},
                    {"id": "B", "role": "treatment"},
                    {"id": "C", "role": "treatment"},
                ]
            },
            "exactly two arms",
        ),
        ({"pattern_keys": []}, "pattern_keys"),
    ],
)
def test_design_errors(over: dict[str, Any], msg: str) -> None:
    d = decision()
    d["prereg"].update(over)
    assert any(msg in e for e in prereg.check_design(d))
    with pytest.raises(prereg.PreregError, match=msg):
        prereg.lock(d, T0)


def test_multivariate_needs_two_treatments() -> None:
    d = decision(type="multivariate")
    assert any("at least two treatment" in e for e in prereg.check_design(d))
    d["prereg"]["arms"].append({"id": "C", "role": "treatment"})
    assert prereg.check_design(d) == []


def test_non_experiments_and_bad_prereg() -> None:
    assert prereg.check_design({"type": "strategy", "prereg": {"hypothesis": "x"}}) == []
    assert prereg.check_design({"type": "ab_test", "prereg": "nope"}) == ["prereg must be a mapping"]
    with pytest.raises(prereg.PreregError, match="only planned"):
        prereg.lock(decision(status="running"), T0)


def test_lock_enforces_config_floor() -> None:
    with pytest.raises(prereg.PreregError, match="floor"):
        prereg.lock(decision(), T0, {"thresholds": {"min_delivered_per_arm": 1000}})


def test_verify_status_consistency() -> None:
    running_unlocked = decision(status="running")
    assert any("not locked" in e for e in prereg.verify(running_unlocked))
    planned_with_hash = decision()
    planned_with_hash["prereg"]["prereg_hash"] = "a" * 64
    assert any("must not carry" in e for e in prereg.verify(planned_with_hash))


def test_days_running() -> None:
    locked = prereg.lock(decision(), T0)
    assert prereg.days_running(locked, ts(2.5)) == pytest.approx(2.5)
    assert prereg.days_running(decision(), ts(3)) == 0.0


def test_conclude_blockers_and_early_error() -> None:
    locked = prereg.lock(decision(), T0)
    ok = {"A": {"delivered": 600}, "B": {"delivered": 600}}
    assert prereg.conclude_blockers(locked, ok, ts(7)) == ([], False)
    blockers, breach = prereg.conclude_blockers(locked, {"A": {"delivered": 100}, "B": {"delivered": 600}}, ts(3))
    assert len(blockers) == 2 and not breach
    assert prereg.early_conclusion_error(blockers, breach, "win").startswith("peeking")
    spam = {"A": {"delivered": 100}, "B": {"delivered": 100, "spam_complaints": 2}}
    blockers, breach = prereg.conclude_blockers(locked, spam, ts(2))
    assert breach
    assert prereg.early_conclusion_error(blockers, breach, "loss") is None
    assert "only allowed as a loss" in str(prereg.early_conclusion_error(blockers, breach, "inconclusive"))
    assert prereg.early_conclusion_error([], False, "win") is None


def test_milestones_three_arms_at_the_full_cap() -> None:
    """DeepSeek's case: 3 arms at the 350 cap. Sending sets the result date, and two challengers raise
    the win-probability bar (90% -> 95%), not the delivered bar."""
    d = decision(type="multivariate")
    d["prereg"].update(
        arms=[{"id": "A", "role": "control"}, {"id": "B", "role": "treatment"}, {"id": "C", "role": "treatment"}],
        daily_sends=350,
        guardrail_min_delivered=100,
        min_delivered_per_arm=1000,
    )
    m = prereg.milestones(prereg.lock(d, T0))
    assert m is not None
    assert m["alarms_armed"] == {"delivered_per_arm": 100, "days": 1, "date": "2026-11-05"}
    # The plan asks for more than the medium tier's 500, so its own 1000 wins: 3000 sends at 350/day = 9 days.
    assert m["normal_result"] == {
        "delivered_per_arm": 1000,
        "days": 9,
        "date": "2026-11-13",
        "send_days": 9,
        "waits_on": "sends",
        "min_positive_per_arm": 5,
        "required_p_beat": 0.95,
    }
    assert m["note"].startswith("earliest dates, not forecasts")


def test_milestones_none_when_there_is_nothing_to_estimate() -> None:
    assert prereg.milestones(decision()) is None  # not locked
    assert prereg.milestones(prereg.lock(decision(), T0)) == {"none": "no estimate: the plan states no daily_sends"}
    # A test counted in accepted connection requests or phone connects can't be dated from daily sends.
    li = decision()
    li["prereg"].update(daily_sends=50, primary_metric="phone_meeting_rate")
    assert "counts connects" in prereg.milestones(prereg.lock(li, T0))["none"]
    assert prereg.milestones(decision(type="strategy", prereg={"locked_at": "2026-11-04T17:00:00Z"})) is None
    # A plan from before guardrail_min_delivered arms its alarms at once.
    d = decision()
    d["prereg"]["daily_sends"] = 50
    m = prereg.milestones(prereg.lock(d, T0), {"thresholds": {"medium": {"p_beat": 0.8, "min_delivered_per_arm": 600}}})
    assert m is not None and m["alarms_armed"]["days"] == 0
    assert m["normal_result"]["delivered_per_arm"] == 600 and m["normal_result"]["days"] == 24
    assert m["normal_result"]["required_p_beat"] == 0.8 and m["normal_result"]["waits_on"] == "sends"
