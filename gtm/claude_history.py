"""Claude Code's own records of a company workspace, removed when the company is offboarded.

Claude Code keeps, per working folder:
- transcripts under ``<config>/projects/<encoded path>/<session-id>.jsonl`` (copy, tool responses,
  campaign numbers), where the encoded path is the absolute folder path with every character that
  isn't a letter or digit replaced by ``-``;
- per-session side files named by session id (``file-history/<id>/``, ``todos/<id>*.json``,
  ``session-env/<id>/``, ``debug/<id>.txt``);
- an entry for the folder under ``projects`` in ``.claude.json``.

``<config>`` is ``$CLAUDE_CONFIG_DIR`` or ``~/.claude``; ``.claude.json`` lives in ``$CLAUDE_CONFIG_DIR``
when that is set, otherwise in the home folder.

The encoding is lossy (``a-b`` and ``a/b`` encode alike), so a folder whose name merely starts with the
workspace's encoded name is removed only when its transcripts say they ran inside the workspace.
"""

from __future__ import annotations

import contextlib
import json
import os
import re
import shutil
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

SIDE_DIRS = ("file-history", "session-env")
SIDE_PREFIX_DIRS = ("todos", "debug")


@dataclass
class HistoryRemoval:
    sessions: int = 0
    folders: list[str] = field(default_factory=list)
    config_entries: int = 0
    config_error: str | None = None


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


def _spellings(workspace: Path) -> list[str]:
    """The workspace path as Claude Code may have recorded it (as given and with symlinks resolved)."""
    out = [os.path.abspath(workspace)]
    with contextlib.suppress(OSError):
        out.append(os.path.realpath(workspace))
    return list(dict.fromkeys(out))


def _within(path: str, roots: list[str]) -> bool:
    return any(path == r or path.startswith(r.rstrip("/") + "/") for r in roots)


def _transcript_cwds(folder: Path) -> set[str]:
    cwds: set[str] = set()
    for transcript in folder.glob("*.jsonl"):
        with contextlib.suppress(OSError), transcript.open(encoding="utf-8", errors="replace") as fh:
            for line in fh:
                try:
                    cwd = json.loads(line).get("cwd")
                except (ValueError, AttributeError):
                    continue
                if isinstance(cwd, str):
                    cwds.add(cwd)
    return cwds


def project_folders(workspace: Path) -> list[Path]:
    """Transcript folders for the workspace and for sessions started inside it."""
    projects = config_dir() / "projects"
    if not projects.is_dir():
        return []
    roots = _spellings(workspace)
    exact = {encode(r) for r in roots}
    found: list[Path] = []
    for folder in sorted(projects.iterdir()):
        if not folder.is_dir():
            continue
        if folder.name in exact:
            found.append(folder)
        elif any(folder.name.startswith(e + "-") for e in exact):
            cwds = _transcript_cwds(folder)
            if cwds and all(_within(c, roots) for c in cwds):
                found.append(folder)
    return found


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


def _remove_config_entries(roots: list[str]) -> int:
    path = config_file()
    if not path.is_file():
        return 0
    data: Any = json.loads(path.read_text(encoding="utf-8"))
    projects = data.get("projects") if isinstance(data, dict) else None
    if not isinstance(projects, dict):
        return 0
    doomed = [key for key in projects if isinstance(key, str) and _within(key, roots)]
    if not doomed:
        return 0
    for key in doomed:
        del projects[key]
    tmp = path.with_name(path.name + ".gtm-tmp")
    tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    os.chmod(tmp, path.stat().st_mode & 0o777)
    tmp.replace(path)
    return len(doomed)


def remove(workspace: Path) -> HistoryRemoval:
    """Delete Claude Code's transcripts, side files and settings entry for ``workspace``."""
    result = HistoryRemoval()
    for folder in project_folders(workspace):
        for transcript in folder.glob("*.jsonl"):
            _remove_side_files(transcript.stem)
            result.sessions += 1
        result.folders.append(folder.as_posix())
        shutil.rmtree(folder)
    try:
        result.config_entries = _remove_config_entries(_spellings(workspace))
    except (OSError, ValueError) as exc:
        result.config_error = f"{config_file()}: {exc}"
    return result
