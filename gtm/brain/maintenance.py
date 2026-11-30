"""Repository maintenance tools: diff isolation, JSONL export and schema migrations.

- `check_diff_isolation.py`: a change to the shared brain may touch only shared-brain content, may not
  name any registered company, and a taxonomy change must be its own commit (spec §10.3 step 7). A
  change to a company workspace may not name any *other* registered company.
- `export_jsonl.py`: one JSON object per entry, for analysis outside the platform. Exports a company
  workspace (decisions, winners, anti-patterns, snapshots) or the shared brain (lessons, patterns,
  anti-patterns, playbooks).
- `migrate.py`: brings entries written by an older platform up to the current `schema_version`.
  Each migration is a pure function registered for one (kind, from-version); none exist yet, because
  every schema is still at version 1.
"""

from __future__ import annotations

import argparse
import contextlib
import json
import sys
from collections.abc import Callable, Iterator, Sequence
from pathlib import Path
from typing import Any

from gtm.brain import index as gindex
from gtm.core.schema import validate as schema_validate
from gtm.core.util import (
    WorkspaceBusy,
    dump_json,
    dump_yaml,
    load_yaml,
    read_frontmatter,
    read_json,
    render_frontmatter,
    workspace_lock,
    write_json,
    write_text,
)
from gtm.safety import anonymize
from gtm.setup.bootstrap import BootstrapError, git

SHARED_ALLOWED = (
    "lessons/",
    "patterns/",
    "anti-patterns/",
    "playbooks/",
    "review-log/",
    "taxonomy/",
    "frameworks/",
    "config/",
    "CHANGELOG.md",
    "VERSION",
    "README.md",
    "index.json",
    ".gitignore",
    ".githooks/",
)
TAXONOMY_COMPANIONS = {"index.json"}


class MaintenanceError(ValueError):
    pass


# --------------------------------------------------------------------------- #
# Diff isolation
# --------------------------------------------------------------------------- #


def _commits(root: Path, base: str) -> list[tuple[str, list[str]]]:
    out = []
    for sha in git(root, "rev-list", "--reverse", f"{base}..HEAD").splitlines():
        files = git(root, "diff-tree", "--no-commit-id", "--name-only", "-r", "--root", sha).splitlines()
        out.append((sha, files))
    return out


def check_diff_isolation(root: Path, base: str, registry: dict[str, Any] | None = None) -> list[str]:
    kind = gindex.repo_kind(root)
    if kind not in {"shared", "client"}:
        raise MaintenanceError(f"{root} is neither a shared brain nor a company workspace")
    try:
        commits = _commits(root, base)
        changed = sorted(set(git(root, "diff", "--name-only", f"{base}...HEAD").splitlines()))
    except BootstrapError as exc:
        raise MaintenanceError(str(exc)) from exc
    entries = list((registry or {}).get("clients", []))
    problems: list[str] = []
    if kind == "shared":
        problems += [f"{f}: not shared-brain content" for f in changed if not f.startswith(SHARED_ALLOWED)]
        for sha, files in commits:
            tax = [f for f in files if f.startswith("taxonomy/")]
            others = [f for f in files if not f.startswith("taxonomy/") and f not in TAXONOMY_COMPANIONS]
            if tax and others:
                problems.append(f"commit {sha[:10]} changes the taxonomy together with other files; commit it alone")
        denylist = anonymize.denylist_from_clients(entries)
    else:
        own = str(read_json(root / "client.json").get("id"))
        problems += [f"{f}: the shared brain copy is never committed" for f in changed if f.startswith("shared/")]
        denylist = anonymize.denylist_from_clients([e for e in entries if e.get("id") != own])
    for rel in changed:
        path = root / rel
        if not path.is_file():
            continue
        text = path.read_text(encoding="utf-8", errors="replace")
        for finding in anonymize.find_identifiers(text, denylist):
            problems.append(f"{rel}:{finding.line}: names a registered company ('{finding.match}')")
    return problems


# --------------------------------------------------------------------------- #
# JSONL export
# --------------------------------------------------------------------------- #

CLIENT_EXPORT = (("decision", "decisions"), ("winner", "winners"), ("anti_pattern", "anti-patterns"))
SHARED_EXPORT = (("lesson", "lessons"), ("pattern", "patterns"), ("anti_pattern", "anti-patterns"))


def export_rows(root: Path) -> Iterator[dict[str, Any]]:
    kind = gindex.repo_kind(root)
    if kind == "client":
        for name, folder in CLIENT_EXPORT:
            for path in sorted((root / folder).glob("*.md")) if (root / folder).is_dir() else []:
                yield {"kind": name, "path": path.relative_to(root).as_posix(), **read_frontmatter(path)[0]}
        for path in sorted((root / "snapshots").glob("*.json")) if (root / "snapshots").is_dir() else []:
            yield {"kind": "snapshot", "path": path.relative_to(root).as_posix(), **read_json(path)}
    elif kind == "shared":
        for name, folder in SHARED_EXPORT:
            for path in sorted((root / folder).glob("*.md")) if (root / folder).is_dir() else []:
                yield {"kind": name, "path": path.relative_to(root).as_posix(), **read_frontmatter(path)[0]}
        for path in sorted((root / "playbooks").rglob("*.yaml")) if (root / "playbooks").is_dir() else []:
            yield {"kind": "playbook", "path": path.relative_to(root).as_posix(), **(load_yaml(path.read_text()) or {})}
    else:
        raise MaintenanceError(f"{root} is neither a shared brain nor a company workspace")


def export_jsonl(root: Path) -> str:
    return "".join(json.dumps(row, sort_keys=True, ensure_ascii=False, default=str) + "\n" for row in export_rows(root))


# --------------------------------------------------------------------------- #
# Migrations
# --------------------------------------------------------------------------- #

Migration = Callable[[dict[str, Any]], dict[str, Any]]
CURRENT: dict[str, int] = {
    "decision": 1,
    "winner": 1,
    "client-anti-pattern": 1,
    "lesson": 1,
    "playbook": 1,
    "snapshot": 1,
    "client": 1,
    "config": 1,
    "registry": 1,
}
# (kind, from_version) -> function returning the entry at from_version + 1. Register new ones here, with
# a test, when a schema's version is raised.
MIGRATIONS: dict[tuple[str, int], Migration] = {}


def _entries(root: Path) -> Iterator[tuple[Path, str, str]]:
    """(path, schema kind, format) for every versioned file in a repository."""
    kind = gindex.repo_kind(root)
    if kind == "client":
        yield root / "client.json", "client", "json"
        for folder, schema in (
            ("decisions", "decision"),
            ("winners", "winner"),
            ("anti-patterns", "client-anti-pattern"),
        ):
            for path in sorted((root / folder).glob("*.md")) if (root / folder).is_dir() else []:
                yield path, schema, "md"
        for path in sorted((root / "snapshots").glob("*.json")) if (root / "snapshots").is_dir() else []:
            yield path, "snapshot", "json"
    elif kind == "shared":
        yield root / "config" / "gtm.json", "config", "json"
        for folder in ("lessons", "patterns", "anti-patterns"):
            for path in sorted((root / folder).glob("*.md")) if (root / folder).is_dir() else []:
                yield path, "lesson", "md"
    elif kind == "review":
        yield root / "registry" / "clients.json", "registry", "json"
    if kind in {"client", "shared"}:
        for path in sorted((root / "playbooks").rglob("*.yaml")) if (root / "playbooks").is_dir() else []:
            yield path, "playbook", "yaml"


def _load(path: Path, fmt: str) -> tuple[dict[str, Any], str]:
    if fmt == "md":
        return read_frontmatter(path)
    if fmt == "yaml":
        return dict(load_yaml(path.read_text(encoding="utf-8")) or {}), ""
    return dict(read_json(path)), ""


def _save(path: Path, fmt: str, data: dict[str, Any], body: str) -> None:
    if fmt == "md":
        write_text(path, render_frontmatter(data, body))
    elif fmt == "yaml":
        write_text(path, dump_yaml(data))
    else:
        write_json(path, data)


def migrate(root: Path, *, apply: bool = False) -> list[dict[str, Any]]:
    """Every file below the current schema version, with the steps that would bring it up (applied if asked).
    Applying in a company workspace takes the workspace lock, so it can't rewrite a test another step is changing."""
    lock = workspace_lock(root) if apply and gindex.repo_kind(root) == "client" else contextlib.nullcontext()
    try:
        with lock:
            return _migrate(root, apply=apply)
    except WorkspaceBusy as exc:
        raise MaintenanceError(str(exc)) from None


def _migrate(root: Path, *, apply: bool) -> list[dict[str, Any]]:
    out = []
    for path, kind, fmt in _entries(root):
        if not path.is_file():
            continue
        data, body = _load(path, fmt)
        version = int(data.get("schema_version", 1))
        target = CURRENT[kind]
        if version > target:
            raise MaintenanceError(
                f"{path.relative_to(root)} has schema_version {version}, newer than this platform ({target}); "
                "update gtm-platform"
            )
        if version == target:
            continue
        steps = []
        while version < target:
            step = MIGRATIONS.get((kind, version))
            if step is None:
                raise MaintenanceError(f"no migration for {kind} from schema_version {version}")
            data = step(data)
            version += 1
            data["schema_version"] = version
            steps.append(f"{kind} v{version - 1} -> v{version}")
        errors = schema_validate(kind, data)
        if errors:
            raise MaintenanceError(f"{path.relative_to(root)} is invalid after migrating: {'; '.join(errors)}")
        if apply:
            _save(path, fmt, data, body)
        out.append({"path": path.relative_to(root).as_posix(), "steps": steps})
    if apply and out and (root / "index.json").exists():
        gindex.write_index(root)
    return out


# --------------------------------------------------------------------------- #
# CLIs
# --------------------------------------------------------------------------- #


def isolation_main(argv: Sequence[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="check_diff_isolation.py", description="Check that a change stays in its lane.")
    ap.add_argument("--root", type=Path, default=Path("."))
    ap.add_argument("--base", required=True, help="the commit or branch the change starts from")
    ap.add_argument("--registry", type=Path, help="registry/clients.json (the company blocklist)")
    args = ap.parse_args(argv)
    try:
        problems = check_diff_isolation(args.root, args.base, read_json(args.registry) if args.registry else None)
    except (MaintenanceError, OSError, ValueError) as exc:
        print(f"check_diff_isolation: {exc}", file=sys.stderr)
        return 2
    for p in problems:
        print(p)
    return 1 if problems else 0


def export_main(argv: Sequence[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="export_jsonl.py", description="Export a repository's entries as JSON Lines.")
    ap.add_argument("--root", type=Path, default=Path("."))
    ap.add_argument("--out", type=Path, help="file to write (default: standard output)")
    args = ap.parse_args(argv)
    try:
        text = export_jsonl(args.root)
    except (MaintenanceError, OSError, ValueError) as exc:
        print(f"export_jsonl: {exc}", file=sys.stderr)
        return 1
    if args.out:
        write_text(args.out, text)
    else:
        sys.stdout.write(text)
    return 0


def migrate_main(argv: Sequence[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="migrate.py", description="Bring entries up to the current schema versions.")
    ap.add_argument("--root", type=Path, default=Path("."))
    ap.add_argument("--apply", action="store_true", help="write the migrated files (default: only report)")
    args = ap.parse_args(argv)
    try:
        out = migrate(args.root, apply=args.apply)
    except (MaintenanceError, OSError, ValueError) as exc:
        print(f"migrate: {exc}", file=sys.stderr)
        return 1
    print(dump_json({"up_to_date": not out, "applied": args.apply, "files": out}), end="")
    return 0 if args.apply or not out else 3
