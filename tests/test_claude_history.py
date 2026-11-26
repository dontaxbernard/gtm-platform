"""Offboarding removes Claude Code's own records of a company workspace."""

from __future__ import annotations

import json
import os
from pathlib import Path

from gtm import claude_history


def _session(config: Path, folder: str, session_id: str, cwd: str) -> Path:
    project = config / "projects" / folder
    project.mkdir(parents=True, exist_ok=True)
    (project / f"{session_id}.jsonl").write_text(json.dumps({"cwd": cwd, "message": "campaign copy"}) + "\n")
    (config / "file-history" / session_id).mkdir(parents=True, exist_ok=True)
    (config / "file-history" / session_id / "backup").write_text("old copy")
    (config / "todos").mkdir(exist_ok=True)
    (config / "todos" / f"{session_id}-agent-{session_id}.json").write_text("[]")
    return project


def test_remove_deletes_transcripts_side_files_and_settings_entry(tmp_path: Path) -> None:
    config = Path(os.environ["CLAUDE_CONFIG_DIR"])
    ws = tmp_path / "clients" / "gtm-client-acme"
    ws.mkdir(parents=True)
    root = os.path.realpath(ws)
    enc = claude_history.encode(root)
    own = _session(config, enc, "s1", root)
    nested = _session(config, enc + "-decisions", "s2", root + "/decisions")
    # A sibling whose encoded name shares the prefix belongs to another company: kept.
    sibling = _session(config, enc + "-2", "s3", root + "-2")
    other = _session(config, claude_history.encode(str(tmp_path / "elsewhere")), "s4", str(tmp_path / "elsewhere"))
    settings = config / ".claude.json"
    settings.write_text(json.dumps({"projects": {root: {"allowedTools": []}, root + "-2": {}}, "theme": "dark"}))

    result = claude_history.remove(ws)

    assert result.sessions == 2 and result.config_entries == 1 and result.config_error is None
    assert not own.exists() and not nested.exists() and sibling.exists() and other.exists()
    assert not (config / "file-history" / "s1").exists() and (config / "file-history" / "s3").exists()
    assert sorted(p.name for p in (config / "todos").iterdir()) == ["s3-agent-s3.json", "s4-agent-s4.json"]
    data = json.loads(settings.read_text())
    assert data == {"projects": {root + "-2": {}}, "theme": "dark"}
    # Running it again finds nothing.
    again = claude_history.remove(ws)
    assert again.sessions == 0 and again.config_entries == 0


def test_unreadable_settings_file_is_reported(tmp_path: Path) -> None:
    config = Path(os.environ["CLAUDE_CONFIG_DIR"])
    (config / ".claude.json").write_text("{not json")
    result = claude_history.remove(tmp_path / "ws")
    assert result.sessions == 0 and result.config_error and ".claude.json" in result.config_error


def test_default_locations_use_the_home_folder(monkeypatch) -> None:  # type: ignore[no-untyped-def]
    monkeypatch.delenv("CLAUDE_CONFIG_DIR")
    assert claude_history.config_dir().name == ".claude"
    assert claude_history.config_file().name == ".claude.json"
    assert claude_history.config_file().parent == claude_history.config_dir().parent
