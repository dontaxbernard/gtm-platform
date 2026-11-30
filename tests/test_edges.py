"""Edge cases that the feature tests don't reach, grouped by module."""

from __future__ import annotations

import json
import shutil
from pathlib import Path
from typing import Any

import pytest
from conftest import T0, RunExperiment, client_fixture, ts
from test_anonymize import _client_playbook

from gtm.brain import index as gindex
from gtm.core import util
from gtm.core.util import read_frontmatter, write_frontmatter
from gtm.experiments import entries, prereg, promotion, provenance
from gtm.safety import anonymize, compliance
from gtm.safety.validation import validate_repo, winner_rule_errors
from gtm.sending import snapshots
from gtm.setup import registry

# --------------------------------------------------------------------------- #
# anonymize, compliance, provenance, util, promotion, registry, snapshots
# --------------------------------------------------------------------------- #


def test_denylist_skips_missing_display_name() -> None:
    assert "acme-co" in anonymize.denylist_from_clients([{"id": "acme-co"}])


def test_anonymize_playbook_without_title_or_deliverability() -> None:
    pb = _client_playbook()
    del pb["title"], pb["deliverability"]
    terms = anonymize.denylist_from_clients([client_fixture("northwind-pay")])
    out = anonymize.anonymize_playbook(
        pb, client_id="northwind-pay", denylist=terms, salt="s", bodies={"bodies/step1-A.md": "Hi."}
    )
    assert "title" not in out and "deliverability" not in out
    assert out["compliance"]["tracking"] == {"opens": False, "links": False}


def test_load_banned_ignores_other_shapes(tmp_path: Path) -> None:
    (tmp_path / "taxonomy").mkdir()
    (tmp_path / "taxonomy" / "banned.json").write_text(json.dumps({"banned": "not a list or map"}))
    assert compliance.load_banned(tmp_path) == {}


def test_earliest_pull_skips_unresolved_snapshots() -> None:
    snaps: dict[str, Any] = {"snap-a": (Path("a"), {"pulled_at": None})}
    d = {"arm_map": {"A": {"snapshot": "snap-a"}, "B": {"snapshot": "missing"}}}
    assert provenance.earliest_pull(d, snaps) is None


def test_normalize_segment_drops_blank_values() -> None:
    assert util.normalize_segment({"vertical": ["  ", ""]}) == {}


def test_summary_problems_without_evidence() -> None:
    assert promotion.summary_problems({"evidence": []}) == []


def test_registry_load_missing_and_malformed(tmp_path: Path) -> None:
    assert registry.load(tmp_path) == {"schema_version": 1, "clients": []}
    path = registry.path_for(tmp_path)
    path.parent.mkdir(parents=True)
    path.write_text("[]")
    with pytest.raises(registry.RegistryError, match="not a JSON object"):
        registry.load(tmp_path)


def test_snapshot_normalize_rejects_a_bad_channel() -> None:
    raw = {"arms": [{"arm_ref": "a", "delivered": 1}], "campaign_ref": "camp-1"}
    with pytest.raises(snapshots.SnapshotError):
        snapshots.normalize(raw, source="sending", pulled_by="@op", connector_version="1.0.0", channel="Bad Channel")


# --------------------------------------------------------------------------- #
# index
# --------------------------------------------------------------------------- #


def test_client_index_skips_bad_arm_refs_and_non_markdown(repo: Any, run_experiment: RunExperiment) -> None:
    dec_id, _ = run_experiment()
    path, d, body = repo.decision(dec_id)
    d["arm_map"]["A"]["arm_ref"] = "no-such-arm"
    write_frontmatter(path, d, body)
    (repo.root / "decisions" / "notes.json").write_text("{}")
    entry = gindex.build_client_index(repo.root)["entries"]["decisions"][0]
    assert entry["arm_progress"] == {"B": 1150}


def test_shared_index_skips_an_unreadable_playbook(shared_brain: Path) -> None:
    (shared_brain / "playbooks").mkdir(exist_ok=True)
    (shared_brain / "playbooks" / "broken.yaml").write_text("- just a list\n")
    paths = [p["path"] for p in gindex.build_shared_index(shared_brain)["entries"]["playbooks"]]
    assert "playbooks/broken.yaml" not in paths


# --------------------------------------------------------------------------- #
# entries
# --------------------------------------------------------------------------- #


def test_decisions_skip_unreadable_and_id_less_files(repo: Any) -> None:
    (repo.root / "decisions" / "broken.md").write_text("---\n: [\n---\n")
    (repo.root / "decisions" / "no-id.md").write_text("---\ntitle: x\n---\n")
    assert repo.decisions() == {}


def test_check_slug_rejects_an_empty_slug(repo: Any) -> None:
    with pytest.raises(entries.EntryError, match="invalid slug"):
        repo.check_slug("!!!")


def test_plan_refuses_to_overwrite(repo: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(entries, "rand4", lambda: "same")
    kw: dict[str, Any] = {"slug": "s", "hypothesis": "Move to mid-market.", "arms": [], "type_": "strategy", "now": T0}
    entries.plan(repo, daily_sends=10, **kw)
    with pytest.raises(entries.EntryError, match="already exists"):
        entries.plan(repo, daily_sends=10, **kw)


def test_conclude_refuses_a_tampered_design(repo: Any, run_experiment: RunExperiment) -> None:
    dec_id, _ = run_experiment(conclude=False)
    path, d, body = repo.decision(dec_id)
    d["prereg"]["min_days"] = 1
    write_frontmatter(path, d, body)
    with pytest.raises(entries.EntryError, match="prereg_hash mismatch"):
        entries.conclude(repo, dec_id, ts(8))


def test_verify_manual_before_conclusion(repo: Any, run_experiment: RunExperiment) -> None:
    dec_id, _ = run_experiment(source="manual", conclude=False)
    d = entries.verify_manual(repo, dec_id, "@second-person")
    assert d["verified_by"] == "@second-person" and not d.get("results")


def test_promote_winner_ignores_other_decisions_winners(repo: Any, run_experiment: RunExperiment) -> None:
    first, _ = run_experiment()
    entries.promote_winner(repo, first, mechanism="m" * 90, falsifier="f" * 20, boundary="b" * 20, now=ts(9))
    second, _ = run_experiment(slug="second-test", start=ts(10))
    path = entries.promote_winner(repo, second, mechanism="m" * 90, falsifier="f" * 20, boundary="b" * 20, now=ts(19))
    assert read_frontmatter(path)[0]["decision_ref"] == second


def test_log_anti_pattern_validates_the_entry(repo: Any, run_experiment: RunExperiment) -> None:
    dec_id, _ = run_experiment((1170, 30), (1150, 5))
    with pytest.raises(entries.EntryError, match="failure_mode"):
        entries.log_anti_pattern(repo, dec_id, failure_mode="short", suspected_cause="c" * 20, do_instead="d" * 20)


def test_cli_reseal(repo: Any, run_experiment: RunExperiment, capsys: pytest.CaptureFixture[str]) -> None:
    dec_id, _ = run_experiment(conclude=False)
    path, d, body = repo.decision(dec_id)
    d["prereg"]["prereg_hash"] = prereg.legacy_prereg_hash(d)
    write_frontmatter(path, d, body)
    assert entries.main(["--root", str(repo.root), "reseal", dec_id]) == 0
    assert json.loads(capsys.readouterr().out)["prereg_hash"].startswith("v2:")


# --------------------------------------------------------------------------- #
# validation
# --------------------------------------------------------------------------- #


def _messages(root: Path, **kw: Any) -> list[str]:
    return [str(i) for i in validate_repo(root, **kw)]


def test_client_validation_survives_bad_files(repo: Any, run_experiment: RunExperiment) -> None:
    root = repo.root
    dec_id, _ = run_experiment()
    (root / "decisions" / "latin1.md").write_bytes(b"---\nid: caf\xe9\n---\n")
    (root / "decisions" / "no-id.md").write_text("---\ntitle: no id\n---\n")
    (root / "snapshots" / "list.json").write_text("[]")
    (root / "winners" / "broken.md").write_text("---\n: [\n---\n")
    pb = _client_playbook()
    pb["source"]["decision_refs"] = [dec_id]
    (root / "playbooks" / "pb.yaml").write_text(util.dump_yaml(pb))
    msgs = _messages(root, denylist=["othercorp"], display_root=Path("/elsewhere"))
    assert any("snapshot must be a JSON object" in m for m in msgs)
    assert not any(f"'{dec_id}' does not exist" in m for m in msgs)
    assert all(m.startswith("/") for m in msgs)  # paths outside display_root stay absolute


def test_client_validation_without_a_playbooks_folder(client_repo: Path) -> None:
    (client_repo / "playbooks").rmdir()
    gindex.write_index(client_repo)
    assert validate_repo(client_repo) == []


def test_winner_rules_need_every_why_field() -> None:
    errors = winner_rule_errors({"why_it_won": {}}, {}, {}, None)
    assert "why_it_won.mechanism is required" in errors


def test_shared_validation_survives_bad_files(shared_brain: Path) -> None:
    (shared_brain / "config" / "gtm.json").write_text("{not json")
    (shared_brain / "taxonomy" / "patterns.json").unlink()
    for rel in ("lessons/broken.md", "frameworks/broken.md"):
        (shared_brain / rel).write_text("---\n: [\n---\n")
    (shared_brain / "playbooks" / "broken.yaml").write_text("- a list\n")
    msgs = _messages(shared_brain)
    assert any("taxonomy/patterns.json is required" in m for m in msgs)
    assert any("config or taxonomy is not valid JSON" in m for m in msgs)
    assert any("playbook must be a YAML mapping" in m for m in msgs)


def test_review_validation_without_registry_or_shared(tmp_path: Path, shared_brain: Path) -> None:
    review = tmp_path / "review"
    (review / "clients").mkdir(parents=True)
    (review / "clients" / "stray.txt").write_text("x")
    shutil.copytree(shared_brain, review / "shared")
    assert validate_repo(review) == []
    (review / "registry").mkdir()
    (review / "registry" / "clients.json").write_text(json.dumps({"schema_version": 1, "clients": []}))
    shutil.rmtree(review / "shared")
    assert validate_repo(review) == []
