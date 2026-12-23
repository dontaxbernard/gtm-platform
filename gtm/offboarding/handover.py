"""The copy of its workspace a company gets when the operator offboards it.

Offboarding deletes the operator's copy of the workspace. A company with no GitHub repository would lose its only
record of its tests with it, so the whole workspace is first written to one zip file next to the data breakdown,
checked, and only then is anything deleted. The operator's shared brain (`shared/`) is never in it, and neither are
the files the workspace keeps out of git (keys, lead lists): those are named, so the operator can move them first.
"""

from __future__ import annotations

import fnmatch
import os
import secrets
import tempfile
import zipfile
from pathlib import Path

from gtm.core.util import TEMP_GLOB
from gtm.setup.bootstrap import BootstrapError, git, is_repo

NOT_THE_COMPANYS = frozenset({".git", ".gtm", "shared"})  # at the top: gtm's own, or in the history file
JUNK = (".DS_Store", TEMP_GLOB)
# The rest of the workspace's .gitignore: settings, lead lists and exports. Left out of the copy, and named.
LOCAL_ONLY = (".env", ".env.*", "*.local.*", "exports", "*.csv", "*.xls", "*.xlsx", "*.key", "*.pem")
HISTORY = "history.bundle"
README = """This is your copy of the outbound testing workspace that was kept for you. Lead lists, keys, exports and
local settings are not in it: the data breakdown that came with this file names any that were left out.

- decisions/        every test: what it tried, its plan, and its result
- winners/          what worked, and why
- anti-patterns/    what did not work, and what to do instead
- snapshots/        the campaign counts each result was worked out from
- digests/          the weekly status pages
- context/          notes on your offer, ideal customer, voice and competitors
- audit/            the record of what the AI assistant did in this workspace

Some folders may be empty or missing if they were never used. The files are plain text: any text editor opens them.
history.bundle, if it is here, holds every earlier version. With git installed, open it with:
git clone history.bundle my-workspace
"""


class HandoverError(ValueError):
    pass


def path_for(breakdown: Path) -> Path:
    """The copy sits next to the breakdown and carries its name."""
    return breakdown.with_name(f"{breakdown.stem}-workspace.zip")


def _matches(name: str, patterns: tuple[str, ...]) -> bool:
    return any(fnmatch.fnmatchcase(name.lower(), p.lower()) for p in patterns)  # Leads.CSV is a lead list too


def _unreadable(exc: OSError) -> None:
    raise exc  # os.walk skips a folder it can't open unless told otherwise


def contents(workspace: Path) -> tuple[list[Path], list[str]]:
    """(files that go in the copy, names of the local-only files and folders left out). Refuses a link: what it
    points at may be anything on the operator's computer, and leaving it out quietly would lose it."""
    keep: list[Path] = []
    left_out: list[str] = []
    for folder, dirs, files in os.walk(workspace, onerror=_unreadable):
        here = Path(folder)
        if here == workspace:
            dirs[:] = [d for d in dirs if d not in NOT_THE_COMPANYS]
            files = [f for f in files if f not in NOT_THE_COMPANYS]
        for name in sorted([*dirs, *files]):
            path = here / name
            rel = path.relative_to(workspace).as_posix()
            if _matches(name, JUNK):
                continue
            if _matches(name, LOCAL_ONLY):
                left_out.append(rel)
            elif path.is_symlink() or not (path.is_dir() or path.is_file()):
                raise HandoverError(
                    f"{rel} in the workspace is a link or a special file; replace it with an ordinary file or delete it"
                )
            elif path.is_file():
                keep.append(path)
        dirs[:] = sorted(d for d in dirs if not _matches(d, (*JUNK, *LOCAL_ONLY)))
    return sorted(keep), sorted(left_out)


def _fill(archive: zipfile.ZipFile, workspace: Path, files: list[Path]) -> None:
    root = workspace.name
    archive.writestr(f"{root}/README-FIRST.txt", README)
    for path in files:
        archive.write(path, f"{root}/{path.relative_to(workspace).as_posix()}")
    if is_repo(workspace):
        with tempfile.TemporaryDirectory() as scratch:
            bundle = Path(scratch) / HISTORY
            git(workspace, "bundle", "create", "-q", str(bundle), "--all", "HEAD")
            archive.write(bundle, f"{root}/{HISTORY}")


def write(workspace: Path, target: Path) -> list[str]:
    """Write the copy whole or not at all, readable by its owner only, and read it back. Returns what was left out."""
    tmp = target.with_name(f".{target.name}.{secrets.token_hex(4)}.tmp")
    try:
        files, left_out = contents(workspace)
        fd = os.open(tmp, os.O_RDWR | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w+b") as fh:
            with zipfile.ZipFile(fh, "w", zipfile.ZIP_DEFLATED, strict_timestamps=False) as archive:
                _fill(archive, workspace, files)
            fh.flush()
            os.fsync(fh.fileno())  # the original is about to be deleted
            with zipfile.ZipFile(fh) as archive:
                if damaged := archive.testzip():
                    raise HandoverError(f"{damaged} did not read back as written")
        os.replace(tmp, target)
    except BootstrapError as exc:
        raise HandoverError(
            f"could not copy the workspace's history for the company: {exc}. Repair the repository, or move "
            f"{workspace / '.git'} somewhere safe to hand over the files without it, then run this again"
        ) from exc
    except (OSError, ValueError, zipfile.BadZipFile) as exc:
        raise HandoverError(f"could not write the company's copy of its workspace: {exc}") from exc
    finally:
        tmp.unlink(missing_ok=True)
    return left_out
