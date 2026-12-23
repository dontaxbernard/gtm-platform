"""The one re-check of a watched win, and `rejudge` for results recorded under an older rule."""

from __future__ import annotations

import contextlib
import io
import json
from pathlib import Path

import pytest
from conftest import RunExperiment, add_snapshot, arm_counts, ts

from gtm.core.util import read_frontmatter, write_frontmatter
from gtm.experiments import entries, provenance, stats
from gtm.safety.validation import validate_repo

MECH = dict(
    mechanism="Technical buyers mid-audit read a question subject as a peer checking on a live problem, "
    "so they open and answer instead of filing it as vendor noise.",
    falsifier="Question subjects show no lift for the same segment when no audit trigger is present.",
    boundary="Probably does not apply to non-technical economic buyers or cold lists without a trigger.",
)


def _watched_win(run_experiment: RunExperiment, **kw) -> tuple[str, dict]:
    """One complaint in 690 sends on a clear winner: a win, capped at low, with a re-check set at 1,380."""
    dec_id, d = run_experiment(a=(700, 8), b=(690, 30), b_extra={"spam_complaints": 1}, **kw)
    assert d["results"]["outcome"] == "win" and d["results"]["confidence"] == "low"
    return dec_id, d


def _pull(
    repo: entries.ClientRepo,
    dec_id: str,
    day: float,
    b: int,
    complaints: int = 1,
    *,
    a: int | None = None,
    positives: tuple[int, int] = (16, 60),
    campaign: str | None = None,
    **kw,
) -> str:
    """A later pull of the test's own campaign (or `campaign`): counts so far for both arms. Returns its id."""
    d = repo.decision(dec_id)[1]
    first_map = (d.get("recheck") or {}).get("first_arm_map") or d["arm_map"]
    first = provenance.load_snapshots(repo.root)[first_map["A"]["snapshot"]][1]
    snap = add_snapshot(
        repo.root,
        {
            "arm-a": arm_counts(b if a is None else a, positives[0]),
            "arm-b": arm_counts(b, positives[1], spam_complaints=complaints),
        },
        ts(day),
        campaign_ref=campaign or first["campaign_ref"],
        **kw,
    )
    return str(snap["id"])


def _cli(root: Path, *args: str) -> tuple[int, dict]:
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        code = entries.main(["--root", str(root), "--now", "2026-11-30T17:00:00Z", *args])
    return code, (json.loads(buf.getvalue()) if code == 0 else {})


# --------------------------------------------------------------------------- #
# recheck
# --------------------------------------------------------------------------- #


def test_the_recheck_sample_is_set_at_conclusion(run_experiment: RunExperiment) -> None:
    _, d = _watched_win(run_experiment)
    assert entries.prereg.recheck_target(d["results"]) == {"arm": "B", "at_delivered": 1380}


def test_a_watched_win_that_clears_its_recheck_can_be_promoted(
    run_experiment: RunExperiment, repo: entries.ClientRepo
) -> None:
    dec_id, first = _watched_win(run_experiment)
    reached = _pull(repo, dec_id, 20, 1380)
    late = _pull(repo, dec_id, 27, 1500)
    d = entries.recheck(repo, dec_id, ts(28))
    r = d["results"]
    assert d["arm_map"] == {"A": {"snapshot": reached, "arm_ref": "arm-a"}, "B": {"snapshot": reached, "arm_ref": "arm-b"}}
    assert r["per_arm"]["B"]["delivered"] == 1380  # counted at the target, not at the later pull
    assert r["outcome"] == "win"
    assert "guardrail_watch" not in r["per_arm"]["B"]
    assert r["confidence"] == "medium"
    assert d["recheck"] == {
        "first_arm_map": first["arm_map"],
        "late_snapshot": late,
        "rechecked_at": "2026-12-02T17:00:00Z",
    }
    assert validate_repo(repo.root) == []
    entries.promote_winner(repo, dec_id, now=ts(29), **MECH)
    assert validate_repo(repo.root) == []


def test_a_recheck_before_its_sample_changes_nothing(run_experiment: RunExperiment, repo: entries.ClientRepo) -> None:
    dec_id, _ = _watched_win(run_experiment)
    _pull(repo, dec_id, 20, 1379)
    path = repo.decision(dec_id)[0]
    before = path.read_bytes()
    with pytest.raises(entries.EntryError, match=r"has 1379 delivered; the re-check waits for 1380.*Nothing was changed"):
        entries.recheck(repo, dec_id, ts(30))
    assert path.read_bytes() == before


def test_a_recheck_waits_for_late_complaints(run_experiment: RunExperiment, repo: entries.ClientRepo) -> None:
    dec_id, _ = _watched_win(run_experiment)
    _pull(repo, dec_id, 20, 1380, 1)
    _pull(repo, dec_id, 26.9, 1450, 1)
    path = repo.decision(dec_id)[0]
    before = path.read_bytes()
    with pytest.raises(entries.EntryError, match="complaints arrive late, so the re-check also needs a pull"
                                                 " from 2026-12-01T17:00Z on"):
        entries.recheck(repo, dec_id, ts(27))
    assert path.read_bytes() == before


def test_a_recheck_uses_the_first_settled_pull_not_a_better_one(
    run_experiment: RunExperiment, repo: entries.ClientRepo
) -> None:
    dec_id, _ = _watched_win(run_experiment)
    reached = _pull(repo, dec_id, 20, 1380, 1)
    first_settled = _pull(repo, dec_id, 27, 1450, 2)  # one late complaint: still on watch
    later = _pull(repo, dec_id, 35, 3000, 2)
    d = entries.recheck(repo, dec_id, ts(36))
    assert d["arm_map"]["B"]["snapshot"] == reached
    assert d["recheck"]["late_snapshot"] == first_settled
    assert d["results"]["per_arm"]["B"]["guardrail_watch"] == ["spam_complaint_rate"]
    assert d["results"]["confidence"] == "low"
    assert validate_repo(repo.root) == []
    _hand_edit(repo, dec_id, recheck={**d["recheck"], "late_snapshot": later})
    msgs = [e.message for e in validate_repo(repo.root)]
    assert msgs == [f"a re-check must use {reached} (the first pull with arm B at 1380 delivered) and {first_settled}"
                    " (the first pull 7 days after it)"]
    _hand_edit(repo, dec_id, recheck={**d["recheck"]}, arm_map={a: {**r, "snapshot": later} for a, r in d["arm_map"].items()})
    assert len(validate_repo(repo.root)) == 1


def test_late_complaints_count_against_the_sends_at_the_target(
    run_experiment: RunExperiment, repo: entries.ClientRepo
) -> None:
    dec_id, _ = _watched_win(run_experiment)
    _pull(repo, dec_id, 20, 1400, 1)  # 1 in 1,400 looks clear
    _pull(repo, dec_id, 27, 3000, 6)  # 5 more complaints came in, and 1,600 more sends that don't dilute them
    r = entries.recheck(repo, dec_id, ts(28))["results"]
    assert r["per_arm"]["B"]["delivered"] == 1400
    assert r["outcome"] == "loss" and r["guardrails_ok"] is False
    assert validate_repo(repo.root) == []


def test_a_first_pull_far_past_the_target_spends_the_recheck(
    run_experiment: RunExperiment, repo: entries.ClientRepo
) -> None:
    dec_id, _ = _watched_win(run_experiment)
    _pull(repo, dec_id, 30, 4140, 1)  # waited for the rate to dip, then pulled once at 3x
    _pull(repo, dec_id, 37, 4200, 1)
    with pytest.raises(entries.EntryError, match=r"4140 delivered, more than 10% past 1380.*stays at low"):
        entries.recheck(repo, dec_id, ts(38))
    assert "recheck" not in repo.decision(dec_id)[1]


def test_a_fresh_campaign_cannot_stand_in_for_the_test(run_experiment: RunExperiment, repo: entries.ClientRepo) -> None:
    dec_id, _ = _watched_win(run_experiment)
    _pull(repo, dec_id, 20, 3000, 0, campaign="camp-clean1")
    _pull(repo, dec_id, 27, 3000, 0, campaign="camp-clean1")
    with pytest.raises(entries.EntryError, match="has 690 delivered; the re-check waits for 1380"):
        entries.recheck(repo, dec_id, ts(28))
    assert "recheck" not in repo.decision(dec_id)[1]


def test_numbers_pulled_before_conclusion_do_not_count(run_experiment: RunExperiment, repo: entries.ClientRepo) -> None:
    dec_id, _ = run_experiment(a=(700, 8), b=(690, 30), b_extra={"spam_complaints": 1}, conclude=False)
    entries.conclude(repo, dec_id, ts(9))
    _pull(repo, dec_id, 8.5, 1400)  # dated before the conclusion, stored after it (conclude refuses a newer stored pull)
    _pull(repo, dec_id, 16, 1400)  # would be 7 days after it if it counted
    with pytest.raises(entries.EntryError, match="reached 1380 delivered in the numbers pulled 2026-11-20T17:00:00Z"):
        entries.recheck(repo, dec_id, ts(17))


def test_a_recheck_refuses_counts_that_went_down(run_experiment: RunExperiment, repo: entries.ClientRepo) -> None:
    dec_id, _ = _watched_win(run_experiment)
    _pull(repo, dec_id, 20, 1380, 1, a=600)
    _pull(repo, dec_id, 27, 1500, 1, a=650)
    with pytest.raises(entries.EntryError, match=r"arm A: .*delivered.* went down in"):
        entries.recheck(repo, dec_id, ts(28))
    assert "recheck" not in repo.decision(dec_id)[1]


def test_a_recheck_refuses_late_counts_that_went_down(run_experiment: RunExperiment, repo: entries.ClientRepo) -> None:
    dec_id, _ = _watched_win(run_experiment)
    _pull(repo, dec_id, 20, 1380, 2)
    _pull(repo, dec_id, 27, 1500, 1)
    with pytest.raises(entries.EntryError, match="arm B: spam_complaints went down in"):
        entries.recheck(repo, dec_id, ts(28))


def test_a_decision_is_rechecked_only_once(run_experiment: RunExperiment, repo: entries.ClientRepo) -> None:
    dec_id, _ = _watched_win(run_experiment)
    _pull(repo, dec_id, 20, 1380, 2)
    _pull(repo, dec_id, 27, 1400, 2)  # still on watch, so still a watched win
    entries.recheck(repo, dec_id, ts(28))
    _pull(repo, dec_id, 40, 5000, 2)
    _pull(repo, dec_id, 47, 5000, 2)
    path = repo.decision(dec_id)[0]
    before = path.read_bytes()
    with pytest.raises(entries.EntryError, match="already re-checked"):
        entries.recheck(repo, dec_id, ts(48))
    assert path.read_bytes() == before


def test_a_recheck_still_on_watch_stays_unpromotable(run_experiment: RunExperiment, repo: entries.ClientRepo) -> None:
    dec_id, _ = _watched_win(run_experiment)
    _pull(repo, dec_id, 20, 1380, 2)
    _pull(repo, dec_id, 27, 1400, 2)
    r = entries.recheck(repo, dec_id, ts(28))["results"]
    assert r["per_arm"]["B"]["guardrail_watch"] == ["spam_complaint_rate"]
    assert r["confidence"] == "low"
    with pytest.raises(entries.EntryError, match="below 'medium'"):
        entries.promote_winner(repo, dec_id, now=ts(29), **MECH)
    assert not list((repo.root / "winners").glob("*.md"))
    assert validate_repo(repo.root) == []


def test_a_recheck_that_breaches_is_a_loss(run_experiment: RunExperiment, repo: entries.ClientRepo) -> None:
    dec_id, _ = _watched_win(run_experiment)
    _pull(repo, dec_id, 20, 1380, 1)
    _pull(repo, dec_id, 27, 1400, 6)
    r = entries.recheck(repo, dec_id, ts(28))["results"]
    assert r["outcome"] == "loss"
    assert r["guardrails_ok"] is False
    assert validate_repo(repo.root) == []


def test_a_recheck_cannot_raise_the_lifts_confidence(run_experiment: RunExperiment, repo: entries.ClientRepo) -> None:
    dec_id, _ = _watched_win(run_experiment)
    _pull(repo, dec_id, 20, 1380, positives=(16, 120))  # a lift strong enough for high on its own
    _pull(repo, dec_id, 27, 1400, positives=(16, 120))
    r = entries.recheck(repo, dec_id, ts(28))["results"]
    assert r["confidence"] == "medium"
    assert any("capped at medium, what the numbers at conclusion supported" in w for w in r["warnings"])
    assert validate_repo(repo.root) == []


def test_only_a_watched_win_can_be_rechecked(run_experiment: RunExperiment, repo: entries.ClientRepo) -> None:
    dec_id, _ = run_experiment()  # a clean win
    with pytest.raises(entries.EntryError, match="only a concluded win with a guardrail on watch"):
        entries.recheck(repo, dec_id, ts(20))
    assert "recheck" not in repo.decision(dec_id)[1]
    running, _ = run_experiment(slug="other-subjects", conclude=False)
    with pytest.raises(entries.EntryError, match="only a concluded win"):
        entries.recheck(repo, running, ts(20))


def test_a_recheck_needs_its_first_numbers_in_one_snapshot(
    run_experiment: RunExperiment, repo: entries.ClientRepo
) -> None:
    dec_id, d = _watched_win(run_experiment)
    provenance.load_snapshots(repo.root)[d["arm_map"]["A"]["snapshot"]][0].unlink()
    with pytest.raises(entries.EntryError, match="in one snapshot that still exists"):
        entries.recheck(repo, dec_id, ts(28))


def test_a_recheck_refuses_arms_read_from_two_snapshots(
    run_experiment: RunExperiment, repo: entries.ClientRepo
) -> None:
    dec_id, d = run_experiment(a=(700, 8), b=(690, 30), b_extra={"spam_complaints": 1}, conclude=False)
    other = add_snapshot(
        repo.root, {"arm-b": arm_counts(690, 30, spam_complaints=1)}, ts(8), campaign_ref="camp-split1"
    )
    entries.attach_snapshot(repo, dec_id, {"B": (other["id"], "arm-b")})
    entries.conclude(repo, dec_id, ts(8))
    with pytest.raises(entries.EntryError, match="in one snapshot that still exists"):
        entries.recheck(repo, dec_id, ts(28))
    del d


def test_hand_typed_recheck_numbers_need_their_own_second_check(
    run_experiment: RunExperiment, repo: entries.ClientRepo
) -> None:
    dec_id, _ = _watched_win(run_experiment, source="manual")
    entries.verify_manual(repo, dec_id, "@second-person")
    _pull(repo, dec_id, 20, 1380, source="manual")
    _pull(repo, dec_id, 27, 1500, source="manual")
    d = entries.recheck(repo, dec_id, ts(28))
    assert "verified_by" not in d
    assert d["results"]["confidence"] == "low"  # manual and unverified caps it again
    assert validate_repo(repo.root) == []


def _hand_edit(repo: entries.ClientRepo, dec_id: str, **changes) -> None:
    path, d, body = repo.decision(dec_id)
    d.update(changes)
    d["results"], _, d["provenance"] = provenance.compute_results(d, provenance.load_snapshots(repo.root), repo.config)
    write_frontmatter(path, d, body)
    repo.reindex()


def _recheck_record(first: dict) -> dict:
    late = first["arm_map"]["A"]["snapshot"]  # any snapshot that exists
    return {"first_arm_map": first["arm_map"], "late_snapshot": late, "rechecked_at": "2026-12-02T17:00:00Z"}


def test_validation_rejects_a_recheck_before_its_numbers_are_ready(
    run_experiment: RunExperiment, repo: entries.ClientRepo
) -> None:
    dec_id, first = _watched_win(run_experiment)
    reached = _pull(repo, dec_id, 20, 1380)
    arm_map = {arm: {**ref, "snapshot": reached} for arm, ref in first["arm_map"].items()}
    _hand_edit(repo, dec_id, arm_map=arm_map, recheck=_recheck_record(first))
    [msg] = [e.message for e in validate_repo(repo.root)]
    assert msg.startswith("re-checked on numbers the rule doesn't allow: arm B reached 1380 delivered")


def test_validation_rejects_a_recheck_of_a_clean_win(run_experiment: RunExperiment, repo: entries.ClientRepo) -> None:
    dec_id, first = run_experiment()
    _hand_edit(repo, dec_id, recheck=_recheck_record(first))
    msgs = [e.message for e in validate_repo(repo.root)]
    assert msgs == ["re-checked, but the first result was not a win with a guardrail on watch"]


def test_validation_rejects_a_recheck_whose_first_numbers_are_gone(
    run_experiment: RunExperiment, repo: entries.ClientRepo
) -> None:
    dec_id, first = _watched_win(run_experiment)
    _pull(repo, dec_id, 20, 1380)
    use = _pull(repo, dec_id, 27, 1500)
    entries.recheck(repo, dec_id, ts(28))
    path, d, body = repo.decision(dec_id)
    d["recheck"]["first_arm_map"] = {
        arm: {**ref, "snapshot": "snap-20200101T0000Z-sending-gone"} for arm, ref in first["arm_map"].items()
    }
    write_frontmatter(path, d, body)
    repo.reindex()
    msgs = [e.message for e in validate_repo(repo.root)]
    assert msgs == ["provenance: arm A: snapshot 'snap-20200101T0000Z-sending-gone' not found"]
    del use


# --------------------------------------------------------------------------- #
# rejudge
# --------------------------------------------------------------------------- #


def _old_rule_loss(run_experiment: RunExperiment, monkeypatch: pytest.MonkeyPatch, **kw) -> tuple[str, dict]:
    """Conclude under the rule before PR 16, when any rate over a limit was a breach."""
    with monkeypatch.context() as m:
        m.setattr(stats, "GUARDRAIL_ALPHA", 1.0)
        dec_id, d = run_experiment(**{"a": (700, 8), "b": (690, 30), "b_extra": {"spam_complaints": 1}, **kw})
    assert d["results"]["outcome"] == "loss"
    return dec_id, d


def test_rejudge_on_current_results_lists_nothing(run_experiment: RunExperiment, repo: entries.ClientRepo) -> None:
    run_experiment()
    _watched_win(run_experiment, slug="other-subjects")
    assert entries.rejudge(repo) == []


def test_rejudge_lists_an_old_loss_that_flips_and_changes_nothing(
    run_experiment: RunExperiment, repo: entries.ClientRepo, monkeypatch: pytest.MonkeyPatch
) -> None:
    dec_id, _ = _old_rule_loss(run_experiment, monkeypatch)
    path = repo.decision(dec_id)[0]
    before = path.read_bytes()
    [msg] = [e.message for e in validate_repo(repo.root)]
    assert "concluded under an older rule: `new_entry.py rejudge` lists those" in msg
    assert entries.rejudge(repo) == [
        {
            "id": dec_id,
            "was": {"outcome": "loss", "confidence": "medium"},
            "now": {"outcome": "win", "confidence": "low"},
            "recheck": {"arm": "B", "at_delivered": 1380},
        }
    ]
    assert path.read_bytes() == before


def test_rejudge_apply_rewrites_only_the_approved_decision(
    run_experiment: RunExperiment, repo: entries.ClientRepo, monkeypatch: pytest.MonkeyPatch
) -> None:
    dec_id, old = _old_rule_loss(run_experiment, monkeypatch)
    other, _ = _old_rule_loss(run_experiment, monkeypatch, slug="other-subjects")
    other_before = repo.decision(other)[0].read_bytes()
    [row] = entries.rejudge(repo, dec_id, apply=True, now=ts(30))
    assert row["id"] == dec_id
    d = repo.decision(dec_id)[1]
    assert d["results"]["outcome"] == "win"
    assert d["rejudged"] == [
        {"at": "2026-12-04T17:00:00Z", "was": {"outcome": "loss", "confidence": "medium"}, "results": old["results"]}
    ]
    assert d["concluded_at"] == old["concluded_at"]
    assert repo.decision(other)[0].read_bytes() == other_before
    assert [Path(e.path).name for e in validate_repo(repo.root)] == [repo.decision(other)[0].name]
    _pull(repo, dec_id, 31, 1380)
    _pull(repo, dec_id, 38, 1500)
    entries.recheck(repo, dec_id, ts(39))  # the flipped win gets its one re-check, on pulls after its conclusion
    assert entries.rejudge(repo, dec_id) == []


def test_rejudge_abandons_an_early_stop_the_current_rule_would_not_allow(
    run_experiment: RunExperiment, repo: entries.ClientRepo, monkeypatch: pytest.MonkeyPatch
) -> None:
    dec_id, _ = _old_rule_loss(run_experiment, monkeypatch, a=(200, 2), b=(200, 3), days=2)
    [row] = entries.rejudge(repo)
    assert row["now"]["status"] == "abandoned"
    assert "peeking" in row["now"]["reason"]
    assert "recheck" not in row
    entries.rejudge(repo, dec_id, apply=True, now=ts(30))
    d = repo.decision(dec_id)[1]
    assert d["status"] == "abandoned"
    assert "results" not in d and "concluded_at" not in d
    assert "the current rule doesn't count" in d["abandon_reason"]
    assert d["rejudged"][0]["was"]["outcome"] == "loss"
    assert validate_repo(repo.root) == []
    assert entries.rejudge(repo) == []


def test_rejudge_will_not_apply_under_an_entry_built_from_the_old_result(
    run_experiment: RunExperiment, repo: entries.ClientRepo, monkeypatch: pytest.MonkeyPatch
) -> None:
    dec_id, _ = _old_rule_loss(run_experiment, monkeypatch)
    anti = entries.log_anti_pattern(repo, dec_id, failure_mode="f" * 20, suspected_cause="c" * 20, do_instead="d" * 20)
    before = repo.decision(dec_id)[0].read_bytes()
    [row] = entries.rejudge(repo)
    assert row["blocked_by"] == f"anti-patterns/{anti.name}"
    with pytest.raises(entries.EntryError, match="delete it first"):
        entries.rejudge(repo, dec_id, apply=True)
    assert repo.decision(dec_id)[0].read_bytes() == before


def test_rejudge_apply_needs_one_changed_decision(run_experiment: RunExperiment, repo: entries.ClientRepo) -> None:
    dec_id, _ = run_experiment()
    with pytest.raises(entries.EntryError, match="needs the id"):
        entries.rejudge(repo, apply=True)
    with pytest.raises(entries.EntryError, match="nothing to apply"):
        entries.rejudge(repo, dec_id, apply=True)


def test_rejudge_reports_a_result_it_cannot_recompute(run_experiment: RunExperiment, repo: entries.ClientRepo) -> None:
    dec_id, d = run_experiment()
    snap_id = d["arm_map"]["A"]["snapshot"]
    provenance.load_snapshots(repo.root)[snap_id][0].unlink()
    [row] = entries.rejudge(repo)
    assert row["id"] == dec_id and "error" in row and "now" not in row


def test_cli_conclude_recheck_and_rejudge(
    run_experiment: RunExperiment, repo: entries.ClientRepo, monkeypatch: pytest.MonkeyPatch
) -> None:
    dec_id, _ = run_experiment(a=(700, 8), b=(690, 30), b_extra={"spam_complaints": 1}, conclude=False)
    code, out = _cli(repo.root, "conclude", dec_id)
    assert code == 0 and out["recheck"] == {"arm": "B", "at_delivered": 1380}
    code, out = _cli(repo.root, "rejudge")
    assert (code, out) == (0, {"changed": [], "applied": False})
    _pull(repo, dec_id, 27, 1400)
    code, out = _cli(repo.root, "recheck", dec_id)
    assert code == 1  # reached at the first pull after conclusion; complaints still need 7 days
    _pull(repo, dec_id, 34, 1500)
    code, out = _cli(repo.root, "recheck", dec_id)
    assert code == 0 and out["outcome"] == "win" and out["confidence"] == "medium"
    old, _ = _old_rule_loss(run_experiment, monkeypatch, slug="old-subjects")
    code, out = _cli(repo.root, "rejudge", old, "--apply")
    assert code == 0 and out["applied"] is True and out["changed"][0]["id"] == old
    assert read_frontmatter(repo.decision(old)[0])[0]["results"]["outcome"] == "win"


# --------------------------------------------------------------------------- #
# council 9: the sample is fixed at the target for every guardrail
# --------------------------------------------------------------------------- #


def _campaign_pull(repo: entries.ClientRepo, dec_id: str, day: float, b: dict[str, int], a: int = 1380) -> str:
    """A later pull of the test's own campaign with arm B's counts given in full."""
    first = provenance.load_snapshots(repo.root)[repo.decision(dec_id)[1]["arm_map"]["A"]["snapshot"]][1]
    snap = add_snapshot(
        repo.root, {"arm-a": arm_counts(a, 16), "arm-b": b}, ts(day), campaign_ref=first["campaign_ref"]
    )
    return str(snap["id"])


def _verdict(d: dict) -> tuple[str, str, list[str], list[str]]:
    b = d["results"]["per_arm"]["B"]
    return d["results"]["outcome"], d["results"]["confidence"], b["guardrail_breaches"], b.get("guardrail_watch", [])


def test_pulling_later_in_the_band_cannot_clear_an_unsubscribe_watch(
    run_experiment: RunExperiment, repo: entries.ClientRepo
) -> None:
    """14 unsubscribes is 1.01% of 1,380 (on watch) but 0.999% of 1,401. Where the pull lands must not matter."""
    verdicts = []
    for slug, delivered in (("at-target", 1380), ("past-line", 1401)):
        dec_id, _ = run_experiment(a=(700, 8), b=(690, 30), b_extra={"unsubscribes": 7}, slug=slug)
        assert repo.decision(dec_id)[1]["results"]["per_arm"]["B"]["guardrail_watch"] == ["unsubscribe_rate"]
        _campaign_pull(repo, dec_id, 20, arm_counts(delivered, 60, unsubscribes=14))
        _campaign_pull(repo, dec_id, 27, arm_counts(delivered, 60, unsubscribes=14))
        d = entries.recheck(repo, dec_id, ts(28))
        assert d["results"]["per_arm"]["B"]["unsubscribe_rate"] == pytest.approx(14 / 1380, abs=1e-4)
        verdicts.append(_verdict(d))
    assert verdicts[0] == verdicts[1] == ("win", "low", [], ["unsubscribe_rate"])
    assert validate_repo(repo.root) == []


def test_pulling_later_in_the_band_cannot_clear_a_bounce_watch(
    run_experiment: RunExperiment, repo: entries.ClientRepo
) -> None:
    """44 bounces is 3.09% of 1,424 contacted (on watch) but 2.985% of 1,474. Where the pull lands must not matter."""
    verdicts = []
    for slug, delivered in (("at-target", 1380), ("past-line", 1430)):
        dec_id, _ = run_experiment(a=(700, 8), b=(690, 30), b_extra={"bounces": 22}, slug=slug)
        assert repo.decision(dec_id)[1]["results"]["per_arm"]["B"]["guardrail_watch"] == ["bounce_rate"]
        _campaign_pull(repo, dec_id, 20, arm_counts(delivered, 60, bounces=44))
        _campaign_pull(repo, dec_id, 27, arm_counts(delivered, 60, bounces=44))
        verdicts.append(_verdict(entries.recheck(repo, dec_id, ts(28))))
    assert verdicts[0] == verdicts[1] == ("win", "low", [], ["bounce_rate"])
    assert validate_repo(repo.root) == []


def test_bounces_after_the_target_pull_count_against_it(
    run_experiment: RunExperiment, repo: entries.ClientRepo
) -> None:
    dec_id, _ = run_experiment(a=(700, 8), b=(690, 30), b_extra={"bounces": 22})
    _campaign_pull(repo, dec_id, 20, arm_counts(1380, 60, bounces=40))  # 2.82%: would clear
    _campaign_pull(repo, dec_id, 27, arm_counts(1380, 60, bounces=44))  # four more bounces reported later
    d = entries.recheck(repo, dec_id, ts(28))
    assert d["results"]["per_arm"]["B"]["guardrail_watch"] == ["bounce_rate"]
    assert d["results"]["confidence"] == "low"


def test_a_recheck_says_its_rates_are_counted_at_the_target(
    run_experiment: RunExperiment, repo: entries.ClientRepo
) -> None:
    dec_id, _ = _watched_win(run_experiment)
    _pull(repo, dec_id, 20, 1500, 2)
    _pull(repo, dec_id, 27, 1500, 2)
    d = entries.recheck(repo, dec_id, ts(28))
    assert d["results"]["per_arm"]["B"]["spam_complaint_rate"] == 0.0014  # 2 of 1,380, not 0.0013 (2 of 1,500)
    assert ("arm B's bounces, complaints and unsubscribes up to the later pull are counted against the 1380 delivered"
            " set at conclusion, so sends past it can't lower its rates") in d["results"]["warnings"]


def test_a_second_guardrail_on_watch_at_the_recheck_keeps_the_cap(
    run_experiment: RunExperiment, repo: entries.ClientRepo
) -> None:
    dec_id, _ = _watched_win(run_experiment)
    _campaign_pull(repo, dec_id, 20, arm_counts(1380, 60, spam_complaints=1, unsubscribes=14))
    _campaign_pull(repo, dec_id, 27, arm_counts(1380, 60, spam_complaints=1, unsubscribes=14))
    d = entries.recheck(repo, dec_id, ts(28))
    assert _verdict(d) == ("win", "low", [], ["unsubscribe_rate"])
    with pytest.raises(entries.EntryError):
        entries.promote_winner(repo, dec_id, now=ts(29), **MECH)


def test_a_recheck_refuses_a_campaign_pull_that_fails_its_seal(
    run_experiment: RunExperiment, repo: entries.ClientRepo
) -> None:
    dec_id, _ = _watched_win(run_experiment)
    reached = _pull(repo, dec_id, 20, 1380, 3)  # three complaints: a breach the operator would rather hide
    _pull(repo, dec_id, 27, 1500, 3)
    snap_path = provenance.load_snapshots(repo.root)[reached][0]
    snap = json.loads(snap_path.read_text())
    snap["arms"][1]["delivered"] = 1  # now it reads as before the target, so it would be skipped
    snap_path.write_text(json.dumps(snap))
    path = repo.decision(dec_id)[0]
    before = path.read_bytes()
    with pytest.raises(entries.EntryError, match=rf"{reached}, pulled from this campaign after conclusion, fails its"
                                                 r" seal check .*Restore it from git\. Nothing was changed"):
        entries.recheck(repo, dec_id, ts(28))
    assert path.read_bytes() == before


def test_a_recheck_refuses_a_snapshot_file_it_cannot_read(
    run_experiment: RunExperiment, repo: entries.ClientRepo
) -> None:
    dec_id, _ = _watched_win(run_experiment)
    _pull(repo, dec_id, 20, 1380)
    _pull(repo, dec_id, 27, 1500)
    (repo.root / "snapshots" / "snap-broken.json").write_text("{not json")
    path = repo.decision(dec_id)[0]
    before = path.read_bytes()
    with pytest.raises(entries.EntryError, match=r"snapshots/snap-broken\.json can't be read as a snapshot.*Nothing"):
        entries.recheck(repo, dec_id, ts(28))
    assert path.read_bytes() == before


def test_validation_rejects_a_recheck_whose_later_pull_is_gone(
    run_experiment: RunExperiment, repo: entries.ClientRepo
) -> None:
    dec_id, _ = _watched_win(run_experiment)
    _pull(repo, dec_id, 20, 1380)
    _pull(repo, dec_id, 27, 1500)
    entries.recheck(repo, dec_id, ts(28))
    path, d, body = repo.decision(dec_id)
    d["recheck"]["late_snapshot"] = "snap-20200101T0000Z-sending-gone"
    write_frontmatter(path, d, body)
    repo.reindex()
    msgs = [e.message for e in validate_repo(repo.root)]
    assert "provenance: the re-check's later pull 'snap-20200101T0000Z-sending-gone' not found" in msgs


def test_a_result_concluded_under_the_monte_carlo_engine_still_verifies(
    run_experiment: RunExperiment, repo: entries.ClientRepo
) -> None:
    # Council 2026-12-17: moving to the exact p_beat (gtm.stats/2) must not turn every older result red.
    dec_id, _ = run_experiment()
    path, d, body = repo.decision(dec_id)
    snaps = provenance.load_snapshots(repo.root)
    d["results"], _, _ = provenance.compute_results(d, snaps, repo.config, "gtm.stats/1")
    write_frontmatter(path, d, body)
    repo.reindex()
    assert provenance.recorded_engine(d) == "gtm.stats/1"
    assert validate_repo(repo.root) == []
    # rejudge still shows what the current engine says, here the same call with slightly different numbers.
    [row] = entries.rejudge(repo)
    assert row["id"] == dec_id and row["was"] == row["now"]
    d["results"]["p_beat_control"] = 0.5  # a hand edit under the old label is still caught
    write_frontmatter(path, d, body)
    repo.reindex()
    [msg] = [e.message for e in validate_repo(repo.root)]
    assert "results do not match a recomputation" in msg


@pytest.mark.parametrize(
    ("missing", "message"),
    [("spam_complaints", "spam_complaints went down"),  # the watched count: the existing drop check refuses it
     ("unsubscribes", "has no unsubscribes count, which the first pull had")],
)  # fmt: skip
def test_a_later_pull_missing_a_guardrail_count_cannot_clear_a_watch(
    run_experiment: RunExperiment, repo: entries.ClientRepo, missing: str, message: str
) -> None:
    """A later pull that simply doesn't report a count must not read as zero events."""
    dec_id, _ = _watched_win(run_experiment)
    reached = _pull(repo, dec_id, 20, 1380)
    first = provenance.load_snapshots(repo.root)[reached][1]
    blind = {"arm-a": arm_counts(1500, 16), "arm-b": arm_counts(1500, 60, spam_complaints=1)}
    for counts in blind.values():
        del counts[missing]
    add_snapshot(repo.root, blind, ts(27), campaign_ref=first["campaign_ref"])
    path = repo.decision(dec_id)[0]
    before = path.read_bytes()
    with pytest.raises((entries.EntryError, provenance.ProvenanceError), match=message):
        entries.recheck(repo, dec_id, ts(28))
    assert path.read_bytes() == before
