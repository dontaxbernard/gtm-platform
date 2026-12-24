"""Generate `index.json` so hooks and skills never walk directories (spec §6.1, §3.8.6).

The index carries no timestamps: a fresh build of an unchanged tree is
byte-identical, which is how freshness is checked.
"""

from __future__ import annotations

import argparse
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import yaml

from gtm.core.util import (
    SCHEMA_VERSION,
    FrontmatterError,
    dump_json,
    load_yaml,
    read_frontmatter,
    read_json,
    sha256_bytes,
    sha256_obj,
    write_text,
)
from gtm.experiments import provenance, stats

INDEX_NAME = "index.json"

CLIENT_DIRS = ("decisions", "snapshots", "winners", "anti-patterns", "playbooks", "context", "bodies")
SHARED_DIRS = ("frameworks", "lessons", "patterns", "anti-patterns", "playbooks", "review-log")


def repo_kind(root: Path) -> str:
    """client | shared | review | platform."""
    if (root / "client.json").is_file():
        return "client"
    if (root / "config" / "gtm.json").is_file():
        return "shared"
    if (root / "registry" / "clients.json").is_file() or ((root / "clients").is_dir() and (root / "shared").is_dir()):
        return "review"
    return "platform"


def _files(root: Path, dirs: tuple[str, ...]) -> list[Path]:
    out: list[Path] = []
    for d in dirs:
        base = root / d
        if base.is_dir():
            out.extend(p for p in base.rglob("*") if p.is_file() and p.suffix in {".md", ".json", ".yaml", ".yml"})
    return sorted(out, key=lambda p: p.relative_to(root).as_posix())


def source_digest(root: Path, files: list[Path]) -> str:
    return sha256_obj([[p.relative_to(root).as_posix(), sha256_bytes(p.read_bytes())] for p in files])


def _fm(path: Path) -> dict[str, Any] | None:
    try:
        data, _ = read_frontmatter(path)
    except (FrontmatterError, OSError, UnicodeDecodeError):
        return None
    return data


def _yaml(path: Path) -> dict[str, Any] | None:
    try:
        data = load_yaml(path.read_text(encoding="utf-8"))
    except (yaml.YAMLError, OSError, UnicodeDecodeError):
        return None
    return data if isinstance(data, dict) else None


def _playbook_entry(rel: str, pb: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": pb.get("id"),
        "path": rel,
        "title": pb.get("title"),
        "scope": pb.get("scope"),
        "status": pb.get("status"),
        "channel": pb.get("channel"),
        "applies_to": pb.get("applies_to") or {},
        "pattern_keys": pb.get("pattern_keys") or [],
    }


def _rel(root: Path, p: Path) -> str:
    return p.relative_to(root).as_posix()


def _decision_entry(
    root: Path, path: Path, d: dict[str, Any], snaps: dict[str, tuple[Path, dict[str, Any]]]
) -> dict[str, Any]:
    prereg = d.get("prereg") or {}
    results = d.get("results") or {}
    progress: dict[str, int] | None = None
    metric_name = prereg.get("primary_metric")
    if d.get("arm_map") and metric_name in stats.METRICS:
        metric = stats.METRICS[str(metric_name)]
        progress = {}
        for arm_id, ref in (d.get("arm_map") or {}).items():
            snap = snaps.get(str((ref or {}).get("snapshot")))
            if snap is None:
                continue
            try:
                counts = provenance.arm_counts(snap[1], str(ref.get("arm_ref")))
                progress[str(arm_id)] = stats.exposure(counts, metric)
            except (provenance.ProvenanceError, stats.StatsError):
                continue
    return {
        "id": d.get("id"),
        "path": _rel(root, path),
        "type": d.get("type"),
        "channel": d.get("channel"),
        "status": d.get("status"),
        "owner": d.get("owner"),
        "started": d.get("started"),
        "ended": d.get("ended"),
        "primary_metric": metric_name,
        "min_days": prereg.get("min_days"),
        "min_delivered_per_arm": prereg.get("min_delivered_per_arm"),
        "segment": prereg.get("segment") or {},
        "pattern_keys": prereg.get("pattern_keys") or [],
        "lessons_applied": prereg.get("lessons_applied") or [],
        "arm_progress": progress,
        "provenance": d.get("provenance"),
        "verified": bool(d.get("verified_by")),
        "outcome": results.get("outcome"),
        "confidence": results.get("confidence"),
        "p_beat_control": results.get("p_beat_control"),
    }


def build_client_index(root: Path) -> dict[str, Any]:
    client = read_json(root / "client.json")
    if not isinstance(client, dict):
        raise ValueError(f"client.json must hold the company's details by name, not a {type(client).__name__}")
    files = _files(root, CLIENT_DIRS)
    snaps = provenance.load_snapshots(root)
    entries: dict[str, list[Any]] = {
        "decisions": [],
        "snapshots": [],
        "winners": [],
        "anti_patterns": [],
        "playbooks": [],
        "context": [],
    }
    for path in files:
        top = path.relative_to(root).parts[0]
        rel = _rel(root, path)
        if top in ("context", "bodies"):
            if top == "context":
                entries["context"].append(rel)
        elif top == "playbooks":
            pb = _yaml(path)
            if pb is not None:
                entries["playbooks"].append(_playbook_entry(rel, pb))
        elif top == "snapshots":
            s = snaps.get(next((k for k, v in snaps.items() if v[0] == path), ""), None)
            if s:
                snap = s[1]
                entries["snapshots"].append(
                    {
                        "id": snap.get("id"),
                        "path": rel,
                        "source": snap.get("source"),
                        "campaign_ref": snap.get("campaign_ref"),
                        "pulled_at": snap.get("pulled_at"),
                    }
                )
        elif path.suffix == ".md":
            fm = _fm(path)
            if fm is None:
                continue
            if top == "decisions":
                entries["decisions"].append(_decision_entry(root, path, fm, snaps))
            elif top == "winners":
                entries["winners"].append(
                    {
                        "id": fm.get("id"),
                        "path": rel,
                        "decision_ref": fm.get("decision_ref"),
                        "channel": fm.get("channel"),
                        "confidence": fm.get("confidence"),
                        "pattern_keys": (fm.get("why_it_won") or {}).get("pattern_keys") or [],
                    }
                )
            else:  # anti-patterns
                entries["anti_patterns"].append(
                    {
                        "id": fm.get("id"),
                        "path": rel,
                        "decision_ref": fm.get("decision_ref"),
                        "channel": fm.get("channel"),
                        "confidence": fm.get("confidence"),
                        "failure_class": fm.get("failure_class"),
                        "pattern_keys": fm.get("pattern_keys") or [],
                    }
                )
    digest_files = [root / "client.json", *files]
    return {
        "schema_version": SCHEMA_VERSION,
        "kind": "client",
        "generated_by": "build_index",
        "source_digest": source_digest(root, digest_files),
        "client": {
            "id": client.get("id"),
            "display_name": client.get("display_name"),
            "segment": client.get("segment") or {},
            "channels": client.get("channels") or [],
            "offer_type": client.get("offer_type"),
            "status": client.get("status"),
        },
        "entries": entries,
    }


def _lesson_entry(root: Path, path: Path, fm: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": fm.get("id"),
        "path": _rel(root, path),
        "title": fm.get("title"),
        "status": fm.get("status"),
        "scope": fm.get("scope"),
        "polarity": fm.get("polarity"),
        "channel": fm.get("channel"),
        "applies_to": fm.get("applies_to") or {},
        "pattern_keys": fm.get("pattern_keys") or [],
        "confidence": fm.get("confidence"),
        "validation_level": fm.get("validation_level"),
        "efficacy_status": (fm.get("efficacy") or {}).get("status"),
        "review_by": fm.get("review_by"),
        "released_in": fm.get("released_in"),
    }


def build_shared_index(root: Path) -> dict[str, Any]:
    files = _files(root, SHARED_DIRS)
    version_file = root / "VERSION"
    version = version_file.read_text(encoding="utf-8").strip() if version_file.is_file() else None
    entries: dict[str, list[Any]] = {
        "lessons": [],
        "patterns": [],
        "anti_patterns": [],
        "frameworks": [],
        "playbooks": [],
        "review_logs": [],
    }
    key_for = {"lessons": "lessons", "patterns": "patterns", "anti-patterns": "anti_patterns"}
    for path in files:
        top = path.relative_to(root).parts[0]
        rel = _rel(root, path)
        if top == "review-log":
            entries["review_logs"].append(rel)
            continue
        if top == "playbooks":
            pb = _yaml(path)
            if pb is not None:
                entries["playbooks"].append(_playbook_entry(rel, pb))
            continue
        fm = _fm(path) if path.suffix == ".md" else None
        if fm is None:
            continue
        if top in key_for:
            entries[key_for[top]].append(_lesson_entry(root, path, fm))
        else:  # frameworks
            entries["frameworks"].append({"id": fm.get("id"), "path": rel, "title": fm.get("title")})
    digest_files = [*([version_file] if version_file.is_file() else []), *files]
    return {
        "schema_version": SCHEMA_VERSION,
        "kind": "shared",
        "generated_by": "build_index",
        "source_digest": source_digest(root, digest_files),
        "version": version,
        "entries": entries,
    }


def build_index(root: Path) -> dict[str, Any]:
    kind = repo_kind(root)
    if kind == "client":
        return build_client_index(root)
    if kind == "shared":
        return build_shared_index(root)
    raise ValueError(f"{root} is not a client repo or shared brain (kind: {kind})")


def render(index: dict[str, Any]) -> str:
    return dump_json(index)


def write_index(root: Path) -> Path:
    path = root / INDEX_NAME
    write_text(path, render(build_index(root)))
    return path


def is_fresh(root: Path) -> bool:
    path = root / INDEX_NAME
    if not path.is_file():
        return False
    return path.read_text(encoding="utf-8") == render(build_index(root))


def main(argv: Sequence[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="build_index.py", description="Generate index.json (never hand-edit it).")
    ap.add_argument("--root", type=Path, default=Path.cwd())
    ap.add_argument("--check", action="store_true", help="exit 1 if index.json is missing or stale")
    args = ap.parse_args(argv)
    root = args.root.resolve()
    try:
        if args.check:
            if is_fresh(root):
                return 0
            print("build_index: index.json is stale or missing; run scripts/build_index.py", file=sys.stderr)
            return 1
        path = write_index(root)
    except (ValueError, OSError) as exc:
        print(f"build_index: error: {exc}", file=sys.stderr)
        return 2
    except (AttributeError, KeyError, OverflowError, TypeError) as exc:
        print(f"build_index: error: a file holds a value of the wrong kind ({type(exc).__name__}: {exc}). "
              "Run scripts/validate.py to see which file", file=sys.stderr)  # fmt: skip
        return 2
    print(path.relative_to(root).as_posix())
    return 0
