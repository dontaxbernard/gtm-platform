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

from gtm import anonymize, provenance
from gtm import index as gindex
from gtm.schema import validate as schema_validate
from gtm.util import NOW_HELP, SCHEMA_VERSION, dump_json, fmt_ts, override_clock, utcnow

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
REF_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,63}\Z")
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


def normalize_arm(raw: Mapping[str, Any]) -> dict[str, Any]:
    arm: dict[str, Any] = {"arm_ref": _ref(raw.get("arm_ref"), "arm_ref")}
    for field in NUMERIC_FIELDS:
        if field in raw and raw[field] is not None:
            arm[field] = _count(raw[field], field)
    if "contacted" in arm and "delivered" in arm and arm["delivered"] > arm["contacted"]:
        raise SnapshotError(f"arm {arm['arm_ref']}: delivered exceeds contacted")
    for num in ("positive_replies", "replies", "spam_complaints", "unsubscribes", "meetings"):
        if num in arm and "delivered" in arm and arm[num] > arm["delivered"]:
            raise SnapshotError(f"arm {arm['arm_ref']}: {num} exceeds delivered")
    if "positive_replies" in arm and "replies" in arm and arm["positive_replies"] > arm["replies"]:
        raise SnapshotError(f"arm {arm['arm_ref']}: positive_replies exceeds replies")
    if "connection_requests_accepted" in arm and arm["connection_requests_accepted"] > arm.get(
        "connection_requests_sent", arm["connection_requests_accepted"]
    ):
        raise SnapshotError(f"arm {arm['arm_ref']}: accepted exceeds sent")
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
    if not re.match(r"^@[A-Za-z0-9][A-Za-z0-9-]*\Z", pulled_by):
        raise SnapshotError("pulled_by must be a GitHub handle like @operator")
    arms_raw = raw.get("arms")
    if not isinstance(arms_raw, list) or not arms_raw:
        raise SnapshotError("input must contain a non-empty 'arms' list")
    arms = [normalize_arm(a) for a in arms_raw if isinstance(a, Mapping)]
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
    path.write_text(dump_json(dict(snapshot)), encoding="utf-8")
    return path


def main(argv: Sequence[str] | None = None) -> int:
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
    ap.add_argument("--channel", default="email")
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
        path = store(root, snap)
        if not args.no_index and gindex.repo_kind(root) == "client":
            gindex.write_index(root)
    except (SnapshotError, ValueError, OSError) as exc:
        print(f"snapshot: error: {exc}", file=sys.stderr)
        return 1
    print(json.dumps({"id": snap["id"], "path": path.relative_to(root).as_posix(), "sha256": snap["sha256"]}))
    return 0
