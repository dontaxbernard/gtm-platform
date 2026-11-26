"""Claude Code's own records of a company workspace, removed when the company is offboarded.

Claude Code keeps, per working folder:
- transcripts under ``<config>/projects/<encoded path>/<session-id>.jsonl`` (copy, tool responses,
  campaign numbers), where the encoded path is the absolute folder path with every character that
  isn't a letter or digit replaced by ``-``;
- per-session side files named by session id (``file-history/<id>/``, ``todos/<id>*.json``,
  ``session-env/<id>/``, ``debug/<id>.txt``);
- the prompts typed, in ``<config>/history.jsonl``, each tagged with its project folder;
- an entry for the folder under ``projects`` in ``.claude.json``.

``<config>`` is ``$CLAUDE_CONFIG_DIR`` or ``~/.claude``; ``.claude.json`` lives in ``$CLAUDE_CONFIG_DIR``
when that is set, otherwise in the home folder.

The encoding is lossy (``a-b`` and ``a/b`` encode alike), so each transcript is judged by the ``cwd``
it records: it is deleted if any line ran inside the workspace. A transcript with no ``cwd`` is deleted
only from the folder whose name is exactly the workspace's encoded path; elsewhere it is counted as
left behind. After deleting, the same scan runs again, so the receipt reports what is actually left.

A running Claude Code keeps writing its transcript and rewrites ``.claude.json`` from memory, so
offboarding refuses while a session runs inside the workspace, and leaves ``.claude.json`` alone
(reporting it) while any Claude Code is running.
"""

from __future__ import annotations

import contextlib
import json
import os
import re
import shutil
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any

SIDE_DIRS = ("file-history", "session-env")
SIDE_PREFIX_DIRS = ("todos", "debug")


@dataclass
class HistoryRemoval:
    sessions: int = 0
    prompts: int = 0
    config_entries: int = 0
    config_error: str | None = None
    config_skipped: bool = False
    sessions_left: int = 0
    config_entries_left: int = 0


def _real_home() -> Path:
    import pwd

    return Path(pwd.getpwuid(os.getuid()).pw_dir)


def config_dir() -> Path:
    env = os.environ.get("CLAUDE_CONFIG_DIR")
    return Path(env).expanduser() if env else _real_home() / ".claude"


def config_file() -> Path:
    env = os.environ.get("CLAUDE_CONFIG_DIR")
    return (Path(env).expanduser() if env else _real_home()) / ".claude.json"


def encode(path: str) -> str:
    return re.sub(r"[^A-Za-z0-9]", "-", path)


def spellings(workspace: Path) -> list[str]:
    """The workspace path as Claude Code may have recorded it: as given, with symlinks resolved, and,
    once the folder is gone, with its parent's symlinks resolved."""
    out = [os.path.abspath(workspace)]
    with contextlib.suppress(OSError):
        out.append(os.path.realpath(workspace))
        out.append(os.path.join(os.path.realpath(workspace.parent), workspace.name))
    return list(dict.fromkeys(out))


def _within(path: str, roots: list[str]) -> bool:
    return any(path == r or path.startswith(r.rstrip("/") + "/") for r in roots)


# --------------------------------------------------------------------------- #
# Running Claude Code processes
# --------------------------------------------------------------------------- #


def _looks_like_claude(argv: list[str]) -> bool:
    return any(
        os.path.basename(a) == "claude" or (a.endswith(("/claude", "/cli.js")) and "claude" in a) for a in argv[:3]
    )


def claude_processes() -> list[tuple[int, str]]:
    """(pid, cwd) of every running Claude Code process this user can see; empty if it can't tell."""
    fake = os.environ.get("GTM_TEST_PROCESSES")
    if fake is not None and os.environ.get("GTM_TEST_CLOCK") == "1":  # test suite only
        return [(int(pid), str(cwd)) for pid, cwd in json.loads(fake)]
    found: list[tuple[int, str]] = []
    proc = Path("/proc")
    if proc.is_dir():
        for entry in proc.iterdir():
            if not (entry.name.isascii() and entry.name.isdigit()) or int(entry.name) == os.getpid():
                continue
            with contextlib.suppress(OSError):
                argv = (entry / "cmdline").read_bytes().split(b"\0")
                if _looks_like_claude([a.decode("utf-8", "replace") for a in argv if a]):
                    found.append((int(entry.name), os.readlink(entry / "cwd")))
        return found
    if sys.platform == "darwin":  # pragma: no cover - exercised on macOS only
        with contextlib.suppress(OSError, subprocess.SubprocessError):
            pids = subprocess.run(["pgrep", "-x", "claude"], capture_output=True, text=True, check=False)
            for pid in pids.stdout.split():
                out = subprocess.run(
                    ["lsof", "-a", "-p", pid, "-d", "cwd", "-Fn"], capture_output=True, text=True, check=False
                ).stdout
                cwd = next((line[1:] for line in out.splitlines() if line.startswith("n")), "")
                found.append((int(pid), cwd))
    return found


def sessions_in(workspace: Path) -> list[int]:
    roots = spellings(workspace)
    return [pid for pid, cwd in claude_processes() if _within(cwd, roots)]


# --------------------------------------------------------------------------- #
# Transcripts
# --------------------------------------------------------------------------- #


def _transcript_cwds(transcript: Path) -> set[str]:
    cwds: set[str] = set()
    with contextlib.suppress(OSError), transcript.open(encoding="utf-8", errors="replace") as fh:
        for line in fh:
            try:
                cwd = json.loads(line).get("cwd")
            except (ValueError, AttributeError):
                continue
            if isinstance(cwd, str):
                cwds.add(cwd)
    return cwds


def scan(workspace: Path) -> tuple[list[Path], int]:
    """(transcripts that belong to the workspace, transcripts that may but can't be told apart)."""
    projects = config_dir() / "projects"
    if not projects.is_dir():
        return [], 0
    roots = spellings(workspace)
    exact = {encode(r) for r in roots}
    mine: list[Path] = []
    unsure = 0
    for folder in sorted(projects.iterdir()):
        if not folder.is_dir():
            continue
        is_exact = folder.name in exact
        if not (is_exact or any(folder.name.startswith(e + "-") for e in exact)):
            continue
        for transcript in sorted(folder.glob("*.jsonl")):
            cwds = _transcript_cwds(transcript)
            if any(_within(c, roots) for c in cwds) or (not cwds and is_exact):
                mine.append(transcript)
            elif not cwds:
                unsure += 1
    return mine, unsure


def _remove_side_files(session_id: str) -> None:
    base = config_dir()
    for name in SIDE_DIRS:
        target = base / name / session_id
        if target.is_dir():
            shutil.rmtree(target)
        elif target.exists():
            target.unlink()
    for name in SIDE_PREFIX_DIRS:
        folder = base / name
        if folder.is_dir():
            for item in folder.glob(f"{session_id}*"):
                if item.is_dir():
                    shutil.rmtree(item)
                else:
                    item.unlink()


def _rewrite(path: Path, text: str) -> None:
    tmp = path.with_name(path.name + ".gtm-tmp")
    tmp.write_text(text, encoding="utf-8")
    os.chmod(tmp, path.stat().st_mode & 0o777)
    tmp.replace(path)


def _remove_prompts(roots: list[str]) -> int:
    """Drop the workspace's prompts from Claude Code's prompt history."""
    path = config_dir() / "history.jsonl"
    if not path.is_file():
        return 0
    kept: list[str] = []
    removed = 0
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        try:
            project = json.loads(line).get("project")
        except (ValueError, AttributeError):
            project = None
        if isinstance(project, str) and _within(project, roots):
            removed += 1
        else:
            kept.append(line)
    if removed:
        _rewrite(path, "".join(f"{line}\n" for line in kept))
    return removed


def _config_entries(roots: list[str]) -> tuple[Any, list[str]]:
    path = config_file()
    if not path.is_file():
        return None, []
    data: Any = json.loads(path.read_text(encoding="utf-8"))
    projects = data.get("projects") if isinstance(data, dict) else None
    if not isinstance(projects, dict):
        return data, []
    return data, [key for key in projects if isinstance(key, str) and _within(key, roots)]


def remove(workspace: Path) -> HistoryRemoval:
    """Delete Claude Code's transcripts, side files, prompts and settings entry for ``workspace``,
    then scan again and report what is left."""
    result = HistoryRemoval()
    roots = spellings(workspace)
    transcripts, _ = scan(workspace)
    for transcript in transcripts:
        _remove_side_files(transcript.stem)
        transcript.unlink()
        result.sessions += 1
        with contextlib.suppress(OSError):
            transcript.parent.rmdir()  # only when nothing else is left in it
    result.prompts = _remove_prompts(roots)
    try:
        data, doomed = _config_entries(roots)
        if doomed and claude_processes():
            result.config_skipped = True  # a running Claude Code would write the entry back
        elif doomed:
            for key in doomed:
                del data["projects"][key]
            _rewrite(config_file(), json.dumps(data, indent=2, ensure_ascii=False) + "\n")
            result.config_entries = len(doomed)
        result.config_entries_left = len(_config_entries(roots)[1])
    except (OSError, ValueError) as exc:
        result.config_error = f"{config_file()}: {exc}"
    left, unsure = scan(workspace)
    result.sessions_left = len(left) + unsure
    return result
