"""A guardrail count the sending tool doesn't report is stored and shown as "not measured", never as zero
(rule H2), and the one real read we have imports through the adapter drafted from it."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from conftest import FIXTURES, ts
from test_sending_connector import capture, hook_env, write_adapter  # noqa: F401  (hook_env is a fixture)

from gtm.core.schema import validate as schema_validate
from gtm.digest import friday_prep
from gtm.experiments import prereg, provenance, stats
from gtm.sending import connector as sending
from gtm.sending import snapshots

ARMS = [{"id": "A", "role": "control"}, {"id": "B", "role": "treatment"}]
FULL = {"contacted": 1000, "delivered": 990, "positive_replies": 10, "bounces": 10, "spam_complaints": 0,
        "unsubscribes": 2}  # fmt: skip
NO_SPAM = {k: v for k, v in FULL.items() if k != "spam_complaints"}
# The real read: the pilot campaign's per-variant report on 2026-11-29, transcribed from the owner's screenshot
# (every count was 0; no contact data). The adapter is the one drafted from that read. Real, not simulated.
# shortcut: the one real read is typed in from the owner's screenshot of the 29 Nov 2026 pilot report and every
# count is 0, so it proves the shape maps, not that real non-zero numbers do; revisit when the first real pull
# after a send is captured (replace this fixture with that capture, numbers kept, ids kept).
REAL_READ = json.loads((FIXTURES / "raw" / "real-read-zero.json").read_text())
REAL_ADAPTER = json.loads((FIXTURES / "raw" / "real-read-adapter.json").read_text())


def _normalize(arms: list[dict[str, Any]]) -> dict[str, Any]:
    return snapshots.normalize(
        {"campaign_ref": "camp-1", "arms": arms}, source="sending", pulled_by="@alex-operator",
        connector_version="1.0.0", pulled_at=ts(1),
    )  # fmt: skip


def test_the_snapshot_lists_guardrail_counts_it_has_no_number_for() -> None:
    snap = _normalize([{"arm_ref": "a", **NO_SPAM}, {"arm_ref": "b", **FULL}])
    assert snap["not_measured"] == ["spam_complaints"]  # missing from one arm is enough
    assert provenance.verify_snapshot(snap) == [] and schema_validate("snapshot", snap) == []
    assert "not_measured" not in _normalize([{"arm_ref": "a", **FULL}])


def test_the_schema_refuses_a_bad_not_measured_list() -> None:
    snap = _normalize([{"arm_ref": "a", **NO_SPAM}])
    for bad in ([], ["replies"], ["spam_complaints", "spam_complaints"], "spam_complaints"):
        assert schema_validate("snapshot", {**snap, "not_measured": bad}), bad


def test_editing_the_not_measured_list_breaks_the_seal() -> None:
    snap = _normalize([{"arm_ref": "a", **NO_SPAM}])
    assert provenance.verify_snapshot({**snap, "not_measured": ["bounces"]})


def test_results_show_a_missing_count_as_not_measured_not_zero() -> None:
    res = stats.analyze({"A": NO_SPAM, "B": NO_SPAM}, ARMS, "positive_reply_rate")
    for arm in res["per_arm"].values():
        assert arm["spam_complaint_rate"] is None and arm["guardrails_not_measured"] == ["spam_complaint_rate"]
        assert arm["bounce_rate"] == 0.01  # a measured rate is still a number
    assert res["guardrails_not_measured"] == ["spam_complaint_rate"]
    assert any(w.startswith("not measured: spam complaint rate. The pull has no count for it,") for w in res["warnings"])
    measured = stats.analyze({"A": FULL, "B": FULL}, ARMS, "positive_reply_rate")
    assert measured["per_arm"]["A"]["spam_complaint_rate"] == 0.0  # a reported zero stays zero
    assert "guardrails_not_measured" not in measured and "guardrails_not_measured" not in measured["per_arm"]["A"]


def test_one_arm_missing_a_count_marks_the_result() -> None:
    res = stats.analyze({"A": FULL, "B": NO_SPAM}, ARMS, "positive_reply_rate")
    assert "guardrails_not_measured" not in res["per_arm"]["A"]
    assert res["guardrails_not_measured"] == ["spam_complaint_rate"]


def test_several_missing_counts_read_as_plural() -> None:
    bare = {"contacted": 1000, "delivered": 1000, "positive_replies": 10}
    res = stats.analyze({"A": bare, "B": bare}, ARMS, "positive_reply_rate")
    assert res["guardrails_not_measured"] == ["bounce_rate", "spam_complaint_rate", "unsubscribe_rate"]
    assert any("no count for them" in w for w in res["warnings"])


def test_a_late_pull_must_carry_every_count_the_first_pull_measured() -> None:
    later = {"bounces": 12, "unsubscribes": 3, "spam_complaints": 1, "delivered": 5}
    assert provenance.with_late_counts(FULL, later) == {**FULL, "bounces": 12, "unsubscribes": 3, "spam_complaints": 1}
    with pytest.raises(provenance.ProvenanceError, match="later pull has no spam_complaints count"):
        provenance.with_late_counts(FULL, {"bounces": 12, "unsubscribes": 3})
    # A count the first pull didn't measure may stay unmeasured, or be measured later.
    assert "spam_complaints" not in provenance.with_late_counts(NO_SPAM, {"bounces": 1, "unsubscribes": 1})
    assert provenance.with_late_counts(NO_SPAM, FULL)["spam_complaints"] == 0


def test_a_win_with_a_guardrail_not_measured_is_capped_at_low() -> None:
    a, b = {**NO_SPAM, "positive_replies": 10}, {**NO_SPAM, "positive_replies": 40}
    res = stats.analyze({"A": a, "B": b}, ARMS, "positive_reply_rate")
    assert (res["outcome"], res["confidence"]) == ("win", "low")
    assert any("was not measured, so confidence is capped at low" in w for w in res["warnings"])
    measured = stats.analyze({"A": {**a, "spam_complaints": 0}, "B": {**b, "spam_complaints": 0}}, ARMS,
                             "positive_reply_rate")  # fmt: skip
    assert (measured["outcome"], measured["confidence"]) == ("win", "medium")
    # Only the winning arm matters: an unmeasured control doesn't cap the winner.
    mixed = stats.analyze({"A": a, "B": {**b, "spam_complaints": 0}}, ARMS, "positive_reply_rate")
    assert mixed["confidence"] == "medium" and mixed["guardrails_not_measured"] == ["spam_complaint_rate"]


def test_an_unmeasured_count_never_trips_or_clears_a_guardrail() -> None:
    assert stats.guardrail_breaches({"delivered": 100}) == [] and stats.guardrail_watch({"delivered": 100}) == []
    assert stats.not_measured({"bounces": 0}) == ["spam_complaint_rate", "unsubscribe_rate"]


def test_an_extreme_bounce_breach_still_stops_a_test_with_spam_not_measured() -> None:
    arm = {"contacted": 110, "delivered": 99, "bounces": 11, "unsubscribes": 0}  # 10%, extreme, under the floor
    assert prereg._breach_counts(arm, dict(stats.DEFAULT_CONFIG["thresholds"]), 100)


def test_the_digest_carries_not_measured_into_the_report() -> None:
    company = friday_prep.Company("northwind-pay", "c-1a2b3c4d", Path("."), {})
    res = stats.analyze({"A": NO_SPAM, "B": NO_SPAM}, ARMS, "positive_reply_rate")
    d = {"id": "dec-1", "status": "concluded", "type": "ab_test", "channel": "email", "results": res, "prereg": {}}
    ev = friday_prep.evidence_for(company, d)
    assert ev is not None and ev["guardrails_not_measured"] == ["spam_complaint_rate"]
    assert friday_prep._report_evidence(ev)["guardrails_not_measured"] == ["spam_complaint_rate"]


# --- the real read ------------------------------------------------------------------------------


def test_the_real_read_imports_through_its_adapter(hook_env: Path) -> None:  # noqa: F811
    write_adapter(hook_env, REAL_ADAPTER)
    snap, path, warnings = sending.import_metrics(
        hook_env, [capture(hook_env, REAL_READ)], pulled_by="@alex-operator", now="2026-11-29T10:53:00Z"
    )
    assert snap["campaign_ref"] == "4715750" and [a["arm_ref"] for a in snap["arms"]] == ["8655275", "8655276"]
    assert snap["arms"][0] == {"arm_ref": "8655275", "contacted": 0, "bounces": 0, "delivered": 0, "replies": 0,
                               "unsubscribes": 0}  # fmt: skip
    assert snap["not_measured"] == ["spam_complaints"]  # the tool's report has no complaint count
    assert warnings == [
        "connectors/sending.json maps no spam_complaints count, so the spam complaint rate guardrail can't fire; map"
        " it if the tool reports it, or watch that rate in the sending tool"
    ]
    assert provenance.verify_snapshot(json.loads(path.read_text())) == []


def test_the_real_read_shape_refuses_a_cut_off_or_changed_answer(hook_env: Path) -> None:  # noqa: F811
    write_adapter(hook_env, REAL_ADAPTER)
    renamed = json.loads(json.dumps(REAL_READ))
    del renamed["data"]["sequences"][0]["variants"][1]["stats"]["sent_count"]
    with pytest.raises(sending.ConnectorError, match=r"no 'stats\.sent_count'"):
        sending.import_metrics(hook_env, [capture(hook_env, renamed)], pulled_by="@alex-operator")
    empty = {"data": {"campaign_id": 4715750, "sequences": [{"variants": []}]}}
    with pytest.raises(sending.ConnectorError, match="non-empty list of arms"):
        sending.import_metrics(hook_env, [capture(hook_env, empty)], pulled_by="@alex-operator")
