"""Normalize and store metric snapshots (spec §3.2).

Snapshots are the only source of experiment numbers. Only whitelisted numeric
fields and refs survive normalization: no reply bodies, lead names, emails, or
free text from the source system.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sys
from collections.abc import Mapping, Sequence
from datetime import datetime
from pathlib import Path
from typing import Any

from gtm.brain import index as gindex
from gtm.core.config import config_path, load_config
from gtm.core.schema import validate as schema_validate
from gtm.core.util import (
    NOW_HELP,
    SCHEMA_VERSION,
    WorkspaceBusy,
    dump_json,
    fmt_ts,
    override_clock,
    read_frontmatter,
    read_json,
    utcnow,
    workspace_lock,
    write_text,
)
from gtm.experiments import provenance
from gtm.experiments.stats import CHANNEL_GUARDRAILS, GUARDRAILS, channel_guardrails, guardrail_over_limit
from gtm.safety import anonymize

# Channel-agnostic aggregate counters (spec §0.1.7).
NUMERIC_FIELDS = (
    "contacted",
    "delivered",
    "positive_replies",
    "replies",
    "meetings",
    "bounces",
    "spam_complaints",
    "unsubscribes",
    "opportunities",
    "closed_won",
    "connection_requests_sent",
    "connection_requests_accepted",
    "calls",
    "connects",
)
# No real campaign sends ten million messages from one arm; a count above this is a tool glitch or a typo, and
# storing it would make every later real pull look like it went backwards (stress trial 2, problem 7).
# shortcut: one fixed cap. A count under it that is still far beyond the plan's daily sends is not caught yet.
MAX_COUNT = 10_000_000
REF_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,63}\Z")
HANDLE_RE = re.compile(r"^@[A-Za-z0-9][A-Za-z0-9-]*\Z")
SOURCE_RE = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*\Z")
CONNECTOR_VERSION_RE = re.compile(r"^\d+\.\d+\.\d+\Z")


class SnapshotError(ValueError):
    pass


def _ref(value: Any, what: str) -> str:
    text = str(value or "")
    if not REF_RE.match(text):
        raise SnapshotError(f"{what} '{text[:40]}' must be a short opaque ref ([A-Za-z0-9_.:-], max 64)")
    if anonymize.find_pii(text) or anonymize.looks_like_secret(text):
        raise SnapshotError(f"{what} looks like PII or a secret")
    return text


def _count(value: Any, field: str) -> int:
    if isinstance(value, bool):
        raise SnapshotError(f"{field} must be an integer")
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    if isinstance(value, str) and value.strip().isascii() and value.strip().isdigit():
        value = int(value.strip())
    if not isinstance(value, int) or value < 0:
        raise SnapshotError(f"{field} must be a non-negative integer, got {value!r}")
    return value


# By channel: the first can't be more than the second.
IMPOSSIBLE = {
    "linkedin": (("positive_replies", "connection_requests_accepted"),),
    "phone": (("connects", "calls"), ("meetings", "connects")),
}


def normalize_arm(raw: Mapping[str, Any], channel: str = "email") -> dict[str, Any]:
    arm: dict[str, Any] = {"arm_ref": _ref(raw.get("arm_ref"), "arm_ref")}
    for field in NUMERIC_FIELDS:
        if field in raw and raw[field] is not None:
            arm[field] = _count(raw[field], field)
            if arm[field] > MAX_COUNT:
                raise SnapshotError(
                    f"arm {arm['arm_ref']}: {field} is {arm[field]:,}, more than {MAX_COUNT:,} for one arm, so it can't"
                    " be a real count (a glitch in the tool's report, or a typo). Nothing was stored"
                )
    if "contacted" in arm and "delivered" in arm and arm["delivered"] > arm["contacted"]:
        raise SnapshotError(f"arm {arm['arm_ref']}: delivered exceeds contacted")
    if "contacted" in arm and "bounces" in arm and arm["bounces"] + arm.get("delivered", 0) > arm["contacted"]:
        # A send either bounces or is delivered, so together they can't exceed what was sent (audit 2026-12-17).
        what = "bounces plus delivered exceed" if "delivered" in arm else "bounces exceed"
        raise SnapshotError(f"arm {arm['arm_ref']}: {what} contacted")
    for num in ("positive_replies", "replies", "spam_complaints", "unsubscribes", "meetings"):
        if num in arm and "delivered" in arm and arm[num] > arm["delivered"]:
            raise SnapshotError(f"arm {arm['arm_ref']}: {num} exceeds delivered")
    if "positive_replies" in arm and "replies" in arm and arm["positive_replies"] > arm["replies"]:
        raise SnapshotError(f"arm {arm['arm_ref']}: positive_replies exceeds replies")
    if "connection_requests_accepted" in arm and arm["connection_requests_accepted"] > arm.get(
        "connection_requests_sent", arm["connection_requests_accepted"]
    ):
        raise SnapshotError(f"arm {arm['arm_ref']}: accepted exceeds sent")
    # The conclusion refuses these too, but by then the wrong numbers are stored.
    for num, den in IMPOSSIBLE.get(channel, ()):
        if num in arm and den in arm and arm[num] > arm[den]:
            raise SnapshotError(f"arm {arm['arm_ref']}: {num} exceeds {den}")
    return arm


def snapshot_id(pulled_at: datetime, source: str, campaign_ref: str) -> str:
    # The readable stub alone collides for refs sharing a prefix (campaign_2026_q4_east/_west), so a short
    # hash of the full ref keeps two campaigns pulled in the same minute apart. The ref is stored in the
    # snapshot itself, and snapshot ids never reach the shared brain (anonymize drops performance_refs).
    # The schema's last segment allows no separator, so stub and hash are joined directly.
    stub = re.sub(r"[^a-z0-9]", "", campaign_ref.lower())[:7] or "x"
    tag = hashlib.sha256(campaign_ref.encode("utf-8")).hexdigest()[:6]
    return f"snap-{pulled_at.strftime('%Y%m%dT%H%MZ')}-{source}-{stub}{tag}"


def snapshot_filename(snap_id: str) -> str:
    # snap-20261121T2104Z-sending-camp7f3 -> 2026-11-21T2104Z-sending-camp7f3.json
    body = snap_id.removeprefix("snap-")
    return f"{body[0:4]}-{body[4:6]}-{body[6:8]}{body[8:]}.json"


def normalize(
    raw: Mapping[str, Any],
    *,
    source: str,
    pulled_by: str,
    connector_version: str,
    channel: str = "email",
    campaign_ref: str | None = None,
    pulled_at: datetime | None = None,
    captures: Sequence[str] = (),
    adapter_sha256: str | None = None,
) -> dict[str, Any]:
    """Build a sealed snapshot from connector output.

    `raw` must hold `arms` (list of mappings) and may hold `campaign_ref`.
    Everything not whitelisted is dropped. `captures` and `adapter_sha256` record where a
    connector import's numbers came from (D24); they are sealed with the rest.
    """
    if not SOURCE_RE.match(source):
        raise SnapshotError(f"source '{source}' must be a lowercase slug")
    if not CONNECTOR_VERSION_RE.match(connector_version):
        raise SnapshotError("connector_version must be semver, e.g. 1.0.0")
    if not HANDLE_RE.match(pulled_by):
        raise SnapshotError("pulled_by must be a GitHub handle like @operator")
    arms_raw = raw.get("arms")
    if not isinstance(arms_raw, list) or not arms_raw:
        raise SnapshotError("input must contain a non-empty 'arms' list")
    arms = [normalize_arm(a, channel) for a in arms_raw if isinstance(a, Mapping)]
    if len(arms) != len(arms_raw):
        raise SnapshotError("every arm must be an object")
    refs = [a["arm_ref"] for a in arms]
    if len(set(refs)) != len(refs):
        raise SnapshotError("arm_ref values must be unique")
    cref = _ref(campaign_ref or raw.get("campaign_ref"), "campaign_ref")
    at = (pulled_at or utcnow()).replace(second=0, microsecond=0)
    snap = {
        "schema_version": SCHEMA_VERSION,
        "id": snapshot_id(at, source, cref),
        "source": source,
        "pulled_at": fmt_ts(at),
        "pulled_by": pulled_by,
        "connector_version": connector_version,
        "campaign_ref": cref,
        "channel": channel,
        "arms": arms,
    }
    # A guardrail count of this channel that an arm doesn't carry was not measured (the sending tool doesn't report
    # it): the snapshot lists it, so it is never read as zero complaints.
    guardrail_counts = [num for _, num, _, _ in channel_guardrails(channel)]
    not_measured = [f for f in guardrail_counts if any(f not in a for a in arms)]
    if not_measured:
        snap["not_measured"] = not_measured
    if captures:
        snap["captures"] = list(captures)
    if adapter_sha256:
        snap["adapter_sha256"] = adapter_sha256
    sealed = provenance.seal(snap)
    errors = schema_validate("snapshot", sealed)
    if errors:
        raise SnapshotError("; ".join(errors))
    return sealed


def store(root: Path, snapshot: Mapping[str, Any]) -> Path:
    """Write a snapshot to `<root>/snapshots/`. Never overwrites."""
    problems = provenance.verify_snapshot(snapshot)
    if problems:
        raise SnapshotError(problems[0])
    path = root / "snapshots" / snapshot_filename(str(snapshot["id"]))
    if path.exists():
        raise SnapshotError(f"{path.name} already exists; snapshots are immutable")
    path.parent.mkdir(parents=True, exist_ok=True)
    write_text(path, dump_json(dict(snapshot)))
    return path


# --------------------------------------------------------------------------- #
# Retiring a bad snapshot
# --------------------------------------------------------------------------- #

RETIRED_DIR = "retired"
REASON_LEN = (10, 300)


def _refs(decision: Mapping[str, Any]) -> set[str]:
    """The snapshot ids a decision's numbers come from: its arm map, and a re-check's first arm map and late pull."""
    raw = decision.get("recheck")
    recheck: Mapping[str, Any] = raw if isinstance(raw, Mapping) else {}
    maps = [decision.get("arm_map"), recheck.get("first_arm_map")]
    refs = {
        str(ref.get("snapshot"))
        for arm_map in maps
        if isinstance(arm_map, Mapping)
        for ref in arm_map.values()
        if isinstance(ref, Mapping)
    }
    return refs | {str(recheck["late_snapshot"])} if recheck.get("late_snapshot") else refs


def _users(root: Path, snap_id: str) -> tuple[list[str], list[str]]:
    """(decisions whose numbers are fixed and come from `snap_id`, running decisions that use it). A decision that
    can't be read counts as fixed, since it may use it."""
    fixed: list[str] = []
    running: list[str] = []
    folder = root / "decisions"
    for path in sorted(folder.glob("*.md")) if folder.is_dir() else []:
        try:
            data = read_frontmatter(path)[0]
        except (ValueError, OSError):
            fixed.append(f"decisions/{path.name} (can't be read, so it may)")
            continue
        if snap_id in _refs(data):
            (running if data.get("status") == "running" else fixed).append(str(data.get("id") or path.stem))
    return fixed, running


def retire(root: Path, ref: str, *, reason: str, by: str, now: datetime | None = None) -> tuple[Path, list[str]]:
    """See `_retire`; run under the workspace lock, so a test can't be attached to the snapshot meanwhile."""
    try:
        with workspace_lock(root):
            return _retire(root, ref, reason=reason, by=by, now=now)
    except WorkspaceBusy as exc:
        raise SnapshotError(str(exc)) from None


def _retire(root: Path, ref: str, *, reason: str, by: str, now: datetime | None = None) -> tuple[Path, list[str]]:
    """Move a bad snapshot out of use, with who, when and why: (where it went, notes for the operator). It goes to
    ``snapshots/retired/`` whole, so the record stays, but nothing reads its numbers any more: not tests, not the
    next pull's went-backwards check. A concluded or locked decision whose numbers come from it blocks the retire,
    since that would change its result; a running one is named, to be attached to a good snapshot again."""
    # shortcut: what this doesn't do:
    # - a snapshot a concluded decision used can't be retired at all (that needs a reopen or supersede flow);
    # - no un-retire command: move the file back by hand with git (the guard asks first);
    # - the change isn't committed for you, and exports, migrations and `gtm validate` skip snapshots/retired/;
    # - lessons already built from the bad numbers aren't flagged;
    # - only decisions are searched for users: winners and anti-patterns name decisions, not snapshots.
    snaps = provenance.load_snapshots(root)
    name = Path(ref).name  # an id, a file name, or snapshots/<file name>
    found = [(p, s) for sid, (p, s) in snaps.items() if name in (sid, p.name, p.stem)]
    if not found:
        raise SnapshotError(f"no snapshot '{ref}' in snapshots/ (give its id or file name). Nothing was changed")
    path, snap = found[0]
    text = " ".join(reason.split())
    if not REASON_LEN[0] <= len(text) <= REASON_LEN[1]:
        raise SnapshotError(
            f"say why in {REASON_LEN[0]} to {REASON_LEN[1]} characters, e.g. 'the tool reported 10^18 sends'"
        )
    try:
        anonymize.assert_clean(text, (), "the reason")
    except anonymize.AnonymizeError as exc:
        raise SnapshotError(f"{exc}; describe the problem without names, addresses or keys") from exc
    if not HANDLE_RE.match(by):
        raise SnapshotError("--by must be a GitHub handle like @operator")
    fixed, running = _users(root, str(snap["id"]))
    if fixed:
        raise SnapshotError(
            f"{', '.join(fixed)} took {'its' if len(fixed) == 1 else 'their'} numbers from {snap['id']}, so retiring"
            " it would change a result that is already fixed. Nothing was changed"
        )
    notes = [
        f"{dec} is running with numbers from {snap['id']}: attach it to a good snapshot again before it concludes"
        for dec in running
    ]
    dest = root / "snapshots" / RETIRED_DIR / path.name
    if dest.exists():
        try:
            done = read_json(dest).get("snapshot") == snap
        except (ValueError, AttributeError):
            done = False
        if not done:
            raise SnapshotError(f"snapshots/{RETIRED_DIR}/{path.name} already exists. Nothing was changed")
        path.unlink()  # a retire that stopped after writing its record: finish it, keeping the first record
        return dest, notes
    record = {
        "schema_version": SCHEMA_VERSION,
        "retired_at": fmt_ts(now or utcnow()),
        "retired_by": by,
        "reason": text,
        "snapshot": dict(snap),
    }
    dest.parent.mkdir(exist_ok=True)
    write_text(dest, dump_json(record))  # the record first: a stop between the two leaves both, and a rerun ends it
    path.unlink()
    return dest, notes


def retire_main(argv: Sequence[str]) -> int:
    ap = argparse.ArgumentParser(
        prog="snapshot.py retire",
        description="Take a bad snapshot (for example a glitch in the tool's report) out of use, with a reason. "
        "It moves to snapshots/retired/ with who, when and why, and nothing reads its numbers again.",
    )
    ap.add_argument("snapshot", help="the snapshot's id or file name")
    ap.add_argument("--reason", required=True, help="why it is wrong, without names, addresses or keys")
    ap.add_argument("--root", type=Path, default=Path.cwd(), help="client repo root")
    ap.add_argument("--by", default=None, help="GitHub handle (default: $GTM_OPERATOR)")
    ap.add_argument("--now", help=NOW_HELP)
    ap.add_argument("--no-index", action="store_true", help="skip rebuilding index.json")
    args = ap.parse_args(argv)
    by = args.by or os.environ.get("GTM_OPERATOR") or ""
    by = by if not by or by.startswith("@") else "@" + by
    root = args.root.resolve()
    try:
        dest, notes = retire(root, args.snapshot, reason=args.reason, by=by, now=override_clock(args.now))
        if not args.no_index and gindex.repo_kind(root) == "client":
            gindex.write_index(root)
    except (SnapshotError, OSError) as exc:
        print(f"snapshot: error: {exc}", file=sys.stderr)
        return 1
    print(json.dumps({"retired": args.snapshot, "path": dest.relative_to(root).as_posix(), "warnings": notes}))
    return 0


def stop_limits(root: Path) -> dict[str, float]:
    """The limit of every stop, from the config. One that can't be read stops the import, naming the file."""
    try:
        found = load_config(root)["thresholds"]
        limits = {key: found[key] for _, _, _, key in GUARDRAILS}
        if any(isinstance(v, bool) or not 0.0 <= v <= 1.0 for v in limits.values()):
            raise ValueError("each stop's limit must be a share from 0 to 1")
    except (ValueError, TypeError, AttributeError) as exc:
        raise SnapshotError(
            f"{config_path(root)} can't be used ({exc}), so the safety stops have no limits. Fix it or restore it from"
            " git, then import again. Nothing was stored"
        ) from exc
    return limits


def over_limit(snap: Mapping[str, Any], limits: Mapping[str, float]) -> list[str]:
    """A warning for each version whose stop rate is over its limit, however few the numbers. A small campaign never
    reaches the sample that lets the stop end a test, so this is where a person hears about it."""
    rules = channel_guardrails(snap["channel"])
    return [
        f"arm {arm['arm_ref']}: {name.replace('_', ' ')} is over its limit ({arm[num]} {num} so far, limit"
        f" {limits[key]:.1%}). Look at it now: the engine ends a test for this only on enough numbers"
        for arm in snap["arms"]
        for name, num, _, key in rules
        if name in guardrail_over_limit(arm, limits, rules)
    ]


def main(argv: Sequence[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv[:1] == ["retire"]:
        return retire_main(argv[1:])
    ap = argparse.ArgumentParser(
        prog="snapshot.py",
        description="Store hand-entered numbers as a sealed snapshot. Numbers from the sending tool go through "
        "sending_import.py metrics --pull <id>, never through this script.",
    )
    ap.add_argument("--root", type=Path, default=Path.cwd(), help="client repo root")
    ap.add_argument(
        "--source",
        required=True,
        choices=["manual"],
        help="always 'manual': typed numbers are capped at low confidence until a second person verifies them",
    )
    src = ap.add_mutually_exclusive_group(required=True)
    src.add_argument("--stdin", action="store_true", help="read connector JSON from stdin")
    src.add_argument("--file", type=Path, help="read connector JSON from a file")
    ap.add_argument("--campaign-ref")
    ap.add_argument("--channel", default="email", choices=sorted(CHANNEL_GUARDRAILS))
    ap.add_argument("--pulled-by", default=None, help="GitHub handle (default: $GTM_OPERATOR)")
    ap.add_argument("--connector-version", default="1.0.0")
    ap.add_argument("--now", help=NOW_HELP)
    ap.add_argument("--no-index", action="store_true", help="skip rebuilding index.json")
    args = ap.parse_args(argv)

    pulled_by = args.pulled_by or os.environ.get("GTM_OPERATOR") or ""
    if pulled_by and not pulled_by.startswith("@"):
        pulled_by = "@" + pulled_by
    try:
        text = sys.stdin.read() if args.stdin else args.file.read_text(encoding="utf-8")
        raw = json.loads(text)
        if not isinstance(raw, dict):
            raise SnapshotError("input must be a JSON object")
        snap = normalize(
            raw,
            source=args.source,
            pulled_by=pulled_by,
            connector_version=args.connector_version,
            channel=args.channel,
            campaign_ref=args.campaign_ref,
            pulled_at=override_clock(args.now),
        )
        root = args.root.resolve()
        warnings = over_limit(snap, stop_limits(root))
        path = store(root, snap)
        if not args.no_index and gindex.repo_kind(root) == "client":
            gindex.write_index(root)
    except (SnapshotError, ValueError, OSError) as exc:
        print(f"snapshot: error: {exc}", file=sys.stderr)
        return 1
    out = {"id": snap["id"], "path": path.relative_to(root).as_posix(), "sha256": snap["sha256"], "warnings": warnings}
    print(json.dumps(out))
    return 0
