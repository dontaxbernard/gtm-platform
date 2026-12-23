"""Decision lifecycle via gtm.experiments.entries and the new_entry.py CLI (acceptance #2-#4 at the script level)."""

from __future__ import annotations

import json
import shutil
from pathlib import Path
from typing import Any

import pytest
from conftest import ARMS_AB, T0, RunExperiment, add_snapshot, arm_counts, ts

from gtm.core.util import read_frontmatter, read_json, write_frontmatter
from gtm.experiments import entries, prereg
from gtm.safety.validation import validate_repo


def test_full_lifecycle_produces_a_valid_repo(repo: entries.ClientRepo, run_experiment: RunExperiment) -> None:
    dec_id, d = run_experiment()
    assert d["status"] == "concluded"
    assert d["provenance"] == "api"
    assert d["results"]["outcome"] == "win"
    assert d["ended"] == ts(8).date().isoformat()
    path = entries.promote_winner(
        repo,
        dec_id,
        mechanism=(
            "Technical buyers mid-audit read a question subject as a peer checking on a live problem, "
            "so they open and answer instead of filing it as vendor noise."
        ),
        falsifier="Question subjects show no lift for the same segment when no audit trigger is present.",
        boundary="Probably does not apply to non-technical economic buyers or cold lists without a trigger.",
        now=ts(9),
    )
    w = read_frontmatter(path)[0]
    assert w["confidence"] == "medium"
    assert w["why_it_won"]["evidence_refs"] == [dec_id]
    assert validate_repo(repo.root) == []
    idx = read_json(repo.root / "index.json")
    assert idx["entries"]["winners"][0]["decision_ref"] == dec_id
    assert idx["entries"]["decisions"][0]["arm_progress"] == {"A": 1170, "B": 1150}
    with pytest.raises(entries.EntryError, match="already has a winner"):
        entries.promote_winner(repo, dec_id, mechanism="x" * 90, falsifier="f" * 20, boundary="b" * 20, now=ts(10))


def test_plan_defaults(repo: entries.ClientRepo) -> None:
    path = entries.plan(
        repo,
        daily_sends=10, planned_per_arm=1000,
        slug="Question Subjects!",
        hypothesis="Question subjects lift replies.",
        arms=ARMS_AB,
        pattern_keys=["subject_line.question"],
        now=T0,
    )
    assert path.name == "2026-11-04-question-subjects-0000.md"
    d = read_frontmatter(path)[0]
    assert d["id"] == "dec-20261104-question-subjects-0000"
    assert d["owner"] == "@alex-operator"
    p = d["prereg"]
    assert p["primary_metric"] == "positive_reply_rate"
    assert p["min_delivered_per_arm"] == 500
    assert p["min_days"] == 7
    assert p["segment"] == {"vertical": "fintech", "persona": "VP Engineering", "company_size": "51-200", "geo": "US"}
    assert d["status"] == "planned"
    assert prereg.verify(d) == []


def test_plan_strategy_decision_has_no_arms(repo: entries.ClientRepo) -> None:
    path = entries.plan(
        repo,
        daily_sends=10,
        slug="move-upmarket",
        hypothesis="Shift to 201-400 accounts.",
        arms=[],
        type_="strategy",
        now=T0,
    )
    d = read_frontmatter(path)[0]
    assert "arms" not in d["prereg"]
    dec_id = d["id"]
    entries.lock(repo, dec_id, T0)
    assert entries.conclude(repo, dec_id, ts(1))["status"] == "concluded"
    assert validate_repo(repo.root) == []


@pytest.mark.parametrize(
    ("kwargs", "msg"),
    [
        ({"slug": "northwind-subjects"}, "client identifier"),
        ({"slug": "northwindpay-test"}, "client identifier"),
        ({"pattern_keys": ["subject_line.fake_reply_prefix"]}, "banned"),
        ({"pattern_keys": ["subject_line.emoji"]}, "not in taxonomy"),
        ({"channel": "linkedin"}, "not enabled"),
        ({"type_": "vibes"}, "type must be"),
        ({"arms": [{"id": "A", "role": "control"}]}, "exactly two arms"),
        ({"primary_metric": "open_rate"}, "measurement standard"),
        ({"pattern_keys": []}, "at least one taxonomy key"),
    ],
)
def test_plan_rejections(repo: entries.ClientRepo, kwargs: dict, msg: str) -> None:
    base = {
        "slug": "subjects",
        "hypothesis": "Question subjects lift replies.",
        "arms": ARMS_AB,
        "pattern_keys": ["subject_line.question"],
        "now": T0,
    }
    base.update(kwargs)
    with pytest.raises(entries.EntryError, match=msg):
        entries.plan(repo, daily_sends=10, planned_per_arm=1000, **base)


def test_owner_required(repo: entries.ClientRepo, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("GTM_OPERATOR")
    with pytest.raises(entries.EntryError, match="owner"):
        entries.plan(
            repo,
            daily_sends=10, planned_per_arm=1000,
            slug="x-test",
            hypothesis="Question subjects lift replies.",
            arms=ARMS_AB,
            pattern_keys=["subject_line.question"],
            now=T0,
        )


def test_lock_rejects_designs_below_the_floor(repo: entries.ClientRepo) -> None:
    path = entries.plan(
        repo,
        daily_sends=10, planned_per_arm=1000,
        slug="tiny",
        hypothesis="Question subjects lift replies.",
        arms=ARMS_AB,
        pattern_keys=["subject_line.question"],
        min_delivered_per_arm=50,
        now=T0,
    )
    with pytest.raises(entries.EntryError, match="below the floor"):
        entries.lock(repo, read_frontmatter(path)[0]["id"], T0)
    path = entries.plan(
        repo,
        daily_sends=10, planned_per_arm=1000,
        slug="short",
        hypothesis="Question subjects lift replies.",
        arms=ARMS_AB,
        pattern_keys=["subject_line.question"],
        min_days=2,
        now=T0,
    )
    with pytest.raises(entries.EntryError, match="min_days"):
        entries.lock(repo, read_frontmatter(path)[0]["id"], T0)


def test_lock_twice_fails(repo: entries.ClientRepo) -> None:
    path = entries.plan(
        repo,
        daily_sends=10, planned_per_arm=1000,
        slug="subjects",
        hypothesis="Question subjects lift replies.",
        arms=ARMS_AB,
        pattern_keys=["subject_line.question"],
        now=T0,
    )
    dec_id = read_frontmatter(path)[0]["id"]
    entries.lock(repo, dec_id, T0)
    with pytest.raises(entries.EntryError, match="only planned"):
        entries.lock(repo, dec_id, T0)


def test_peeking_before_min_days_is_rejected(run_experiment: RunExperiment) -> None:
    with pytest.raises(entries.EntryError, match=r"peeking.*days"):
        run_experiment(days=3)


def test_peeking_before_min_sample_is_rejected(run_experiment: RunExperiment) -> None:
    with pytest.raises(entries.EntryError, match="needs 500"):
        run_experiment(a=(400, 10), b=(400, 20), days=10)


def test_guardrail_breach_allows_early_loss(run_experiment: RunExperiment) -> None:
    _dec_id, d = run_experiment(a=(200, 2), b=(200, 3), days=2, b_extra={"spam_complaints": 2})
    assert d["status"] == "concluded"
    assert d["results"]["outcome"] == "loss"
    assert d["results"]["guardrails_ok"] is False


def test_one_complaint_on_a_winner_is_a_win_that_cannot_be_promoted(
    run_experiment: RunExperiment, repo: entries.ClientRepo
) -> None:
    dec_id, d = run_experiment(a=(700, 8), b=(690, 30), b_extra={"spam_complaints": 1})
    assert d["results"]["outcome"] == "win"
    assert d["results"]["guardrails_ok"] is True
    assert d["results"]["per_arm"]["B"]["guardrail_watch"] == ["spam_complaint_rate"]
    assert d["results"]["confidence"] == "low"
    with pytest.raises(entries.EntryError, match="below 'medium'"):
        entries.promote_winner(repo, dec_id, mechanism="m" * 90, falsifier="falsifier text", boundary="boundary text")
    assert not list((repo.root / "winners").glob("*.md"))


def test_guardrail_breach_on_control_only_cannot_conclude_early(run_experiment: RunExperiment, repo) -> None:
    dec_id, _ = run_experiment(a=(200, 2), b=(200, 3), days=2, conclude=False)
    # Re-attach with a control that breaches: the treatment is not a loss, so no early stop.
    snap = add_snapshot(
        repo.root,
        {"a": arm_counts(200, 2, spam_complaints=2), "b": arm_counts(200, 3)},
        ts(2, T0),
        campaign_ref="camp-ctrl",
    )
    entries.attach_snapshot(repo, dec_id, {"A": (snap["id"], "a"), "B": (snap["id"], "b")})
    with pytest.raises(entries.EntryError, match="peeking"):
        entries.conclude(repo, dec_id, ts(2))


def test_control_breach_with_losing_treatment_still_cannot_stop_early(run_experiment: RunExperiment, repo) -> None:
    # A losing treatment plus a control breach is a peeking loss, not a guardrail stop.
    dec_id, _ = run_experiment(a=(200, 6), b=(200, 1), days=2, conclude=False)
    snap = add_snapshot(
        repo.root,
        {"a": arm_counts(200, 6, spam_complaints=2), "b": arm_counts(200, 1)},
        ts(2, T0),
        campaign_ref="camp-ctl2",
    )
    entries.attach_snapshot(repo, dec_id, {"A": (snap["id"], "a"), "B": (snap["id"], "b")})
    with pytest.raises(entries.EntryError, match="peeking"):
        entries.conclude(repo, dec_id, ts(2))


def test_numbers_pulled_before_min_days_cannot_conclude(run_experiment: RunExperiment, repo) -> None:
    dec_id, _ = run_experiment(days=0.5, conclude=False)
    with pytest.raises(entries.EntryError, match=r"pulled 0\.5 days after launch"):
        entries.conclude(repo, dec_id, ts(8))


def test_snapshot_from_another_channel_is_refused(run_experiment: RunExperiment, repo) -> None:
    dec_id, _ = run_experiment(conclude=False)
    snap = add_snapshot(
        repo.root,
        {"a": arm_counts(1170, 14), "b": arm_counts(1150, 23)},
        ts(8),
        campaign_ref="c-li",
        channel="linkedin",
    )
    entries.attach_snapshot(repo, dec_id, {"A": (snap["id"], "a"), "B": (snap["id"], "b")})
    with pytest.raises(entries.EntryError, match="channel 'linkedin'"):
        entries.conclude(repo, dec_id, ts(8))


def test_changing_type_after_lock_breaks_the_seal(run_experiment: RunExperiment, repo) -> None:
    dec_id, _ = run_experiment(days=3, conclude=False)
    path, d, body = repo.decision(dec_id)
    d["type"] = "strategy"
    write_frontmatter(path, d, body)  # a hand edit, bypassing the checks in save_decision
    with pytest.raises(entries.EntryError, match=r"prereg_hash mismatch|experiment fields"):
        entries.conclude(repo, dec_id, ts(3))
    # Stripping the experiment fields and the seal is caught too.
    d["prereg"] = {"hypothesis": d["prereg"]["hypothesis"], "pattern_keys": d["prereg"]["pattern_keys"]}
    assert any("not locked" in e for e in prereg.verify(d))


def test_now_needs_the_test_clock(monkeypatch: pytest.MonkeyPatch, client_repo: Path) -> None:
    monkeypatch.delenv("GTM_TEST_CLOCK")
    with pytest.raises(SystemExit, match="test suite"):
        entries.main(["--root", str(client_repo), "--now", "2026-11-04T17:00:00Z", "lock", "dec-x"])


def test_conclude_requires_complete_arm_map(repo: entries.ClientRepo) -> None:
    path = entries.plan(
        repo,
        daily_sends=10, planned_per_arm=1000,
        slug="subjects",
        hypothesis="Question subjects lift replies.",
        arms=ARMS_AB,
        pattern_keys=["subject_line.question"],
        now=T0,
    )
    dec_id = read_frontmatter(path)[0]["id"]
    with pytest.raises(entries.EntryError, match="only running"):
        entries.conclude(repo, dec_id, ts(8))
    entries.lock(repo, dec_id, T0)
    snap = add_snapshot(repo.root, {"a": arm_counts(1000, 10)}, ts(8))
    entries.attach_snapshot(repo, dec_id, {"A": (snap["id"], "a")})
    with pytest.raises(entries.EntryError, match="no entry for arm"):
        entries.conclude(repo, dec_id, ts(8))


def test_attach_snapshot_errors(run_experiment: RunExperiment, repo: entries.ClientRepo) -> None:
    dec_id, _ = run_experiment(conclude=False)
    with pytest.raises(entries.EntryError, match="unknown arm"):
        entries.attach_snapshot(repo, dec_id, {"Z": ("snap-x", "a")})
    with pytest.raises(entries.EntryError, match="not found"):
        entries.attach_snapshot(repo, dec_id, {"A": ("snap-20990101T0000Z-sending-nope", "a")})
    snap_id = read_frontmatter(repo.decision(dec_id)[0])[0]["arm_map"]["A"]["snapshot"]
    with pytest.raises(Exception, match="no arm_ref"):
        entries.attach_snapshot(repo, dec_id, {"A": (snap_id, "missing")})
    entries.conclude(repo, dec_id, ts(8))
    with pytest.raises(entries.EntryError, match="running"):
        entries.attach_snapshot(repo, dec_id, {"A": (snap_id, "arm-a")})


def test_attach_rejects_tampered_snapshot(run_experiment: RunExperiment, repo: entries.ClientRepo) -> None:
    dec_id, _d = run_experiment(conclude=False)
    snap_path = next((repo.root / "snapshots").glob("*.json"))
    data = json.loads(snap_path.read_text())
    data["arms"][1]["positive_replies"] = 99
    snap_path.write_text(json.dumps(data))
    with pytest.raises(entries.EntryError, match="sha256 mismatch"):
        entries.attach_snapshot(repo, dec_id, {"A": (data["id"], "arm-a")})


def test_manual_provenance_caps_and_verification(run_experiment: RunExperiment, repo: entries.ClientRepo) -> None:
    a, b = (1200, 20), (1200, 45)
    dec_id, d = run_experiment(a=a, b=b, source="manual")
    assert d["provenance"] == "manual"
    assert d["results"]["confidence"] == "low"
    with pytest.raises(entries.EntryError, match=r"below 'medium'.*manual"):
        entries.promote_winner(repo, dec_id, mechanism="x" * 90, falsifier="falsifier text", boundary="boundary text")
    with pytest.raises(entries.EntryError, match="different person"):
        entries.verify_manual(repo, dec_id, "@alex-operator")
    d = entries.verify_manual(repo, dec_id, "reviewer-two")
    assert d["verified_by"] == "@reviewer-two"
    assert d["results"]["confidence"] == "high"
    assert validate_repo(repo.root) == []


def test_verify_only_for_manual(run_experiment: RunExperiment, repo: entries.ClientRepo) -> None:
    dec_id, _ = run_experiment()
    with pytest.raises(entries.EntryError, match="manual provenance"):
        entries.verify_manual(repo, dec_id, "@reviewer-two")


def test_promote_winner_rules(run_experiment: RunExperiment, repo: entries.ClientRepo) -> None:
    dec_id, _ = run_experiment(a=(1000, 30), b=(1000, 31), slug="flat-test")
    with pytest.raises(entries.EntryError, match="outcome 'win'"):
        entries.promote_winner(repo, dec_id, mechanism="m" * 90, falsifier="falsifier text", boundary="boundary text")
    dec2, _ = run_experiment(slug="subjects-two", start=ts(20))
    with pytest.raises(entries.EntryError, match="80 characters"):
        entries.promote_winner(repo, dec2, mechanism="too short", falsifier="falsifier text", boundary="boundary text")
    with pytest.raises(entries.EntryError, match="banned"):
        entries.promote_winner(
            repo,
            dec2,
            mechanism="m" * 90,
            falsifier="falsifier text",
            boundary="boundary text",
            pattern_keys=["subject_line.fake_reply_prefix"],
        )


def test_log_anti_pattern(run_experiment: RunExperiment, repo: entries.ClientRepo) -> None:
    win_id, _ = run_experiment()
    with pytest.raises(entries.EntryError, match="outcome 'loss'"):
        entries.log_anti_pattern(
            repo, win_id, failure_mode="aaaaaaaaaaaa", suspected_cause="bbbbbbbbbbbb", do_instead="cccccccccccc"
        )
    loss_id, _ = run_experiment(a=(1200, 45), b=(1200, 20), slug="pain-cost", start=ts(30))
    path = entries.log_anti_pattern(
        repo,
        loss_id,
        failure_mode="Cost-of-inaction framing read as fear-mongering.",
        suspected_cause="Buyers mid-audit already feel the pain; numbers felt manipulative.",
        do_instead="Lead with a peer's result and let the buyer infer the cost.",
        now=ts(40),
    )
    a = read_frontmatter(path)[0]
    assert a["failure_class"] == "performance"
    assert a["confidence"] == "high"
    breach_id, _ = run_experiment(
        a=(200, 2), b=(200, 3), days=2, b_extra={"spam_complaints": 2}, slug="aggr", start=ts(50)
    )
    path = entries.log_anti_pattern(
        repo,
        breach_id,
        failure_mode="Spam complaints spiked.",
        suspected_cause="Aggressive copy.",
        do_instead="Soften the CTA.",
    )
    assert read_frontmatter(path)[0]["failure_class"] == "deliverability"
    assert validate_repo(repo.root) == []


def test_abandon(repo: entries.ClientRepo, run_experiment: RunExperiment) -> None:
    path = entries.plan(
        repo,
        daily_sends=10, planned_per_arm=1000,
        slug="never-run",
        hypothesis="Question subjects lift replies.",
        arms=ARMS_AB,
        pattern_keys=["subject_line.question"],
        now=T0,
    )
    dec_id = read_frontmatter(path)[0]["id"]
    with pytest.raises(entries.EntryError, match="reason"):
        entries.abandon(repo, dec_id, "  ")
    d = entries.abandon(repo, dec_id, "Client paused outbound.", now=ts(1))
    assert d["status"] == "abandoned"
    assert d["prereg"]["prereg_hash"]
    running_id, _ = run_experiment(conclude=False, slug="mid-flight")
    assert entries.abandon(repo, running_id, "Design changed; reopening.", now=ts(2))["status"] == "abandoned"
    with pytest.raises(entries.EntryError, match="cannot abandon"):
        entries.abandon(repo, running_id, "again")
    assert validate_repo(repo.root) == []


def test_missing_decision_and_non_client_root(repo: entries.ClientRepo, tmp_path: Path) -> None:
    with pytest.raises(entries.EntryError, match="not found"):
        repo.decision("dec-20260101-nope-0000")
    with pytest.raises(entries.EntryError, match="not a client repo"):
        entries.ClientRepo(tmp_path)


def _cli(root: Path, *args: str) -> tuple[int, dict]:
    import contextlib
    import io

    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        code = entries.main(["--root", str(root), *args])
    return code, (json.loads(buf.getvalue()) if code == 0 else {})


def _cli_err(root: Path, *args: str) -> tuple[int, str]:
    import contextlib
    import io

    buf = io.StringIO()
    with contextlib.redirect_stderr(buf), contextlib.redirect_stdout(io.StringIO()):
        code = entries.main(["--root", str(root), *args])
    return code, buf.getvalue()


def test_lesson_warnings_read_the_workspace_brain(client_repo: Path) -> None:
    from hook_helpers import add_lesson

    repo = entries.ClientRepo(client_repo)
    shared = client_repo / "shared"
    add_lesson(shared, "les-a", "Sound", status="active")
    add_lesson(shared, "les-b", "Demoted", status="candidate")
    add_lesson(shared, "les-c", "Old", status="superseded")
    (shared / "patterns" / "broken.md").write_text("no frontmatter\n")  # an unreadable entry is skipped
    shutil.rmtree(shared / "anti-patterns")
    decision = {"prereg": {"lessons_applied": ["les-a", "les-b", "les-c"]}}
    out = entries.lesson_warnings(repo, decision)
    assert out == [
        "this test relies on lesson les-b, which is only a candidate now (too few companies' results back it to rely"
        " on); consider planning it without the lesson",
        "this test relies on lesson les-c, which is superseded by a newer lesson; consider planning it without the"
        " lesson",
    ]
    assert entries.lesson_warnings(repo, {"prereg": {"lessons_applied": ["les-a"]}}) == []  # sound: nothing
    # An entry whose file can't be read is unknown, not withdrawn: nothing is said about it.
    assert entries.lesson_warnings(repo, {"prereg": {"lessons_applied": ["broken"]}}) == []
    assert entries.lesson_warnings(repo, {"prereg": {"lessons_applied": ["les-zzz"]}}, launched=True) == [
        "this test relies on lesson les-zzz, which is not in the shared brain (withdrawn, or never there); it is"
        " running now: decide whether it should keep going, or abandon it and plan again without the lesson"
    ]
    assert entries.lesson_warnings(repo, {"prereg": {}}) == []  # none applied: nothing
    shutil.rmtree(shared)
    assert entries.lesson_warnings(repo, decision) == []  # no brain copy: nothing to compare against


def test_cli_plan_and_lock_warn_about_a_lesson_not_in_the_brain(client_repo: Path) -> None:
    plan = (
        "plan", "--daily-sends", "200", "--planned-per-arm", "1000", "--slug", "uses-gone", "--hypothesis", "Question subjects lift positive replies.",
        "--arm", "A:control:Statement subject", "--arm", "B:treatment:Question subject",
        "--pattern-key", "subject_line.question", "--lesson", "les-20261099-gone-zz99",
    )  # fmt: skip
    code, out = _cli(client_repo, "--now", "2026-11-04T17:00:00Z", *plan)
    assert code == 0 and out["warnings"] == [
        "this test relies on lesson les-20261099-gone-zz99, which is not in the shared brain (withdrawn, or never"
        " there); consider planning it without the lesson"
    ]
    code, out = _cli(client_repo, "--now", "2026-11-04T17:00:00Z", "lock", out["id"])
    assert code == 0 and out["status"] == "running" and "abandon it and plan again" in out["warnings"][0]


def test_cli_end_to_end(client_repo: Path, capsys: pytest.CaptureFixture[str]) -> None:
    from hook_helpers import add_lesson

    add_lesson(client_repo / "shared", "les-20261010-trigger-event-angle-q7d1", "Trigger-event angle")
    code, out = _cli(
        client_repo,
        "--now", "2026-11-04T17:00:00Z",
        "plan", "--daily-sends", "200", "--planned-per-arm", "500", "--slug", "question-subjects", "--hypothesis", "Question subjects lift positive replies.",
        "--arm", "A:control:Statement subject", "--arm", "B:treatment:Question subject",
        "--segment", "vertical=fintech", "--pattern-key", "subject_line.question",
        "--secondary-metric", "meetings_per_1k", "--lesson", "les-20261010-trigger-event-angle-q7d1",
    )  # fmt: skip
    assert code == 0 and "warnings" not in out  # the lesson it applies is sound: no warning
    dec_id = out["id"]
    code, out = _cli(client_repo, "--now", "2026-11-04T17:00:00Z", "lock", dec_id)
    # 200/day over 2 arms: alarms armed after 100/arm (1 day); sending reaches 500/arm in 5 days, but the
    # 7-day minimum sets the result date. One challenger: the bar stays at 90%.
    assert out == {
        "id": dec_id,
        "status": "running",
        "earliest": {
            "daily_sends": 200,
            "arms": 2,
            "alarms_armed": {"delivered_per_arm": 100, "days": 1, "date": "2026-11-05"},
            "normal_result": {
                "delivered_per_arm": 500,
                "days": 7,
                "date": "2026-11-11",
                "send_days": 5,
                "waits_on": "min_days",
                "min_positive_per_arm": 5,
                "required_p_beat": 0.9,
            },
            "note": out["earliest"]["note"],
        },
        # 500 per arm at an assumed 2%: about 10 positive replies per arm, and only a +117% lift is found 8 in 10.
        "detectable": {
            "planned_per_arm": 500,
            "baseline_rate": 0.02,
            "baseline_from": "assumed: no concluded test yet",
            "expected_positive_replies_per_arm": 10.0,
            "best_confidence": "medium",
            "min_detectable_lift": "+117% (2.0% to 4.3%)",
            "meaning": out["detectable"]["meaning"],
        },
    }
    assert out["earliest"]["note"].startswith("earliest dates, not forecasts")
    snap = add_snapshot(client_repo, {"a": arm_counts(1170, 14), "b": arm_counts(1150, 23)}, ts(8))
    code, out = _cli(client_repo, "attach-snapshot", dec_id, "--arm", f"A={snap['id']}:a", "--arm", f"B={snap['id']}:b")
    assert code == 0 and out["arm_map"]["B"]["arm_ref"] == "b"
    code, out = _cli(client_repo, "--now", "2026-11-12T18:00:00Z", "conclude", dec_id)
    assert out == {
        "id": dec_id,
        "status": "concluded",
        "outcome": "win",
        "confidence": "medium",
        "p_beat_control": 0.9369,  # exact (Monte Carlo gave 0.9374 before gtm.stats/2)
        "sample": {
            "unit": "delivered",
            "required_per_arm": 500,
            "normal_result_per_arm": 500,
            "had_per_arm": {"A": 1170, "B": 1150},
            "required_p_beat": 0.9,
        },
    }
    code, out = _cli(
        client_repo, "promote-winner", dec_id, "--mechanism", "m" * 90, "--falsifier", "falsifier text",
        "--boundary", "boundary text", "--title", "Question subjects",
    )  # fmt: skip
    assert code == 0 and out["path"].startswith("winners/")
    assert validate_repo(client_repo) == []
    # errors go to stderr with exit 1
    assert _cli(client_repo, "conclude", dec_id)[0] == 1
    assert "only running" in capsys.readouterr().err
    assert _cli(client_repo, "plan", "--slug", "s", "--hypothesis", "hypothesis!", "--segment", "colour=red")[0] == 1


def test_cli_other_commands(client_repo: Path) -> None:
    code, out = _cli(
        client_repo, "--now", "2026-11-04T17:00:00Z", "plan", "--daily-sends", "200", "--planned-per-arm", "1000", "--slug", "loss-test", "--hypothesis", "Pain framing lifts replies.",
        "--arm", "A:control", "--arm", "B:treatment", "--pattern-key", "angle.pain_cost",
    )  # fmt: skip
    dec_id = out["id"]
    _cli(client_repo, "--now", "2026-11-04T17:00:00Z", "lock", dec_id)
    snap = add_snapshot(client_repo, {"a": arm_counts(1200, 45), "b": arm_counts(1200, 20)}, ts(8), source="manual")
    _cli(client_repo, "attach-snapshot", dec_id, "--arm", f"A={snap['id']}:a", "--arm", f"B={snap['id']}:b")
    assert _cli(client_repo, "--now", "2026-11-13T00:00:00Z", "conclude", dec_id)[1]["confidence"] == "low"
    assert _cli(client_repo, "verify", dec_id, "--by", "@reviewer-two")[1]["verified_by"] == "@reviewer-two"
    code, out = _cli(
        client_repo, "log-anti-pattern", dec_id, "--failure-mode", "Pain framing backfired.",
        "--suspected-cause", "Felt manipulative.", "--do-instead", "Lead with peer proof.",
    )  # fmt: skip
    assert code == 0 and out["path"].startswith("anti-patterns/")
    code, out = _cli(
        client_repo, "--now", "2026-11-04T17:00:00Z", "plan", "--daily-sends", "200", "--planned-per-arm", "1000", "--slug", "drop-me", "--hypothesis", "Short subjects lift replies.",
        "--arm", "A:control", "--arm", "B:treatment", "--pattern-key", "subject_line.statement",
    )  # fmt: skip
    assert _cli(client_repo, "abandon", out["id"], "--reason", "Out of scope.")[1]["status"] == "abandoned"
    with pytest.raises(SystemExit):
        entries.main(["--root", str(client_repo), "plan", "--slug", "x", "--hypothesis", "h", "--arm", "A:boss"])
    with pytest.raises(SystemExit):
        entries.main(["--root", str(client_repo), "attach-snapshot", dec_id, "--arm", "nonsense"])
    with pytest.raises(SystemExit):
        entries.main(["--root", str(client_repo), "plan", "--slug", "x", "--hypothesis", "h", "--segment", "novalue"])


def test_decisions_sealed_before_v2_still_verify_and_can_be_resealed(run_experiment: RunExperiment, repo) -> None:
    dec_id, _ = run_experiment(conclude=False)
    path, d, body = repo.decision(dec_id)
    # What a decision locked by the earlier release looks like: the bare-prereg seal.
    d["prereg"]["prereg_hash"] = prereg.legacy_prereg_hash(d)
    write_frontmatter(path, d, body)
    repo.reindex()
    assert prereg.verify(d) == []
    assert validate_repo(repo.root) == []
    # Changing its type is still caught (experiment fields on a strategy decision).
    assert prereg.verify({**d, "type": "strategy"})
    sealed = entries.reseal(repo, dec_id)
    assert sealed["prereg"]["prereg_hash"].startswith("v2:") and prereg.verify(sealed) == []
    with pytest.raises(entries.EntryError, match="already has a v2 seal"):
        entries.reseal(repo, dec_id)
    # A tampered legacy seal is never upgraded.
    d["prereg"]["min_days"] = 1
    write_frontmatter(path, d, body)
    with pytest.raises(entries.EntryError, match="does not match"):
        entries.reseal(repo, dec_id)


def test_unlocked_running_non_experiment_can_be_sealed(repo: entries.ClientRepo) -> None:
    path = entries.plan(
        repo, daily_sends=10, slug="icp-shift", hypothesis="Move to mid-market.", arms=[], type_="strategy", now=T0
    )
    d, body = read_frontmatter(path)
    d["status"] = "running"  # what an earlier release allowed: running without a lock
    write_frontmatter(path, d, body)
    repo.reindex()
    assert any("not locked" in e for e in prereg.verify(d))
    sealed = entries.reseal(repo, d["id"], T0)
    assert sealed["prereg"]["prereg_hash"].startswith("v2:") and prereg.verify(sealed) == []
    assert validate_repo(repo.root) == []
    # An experiment without a seal is never sealed after the fact.
    exp = entries.plan(
        repo,
        daily_sends=10, planned_per_arm=1000,
        slug="late-seal",
        hypothesis="Trigger angles lift replies.",
        arms=ARMS_AB,
        pattern_keys=["angle.trigger_event"],
        now=T0,
    )
    e, ebody = read_frontmatter(exp)
    e["status"] = "running"
    write_frontmatter(exp, e, ebody)
    with pytest.raises(entries.EntryError, match="not locked"):
        entries.reseal(repo, e["id"], T0)


def _plan_exp(repo: entries.ClientRepo, slug: str, **kwargs: object) -> str:
    path = entries.plan(
        repo,
        daily_sends=10, planned_per_arm=1000,
        slug=slug,
        hypothesis="Question subjects lift positive replies for technical buyers with an audit trigger.",
        arms=ARMS_AB,
        pattern_keys=["subject_line.question"],
        now=T0,
        **kwargs,  # type: ignore[arg-type]
    )
    return str(read_frontmatter(path)[0]["id"])


def test_lock_refuses_an_experiment_that_overlaps_a_running_one(repo: entries.ClientRepo) -> None:
    first = _plan_exp(repo, "first")
    entries.lock(repo, first, T0)
    second = _plan_exp(repo, "second")
    with pytest.raises(entries.EntryError, match=f"overlaps running experiment.*{first}"):
        entries.lock(repo, second, T0)
    assert read_frontmatter(repo.decision(second)[0])[0]["status"] == "planned"
    # A disjoint segment, or a different audience on both, does not overlap.
    entries.lock(repo, _plan_exp(repo, "other-geo", segment={"geo": "mars"}), T0)
    a = _plan_exp(repo, "list-a", audience="list-a")
    b = _plan_exp(repo, "list-b", audience="list-b")
    with pytest.raises(entries.EntryError, match="overlaps"):
        entries.lock(repo, a, T0)  # `first` has no audience, so it could still reach list-a
    entries.abandon(repo, first, "Superseded by a split by audience.", ts(1))
    entries.lock(repo, a, ts(1))
    entries.lock(repo, b, ts(1))
    # Strategic decisions never clash.
    strat = entries.plan(
        repo, daily_sends=10, slug="icp-shift", hypothesis="Move to mid-market.", arms=[], type_="strategy", now=T0
    )
    entries.lock(repo, read_frontmatter(strat)[0]["id"], ts(1))
    assert validate_repo(repo.root) == []


def test_holdout_and_randomization_are_locked_into_the_design(repo: entries.ClientRepo) -> None:
    rnd = {"unit": "account", "method": "hash", "seed": "s1"}
    dec_id = _plan_exp(repo, "holdout", holdout_pct=10, randomization=rnd)
    locked = entries.lock(repo, dec_id, T0)
    assert locked["prereg"]["holdout_pct"] == 10
    assert locked["prereg"]["randomization"] == rnd
    tampered = dict(locked, prereg={**locked["prereg"], "holdout_pct": 20})
    assert any("prereg_hash mismatch" in e for e in prereg.verify(tampered))
    with pytest.raises(entries.EntryError, match="seed is required"):
        _plan_exp(repo, "no-seed", randomization={"unit": "contact", "method": "hash"})
    for bad in ({"holdout_pct": 60}, {"randomization": {"unit": "household", "method": "manual"}}):
        d = dict(locked, status="planned", prereg={**locked["prereg"], **bad, "locked_at": None, "prereg_hash": None})
        with pytest.raises(entries.EntryError):
            repo.save_decision(repo.root / "decisions" / "bad.md", d, "")
    strat = {"type": "strategy", "prereg": {"hypothesis": "Move to mid-market.", "holdout_pct": 5}}
    assert any("experiment fields" in e for e in prereg.check_design(strat))


def test_cli_plan_takes_holdout_and_randomization(client_repo: Path) -> None:
    code, out = _cli(
        client_repo,
        "plan", "--daily-sends", "200", "--planned-per-arm", "1000", "--slug", "split", "--hypothesis", "Question subjects lift replies for technical buyers.",
        "--arm", "A:control", "--arm", "B:treatment", "--pattern-key", "subject_line.question",
        "--audience", "q4-list", "--holdout-pct", "5",
        "--randomization-unit", "contact", "--randomization-method", "sending_tool",
    )  # fmt: skip
    assert code == 0
    pre = read_frontmatter(client_repo / out["path"])[0]["prereg"]
    assert pre["audience"] == "q4-list"
    assert pre["holdout_pct"] == 5
    assert pre["randomization"] == {"unit": "contact", "method": "sending_tool"}


def test_same_accounts_can_be_reused_after_an_experiment_ends(
    repo: entries.ClientRepo, run_experiment: RunExperiment
) -> None:
    # Only experiments running at the same time clash; earlier ones and their results stay as they are.
    done_id, done = run_experiment()
    later = _plan_exp(repo, "follow-up")
    entries.lock(repo, later, ts(9))
    assert repo.decision(done_id)[1] == done
    assert validate_repo(repo.root) == []


def test_audience_names_match_ignoring_case_and_spaces(repo: entries.ClientRepo) -> None:
    entries.lock(repo, _plan_exp(repo, "first", audience="Q4-List"), T0)
    with pytest.raises(entries.EntryError, match="overlaps"):
        entries.lock(repo, _plan_exp(repo, "second", audience=" q4-list "), T0)


@pytest.mark.parametrize(
    ("kwargs", "msg"),
    [
        ({"randomization": {"seed": "s1"}}, "need both --randomization-unit and --randomization-method"),
        ({"randomization": {"method": "hash", "seed": "s1"}}, "need both"),
        ({"holdout_pct": 0}, "more than 0 and at most 50"),
        ({"holdout_pct": 60}, "more than 0 and at most 50"),
    ],
)
def test_plan_rejects_partial_randomization_and_bad_holdout(repo: entries.ClientRepo, kwargs: dict, msg: str) -> None:
    with pytest.raises(entries.EntryError, match=msg):
        _plan_exp(repo, "bad", **kwargs)


def test_validation_flags_overlapping_experiments_set_running_by_hand(repo: entries.ClientRepo) -> None:
    entries.lock(repo, _plan_exp(repo, "first"), T0)
    second = _plan_exp(repo, "second")
    path, d, body = repo.decision(second)
    write_frontmatter(path, prereg.lock(d, T0), body)  # skips the lock-time check
    assert any("overlapping experiment" in i.message for i in validate_repo(repo.root))


def test_cli_non_experiment_has_no_dates_or_sample(client_repo: Path) -> None:
    """A strategy decision has no arms, so lock prints no expected dates and conclude no sample check."""
    code, out = _cli(
        client_repo, "--now", "2026-11-04T17:00:00Z", "plan", "--type", "strategy", "--daily-sends", "10",
        "--slug", "icp-shift", "--hypothesis", "Move to mid-market.",
    )  # fmt: skip
    assert code == 0
    dec_id = out["id"]
    assert _cli(client_repo, "--now", "2026-11-04T17:00:00Z", "lock", dec_id)[1] == {"id": dec_id, "status": "running"}
    code, out = _cli(client_repo, "--now", "2026-11-05T17:00:00Z", "conclude", dec_id)
    assert out == {"id": dec_id, "status": "concluded", "outcome": None, "confidence": None, "p_beat_control": None}


def test_cli_lock_display_never_fails_a_sealed_plan(client_repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A plan at the 300 floor: lock and conclude name the same two numbers (300 to call it, 500 for a
    normal result). And if the date display breaks, lock still reports the plan as sealed."""
    code, out = _cli(
        client_repo, "--now", "2026-11-04T17:00:00Z", "plan", "--daily-sends", "200", "--planned-per-arm", "1000", "--slug", "floor-test",
        "--hypothesis", "Short subjects lift replies.", "--arm", "A:control", "--arm", "B:treatment",
        "--pattern-key", "subject_line.statement", "--min-delivered", "300",
    )  # fmt: skip
    dec_id = out["id"]

    def broken(*_: object) -> None:
        raise KeyError("medium")

    monkeypatch.setattr(prereg, "milestones", broken)
    code, out = _cli(client_repo, "--now", "2026-11-04T17:00:00Z", "lock", dec_id)
    assert code == 0 and out["status"] == "running"
    assert out["earliest"] == {"none": "no estimate (KeyError('medium')); the plan is sealed"}
    snap = add_snapshot(client_repo, {"a": arm_counts(320, 9), "b": arm_counts(330, 12)}, ts(8))
    _cli(client_repo, "attach-snapshot", dec_id, "--arm", f"A={snap['id']}:a", "--arm", f"B={snap['id']}:b")
    sample = _cli(client_repo, "--now", "2026-11-12T18:00:00Z", "conclude", dec_id)[1]["sample"]
    assert sample["required_per_arm"] == 300 and sample["normal_result_per_arm"] == 500
    assert sample["had_per_arm"] == {"A": 320, "B": 330}


def test_an_empty_operator_is_no_owner(monkeypatch: pytest.MonkeyPatch) -> None:
    # gtm start passes an empty GTM_OPERATOR when it can't find the username: records must not get a made-up owner.
    from gtm.experiments.entries import EntryError, _owner

    monkeypatch.setenv("GTM_OPERATOR", "")
    with pytest.raises(EntryError, match="owner is required"):
        _owner(None)


def test_lock_refuses_the_230_contact_pilot_unless_the_operator_accepts_it(
    client_repo: Path, run_experiment: RunExperiment, repo: entries.ClientRepo
) -> None:
    """Audit 2026-12-17: a 230-contact pilot (115 per arm) could be locked although it can never answer the test."""
    plan_args = (
        "--now", "2026-11-04T17:00:00Z", "plan", "--daily-sends", "20", "--slug", "tiny-pilot",
        "--hypothesis", "Question subjects lift positive replies.", "--arm", "A:control:x", "--arm", "B:treatment:y",
        "--primary-metric", "positive_reply_rate", "--min-delivered", "300", "--pattern-key", "subject_line.question",
    )  # fmt: skip
    code, err = _cli_err(client_repo, *plan_args)
    assert code == 1 and "--planned-per-arm is required" in err
    code, out = _cli(client_repo, *plan_args, "--planned-per-arm", "115")
    pilot = out["id"]
    assert code == 0 and out["detectable"]["best_confidence"] == "insufficient"
    assert out["detectable"]["expected_positive_replies_per_arm"] == 2.3
    assert len(out["detectable"]["lock_refuses"]) == 2
    code, err = _cli_err(client_repo, "--now", "2026-11-04T17:00:00Z", "lock", pilot)
    assert code == 1 and "too small to answer this test" in err and "under the plan's own minimum" in err
    assert repo.decision(pilot)[1]["status"] == "planned"
    code, err = _cli_err(client_repo, "lock", pilot, "--accept-small-sample", "  ")
    assert code == 1 and "needs a reason" in err
    code, out = _cli(client_repo, "--now", "2026-11-04T17:00:00Z", "lock", pilot, "--accept-small-sample", "smoke test")
    assert code == 0 and out["status"] == "running"
    accepted = repo.decision(pilot)[1]["prereg"]["small_sample_accepted"]
    assert accepted["reason"] == "smoke test" and len(accepted["problems"]) == 2  # sealed with the plan
    assert prereg.seal_matches(repo.decision(pilot)[1])


def test_lock_refuses_an_acceptance_the_plan_does_not_need(client_repo: Path) -> None:
    code, out = _cli(
        client_repo, "--now", "2026-11-04T17:00:00Z", "plan", "--daily-sends", "200", "--planned-per-arm", "600",
        "--slug", "roomy", "--hypothesis", "Question subjects lift positive replies.", "--arm", "A:control:x",
        "--arm", "B:treatment:y", "--pattern-key", "subject_line.question",
    )  # fmt: skip
    assert code == 0 and "lock_refuses" not in out["detectable"]
    code, err = _cli_err(client_repo, "--now", "2026-11-04T17:00:00Z", "lock", out["id"], "--accept-small-sample", "y")
    assert code == 1 and "large enough" in err


def test_planned_per_arm_is_only_for_experiments_and_must_be_positive(repo: entries.ClientRepo) -> None:
    kw: dict[str, Any] = {"slug": "s", "hypothesis": "Move to mid-market.", "now": T0}
    with pytest.raises(entries.EntryError, match="only for experiments"):
        entries.plan(repo, arms=[], type_="strategy", planned_per_arm=100, **kw)
    with pytest.raises(entries.EntryError, match="required for an experiment"):
        entries.plan(repo, arms=ARMS_AB, daily_sends=10, planned_per_arm=0, pattern_keys=["subject_line.question"], **kw)


def test_the_company_rate_replaces_the_assumed_one(run_experiment: RunExperiment, repo: entries.ClientRepo) -> None:
    assert entries.baseline_rate(repo, "positive_reply_rate") == (0.02, "assumed: no concluded test yet")
    run_experiment(slug="past-test")  # control 14 of 1,170
    rate, source = entries.baseline_rate(repo, "positive_reply_rate")
    assert rate == pytest.approx(14 / 1170)
    assert source == "this company's 1 concluded test(s): 14 positive_replies in 1170 sent"
    assert entries.baseline_rate(repo, "meetings_per_1k") == (None, "none")
    assert entries.baseline_rate(repo, "reply_rate") == (0.05, "assumed: no concluded test yet")


def test_a_company_whose_controls_got_no_replies_is_not_given_the_assumed_rate(
    run_experiment: RunExperiment, repo: entries.ClientRepo
) -> None:
    # Council 2026-12-17: zero events on past controls used to fall back to "assumed (no concluded test yet)".
    dec_id, _ = run_experiment(slug="silent")
    path, d, body = repo.decision(dec_id)
    d["results"]["per_arm"]["A"]["positive_replies"] = 0
    write_frontmatter(path, d, body)
    assert entries.baseline_rate(repo, "positive_reply_rate") == (
        0.0,
        "this company's 1 concluded test(s): 0 positive_replies in 1170 sent",
    )


def test_detectable_is_skipped_for_a_strategy_decision(repo: entries.ClientRepo) -> None:
    path = entries.plan(repo, daily_sends=10, slug="move-upmarket", hypothesis="Shift to 201-400 accounts.", arms=[],
                        type_="strategy", now=T0)
    assert entries._detectable(repo, read_frontmatter(path)[0]) is None
