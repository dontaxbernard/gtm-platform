"""Leak scanning: client identifiers, PII, and secrets in any tree (spec §3.8.5, §9.3)."""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Iterable, Sequence
from pathlib import Path

from gtm.brain import index as gindex
from gtm.core.util import read_json
from gtm.safety import anonymize
from gtm.safety.validation import Issue, iter_text_files


def load_denylist(
    *, registry: Path | None = None, denylist_file: Path | None = None, use_env: bool = True
) -> list[str]:
    terms: set[str] = set()
    if registry is not None:
        terms.update(anonymize.denylist_from_registry(read_json(registry)))
    if denylist_file is not None:
        terms.update(anonymize.denylist_from_env(denylist_file.read_text(encoding="utf-8")))
    if use_env:
        terms.update(anonymize.denylist_from_env())
    return sorted(terms)


def scan(root: Path, denylist: Iterable[str] = (), exclude: Iterable[str] = ()) -> list[Issue]:
    """Scan every text file under `root`.

    In a client repo the client's own identifiers are allowed; other clients'
    identifiers, PII, and secrets never are. The `shared/` submodule is skipped
    in client repos (it is scanned in its own repo).
    """
    root = root.resolve()
    terms = sorted(set(denylist))
    excluded = list(exclude)
    if gindex.repo_kind(root) == "client":
        own = {t.lower() for t in anonymize.denylist_from_clients([read_json(root / "client.json")])}
        terms = [t for t in terms if t.lower() not in own]
        excluded.append("shared")
    issues: list[Issue] = []
    for path in iter_text_files(root, exclude=excluded):
        try:
            text = path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            continue
        rel = path.relative_to(root).as_posix()
        for f in anonymize.find_identifiers(text, terms):
            issues.append(Issue(rel, "identity", f"line {f.line}: client identifier '{f.match}'"))
        for f in anonymize.find_pii(text):
            issues.append(Issue(rel, "pii", f"line {f.line}: possible {f.kind} ({f.redacted()})"))
        for f in anonymize.find_secrets(text):
            issues.append(Issue(rel, "secret", f"line {f.line}: key-like value ({f.redacted()})"))
    return sorted(issues)


def main(argv: Sequence[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="scan_leaks.py", description="Scan for client identifiers, PII and secrets.")
    ap.add_argument("--root", type=Path, default=Path.cwd())
    ap.add_argument("--registry", type=Path, help="gtm-review registry/clients.json to use as denylist")
    ap.add_argument("--denylist-file", type=Path, help="file of comma/newline-separated terms")
    ap.add_argument("--no-env", action="store_true", help="ignore $CLIENT_DENYLIST")
    ap.add_argument("--exclude", action="append", default=[], help="relative path to skip")
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args(argv)
    try:
        terms = load_denylist(registry=args.registry, denylist_file=args.denylist_file, use_env=not args.no_env)
        issues = scan(args.root, terms, args.exclude)
    except (OSError, ValueError) as exc:
        print(f"scan_leaks: error: {exc}", file=sys.stderr)
        return 2
    if args.json:
        print(json.dumps([i.__dict__ for i in issues], indent=2))
    else:
        for issue in issues:
            print(issue)
        print(f"scan_leaks: {len(issues)} finding(s), {len(terms)} denylist term(s)", file=sys.stderr)
    return 1 if issues else 0
