#!/usr/bin/env python3
"""Search the shared brain's index.json by pattern key, segment and channel.

Standard library only, read-only. Prints matching lessons, patterns and anti-patterns ranked the
same way the SessionStart loader ranks them (confidence, then efficacy, then validation level),
each marked in-segment or out-of-segment so out-of-segment results are treated as hypotheses.

Usage:
  query.py [--shared DIR] [--pattern-key KEY ...] [--family FAMILY] [--channel CH]
           [--vertical V] [--persona P] [--company-size S] [--geo G] [--offer-type O]
           [--client-json PATH] [--include-inactive] [--json]

With --client-json (default: ./client.json when present) the segment comes from the client.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from collections.abc import Mapping
from typing import Any

CONF = {"high": 3, "medium": 2, "low": 1, "insufficient": 0}
EFF = {"helping": 3, "unmeasured": 2, "neutral": 1, "hurting": 0}
LEVEL = {"revenue": 3, "pipeline": 2, "meetings": 1, "leading": 0}
SEGMENT_FIELDS = (
    ("verticals", "vertical"),
    ("personas", "persona"),
    ("company_sizes", "company_size"),
    ("geos", "geo"),
)


def as_set(value: Any) -> set[str]:
    if value is None:
        return set()
    if isinstance(value, (list, tuple)):
        return {str(v).lower() for v in value}
    return {str(value).lower()}


def in_segment(entry: Mapping[str, Any], segment: Mapping[str, set[str]], offer: set[str]) -> bool:
    if entry.get("scope") == "universal":
        return True
    applies = entry.get("applies_to") or {}
    for key, _ in SEGMENT_FIELDS:
        want, have = as_set(applies.get(key)), segment.get(key, set())
        if want and have and not want & have:
            return False
    want_offer = as_set(applies.get("offer_types"))
    return not (want_offer and offer and not want_offer & offer)


def rank(entry: Mapping[str, Any]) -> tuple[int, int, int, str]:
    return (
        -CONF.get(str(entry.get("confidence")), -1),
        -EFF.get(str(entry.get("efficacy_status") or "unmeasured"), 2),
        -LEVEL.get(str(entry.get("validation_level")), -1),
        str(entry.get("id")),
    )


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--shared", default="shared", help="shared-brain directory (default: ./shared)")
    ap.add_argument("--pattern-key", action="append", default=[], help="taxonomy key, e.g. angle.trigger_event")
    ap.add_argument("--family", help="taxonomy family, e.g. subject_line")
    ap.add_argument("--channel")
    ap.add_argument("--vertical", action="append", default=[])
    ap.add_argument("--persona", action="append", default=[])
    ap.add_argument("--company-size", action="append", default=[])
    ap.add_argument("--geo", action="append", default=[])
    ap.add_argument("--offer-type", action="append", default=[])
    ap.add_argument("--client-json", default=None)
    ap.add_argument("--include-inactive", action="store_true", help="also list candidate/deprecated entries")
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args(argv)

    root = args.shared if os.path.isdir(args.shared) else "."
    try:
        with open(os.path.join(root, "index.json"), encoding="utf-8") as fh:
            index = json.load(fh)
    except (OSError, ValueError) as exc:
        print(f"query.py: cannot read {root}/index.json ({exc}); run build_index.py", file=sys.stderr)
        return 2

    segment: dict[str, set[str]] = {k: as_set(getattr(args, a)) for k, a in SEGMENT_FIELDS}
    offer = as_set(args.offer_type)
    channel = args.channel
    client_path = args.client_json or ("client.json" if os.path.isfile("client.json") else None)
    if client_path:
        with open(client_path, encoding="utf-8") as fh:
            client = json.load(fh)
        seg = client.get("segment") or {}
        for key, _ in SEGMENT_FIELDS:
            segment[key] = segment[key] or as_set(seg.get(key))
        offer = offer or as_set(client.get("offer_type"))
        if not channel and len(client.get("channels") or []) == 1:
            channel = client["channels"][0]

    entries = index.get("entries", {})
    rows: list[dict[str, Any]] = []
    for kind in ("lessons", "patterns", "anti_patterns"):
        for entry in entries.get(kind, []):
            if not args.include_inactive and entry.get("status") not in {"active", "seed"}:
                continue
            keys = set(entry.get("pattern_keys") or [])
            if args.pattern_key and not keys & set(args.pattern_key):
                continue
            if args.family and not any(k.split(".", 1)[0] == args.family for k in keys):
                continue
            if channel and entry.get("channel") and entry.get("channel") != channel:
                continue
            rows.append({**entry, "kind": kind[:-1], "in_segment": in_segment(entry, segment, offer)})
    rows.sort(key=lambda e: (not e["in_segment"], e.get("efficacy_status") == "hurting", *rank(e)))

    if args.json:
        json.dump(rows, sys.stdout, indent=2)
        print()
        return 0
    if not rows:
        print("No matching shared entries. Treat the idea as a new hypothesis and pre-register it.")
        return 0
    for e in rows:
        tag = "in-segment" if e["in_segment"] else "OUT-OF-SEGMENT (hypothesis only)"
        print(
            f"{e['id']} [{e['kind']}, {e.get('status')}, {e.get('scope')}, {e.get('polarity', 'n/a')}, "
            f"conf {e.get('confidence')}, efficacy {e.get('efficacy_status') or 'unmeasured'}, "
            f"level {e.get('validation_level')}] {tag}\n  {e.get('title')}"
            f"\n  keys: {', '.join(e.get('pattern_keys') or [])}"
            f"\n  file: {os.path.join(root, e.get('path', ''))}"
        )
    return 0


if __name__ == "__main__":
    sys.exit(main())
