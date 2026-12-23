"""Provenance: every number comes from a hashed snapshot (spec §0.1.3, §3.2, §3.8.2)."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from gtm.core.util import parse_ts, read_json, sha256_obj
from gtm.experiments import prereg, stats

MANUAL_SOURCES = {"manual"}
# A re-check reads every guardrail's events from its later pull: complaints and unsubscribes arrive days after a send,
# and bounces would otherwise be read at a pull the operator timed.
LATE_COUNTS = ("bounces", "spam_complaints", "unsubscribes")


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


def _campaign(snap: Mapping[str, Any]) -> tuple[Any, ...]:
    # No source: hand-typed numbers for a campaign are the same series as its tool pulls, so they can't be mixed in.
    return (snap.get("channel"), snap.get("campaign_ref"))


def pull_problems(
    decision: Mapping[str, Any],
    snapshots: Mapping[str, tuple[Path, Mapping[str, Any]]],
    now: datetime | None = None,
) -> list[str]:
    """Why the pulls the arms point to can't stand for the test: a pull from before launch, arms reading different
    pulls of one campaign (different days side by side), or, when `now` is given, a newer pull of that campaign
    already stored (calling the test on an older, luckier pull)."""
    # shortcut: with one campaign per arm, the arms can still read different days; upgrade by requiring pulls of
    # every campaign within a day of each other if a test is ever run that way.
    locked = (decision.get("prereg") or {}).get("locked_at")
    problems: list[str] = []
    used: dict[tuple[Any, ...], set[str]] = {}
    for arm_id, ref in sorted((decision.get("arm_map") or {}).items()):
        snap_id = str((ref or {}).get("snapshot"))
        if snap_id not in snapshots:
            continue  # resolve_arm_map names a missing snapshot
        snap = snapshots[snap_id][1]
        if locked and parse_ts(str(snap["pulled_at"])) < parse_ts(str(locked)):
            problems.append(f"arm {arm_id}: {snap_id} was pulled before the test launched ({locked})")
        used.setdefault(_campaign(snap), set()).add(snap_id)
    for key, ids in used.items():
        if len(ids) > 1:
            problems.append(
                f"the arms read {len(ids)} different pulls of campaign {key[1]} ({', '.join(sorted(ids))}); attach one"
                " pull to every arm so the arms are compared on the same day"
            )
        elif now is not None:
            mine = snapshots[next(iter(ids))][1]
            newer = sorted(
                str(s["id"])
                for _, s in snapshots.values()
                if _campaign(s) == key and parse_ts(str(mine["pulled_at"])) < parse_ts(str(s["pulled_at"])) <= now
            )
            if newer:
                problems.append(
                    f"a newer pull of campaign {key[1]} is stored ({newer[-1]}); attach it to every arm before"
                    " concluding, so the result uses the latest numbers. If that pull is wrong, the operator can retire"
                    " it: scripts/snapshot.py retire <snapshot> --reason \"...\""
                )
    return problems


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


recorded_engine = prereg.recorded_engine


def compute_results(
    decision: Mapping[str, Any],
    snapshots: Mapping[str, tuple[Path, Mapping[str, Any]]],
    config: Mapping[str, Any] | None = None,
    engine: str = stats.ENGINE,
) -> tuple[dict[str, Any], dict[str, dict[str, Any]], str]:
    """Recompute `results` exactly as `new_entry.py conclude` would, with `engine` (the current one by default)."""
    counts, provenance = resolve_arm_map(decision, snapshots)
    first = first_results(decision, snapshots, config, engine) if decision.get("recheck") else None
    target = prereg.recheck_target(first) if first else None
    sample = _at_target(counts[str(target["arm"])], int(target["at_delivered"]), _unit(decision)) if target else {}
    late = str((decision.get("recheck") or {}).get("late_snapshot") or "")
    if late:
        if late not in snapshots:
            raise ProvenanceError(f"the re-check's later pull '{late}' not found")
        for arm_id, ref in (decision.get("arm_map") or {}).items():
            later = arm_counts(snapshots[late][1], str(ref["arm_ref"]))
            counts[arm_id] = with_late_counts(counts[arm_id], later)
    plan = decision.get("prereg") or {}
    results = stats.analyze(
        counts,
        plan.get("arms") or [],
        str(plan.get("primary_metric")),
        config,
        provenance=provenance,
        verified_by=decision.get("verified_by"),
        guardrail_counts={str(target["arm"]): {**counts[str(target["arm"])], **sample}} if target else None,
        engine=engine,
    )
    if target:
        results.setdefault("warnings", []).append(
            f"arm {target['arm']}'s bounces, complaints and unsubscribes up to the later pull are counted against the"
            f" {target['at_delivered']} {_unit(decision)} set at conclusion, so sends past it can't lower its rates"
        )
    if decision.get("recheck"):
        cap = _first_confidence(decision, snapshots, config, engine)
        if stats.cap_confidence(results["confidence"], cap) != results["confidence"]:
            results["confidence"] = cap
            results.setdefault("warnings", []).append(
                f"confidence is capped at {cap}, what the numbers at conclusion supported, so a re-check of the"
                " guardrail can't raise the lift's confidence"
            )
    return results, counts, provenance


def with_late_counts(counts: Mapping[str, Any], later: Mapping[str, Any]) -> dict[str, Any]:
    """`counts` with the late counts taken from a later pull. A count the first pull measured and the later one
    lacks is refused: dropping it would clear a guardrail on watch, and filling in 0 would invent a number."""
    lost = [k for k in LATE_COUNTS if k in counts and k not in later]
    if lost:
        raise ProvenanceError(
            f"the re-check's later pull has no {', '.join(lost)} count, which the first pull had, so the re-check can't"
            " judge it; pull the campaign again with the same adapter"
        )
    return {**counts, **{k: later[k] for k in LATE_COUNTS if k in later}}


def _unit(decision: Mapping[str, Any]) -> str:
    """What a test's sample is counted in: delivered emails, accepted LinkedIn requests or phone connects."""
    return stats.metric_for(str((decision.get("prereg") or {}).get("primary_metric"))).denominator


def _at_target(reached: Mapping[str, Any], need: int, unit: str) -> dict[str, int]:
    """The winning arm's guardrail denominators fixed at the sample set at conclusion: `unit` is `need`, and
    contacted is scaled by the same share. Every event up to the later pull counts against them, so a pull taken
    anywhere past the target, or an earlier one left out, can only raise the rates."""
    # shortcut: the same campaign_ref is trusted to mean the same audience; it is the operator's written promise until
    # the sending tool reports which leads each send went to.
    got = int(reached.get(unit) or 0)
    contacted = int(reached.get("contacted") or 0) or got + int(reached.get("bounces") or 0)
    return {unit: need, "contacted": contacted * need // got}


def first_results(
    decision: Mapping[str, Any],
    snapshots: Mapping[str, tuple[Path, Mapping[str, Any]]],
    config: Mapping[str, Any] | None = None,
    engine: str = stats.ENGINE,
) -> dict[str, Any]:
    """The results a re-checked decision had at conclusion, recomputed from `recheck.first_arm_map`."""
    first = {k: v for k, v in decision.items() if k != "recheck"}
    first["arm_map"] = (decision.get("recheck") or {}).get("first_arm_map")
    return compute_results(first, snapshots, config, engine)[0]


def _first_confidence(
    decision: Mapping[str, Any],
    snapshots: Mapping[str, tuple[Path, Mapping[str, Any]]],
    config: Mapping[str, Any] | None,
    engine: str,
) -> str:
    """The confidence the numbers at conclusion supported with the watch set aside: the most a re-check may give."""
    first = {k: v for k, v in decision.items() if k != "recheck"}
    first["arm_map"] = decision["recheck"]["first_arm_map"]
    counts, provenance = resolve_arm_map(first, snapshots)
    plan = decision.get("prereg") or {}
    rules = stats.guardrails_for(str(plan.get("primary_metric")), engine)
    args = (plan.get("arms") or [], str(plan.get("primary_metric")), config)
    by = first.get("verified_by")
    won = stats.analyze(counts, *args, provenance=provenance, verified_by=by, engine=engine)["lift"]["arm"]
    counts[won] = {**counts[won], **{num: 0 for _, num, _, _ in rules}}
    return str(stats.analyze(counts, *args, provenance=provenance, verified_by=by, engine=engine)["confidence"])


def recheck_arm_map(
    decision: Mapping[str, Any],
    first_arm_map: Mapping[str, Any],
    snapshots: Mapping[str, tuple[Path, Mapping[str, Any]]],
    target: Mapping[str, Any],
) -> tuple[dict[str, Any], str]:
    """The numbers a re-check must use, picked by rule: (the arm map at the first pull of the same campaign, after
    conclusion, where the winning arm reached `target`; the first pull at least `prereg.RECHECK_SETTLE_DAYS` later,
    for the bounces, complaints and unsubscribes, which arrive later). `compute_results` counts those against the
    target, so pulling later can't dilute a rate, and a first pull too far past it spends the re-check. A pull of this
    campaign that fails its seal is refused, not skipped. Raises ProvenanceError."""
    ids = {str((ref or {}).get("snapshot")) for ref in first_arm_map.values()}
    if len(ids) != 1 or next(iter(ids)) not in snapshots:
        # shortcut: arms read from different snapshots can't be re-checked; upgrade if a test ever splits them.
        raise ProvenanceError("a re-check needs every arm's numbers at conclusion in one snapshot that still exists")
    first = snapshots[next(iter(ids))][1]
    after = max(parse_ts(str(first["pulled_at"])), parse_ts(str(decision.get("concluded_at") or first["pulled_at"])))
    later = sorted(
        (
            snap
            for _, snap in snapshots.values()
            if snap.get("campaign_ref") == first.get("campaign_ref")
            and snap.get("channel") == first.get("channel")
            and parse_ts(str(snap["pulled_at"])) > after
        ),
        key=lambda snap: parse_ts(str(snap["pulled_at"])),
    )
    broken = [str(snap["id"]) for snap in later if verify_snapshot(snap)]
    if broken:
        raise ProvenanceError(
            f"{', '.join(broken)}, pulled from this campaign after conclusion, fails its seal check (edited after it"
            " was stored), so the re-check can't tell which numbers are real. Restore it from git"
        )
    arm, need, unit = str(target["arm"]), int(target["at_delivered"]), _unit(decision)
    arm_ref = str(first_arm_map[arm]["arm_ref"])
    reached = next((snap for snap in later if int(arm_counts(snap, arm_ref).get(unit) or 0) >= need), None)
    if reached is None:
        got = int(arm_counts(later[-1] if later else first, arm_ref).get(unit) or 0)
        raise ProvenanceError(f"arm {arm} has {got} {unit}; the re-check waits for {need}, set at conclusion")
    got = int(arm_counts(reached, arm_ref).get(unit) or 0)
    if got > need * (1 + prereg.RECHECK_OVERSHOOT):
        raise ProvenanceError(
            f"the first pull past the target, {reached['id']}, has arm {arm} at {got} {unit}, more than"
            f" {prereg.RECHECK_OVERSHOOT:.0%} past {need}, so the re-check can't be taken at its set sample. It is"
            " spent: the win stays at low"
        )
    settle = parse_ts(str(reached["pulled_at"])) + timedelta(days=prereg.RECHECK_SETTLE_DAYS)
    late = next((snap for snap in later if parse_ts(str(snap["pulled_at"])) >= settle), None)
    if late is None:
        raise ProvenanceError(
            f"arm {arm} reached {need} {unit} in the numbers pulled {reached['pulled_at']}; complaints arrive"
            f" late, so the re-check also needs a pull from {settle.strftime('%Y-%m-%dT%H:%MZ')} on"
        )
    for arm_id, ref in sorted(first_arm_map.items()):
        steps = ((first, reached, None), (reached, late, LATE_COUNTS))
        for older, newer, keys in steps:
            old, new = arm_counts(older, str(ref["arm_ref"])), arm_counts(newer, str(ref["arm_ref"]))
            lower = [k for k, v in old.items() if (keys is None or k in keys) and int(new.get(k) or 0) < int(v or 0)]
            if lower:
                raise ProvenanceError(
                    f"arm {arm_id}: {', '.join(lower)} went down in {newer['id']}, so those numbers don't continue"
                    " the test"
                )
    arm_map = {
        arm_id: {"snapshot": str(reached["id"]), "arm_ref": str(ref["arm_ref"])}
        for arm_id, ref in first_arm_map.items()
    }
    return arm_map, str(late["id"])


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
        expected, _, provenance = compute_results(decision, snapshots, config, recorded_engine(decision))
    except (ProvenanceError, stats.StatsError) as exc:
        return [f"provenance: {exc}"]
    errors: list[str] = []
    if decision.get("provenance") != provenance:
        errors.append(f"provenance field is {decision.get('provenance')!r} but snapshots imply {provenance!r}")
    if decision.get("results") != expected:
        diffs = _diff(decision.get("results"), expected)
        errors.append(
            "results do not match a recomputation from snapshots (hand-edited, or concluded under an older rule:"
            " `new_entry.py rejudge` lists those): " + ", ".join(diffs[:5])
        )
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
