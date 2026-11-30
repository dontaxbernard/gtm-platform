"""Shared-brain releases: bump `VERSION`, record the change in `CHANGELOG.md`, rebuild the index, tag.

Local only. Company workspaces pick a release up with `gtm sync`.
"""

from __future__ import annotations

import re
from datetime import date
from pathlib import Path

from gtm.brain import index as gindex
from gtm.core.util import read_frontmatter, write_frontmatter, write_text
from gtm.setup.bootstrap import BootstrapError, commit_all, git, is_repo, semver

PARTS = ("major", "minor", "patch")


class ReleaseError(ValueError):
    pass


def current_version(shared: Path) -> str:
    version = (shared / "VERSION").read_text(encoding="utf-8").strip()
    if not semver(version):
        raise ReleaseError(f"{shared / 'VERSION'} holds '{version}', not a semantic version")
    return version


def next_version(version: str, part: str) -> str:
    parsed = semver(version)
    if parsed is None or part not in PARTS:
        raise ReleaseError(f"cannot bump '{version}' by '{part}'")
    major, minor, patch = parsed
    if part == "major":
        return f"{major + 1}.0.0"
    if part == "minor":
        return f"{major}.{minor + 1}.0"
    return f"{major}.{minor}.{patch + 1}"


def add_changelog_entry(shared: Path, version: str, today: date, notes: list[str]) -> None:
    path = shared / "CHANGELOG.md"
    text = path.read_text(encoding="utf-8") if path.is_file() else "# Changelog\n"
    entry = f"## {version} ({today.isoformat()})\n" + "".join(f"- {n}\n" for n in notes) + "\n"
    m = re.search(r"^## ", text, flags=re.M)
    text = text[: m.start()] + entry + text[m.start() :] if m else text.rstrip() + "\n\n" + entry
    write_text(path, text)


def mark_released(shared: Path, version: str) -> list[str]:
    """Set `released_in` on lessons, patterns and anti-patterns released for the first time (spec §10.4)."""
    marked = []
    for top in ("lessons", "patterns", "anti-patterns"):
        for path in sorted((shared / top).glob("*.md")) if (shared / top).is_dir() else []:
            data, body = read_frontmatter(path)
            if data.get("status") in {"active", "candidate"} and not data.get("released_in"):
                data["released_in"] = f"v{version}"
                write_frontmatter(path, data, body)
                marked.append(str(data.get("id")))
    return marked


def tag_exists(shared: Path, tag: str) -> bool:
    return bool(git(shared, "tag", "--list", tag))


def unreleased(shared: Path) -> list[str]:
    """Ids of live lessons, patterns and anti-patterns that no release has published yet."""
    out = []
    for top in ("lessons", "patterns", "anti-patterns"):
        for path in sorted((shared / top).glob("*.md")) if (shared / top).is_dir() else []:
            data, _ = read_frontmatter(path)
            if data.get("status") in {"active", "candidate"} and not data.get("released_in"):
                out.append(str(data.get("id")))
    return out


def auto_part(shared: Path) -> str:
    """`minor` when the release would publish new entries, otherwise `patch`."""
    return "minor" if unreleased(shared) else "patch"


def refuse_departed(shared: Path, registry: Path | None = None) -> None:
    """No release may publish anything filed under a company that has left: every path that publishes
    (gtm release, offboarding, the learning loop, gtm undo) goes through here. ``registry`` defaults to the
    home's registry next to the shared brain."""
    from gtm.core.util import read_json
    from gtm.digest.review import departed_in

    path = registry or shared.parent / "registry" / "clients.json"
    if not is_repo(shared) or not path.is_file():
        return
    back = departed_in(shared, None, read_json(path))
    if back:
        raise ReleaseError(
            f"the shared brain still holds evidence from a company that has left ({', '.join(back)}); nothing was "
            "released. Run gtm offboard <company-id> again for that company to withdraw it."
        )


def release(
    shared: Path,
    part: str,
    notes: list[str],
    today: date,
    *,
    commit_message: str | None = None,
    mark: bool = True,
    registry: Path | None = None,
) -> str:
    """Bump, rebuild the index, and (in a git repo) commit everything and tag `v<new>`.

    `mark=False` (the automated loop and `gtm undo`) never publishes an entry for the first time: those
    callers refuse to run while anything is waiting for a signed-off `gtm release`.
    """
    refuse_departed(shared, registry)
    new = next_version(current_version(shared), part)
    while is_repo(shared) and tag_exists(shared, f"v{new}"):
        new = next_version(new, "patch")  # never reuse a tag: it would still point at the old content
    write_text(shared / "VERSION", new + "\n")
    add_changelog_entry(shared, new, today, notes)
    if mark:
        mark_released(shared, new)
    gindex.write_index(shared)
    if is_repo(shared):
        commit_all(shared, commit_message or f"release: shared brain {new}")
        git(shared, "tag", "-a", f"v{new}", "-m", f"Shared brain {new}")
    return new


def main(argv: list[str] | None = None) -> int:
    """`gtm release`: validate the shared brain, then bump, tag and record a release."""
    import argparse
    import json
    import sys

    from gtm.core.util import NOW_HELP, override_clock, read_json, utcnow
    from gtm.safety import anonymize
    from gtm.safety.validation import validate_repo

    ap = argparse.ArgumentParser(prog="release_shared.py", description=main.__doc__)
    ap.add_argument("part", nargs="?", choices=(*PARTS, "auto"), default="auto",
                    help="auto (default): minor if new entries are published, otherwise patch")  # fmt: skip
    ap.add_argument("--shared", type=Path, required=True)
    ap.add_argument("--registry", type=Path, help="registry/clients.json, the identity blocklist")
    ap.add_argument("--note", action="append", default=[], help="a changelog line (repeatable)")
    ap.add_argument("--now", help=NOW_HELP)
    args = ap.parse_args(argv)
    today = (override_clock(args.now) or utcnow()).date()
    try:
        if not is_repo(args.shared):
            raise ReleaseError(f"{args.shared} is not a git repository")
        if git(args.shared, "status", "--porcelain"):
            raise ReleaseError("the shared brain has uncommitted changes; commit them (or gtm review --accept) first")
        branch = git(args.shared, "rev-parse", "--abbrev-ref", "HEAD")
        if branch.startswith("friday-review/"):
            raise ReleaseError(f"the shared brain is on {branch}; accept it with gtm review --accept first")
        denylist = anonymize.denylist_from_registry(read_json(args.registry)) if args.registry else []
        issues = validate_repo(args.shared, denylist)
        if issues:
            raise ReleaseError(
                "the shared brain does not validate:\n" + "\n".join(f"  {i.path}: {i.message}" for i in issues)
            )
        part = auto_part(args.shared) if args.part == "auto" else args.part
        if part == "patch" and unreleased(args.shared):
            raise ReleaseError(
                "this release publishes new entries ("
                + ", ".join(unreleased(args.shared))
                + "); use gtm release minor (or leave the part out)"
            )
        version = release(
            args.shared, part, args.note or [f"{part.capitalize()} release."], today, registry=args.registry
        )
    except (ReleaseError, BootstrapError, ValueError, OSError) as exc:
        print(f"release: {exc}", file=sys.stderr)
        return 1
    print(json.dumps({"version": version, "tag": f"v{version}", "part": part}))
    return 0
