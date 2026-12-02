"""Command line for the job-hunt helpers.

    python -m jobhunt.hunt init      # create the private workspace and profile templates
    python -m jobhunt.hunt go        # allow hunting (creates the GO file); `pause` removes it
    python -m jobhunt.hunt fetch     # pull every board, keep matching roles, append new ones
    python -m jobhunt.hunt status    # counts per track, stage and the GO state

Nothing here sends anything. `fetch` only reads public job boards, and refuses to run until GO.
"""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from datetime import date
from pathlib import Path
from typing import Any

import yaml

from jobhunt.hunt import ats, filters, store

CONFIG = store.PKG / "config"


def load_yaml(path: Path) -> Any:
    return yaml.safe_load(path.read_text(encoding="utf-8"))


def companies(root: Path) -> list[dict[str, Any]]:
    """Seed boards from config plus every company the Funding Scout added that has a known board."""
    seeds = load_yaml(CONFIG / "boards.yaml")["companies"]
    found = [c for c in store.read_jsonl(root / "data" / "companies.jsonl") if c.get("ats") and c.get("slug")]
    by_key = {(c["ats"], c["slug"]): c for c in seeds}
    for c in found:
        by_key[(c["ats"], c["slug"])] = {**by_key.get((c["ats"], c["slug"]), {}), **c}
    return list(by_key.values())


def cmd_fetch(root: Path, today: date, get: ats.Fetch = ats.http_get_json) -> int:
    if not store.go_flag(root).exists():
        print("Not started: the hunt is paused until you run `python -m jobhunt.hunt go`.", file=sys.stderr)
        return 2
    targets = load_yaml(CONFIG / "targets.yaml")
    kept: list[dict[str, Any]] = []
    errors: list[str] = []
    for c in companies(root):
        try:
            roles = ats.fetch_board(c["ats"], c["slug"], c["name"], get)
        except Exception as e:  # one dead board must not stop the run
            errors.append(f"{c['name']} ({c['ats']}/{c['slug']}): {e}")
            continue
        kept += filters.keep(roles, c, targets, today)
    new = store.append_new(root / "data" / "roles.jsonl", kept, "first_seen", today.isoformat())
    raw = root / "data" / "raw" / f"{today.isoformat()}.json"
    raw.write_text(json.dumps({"matched": len(kept), "new": [r["id"] for r in new], "errors": errors}, indent=2))
    print(f"{len(kept)} matching roles, {len(new)} new, {len(errors)} boards failed")
    for err in errors:
        print(f"  board failed: {err}", file=sys.stderr)
    return 0


def cmd_status(root: Path) -> int:
    roles = store.read_jsonl(root / "data" / "roles.jsonl")
    stages = Counter(p.get("stage", "?") for p in store.read_jsonl(root / "data" / "pipeline.jsonl"))
    print(f"workspace: {root}")
    print(f"GO: {'yes' if store.go_flag(root).exists() else 'no (paused)'}")
    print(f"roles: {len(roles)} " + json.dumps(dict(Counter(r.get('track') for r in roles))))
    print(f"pipeline: {json.dumps(dict(stages))}")
    return 0


def main(argv: list[str] | None = None, today: date | None = None) -> int:
    p = argparse.ArgumentParser(prog="python -m jobhunt.hunt", description=__doc__.split("\n\n")[0])
    p.add_argument("command", choices=["init", "go", "pause", "fetch", "status"])
    args = p.parse_args(argv)
    root = store.home()
    today = today or date.today()
    if args.command == "init":
        made = store.init(root)
        print(f"workspace ready at {root}" + "".join(f"\n  created {m}" for m in made))
        return 0
    if args.command == "go":
        root.mkdir(parents=True, exist_ok=True)
        store.go_flag(root).write_text(f"go since {today.isoformat()}\n")
        print("GO: hunters may run.")
        return 0
    if args.command == "pause":
        store.go_flag(root).unlink(missing_ok=True)
        print("Paused: hunters will not run.")
        return 0
    if args.command == "fetch":
        return cmd_fetch(root, today)
    return cmd_status(root)
