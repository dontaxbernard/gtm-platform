"""Snapshot hashing and arm-map resolution (spec §3.2, §3.8.2)."""

from __future__ import annotations

from pathlib import Path

import pytest
from conftest import T0, add_snapshot, arm_counts

from gtm.experiments import provenance


def test_seal_and_verify() -> None:
    snap = provenance.seal({"id": "snap-x", "arms": [{"arm_ref": "a", "delivered": 1}], "sha256": "old"})
    assert provenance.verify_snapshot(snap) == []
    assert provenance.verify_snapshot({**snap, "id": "snap-y"})[0].startswith("snapshot sha256 mismatch")
    assert provenance.verify_snapshot({"id": "x"}) == ["snapshot has no sha256"]


def test_load_snapshots_skips_junk(client_repo: Path) -> None:
    snap = add_snapshot(client_repo, {"a": arm_counts(10, 1)}, T0)
    (client_repo / "snapshots" / "junk.json").write_text("{")
    (client_repo / "snapshots" / "list.json").write_text("[1]")
    loaded = provenance.load_snapshots(client_repo)
    assert list(loaded) == [snap["id"]]
    assert provenance.load_snapshots(client_repo / "nowhere") == {}


def test_resolve_arm_map_errors(client_repo: Path) -> None:
    snap = add_snapshot(client_repo, {"a": arm_counts(10, 1), "b": arm_counts(10, 2)}, T0)
    snaps = provenance.load_snapshots(client_repo)
    arms = {"prereg": {"arms": [{"id": "A"}, {"id": "B"}]}}
    good = {"A": {"snapshot": snap["id"], "arm_ref": "a"}, "B": {"snapshot": snap["id"], "arm_ref": "b"}}
    counts, prov = provenance.resolve_arm_map({**arms, "arm_map": good}, snaps)
    assert prov == "api" and counts["B"]["positive_replies"] == 2
    with pytest.raises(provenance.ProvenanceError, match="unknown arm"):
        provenance.resolve_arm_map({**arms, "arm_map": {**good, "C": good["A"]}}, snaps)
    with pytest.raises(provenance.ProvenanceError, match="no arm_ref"):
        provenance.resolve_arm_map({**arms, "arm_map": {**good, "B": {"snapshot": snap["id"], "arm_ref": "z"}}}, snaps)
    tampered = {snap["id"]: (snaps[snap["id"]][0], {**snap, "channel": "phone"})}
    with pytest.raises(provenance.ProvenanceError, match="sha256"):
        provenance.resolve_arm_map({**arms, "arm_map": good}, tampered)


def test_verify_results_without_results() -> None:
    assert provenance.verify_results({"status": "running", "type": "ab_test"}, {}) == []
    assert provenance.verify_results({"status": "concluded", "type": "strategy"}, {}) == []
    assert provenance._diff({"a": 1}, {"a": 2}) == ["results.a"]
