"""Offboarding removes Claude Code's own records of a company workspace."""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from gtm.offboarding import claude_history


def _config() -> Path:
    return Path(os.environ["CLAUDE_CONFIG_DIR"])


def _session(folder: str, session_id: str, *cwds: str | None) -> Path:
    config = _config()
    project = config / "projects" / folder
    project.mkdir(parents=True, exist_ok=True)
    lines = [json.dumps({"cwd": c, "message": "campaign copy"} if c else {"message": "summary"}) for c in cwds]
    (project / f"{session_id}.jsonl").write_text("\n".join(lines) + "\n")
    (config / "file-history" / session_id).mkdir(parents=True, exist_ok=True)
    (config / "file-history" / session_id / "backup").write_text("old copy")
    (config / "todos").mkdir(exist_ok=True)
    (config / "todos" / f"{session_id}-agent-{session_id}.json").write_text("[]")
    return project / f"{session_id}.jsonl"


def _workspace(tmp_path: Path) -> tuple[Path, str, str]:
    ws = tmp_path / "clients" / "gtm-client-acme"
    ws.mkdir(parents=True)
    root = os.path.realpath(ws)
    return ws, root, claude_history.encode(root)


def test_remove_deletes_transcripts_side_files_prompts_and_settings_entry(tmp_path: Path) -> None:
    config = _config()
    ws, root, enc = _workspace(tmp_path)
    own = _session(enc, "s1", root)
    nested = _session(enc + "-decisions", "s2", root + "/decisions")
    # A sibling whose encoded name shares the prefix belongs to another company: kept.
    sibling = _session(enc + "-2", "s3", root + "-2")
    other = _session(claude_history.encode(str(tmp_path / "elsewhere")), "s4", str(tmp_path / "elsewhere"))
    settings = config / ".claude.json"
    settings.write_text(json.dumps({"projects": {root: {"allowedTools": []}, root + "-2": {}}, "theme": "dark"}))
    (config / "history.jsonl").write_text(
        json.dumps({"display": "draft acme copy", "project": root})
        + "\n"
        + json.dumps({"display": "other", "project": root + "-2"})
        + "\nnot json\n"
    )

    result = claude_history.remove(ws)

    assert (result.sessions, result.prompts, result.config_entries) == (2, 1, 1)
    assert result.config_error is None and not result.config_skipped
    assert (result.sessions_left, result.config_entries_left) == (0, 0)
    assert not own.exists() and not nested.exists() and sibling.exists() and other.exists()
    assert not own.parent.exists()  # emptied folder removed
    assert not (config / "file-history" / "s1").exists() and (config / "file-history" / "s3").exists()
    assert sorted(p.name for p in (config / "todos").iterdir()) == ["s3-agent-s3.json", "s4-agent-s4.json"]
    assert json.loads(settings.read_text()) == {"projects": {root + "-2": {}}, "theme": "dark"}
    assert (config / "history.jsonl").read_text().splitlines()[1:] == ["not json"]
    again = claude_history.remove(ws)
    assert (again.sessions, again.prompts, again.config_entries) == (0, 0, 0)


def test_each_transcript_is_judged_by_its_cwd(tmp_path: Path) -> None:
    ws, root, enc = _workspace(tmp_path)
    # Same encoded folder as a different real path ("a-b" vs "a/b"): only the workspace's transcript goes.
    mixed_folder = enc
    mine = _session(mixed_folder, "m1", str(tmp_path / "x"), root)  # moved into the workspace mid-session
    theirs = _session(mixed_folder, "t1", root.replace("gtm-client-acme", "gtm/client/acme"))
    no_cwd_exact = _session(enc, "n1", None)
    no_cwd_prefix = _session(enc + "-old", "n2", None)

    result = claude_history.remove(ws)

    assert not mine.exists() and not no_cwd_exact.exists()
    assert theirs.exists() and no_cwd_prefix.exists()
    assert result.sessions == 2 and result.sessions_left == 1  # the prefix one can't be told apart


def test_symlinked_workspace_is_found_by_every_spelling(tmp_path: Path) -> None:
    real = tmp_path / "real" / "gtm-client-acme"
    real.mkdir(parents=True)
    (tmp_path / "link").symlink_to(tmp_path / "real")
    ws = tmp_path / "link" / "gtm-client-acme"
    via_link = _session(claude_history.encode(os.path.abspath(ws)), "l1", os.path.abspath(ws))
    via_real = _session(claude_history.encode(os.path.realpath(real)), "r1", os.path.realpath(real))

    assert claude_history.remove(ws).sessions == 2
    assert not via_link.exists() and not via_real.exists()


def test_settings_left_alone_while_claude_code_runs(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    config = _config()
    ws, root, _ = _workspace(tmp_path)
    (config / ".claude.json").write_text(json.dumps({"projects": {root: {}}}))
    monkeypatch.setenv("GTM_TEST_PROCESSES", json.dumps([[4242, str(tmp_path / "elsewhere")]]))

    result = claude_history.remove(ws)

    assert result.config_skipped and result.config_entries == 0 and result.config_entries_left == 1
    assert json.loads((config / ".claude.json").read_text()) == {"projects": {root: {}}}


def test_sessions_in_finds_processes_inside_the_workspace(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    ws, root, _ = _workspace(tmp_path)
    procs = [[1, root], [2, root + "/decisions"], [3, root + "-2"], [4, "/"]]
    monkeypatch.setenv("GTM_TEST_PROCESSES", json.dumps(procs))
    assert claude_history.sessions_in(ws) == [1, 2]
    # Outside the test suite the override is ignored.
    monkeypatch.delenv("GTM_TEST_CLOCK")
    assert all(isinstance(pid, int) for pid, _ in claude_history.claude_processes())


def test_looks_like_claude() -> None:
    assert claude_history._looks_like_claude(["claude", "--resume"])
    assert claude_history._looks_like_claude(["node", "/usr/lib/node_modules/@anthropic-ai/claude-code/cli.js"])
    assert not claude_history._looks_like_claude(["python3", "cli.js"])
    assert not claude_history._looks_like_claude(["vim", "notes.txt"])


def test_unreadable_settings_file_is_reported(tmp_path: Path) -> None:
    (_config() / ".claude.json").write_text("{not json")
    result = claude_history.remove(tmp_path / "ws")
    assert result.sessions == 0 and result.config_error and ".claude.json" in result.config_error


def test_default_locations_use_the_home_folder(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("CLAUDE_CONFIG_DIR")
    assert claude_history.config_dir().name == ".claude"
    assert claude_history.config_file().name == ".claude.json"
    assert claude_history.config_file().parent == claude_history.config_dir().parent


def test_odd_files_in_claude_codes_folders(tmp_path: Path) -> None:
    config = _config()
    ws, root, enc = _workspace(tmp_path)
    transcript = _session(enc, "s1", root)
    with transcript.open("a") as fh:
        fh.write("not json\n[1, 2]\n")
    (config / "projects" / "stray-file").write_text("x")
    (config / "session-env").mkdir()
    (config / "session-env" / "s1").write_text("a file, not a folder")
    (config / "debug").mkdir()
    (config / "debug" / "s1-run").mkdir()
    (config / ".claude.json").write_text(json.dumps({"projects": ["not", "a", "map"]}))
    result = claude_history.remove(ws)
    assert result.sessions == 1 and result.config_entries == 0
    assert not (config / "session-env" / "s1").exists() and not (config / "debug" / "s1-run").exists()


def test_no_process_list_on_other_systems(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("GTM_TEST_PROCESSES", raising=False)
    monkeypatch.setattr(claude_history, "Path", lambda _: tmp_path / "no-proc")
    monkeypatch.setattr(claude_history.sys, "platform", "win32")
    assert claude_history.claude_processes() == []


def test_process_list_is_read_from_proc(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # A fake /proc, so the result doesn't depend on what is running on the machine.
    monkeypatch.delenv("GTM_TEST_PROCESSES", raising=False)
    proc = tmp_path / "proc"
    for pid, argv in (("101", b"claude\0--resume\0"), ("102", b"vim\0notes.txt\0")):
        (proc / pid).mkdir(parents=True)
        (proc / pid / "cmdline").write_bytes(argv)
        (proc / pid / "cwd").symlink_to(tmp_path)
    (proc / "self").mkdir()
    monkeypatch.setattr(claude_history, "Path", lambda _: proc)
    assert claude_history.claude_processes() == [(101, str(tmp_path))]
