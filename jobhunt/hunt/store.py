"""The private workspace: where the profile, found roles, contacts, drafts and Breakdowns live.

It is NOT inside the public repo. `JOBHUNT_HOME` points at it (default: jobhunt/private/, which
is git-ignored). Records are JSON Lines, one object per line, keyed by `id`, so every hunter can
append without rewriting the file and git diffs stay readable.
"""

from __future__ import annotations

import json
import os
import shutil
from collections.abc import Iterable
from pathlib import Path
from typing import Any

PKG = Path(__file__).resolve().parent.parent
WORKSPACE_DIRS = ("profile", "data", "data/raw", "outreach", "breakdowns")
DATA_FILES = ("roles.jsonl", "companies.jsonl", "contacts.jsonl", "pipeline.jsonl")


def home() -> Path:
    return Path(os.environ.get("JOBHUNT_HOME") or PKG / "private").expanduser().resolve()


def init(root: Path) -> list[str]:
    """Create the workspace and copy profile templates in. Never overwrites a file that exists."""
    created = []
    for d in WORKSPACE_DIRS:
        (root / d).mkdir(parents=True, exist_ok=True)
    for name in DATA_FILES:
        f = root / "data" / name
        if not f.exists():
            f.touch()
            created.append(str(f.relative_to(root)))
    for src in sorted((PKG / "templates" / "profile").glob("*.md")):
        dst = root / "profile" / src.name
        if not dst.exists():
            shutil.copyfile(src, dst)
            created.append(str(dst.relative_to(root)))
    return created


def read_jsonl(path: Path) -> list[dict[str, Any]]:
    if not path.exists():
        return []
    out = []
    for n, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        if line.strip():
            try:
                out.append(json.loads(line))
            except json.JSONDecodeError as e:
                raise ValueError(f"{path}:{n}: not valid JSON ({e.msg})") from e
    return out


def append_new(path: Path, records: Iterable[dict[str, Any]], seen_field: str, today: str) -> list[dict[str, Any]]:
    """Append records whose `id` is not in the file yet; stamp them with `seen_field`. Returns the new ones."""
    known = {r["id"] for r in read_jsonl(path)}
    new = []
    for r in records:
        if r["id"] in known:
            continue
        known.add(r["id"])
        new.append({**r, seen_field: today})
    if new:
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as fh:
            for r in new:
                fh.write(json.dumps(r, sort_keys=True) + "\n")
    return new


def go_flag(root: Path) -> Path:
    return root / "GO"
