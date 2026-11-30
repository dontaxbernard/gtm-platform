"""index.json generation and freshness (spec §6.1, §3.8.6)."""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml
from conftest import RunExperiment

from gtm.brain import index as gindex
from gtm.core.util import read_json, render_frontmatter


def test_repo_kind(tmp_path: Path, client_repo: Path, shared_brain: Path) -> None:
    assert gindex.repo_kind(client_repo) == "client"
    assert gindex.repo_kind(shared_brain) == "shared"
    (tmp_path / "ws" / "clients").mkdir(parents=True)
    (tmp_path / "ws" / "shared").mkdir()
    assert gindex.repo_kind(tmp_path / "ws") == "review"
    assert gindex.repo_kind(tmp_path) == "platform"
    with pytest.raises(ValueError, match="not a client repo"):
        gindex.build_index(tmp_path)


def test_build_is_deterministic_and_detects_changes(client_repo: Path, run_experiment: RunExperiment) -> None:
    run_experiment()
    gindex.write_index(client_repo)
    first = (client_repo / "index.json").read_text()
    gindex.write_index(client_repo)
    assert (client_repo / "index.json").read_text() == first
    assert gindex.is_fresh(client_repo)
    (client_repo / "context" / "icp.md").write_text("changed\n")
    assert not gindex.is_fresh(client_repo)


def test_client_index_contents(client_repo: Path, run_experiment: RunExperiment) -> None:
    run_experiment(conclude=False)
    (client_repo / "decisions" / "broken.md").write_text("no frontmatter")
    (client_repo / "snapshots" / "junk.json").write_text("{")
    pb = {"id": "pb-20261121-x-0000", "title": "Sequence", "scope": "client", "channel": "email"}
    (client_repo / "playbooks" / "email").mkdir()
    (client_repo / "playbooks" / "email" / "pb-20261121-x-0000.yaml").write_text(yaml.safe_dump(pb))
    (client_repo / "playbooks" / "email" / "bad.yaml").write_text("a: [")
    (client_repo / "bodies").mkdir()
    (client_repo / "bodies" / "step1-A.md").write_text("Hi\n")
    idx = gindex.build_index(client_repo)
    assert idx["client"]["id"] == "northwind-pay"
    assert idx["client"]["display_name"] == "Northwind Pay"
    dec = idx["entries"]["decisions"][0]
    assert dec["status"] == "running"
    assert dec["arm_progress"] == {"A": 1170, "B": 1150}
    assert dec["min_delivered_per_arm"] == 500
    assert len(idx["entries"]["snapshots"]) == 1
    assert idx["entries"]["context"] == ["context/icp.md"]
    assert idx["entries"]["playbooks"] == [
        {"id": "pb-20261121-x-0000", "path": "playbooks/email/pb-20261121-x-0000.yaml", "title": "Sequence",
         "scope": "client", "status": None, "channel": "email", "applies_to": {}, "pattern_keys": []}
    ]  # fmt: skip


def test_arm_progress_tolerates_missing_snapshot(client_repo: Path, run_experiment: RunExperiment) -> None:
    run_experiment(conclude=False)
    for p in (client_repo / "snapshots").glob("*.json"):
        p.unlink()
    assert gindex.build_index(client_repo)["entries"]["decisions"][0]["arm_progress"] == {}


def test_shared_index_contents(shared_brain: Path) -> None:
    lesson = {
        "id": "les-20261128-q-x8r2", "title": "Q", "status": "active", "scope": "segment", "polarity": "positive",
        "channel": "email", "applies_to": {"verticals": ["fintech"]}, "pattern_keys": ["subject_line.question"],
        "confidence": "medium", "validation_level": "leading", "efficacy": {"status": "helping"}, "review_by": "2027-02-26",
    }  # fmt: skip
    (shared_brain / "lessons" / "q.md").write_text(render_frontmatter(lesson, "\n"))
    (shared_brain / "lessons" / "broken.md").write_text("nope")
    (shared_brain / "anti-patterns" / "a.md").write_text(render_frontmatter({**lesson, "id": "anti-1"}))
    (shared_brain / "review-log" / "2026-11-28.md").write_text("# Review\n")
    (shared_brain / "playbooks" / "email").mkdir()
    (shared_brain / "playbooks" / "email" / "pb.yaml").write_text(yaml.safe_dump({"id": "pb-1", "scope": "shared"}))
    gindex.write_index(shared_brain)
    idx = read_json(shared_brain / "index.json")
    assert idx["version"] == "1.0.0"
    les = idx["entries"]["lessons"]
    assert [entry["id"] for entry in les] == ["les-20261128-q-x8r2"]
    assert les[0]["efficacy_status"] == "helping"
    assert idx["entries"]["anti_patterns"][0]["id"] == "anti-1"
    assert idx["entries"]["frameworks"][0]["id"] == "fw-measurement-standard"
    assert idx["entries"]["review_logs"] == ["review-log/2026-11-28.md"]
    assert idx["entries"]["playbooks"][0]["id"] == "pb-1"
    (shared_brain / "VERSION").unlink()
    assert gindex.build_index(shared_brain)["version"] is None


def test_cli(client_repo: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert gindex.main(["--root", str(client_repo), "--check"]) == 0
    (client_repo / "context" / "offer.md").write_text("# Offer\n")
    assert gindex.main(["--root", str(client_repo), "--check"]) == 1
    assert "stale" in capsys.readouterr().err
    assert gindex.main(["--root", str(client_repo)]) == 0
    assert capsys.readouterr().out.strip() == "index.json"
    assert gindex.main(["--root", str(client_repo), "--check"]) == 0
    assert gindex.main(["--root", str(tmp_path)]) == 2
    assert not gindex.is_fresh(tmp_path)
