"""Provenance: every number comes from a hashed snapshot (spec §0.1.3, §3.2, §3.8.2)."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime
from pathlib import Path
from typing import Any

from gtm import stats
from gtm.util import parse_ts, read_json, sha256_obj

MANUAL_SOURCES = {"manual"}


class ProvenanceError(ValueError):
    pass


def snapshot_hash(snapshot: Mapping[str, Any]) -> str:
    """sha256 of canonical JSON of the snapshot without its `sha256` field."""
    return sha256_obj({k: v for k, v in snapshot.items() if k != "sha256"})


def seal(snapshot: Mapping[str, Any]) -> dict[str, Any]:
    out = {k: v for k, v in snapshot.items() if k != "sha256"}
    out["sha256"] = snapshot_hash(out)
    return out


def verify_snapshot(snapshot: Mapping[str, Any]) -> list[str]:
    stored = snapshot.get("sha256")
    if not stored:
        return ["snapshot has no sha256"]
    if stored != snapshot_hash(snapshot):
        return ["snapshot sha256 mismatch: snapshot was edited after it was stored"]
    return []


def load_snapshots(root: Path) -> dict[str, tuple[Path, dict[str, Any]]]:
    """Map snapshot id -> (path, snapshot) for `<root>/snapshots/*.json`."""
    out: dict[str, tuple[Path, dict[str, Any]]] = {}
    snap_dir = root / "snapshots"
    if not snap_dir.is_dir():
        return out
    for path in sorted(snap_dir.glob("*.json")):
        try:
            snap = read_json(path)
        except ValueError:
            continue
        if isinstance(snap, dict) and isinstance(snap.get("id"), str):
            out[snap["id"]] = (path, snap)
    return out


def arm_counts(snapshot: Mapping[str, Any], arm_ref: str) -> dict[str, Any]:
    for arm in snapshot.get("arms") or []:
        if arm.get("arm_ref") == arm_ref:
            return {k: v for k, v in arm.items() if k != "arm_ref"}
    raise ProvenanceError(f"snapshot {snapshot.get('id')} has no arm_ref '{arm_ref}'")


def resolve_arm_map(
    decision: Mapping[str, Any], snapshots: Mapping[str, tuple[Path, Mapping[str, Any]]]
) -> tuple[dict[str, dict[str, Any]], str]:
    """Resolve each arm to snapshot counts. Returns (counts by arm, provenance)."""
    arm_map = decision.get("arm_map") or {}
    prereg_arms = [str(a["id"]) for a in (decision.get("prereg") or {}).get("arms") or []]
    missing = [a for a in prereg_arms if a not in arm_map]
    if missing:
        raise ProvenanceError(f"arm_map has no entry for arm(s): {', '.join(missing)}")
    extra = [a for a in arm_map if a not in prereg_arms]
    if extra:
        raise ProvenanceError(f"arm_map has unknown arm(s): {', '.join(map(str, extra))}")
    counts: dict[str, dict[str, Any]] = {}
    manual = False
    for arm_id in prereg_arms:
        ref = arm_map[arm_id] or {}
        snap_id = str(ref.get("snapshot"))
        if snap_id not in snapshots:
            raise ProvenanceError(f"arm {arm_id}: snapshot '{snap_id}' not found")
        _, snap = snapshots[snap_id]
        problems = verify_snapshot(snap)
        if problems:
            raise ProvenanceError(f"arm {arm_id}: snapshot '{snap_id}': {problems[0]}")
        if decision.get("channel") and snap.get("channel") != decision.get("channel"):
            raise ProvenanceError(
                f"arm {arm_id}: snapshot '{snap_id}' is for channel {snap.get('channel')!r}, "
                f"but the decision is {decision.get('channel')!r}"
            )
        counts[arm_id] = arm_counts(snap, str(ref.get("arm_ref")))
        if snap.get("source") in MANUAL_SOURCES:
            manual = True
    return counts, ("manual" if manual else "api")


def earliest_pull(
    decision: Mapping[str, Any], snapshots: Mapping[str, tuple[Path, Mapping[str, Any]]]
) -> datetime | None:
    """The oldest `pulled_at` among the snapshots the arms point to (None if none resolve)."""
    times = []
    for ref in (decision.get("arm_map") or {}).values():
        entry = snapshots.get(str((ref or {}).get("snapshot")))
        if entry and entry[1].get("pulled_at"):
            times.append(parse_ts(str(entry[1]["pulled_at"])))
    return min(times) if times else None


def compute_results(
    decision: Mapping[str, Any],
    snapshots: Mapping[str, tuple[Path, Mapping[str, Any]]],
    config: Mapping[str, Any] | None = None,
) -> tuple[dict[str, Any], dict[str, dict[str, Any]], str]:
    """Recompute `results` exactly as `new_entry.py conclude` would."""
    counts, provenance = resolve_arm_map(decision, snapshots)
    prereg = decision.get("prereg") or {}
    results = stats.analyze(
        counts,
        prereg.get("arms") or [],
        str(prereg.get("primary_metric")),
        config,
        provenance=provenance,
        verified_by=decision.get("verified_by"),
    )
    return results, counts, provenance


def verify_results(
    decision: Mapping[str, Any],
    snapshots: Mapping[str, tuple[Path, Mapping[str, Any]]],
    config: Mapping[str, Any] | None = None,
) -> list[str]:
    """`results` must equal what stats.py produces from the referenced snapshots."""
    if decision.get("results") in (None, {}):
        if decision.get("status") == "concluded" and decision.get("type") in {"ab_test", "multivariate"}:
            return ["concluded experiment has no results"]
        return []
    try:
        expected, _, provenance = compute_results(decision, snapshots, config)
    except (ProvenanceError, stats.StatsError) as exc:
        return [f"provenance: {exc}"]
    errors: list[str] = []
    if decision.get("provenance") != provenance:
        errors.append(f"provenance field is {decision.get('provenance')!r} but snapshots imply {provenance!r}")
    if decision.get("results") != expected:
        diffs = _diff(decision.get("results"), expected)
        errors.append("results do not match a recomputation from snapshots (hand-edited?): " + ", ".join(diffs[:5]))
    if provenance == "manual" and decision.get("verified_by") and decision.get("verified_by") == decision.get("owner"):
        errors.append("verified_by must be a different person than the owner")
    return errors


def _diff(a: Any, b: Any, path: str = "results") -> list[str]:
    if isinstance(a, Mapping) and isinstance(b, Mapping):
        out: list[str] = []
        for key in sorted(set(a) | set(b), key=str):
            out.extend(_diff(a.get(key), b.get(key), f"{path}.{key}"))
        return out
    return [] if a == b else [path]
