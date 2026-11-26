"""Shared-brain releases: bump `VERSION`, record the change in `CHANGELOG.md`, rebuild the index, tag.

Local only. Company workspaces pick a release up with `gtm sync`.
"""

from __future__ import annotations

import re
from datetime import date
from pathlib import Path

from gtm import index as gindex
from gtm.bootstrap import commit_all, git, is_repo, semver
from gtm.util import read_frontmatter, write_frontmatter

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
    path.write_text(text, encoding="utf-8")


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


def release(shared: Path, part: str, notes: list[str], today: date, *, commit_message: str | None = None) -> str:
    """Bump, rebuild the index, and (in a git repo) commit everything and tag `v<new>`."""
    new = next_version(current_version(shared), part)
    while is_repo(shared) and tag_exists(shared, f"v{new}"):
        new = next_version(new, "patch")  # never reuse a tag: it would still point at the old content
    (shared / "VERSION").write_text(new + "\n", encoding="utf-8")
    add_changelog_entry(shared, new, today, notes)
    mark_released(shared, new)
    gindex.write_index(shared)
    if is_repo(shared):
        commit_all(shared, commit_message or f"release: shared brain {new}")
        git(shared, "tag", "-a", f"v{new}", "-m", f"Shared brain {new}")
    return new
