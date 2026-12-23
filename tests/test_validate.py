"""Repository validation (spec §3.8; acceptance #2, #3, #4, #7, #8 at the validator level)."""

from __future__ import annotations

import json
import shutil
from pathlib import Path
from typing import Any

import pytest
import yaml
from conftest import T0, RunExperiment, build_client, build_shared, client_fixture, ts

from gtm.brain import index as gindex
from gtm.core.util import read_frontmatter, render_frontmatter, write_frontmatter, write_json
from gtm.experiments import entries
from gtm.safety.validation import Issue, main, validate_repo


def rules(issues: list[Issue]) -> set[str]:
    return {i.rule for i in issues}


def edit_decision(repo: entries.ClientRepo, dec_id: str, fn: Any) -> None:
    path, d, body = repo.decision(dec_id)
    fn(d)
    write_frontmatter(path, d, body)
    gindex.write_index(repo.root)


# --------------------------------------------------------------------------- #
# Client repo
# --------------------------------------------------------------------------- #


def test_fresh_repos_are_valid(client_repo: Path, shared_brain: Path) -> None:
    assert validate_repo(client_repo) == []
    assert validate_repo(shared_brain) == []


def test_prereg_tamper_is_detected(repo: entries.ClientRepo, run_experiment: RunExperiment) -> None:
    dec_id, _ = run_experiment(conclude=False)
    edit_decision(repo, dec_id, lambda d: d["prereg"].update(hypothesis="A different hypothesis entirely."))
    issues = validate_repo(repo.root)
    assert any(i.rule == "prereg" and "prereg_hash mismatch" in i.message for i in issues)


def test_unlocked_running_decision_is_rejected(repo: entries.ClientRepo, run_experiment: RunExperiment) -> None:
    dec_id, _ = run_experiment(conclude=False)
    edit_decision(repo, dec_id, lambda d: d["prereg"].update(prereg_hash=None, locked_at=None))
    assert any("not locked" in i.message for i in validate_repo(repo.root))


def test_planned_with_hash_or_results_is_rejected(repo: entries.ClientRepo) -> None:
    path = entries.plan(repo, daily_sends=10, planned_per_arm=1000, slug="subjects", hypothesis="Question subjects lift replies.", arms=[
            {"id": "A", "role": "control"}, {"id": "B", "role": "treatment"}],
        pattern_keys=["subject_line.question"], now=T0,
    )  # fmt: skip
    dec_id = read_frontmatter(path)[0]["id"]
    edit_decision(
        repo, dec_id, lambda d: d.update(results={"outcome": "win"}) or d["prereg"].update(prereg_hash="0" * 64)
    )
    msgs = [i.message for i in validate_repo(repo.root)]
    assert any("must not carry a prereg_hash" in m for m in msgs)
    assert any("must not have results" in m for m in msgs)


def test_hand_edited_results_fail_provenance(repo: entries.ClientRepo, run_experiment: RunExperiment) -> None:
    dec_id, _ = run_experiment()
    edit_decision(repo, dec_id, lambda d: d["results"].update(p_beat_control=0.99))
    issues = validate_repo(repo.root)
    assert any(i.rule == "provenance" and "results.p_beat_control" in i.message for i in issues)


def test_wrong_provenance_label_and_self_verification(repo: entries.ClientRepo, run_experiment: RunExperiment) -> None:
    dec_id, _ = run_experiment(source="manual")
    edit_decision(repo, dec_id, lambda d: d.update(provenance="api"))
    assert any("snapshots imply 'manual'" in i.message for i in validate_repo(repo.root))
    edit_decision(repo, dec_id, lambda d: d.update(provenance="manual", verified_by="@alex-operator"))
    msgs = [i.message for i in validate_repo(repo.root)]
    assert any("different person" in m for m in msgs)


def test_concluded_without_results_or_snapshot(repo: entries.ClientRepo, run_experiment: RunExperiment) -> None:
    dec_id, _ = run_experiment()
    edit_decision(repo, dec_id, lambda d: d.update(results=None))
    assert any("has no results" in i.message for i in validate_repo(repo.root))
    _dec2, _ = run_experiment(slug="second", start=ts(30))
    for p in (repo.root / "snapshots").glob("*.json"):
        p.unlink()
    gindex.write_index(repo.root)
    assert any("not found" in i.message for i in validate_repo(repo.root))


def test_tampered_snapshot(repo: entries.ClientRepo, run_experiment: RunExperiment) -> None:
    run_experiment()
    snap_path = next((repo.root / "snapshots").glob("*.json"))
    data = json.loads(snap_path.read_text())
    data["arms"][0]["delivered"] = 1169
    snap_path.write_text(json.dumps(data, indent=2))
    gindex.write_index(repo.root)
    issues = validate_repo(repo.root)
    assert any(i.rule == "provenance" and "sha256 mismatch" in i.message for i in issues)


def test_snapshot_naming_and_schema(repo: entries.ClientRepo, run_experiment: RunExperiment) -> None:
    run_experiment()
    snap_path = next((repo.root / "snapshots").glob("*.json"))
    shutil.copy(snap_path, repo.root / "snapshots" / "badname.json")
    (repo.root / "snapshots" / "2026-01-01T0000Z-x-y.json").write_text('{"id": 5}')
    (repo.root / "snapshots" / "broken.json").write_text("{nope")
    gindex.write_index(repo.root)
    issues = validate_repo(repo.root)
    msgs = " | ".join(str(i) for i in issues)
    assert "file name must be" in msgs
    assert "duplicate id" in msgs
    assert "invalid JSON" in msgs
    assert "schema[snapshot]" in msgs
    renamed = repo.root / "snapshots" / "2026-01-01T0000Z-sending-zzz.json"
    shutil.move(repo.root / "snapshots" / "badname.json", renamed)
    gindex.write_index(repo.root)
    assert any("does not match file name" in i.message for i in validate_repo(repo.root))


def test_peeking_detected_after_the_fact(repo: entries.ClientRepo, run_experiment: RunExperiment) -> None:
    dec_id, _d = run_experiment()
    # Pretend it was concluded on day 3 by hand.
    edit_decision(repo, dec_id, lambda d: d.update(concluded_at="2026-11-07T17:00:00Z"))
    assert any(i.rule == "peeking" for i in validate_repo(repo.root))
    edit_decision(repo, dec_id, lambda d: d.pop("concluded_at"))
    assert not any(i.rule == "peeking" for i in validate_repo(repo.root))
    edit_decision(repo, dec_id, lambda d: d.update(ended="2026-11-06"))
    assert any(i.rule == "peeking" for i in validate_repo(repo.root))


def test_concluded_requires_ended(repo: entries.ClientRepo, run_experiment: RunExperiment) -> None:
    dec_id, _ = run_experiment()
    edit_decision(repo, dec_id, lambda d: d.update(ended=None, concluded_at=None))
    msgs = [i.message for i in validate_repo(repo.root)]
    assert any("must set 'ended'" in m for m in msgs)


def test_decision_id_and_schema_errors(repo: entries.ClientRepo, run_experiment: RunExperiment) -> None:
    dec_id, _ = run_experiment(conclude=False)
    path = repo.decision(dec_id)[0]
    shutil.copy(path, repo.root / "decisions" / "notes.md")
    (repo.root / "decisions" / "2026-11-05-bad-0001.md").write_text("no frontmatter here")
    (repo.root / "decisions" / "2026-11-06-schema-0002.md").write_text(
        render_frontmatter({"schema_version": 1, "id": "x"})
    )
    gindex.write_index(repo.root)
    msgs = " | ".join(str(i) for i in validate_repo(repo.root))
    assert "YYYY-MM-DD-<slug>-<rand4>.md" in msgs
    assert "duplicate id" in msgs
    assert "missing YAML frontmatter" in msgs
    assert "schema[decision]" in msgs
    shutil.move(repo.root / "decisions" / "notes.md", repo.root / "decisions" / "2026-11-04-other-zzzz.md")
    gindex.write_index(repo.root)
    assert any("does not match file name" in i.message for i in validate_repo(repo.root))


def test_identifier_in_decision_id(repo: entries.ClientRepo, run_experiment: RunExperiment) -> None:
    dec_id, _ = run_experiment(conclude=False)
    path, d, body = repo.decision(dec_id)
    new_id = dec_id.replace("question-subjects", "northwind-subjects")
    d["id"] = new_id
    path.unlink()
    write_frontmatter(path.with_name(path.name.replace("question-subjects", "northwind-subjects")), d, body)
    gindex.write_index(repo.root)
    assert any(i.rule == "identity" and "entry id" in i.message for i in validate_repo(repo.root))


def test_banned_pattern_key_in_decision(repo: entries.ClientRepo, run_experiment: RunExperiment) -> None:
    dec_id, _ = run_experiment(conclude=False)
    path, d, body = repo.decision(dec_id)
    d["status"] = "planned"
    d["prereg"].update(pattern_keys=["subject_line.fake_reply_prefix"], prereg_hash=None, locked_at=None)
    d["arm_map"] = None
    d["provenance"] = None
    write_frontmatter(path, d, body)
    gindex.write_index(repo.root)
    assert any(i.rule == "compliance" and "banned" in i.message for i in validate_repo(repo.root))


WINNER_WHY = {
    "mechanism": "Technical buyers mid-audit read a question subject as a peer checking on a live problem, so they reply.",
    "pattern_keys": ["subject_line.question"],
    "falsifier": "No lift when no audit trigger is present.",
    "boundary": "Not for non-technical economic buyers.",
}


def _write_winner(
    root: Path,
    dec_id: str,
    confidence: str = "medium",
    decision: dict[str, Any] | None = None,
    name: str = "zz99",
    **why: Any,
) -> Path:
    w: dict[str, Any] = {
        "schema_version": 1,
        "id": "win-20261113-question-subjects-zz99",
        "decision_ref": dec_id,
        "channel": "email",
        "confidence": confidence,
        "why_it_won": {**WINNER_WHY, "evidence_refs": [dec_id], **why},
        "created": "2026-11-13",
    }
    if decision is not None:
        results = decision.get("results") or {}
        w["lift"] = results.get("lift")
        w["validation_level"] = results.get("validation_level")
        w["segment"] = decision["prereg"].get("segment") or {}
    w["id"] = f"win-20261113-question-subjects-{name}"
    path = root / "winners" / f"2026-11-13-question-subjects-{name}.md"
    write_frontmatter(path, w, "\n")
    gindex.write_index(root)
    return path


def test_winner_rules(repo: entries.ClientRepo, run_experiment: RunExperiment) -> None:
    win_id, d = run_experiment()
    _write_winner(repo.root, win_id, decision=d)
    assert validate_repo(repo.root) == []
    # A second winner for the same decision is refused.
    second = _write_winner(repo.root, win_id, decision=d, name="zz98")
    assert any("already has a winner" in i.message for i in validate_repo(repo.root))
    second.unlink()
    # Measured fields can't be edited.
    edited = {**d, "results": {**d["results"], "lift": {**d["results"]["lift"], "relative": 9.99}}}
    _write_winner(repo.root, win_id, decision=edited)
    assert any("winner lift must equal" in i.message for i in validate_repo(repo.root))
    _write_winner(repo.root, win_id, decision=d, pattern_keys=["subject_line.fake_reply_prefix"])
    assert any(i.rule == "winner" and "banned" in i.message for i in validate_repo(repo.root))
    _write_winner(repo.root, win_id, decision=d, confidence="high")
    assert any("must equal the decision" in i.message for i in validate_repo(repo.root))
    _write_winner(repo.root, win_id, evidence_refs=["dec-20261104-other-0000"])
    assert any("must include decision_ref" in i.message for i in validate_repo(repo.root))
    _write_winner(repo.root, "dec-20261104-ghost-0000")
    assert any("does not exist" in i.message for i in validate_repo(repo.root))
    _write_winner(repo.root, win_id, falsifier="")
    assert any(i.rule == "schema" for i in validate_repo(repo.root))


def test_winner_from_loss_or_failed_guardrails(repo: entries.ClientRepo, run_experiment: RunExperiment) -> None:
    loss_id, _ = run_experiment(a=(200, 2), b=(200, 3), days=2, b_extra={"spam_complaints": 2})
    _write_winner(repo.root, loss_id, confidence="insufficient")
    msgs = [i.message for i in validate_repo(repo.root)]
    assert any("outcome 'win'" in m for m in msgs)
    assert any("failed guardrails" in m for m in msgs)
    assert any("below 'medium'" in m for m in msgs)


def test_client_anti_pattern_rules(repo: entries.ClientRepo, run_experiment: RunExperiment) -> None:
    win_id, _ = run_experiment()
    breach_id, _ = run_experiment(
        a=(200, 2), b=(200, 3), days=2, b_extra={"spam_complaints": 2}, slug="aggr", start=ts(20)
    )
    base = {
        "schema_version": 1,
        "channel": "email",
        "failure_mode": "Spam complaints spiked.",
        "suspected_cause": "Aggressive copy.",
        "do_instead": "Soften the call to action.",
        "pattern_keys": ["cta.meeting_ask"],
        "created": "2026-11-30",
    }
    for i, (ref, extra) in enumerate(
        [
            (win_id, {"confidence": "medium", "failure_class": "performance"}),
            (breach_id, {"confidence": "high", "failure_class": "performance"}),
            ("dec-20261104-ghost-0000", {"confidence": "low"}),
        ]
    ):
        write_frontmatter(
            repo.root / "anti-patterns" / f"2026-11-30-x-000{i}.md",
            {**base, "id": f"anti-20261130-x-000{i}", "decision_ref": ref, **extra},
        )
    (repo.root / "anti-patterns" / "2026-11-30-y-0009.md").write_text(
        render_frontmatter({"schema_version": 1, "id": "anti-1"})
    )
    gindex.write_index(repo.root)
    msgs = " | ".join(str(i) for i in validate_repo(repo.root))
    assert "outcome 'loss'" in msgs
    assert "confidence must equal" in msgs
    assert "failure_class: deliverability" in msgs
    assert "does not exist" in msgs
    assert "schema[client-anti-pattern]" in msgs


def test_client_json_problems(client_repo: Path) -> None:
    c = client_fixture("northwind-pay")
    c["connectors"]["sending"]["secret_ref"] = "Xk9fQ2mZ7rTq4LpW8nVb3HsJ6dYc1Ga5"
    write_json(client_repo / "client.json", c)
    gindex.write_index(client_repo)
    msgs = [str(i) for i in validate_repo(client_repo)]
    assert any("[secret] connectors.sending.secret_ref" in m for m in msgs)
    assert any("[secret] line" in m for m in msgs)
    assert any("schema[client]" in m for m in msgs)
    (client_repo / "client.json").write_text("{")
    assert any(i.rule == "parse" for i in validate_repo(client_repo))


def test_pii_and_other_client_identifiers(client_repo: Path) -> None:
    (client_repo / "context" / "voice.md").write_text(
        "Write like Ledgerly does.\nCall jordan@bigbank.com or +1 415-555-2671.\nPlaceholder ok: {{first_name}}@example.com, 555-0123.\n"
    )
    gindex.write_index(client_repo)
    issues = validate_repo(client_repo, denylist=["Ledgerly", "Northwind Pay"])
    kinds = sorted(i.rule for i in issues)
    assert kinds == ["identity", "pii", "pii"]  # own name allowed, other client's name not
    assert all("bigbank" not in i.message for i in issues)  # findings are redacted


def test_stale_and_missing_index(client_repo: Path) -> None:
    (client_repo / "context" / "offer.md").write_text("# Offer\n")
    assert any(i.rule == "index" and "stale" in i.message for i in validate_repo(client_repo))
    (client_repo / "index.json").unlink()
    assert any(i.rule == "index" and "missing" in i.message for i in validate_repo(client_repo))


def _playbook(scope: str = "client", **over: Any) -> dict[str, Any]:
    pb: dict[str, Any] = {
        "schema_version": 1,
        "id": "pb-20261121-audit-trigger-3step-m4k8",
        "title": "3-step audit-trigger sequence for technical buyers",
        "scope": scope,
        "status": "active",
        "channel": "email",
        "connector": "sending",
        "connector_version": "1.0.0",
        "source": {"campaign_ref": "camp-7f3a91c2", "decision_refs": [], "client_refs": []},
        "applies_to": {"verticals": ["fintech"]},
        "pattern_keys": ["angle.trigger_event", "subject_line.question"],
        "sequence": [
            {
                "step": 1,
                "delay_days": 0,
                "variants": [
                    {
                        "id": "A",
                        "subject": "{{trigger_event}} at {{company}}?",
                        "body_template_ref": "bodies/step1-A.md",
                    }
                ],
                "stop_on": ["reply", "unsubscribe"],
            }
        ],
        "deliverability": {
            "daily_cap_per_inbox": 30,
            "warmup_required": True,
            "tracking": {"opens": False, "links": False},
        },
        "compliance": {
            "opt_out_mechanism": True,
            "physical_address": True,
            "suppression_honored": True,
            "tracking": {"opens": False, "links": False},
        },
        "created": "2026-11-21",
        "updated": "2026-11-21",
    }
    if scope == "shared":
        pb["source"] = {"decision_refs": [], "client_refs": ["c-0123abcd"]}
        pb["sequence"][0]["variants"][0].pop("body_template_ref")
        pb["sequence"][0]["variants"][0]["body_template"] = "Saw {{trigger_event}}. Worth a look?"
    pb.update(over)
    return pb


def _put_playbook(root: Path, pb: dict[str, Any], name: str | None = None) -> None:
    path = root / "playbooks" / pb.get("channel", "email") / (name or f"{pb['id']}.yaml")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(yaml.safe_dump(pb, sort_keys=False))
    gindex.write_index(root)


def test_client_playbook(client_repo: Path) -> None:
    _put_playbook(client_repo, _playbook())
    assert any("body_template_ref 'bodies/step1-A.md' does not exist" in i.message for i in validate_repo(client_repo))
    (client_repo / "bodies").mkdir()
    (client_repo / "bodies" / "step1-A.md").write_text("Hi {{first_name}},\n")
    gindex.write_index(client_repo)
    assert validate_repo(client_repo) == []
    _put_playbook(
        client_repo, _playbook(source={"decision_refs": ["dec-20261104-ghost-0000"], "client_refs": ["c-0123abcd"]})
    )
    msgs = [i.message for i in validate_repo(client_repo)]
    assert any("decision_refs" in m for m in msgs)
    assert any("must not carry source.client_refs" in m for m in msgs)


def test_playbook_file_rules(client_repo: Path) -> None:
    (client_repo / "bodies").mkdir()
    (client_repo / "bodies" / "step1-A.md").write_text("Hi\n")
    _put_playbook(client_repo, _playbook(scope="shared"), name="wrong-name.yaml")
    msgs = [i.message for i in validate_repo(client_repo)]
    assert any("scope: client" in m for m in msgs)
    assert any("file name must be" in m for m in msgs)
    pb = _playbook()
    path = client_repo / "playbooks" / "linkedin" / f"{pb['id']}.yaml"
    path.parent.mkdir(parents=True)
    path.write_text(yaml.safe_dump(pb))
    (client_repo / "playbooks" / "email" / "broken.yaml").write_text("a: [")
    (client_repo / "playbooks" / "email" / "list.yaml").write_text("- 1\n")
    (client_repo / "playbooks" / "email" / "bad-schema.yaml").write_text("schema_version: 1\n")
    gindex.write_index(client_repo)
    msgs = [str(i) for i in validate_repo(client_repo)]
    assert any("playbooks/email/" in m and "must live under" in m for m in msgs)
    assert any("invalid YAML" in m for m in msgs)
    assert any("must be a YAML mapping" in m for m in msgs)
    assert any("schema[playbook]" in m for m in msgs)


# --------------------------------------------------------------------------- #
# Shared brain
# --------------------------------------------------------------------------- #


def lesson(**over: Any) -> dict[str, Any]:
    data: dict[str, Any] = {
        "schema_version": 1,
        "id": "les-20261128-question-subjects-technical-buyers-x8r2",
        "title": "Question subjects lift replies from technical buyers with an audit trigger",
        "status": "active",
        "scope": "segment",
        "polarity": "positive",
        "channel": "email",
        "applies_to": {"verticals": ["fintech"], "personas": ["VP Engineering"]},
        "pattern_keys": ["subject_line.question", "angle.trigger_event"],
        "confidence": "medium",
        "validation_level": "leading",
        "evidence": [
            {"client_ref": "c-3f9a1b2e", "decision_id": "dec-20261104-question-subjects-k2p9", "relative_lift": 0.66,
             "ci95_relative": [0.05, 1.6], "delivered_per_arm": 1150, "confidence": "medium", "provenance": "api"},
            {"client_ref": "c-7d20aa11", "decision_id": "dec-20261101-question-subjects-r2d2", "relative_lift": 0.41,
             "ci95_relative": [0.02, 0.9], "delivered_per_arm": 900, "confidence": "medium", "provenance": "api"},
        ],
        "effect_range_relative": [0.41, 0.66],
        "mechanism": "When {{persona}} is mid-audit, a question about {{trigger_event}} reads as a peer check-in.",
        "how_to_apply": "Ask one specific question that names the trigger.",
        "boundary": "Weak for non-technical economic buyers.",
        "efficacy": {"applications": 0, "wins_when_applied": 0, "baseline_win_rate": None, "status": "unmeasured"},
        "first_promoted": "2026-11-28",
        "last_validated": "2026-11-28",
        "review_by": "2027-02-26",
        "supersedes": [],
        "contradicted_by": [],
        "released_in": None,
    }  # fmt: skip
    data.update(over)
    return data


def put_lesson(root: Path, data: dict[str, Any], folder: str = "lessons") -> None:
    write_frontmatter(
        root / folder / f"{data['id'][4:] if folder != 'anti-patterns' else data['id'][5:]}.md", data, "\n"
    )
    gindex.write_index(root)


def test_valid_shared_lesson(shared_brain: Path) -> None:
    put_lesson(shared_brain, lesson())
    assert validate_repo(shared_brain) == []


@pytest.mark.parametrize(
    ("over", "expected"),
    [
        ({"evidence": lesson()["evidence"][:1]}, "needs 2 clients, has 1"),
        ({"scope": "universal"}, "needs 3 clients, has 2"),
        ({"confidence": "high"}, "weakest evidence is 'medium'"),
        ({"effect_range_relative": [0.1, 0.9]}, "but the evidence spans"),
        ({"polarity": "negative"}, "opposite way to polarity"),
        ({"mechanism": "Question subjects work for VP Engineering at fintechs."}, "placeholders"),
        ({"pattern_keys": ["angle.false_urgency"]}, "banned"),
        ({"id": "pat-20261128-question-subjects-x8r2"}, "starting with 'les-'"),
        ({"title": ""}, "schema[lesson]"),
    ],
)
def test_shared_lesson_rules(shared_brain: Path, over: dict[str, Any], expected: str) -> None:
    put_lesson(shared_brain, lesson(**over))
    assert any(expected in str(i) for i in validate_repo(shared_brain))


def test_weak_evidence_blocks_active_lesson(shared_brain: Path) -> None:
    ev = lesson()["evidence"]
    ev[1] = {**ev[1], "confidence": "low"}
    put_lesson(shared_brain, lesson(evidence=ev))
    assert any("below medium confidence" in i.message for i in validate_repo(shared_brain))


def test_mixed_directions_and_missing_verticals_block_universal(shared_brain: Path) -> None:
    ev = lesson()["evidence"]
    third = {**ev[1], "client_ref": "c-0000abcd", "decision_id": "dec-20261103-question-subjects-c3d4"}
    mixed = [ev[0], {**ev[1], "relative_lift": -0.4, "outcome": "loss"}, third]
    for item in mixed:
        item.pop("vertical", None)
    put_lesson(shared_brain, lesson(scope="universal", evidence=mixed, effect_range_relative=[-0.4, 0.66]))
    msgs = [i.message for i in validate_repo(shared_brain)]
    assert any("both directions" in m for m in msgs)
    assert any("vertical on every evidence item" in m for m in msgs)


def test_shared_anti_pattern_polarity(shared_brain: Path) -> None:
    put_lesson(shared_brain, lesson(id="anti-20261128-pain-cost-x8r2"), folder="anti-patterns")
    assert any("polarity: negative" in i.message for i in validate_repo(shared_brain))


def test_client_alias_in_shared_lesson_fails_identity(shared_brain: Path) -> None:
    put_lesson(shared_brain, lesson(how_to_apply="Do what Northwind did: ask one specific question."))
    issues = validate_repo(shared_brain, denylist=["Northwind", "Ledgerly"])
    assert any(i.rule == "identity" and "Northwind" in i.message for i in issues)


def test_shared_playbook_compliance(shared_brain: Path) -> None:
    _put_playbook(shared_brain, _playbook("shared"))
    assert validate_repo(shared_brain) == []
    bad = _playbook("shared")
    del bad["compliance"]
    _put_playbook(shared_brain, bad)
    assert any(
        i.rule == "compliance" and "missing its compliance block" in i.message for i in validate_repo(shared_brain)
    )
    _put_playbook(shared_brain, _playbook("shared", title="Generic three-step sequence", sequence=[
        {"step": 1, "delay_days": 0, "variants": [{"id": "A", "subject": "Quick question", "body_template": "Hi there."}]}
    ]))  # fmt: skip
    assert any(i.rule == "anonymize" for i in validate_repo(shared_brain))


def test_shared_required_files_and_taxonomy(shared_brain: Path) -> None:
    (shared_brain / "taxonomy" / "banned.json").unlink()
    gindex.write_index(shared_brain)
    assert any("taxonomy/banned.json is required" in i.message for i in validate_repo(shared_brain))
    write_json(
        shared_brain / "taxonomy" / "banned.json",
        {"schema_version": 1, "banned": [{"key": "angle.trigger_event", "reason": "test overlap"}]},
    )
    issues = validate_repo(shared_brain)
    assert any("banned keys present in taxonomy" in i.message for i in issues)
    write_json(shared_brain / "config" / "gtm.json", {"schema_version": 1, "thresholds": {"low": {"p_beat": 2}}})
    assert any("schema[config]" in i.message for i in validate_repo(shared_brain))


def test_shared_frameworks_and_duplicates(shared_brain: Path) -> None:
    (shared_brain / "frameworks" / "bad.md").write_text(
        render_frontmatter({"schema_version": 1, "id": "fw-measurement-standard"})
    )
    gindex.write_index(shared_brain)
    msgs = [i.message for i in validate_repo(shared_brain)]
    assert any("schema[framework]" in m for m in msgs)
    assert any("duplicate id" in m for m in msgs)


# --------------------------------------------------------------------------- #
# Review workspace and CLI
# --------------------------------------------------------------------------- #


def _review_workspace(tmp_path: Path) -> Path:
    ws = tmp_path / "review"
    shared = build_shared(ws / "shared")
    for cid in ("northwind-pay", "ledgerly"):
        build_client(ws / "clients" / cid, cid, None)
    registry = {
        "schema_version": 1,
        "clients": [
            {"id": c, "display_name": client_fixture(c)["display_name"], "aliases": client_fixture(c)["aliases"],
             "domains": client_fixture(c)["domains"], "repo": f"acme-org/gtm-client-{c}", "owners": ["@x"], "status": "active"}
            for c in ("northwind-pay", "ledgerly")
        ],
    }  # fmt: skip
    write_json(ws / "registry" / "clients.json", registry)
    assert shared.is_dir()
    return ws


def test_review_workspace(tmp_path: Path) -> None:
    ws = _review_workspace(tmp_path)
    assert validate_repo(ws) == []
    put_lesson(ws / "shared", lesson(how_to_apply="Mirror the Ledgerly Labs cadence exactly."))
    issues = validate_repo(ws)
    assert [i.path for i in issues if i.rule == "identity"] == [
        "shared/lessons/20261128-question-subjects-technical-buyers-x8r2.md"
    ]


def test_platform_root_is_not_a_repo(tmp_path: Path) -> None:
    assert rules(validate_repo(tmp_path)) == {"kind"}


def test_cli(
    client_repo: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    assert main([str(client_repo)]) == 0
    (client_repo / "context" / "voice.md").write_text("Like Ledgerly.\n")
    gindex.write_index(client_repo)
    assert main([str(client_repo)]) == 0
    deny = tmp_path / "deny.txt"
    deny.write_text("Ledgerly, Carewell\n")
    assert main([str(client_repo), "--denylist-file", str(deny)]) == 1
    assert "client identifier 'Ledgerly'" in capsys.readouterr().out
    monkeypatch.setenv("CLIENT_DENYLIST", "Ledgerly")
    assert main([str(client_repo), "--json"]) == 1
    assert json.loads(capsys.readouterr().out)[0]["rule"] == "identity"
    assert main([str(client_repo), "--no-env"]) == 0
    ws = _review_workspace(tmp_path)
    assert main([str(client_repo), "--no-env", "--registry", str(ws / "registry" / "clients.json")]) == 1
