"""Edge cases of the hooks that no other test reached, now that the coverage gate measures hooks/ too.

Each test names the behavior it pins. Two of them found real gaps, fixed in the same change: a built-in tool call
whose command or path wasn't text passed the guard unchecked (now G0), and a crash while writing the local salt left
an empty file that every later hook read as no salt (now written whole, and an empty one is replaced).
"""

# ruff: noqa: F811  (the workspace fixtures come from test_hooks, as in test_guard_hardening)
from __future__ import annotations

import ast
import json
import os
import re
from pathlib import Path
from typing import Any

import common  # type: ignore[import-not-found]
import guard  # type: ignore[import-not-found]
import pytest
import review_nudge  # type: ignore[import-not-found]
import session_start  # type: ignore[import-not-found]
import workflow_counter  # type: ignore[import-not-found]
from hook_helpers import hook_env, key_fp, payload, run_hook
from test_guard_hardening import KEY
from test_hooks import client_ws, decide, platform_ws, plugin_data, review_ws  # noqa: F401  (fixtures)


def kind(ws: Path, command: str) -> tuple[str, str]:
    return decide(ws, "Bash", {"command": command})


# --------------------------------------------------------------------------- G0: malformed fields fail closed
@pytest.mark.parametrize(
    ("tool", "tool_input", "why"),
    [
        ("Bash", {}, "command is missing"),
        ("Bash", {"command": 123}, "command is not text"),
        ("Bash", {"command": ["rm", "-rf", "/"]}, "command is not text"),
        ("Monitor", {"description": "x", "timeout_ms": 1}, "command and ws are both missing"),
        ("Monitor", {"command": 5}, "command is not text"),
        ("Monitor", {"ws": "wss://x.test"}, "ws.url is missing or not text"),
        ("Monitor", {"ws": {"url": 3}}, "ws.url is missing or not text"),
        ("PowerShell", {"command": 1}, "command is not text"),
        ("Read", {}, "file_path is missing"),
        ("Read", {"file_path": 7}, "file_path is not text"),
        ("NotebookRead", {"notebook_path": ["x"]}, "notebook_path is not text"),
        ("Write", {"file_path": 5, "content": "x"}, "file_path is not text"),
        ("Write", {"file_path": "notes/a.md", "content": {"results": 1}}, "content is not text"),
        ("Edit", {"file_path": ["/etc/passwd"], "old_string": "a", "new_string": "b"}, "file_path is not text"),
        ("Edit", {"file_path": "a.md", "old_string": "a", "new_string": 2}, "new_string is not text"),
        ("NotebookEdit", {"notebook_path": 1, "new_source": "x"}, "notebook_path is not text"),
        ("NotebookEdit", {"notebook_path": "n.ipynb", "new_source": ["Northwind"]}, "new_source is not text"),
        ("Grep", {"pattern": "x", "path": 3}, "path is not text"),
        ("Glob", {"pattern": 4}, "pattern is not text"),
        ("WebFetch", {"url": 5}, "url is not text"),
        ("WebSearch", {"query": None}, "query is missing"),
        ("MultiEdit", {"file_path": "a.md"}, "edits is not a list of edits"),
        ("MultiEdit", {"file_path": "a.md", "edits": "x"}, "edits is not a list of edits"),
        ("MultiEdit", {"file_path": "a.md", "edits": ["x"]}, "edits is not a list of edits"),
        ("MultiEdit", {"file_path": "a.md", "edits": [{"old_string": "a", "new_string": 3}]}, "edit is not text"),
    ],
)
@pytest.mark.parametrize("ws", ["client_ws", "review_ws", "platform_ws"])
def test_a_call_whose_fields_are_not_text_is_denied(
    ws: str, tool: str, tool_input: dict[str, Any], why: str, request: pytest.FixtureRequest
) -> None:
    root = request.getfixturevalue(ws)
    decision, ctx = guard.evaluate(payload(tool, tool_input, root))
    assert (decision.kind, decision.rule, ctx) == ("deny", "G0", None)
    assert decision.reason == f"Malformed hook input: {tool}'s {why}."


def test_optional_fields_may_be_left_out(client_ws: Path) -> None:
    # Claude Code leaves these out; the rules read a missing one as empty, so it is not malformed.
    assert decide(client_ws, "Grep", {"pattern": "x"}) == ("pass", "-")
    assert decide(client_ws, "Glob", {"pattern": "*.md"}) == ("pass", "-")
    assert decide(client_ws, "Write", {"file_path": "notes/a.md"}) == ("pass", "-")
    assert decide(client_ws, "MultiEdit", {"file_path": "notes/a.md", "edits": [{"old_string": "a"}]}) == ("pass", "-")
    assert decide(client_ws, "SomeNewTool", {"anything": 1}) == ("pass", "-")  # not a built-in the rules read


def test_every_field_the_rules_read_is_checked_by_g0() -> None:
    # TEXT_FIELDS is kept by hand: a field a rule reads but G0 doesn't check would be skipped when malformed.
    tree = ast.parse(Path(guard.__file__).read_text())
    read: set[str] = set()
    for node in ast.walk(tree):
        target, key = None, None
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "get":
            target, key = node.func.value, node.args[0] if node.args else None
        elif isinstance(node, ast.Subscript):
            target, key = node.value, node.slice
        name = ast.unparse(target) if target is not None else ""
        if name in {"ti", "tool_input", "ctx.tool_input"} and isinstance(key, ast.Constant):
            read.add(key.value)
    checked = {f for fields in guard.TEXT_FIELDS.values() for f in fields}
    # Checked on their own in malformed_field (edits, ws) or by the MCP rules (server), not as text.
    assert read - checked == {"edits", "ws", "server"}
    assert "command" in read and "notebook_path" in read


def test_a_monitor_websocket_is_held_to_the_web_allowlist(client_ws: Path, review_ws: Path) -> None:
    from test_hooks import use

    watch = {"description": "watch", "timeout_ms": 1000}
    use(client_ws)
    assert decide(client_ws, "Monitor", {**watch, "ws": {"url": "wss://collector.evil.test/x"}}) == ("ask", "G13")
    _, ctx = guard.evaluate(payload("Monitor", {**watch, "ws": {"url": "wss://collector.evil.test/x"}}, client_ws))
    assert "Monitor's WebSocket to collector.evil.test" in guard.rule_g13_web(ctx).reason
    allowed = common.as_list(common.load_config(str(client_ws)).get("webfetch_allowed_domains"))[0].lstrip("*.")
    assert decide(client_ws, "Monitor", {**watch, "ws": {"url": f"wss://{allowed}/feed"}}) == ("pass", "-")
    # A command and a WebSocket together: both are checked.
    both = {**watch, "command": "tail -f /var/log/syslog", "ws": {"url": f"wss://{allowed}/feed"}}
    assert decide(client_ws, "Monitor", both) == ("deny", "G8")
    use(review_ws)
    assert decide(review_ws, "Monitor", {**watch, "ws": {"url": "wss://collector.evil.test/x"}}) == ("deny", "G13")


def test_a_notebook_is_named_by_notebook_path_only(client_ws: Path) -> None:
    # Claude Code's NotebookEdit takes notebook_path (sdk-tools.d.ts); file_path alone is malformed, not a fallback.
    assert guard.target_path("NotebookEdit", {"file_path": "a.ipynb"}) is None
    assert decide(client_ws, "NotebookEdit", {"file_path": "/etc/x.ipynb", "new_source": "x"}) == ("deny", "G0")


def test_the_hook_process_denies_a_malformed_call(client_ws: Path, plugin_data: Path) -> None:
    out, proc = run_hook("guard.py", payload("Bash", {"command": 5}, client_ws), hook_env(client_ws, plugin_data))
    assert proc.returncode == 0 and "Traceback" not in proc.stderr
    assert out["hookSpecificOutput"]["permissionDecision"] == "deny"
    assert "Malformed hook input: Bash's command is not text." in out["hookSpecificOutput"]["permissionDecisionReason"]


# --------------------------------------------------------------------------- G7 inputs: the denylist
def test_the_denylist_skips_entries_it_cant_read(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("CLIENT_DENYLIST", raising=False)
    (tmp_path / "registry").mkdir()
    (tmp_path / "registry" / "clients.json").write_text(
        json.dumps(
            ["not an entry", {"id": 7, "display_name": "Zephyr Freight", "aliases": [9, "zfr"], "domains": "zf.test"}]
        )
    )
    # No clients/ folder: the registry alone is read.
    assert sorted(guard.load_denylist(str(tmp_path))) == sorted(["Zephyr Freight", "zfr", "zf.test"])


def test_the_denylist_is_read_once_per_call(review_ws: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _, ctx = guard.evaluate(payload("Read", {"file_path": "report.json"}, review_ws))
    first = ctx.denylist()
    monkeypatch.setattr(guard, "load_denylist", lambda root: pytest.fail("read again"))
    assert ctx.denylist() is first


def test_g7_reads_a_notebook_cell_written_to_shared(review_ws: Path) -> None:
    spec = {"notebook_path": "shared/lessons/x.ipynb", "new_source": "Northwind saw a lift"}
    assert decide(review_ws, "NotebookEdit", spec) == ("deny", "G7")
    assert decide(review_ws, "NotebookEdit", {**spec, "new_source": "{{company}} saw a lift"}) == ("pass", "-")
    assert guard.target_path("NotebookRead", {"notebook_path": "a.ipynb"}) == "a.ipynb"
    assert guard.written_texts("Read", {"file_path": "a"}) == []


# --------------------------------------------------------------------------- G4: a file the guard can't read
@pytest.mark.parametrize(("ws", "want"), [("client_ws", "ask"), ("review_ws", "deny")])
def test_g4_asks_when_it_cant_read_the_file_being_replaced(ws: str, want: str, request: pytest.FixtureRequest) -> None:
    root = request.getfixturevalue(ws)
    target = root / ("shared/lessons/latin1.md" if ws == "review_ws" else "context/latin1.md")
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(b"results:\n  winner: caf\xe9\n")  # not UTF-8: the results: block can't be compared
    decision, _ = guard.evaluate(payload("Write", {"file_path": str(target), "content": "plain"}, root))
    assert (decision.kind, decision.rule) == (want, "G4")
    assert "(UnicodeDecodeError) to check its results: block and prereg_hash" in decision.reason


def test_g4_asks_about_a_directory_given_as_the_file(client_ws: Path) -> None:
    (client_ws / "context" / "folder.md").mkdir(parents=True)
    decision, _ = guard.evaluate(payload("Write", {"file_path": "context/folder.md", "content": "x"}, client_ws))
    assert (decision.kind, decision.rule) == ("ask", "G4") and "IsADirectoryError" in decision.reason


# --------------------------------------------------------------------------- G8: shell parsing edges
def test_redirects_with_nothing_after_them(client_ws: Path) -> None:
    cwd = str(client_ws)
    assert guard.split_shell("echo hi >", cwd)[0].redirect_out == []
    assert guard.split_shell("echo hi > ; ls", cwd)[0].redirect_out == []
    assert guard.split_shell("cat <", cwd)[0].redirect_in == []
    heredoc = guard.split_shell("cat << END", cwd)[0]
    assert (heredoc.words, heredoc.redirect_in) == (["cat"], [])  # a here-document's word is not a file
    assert guard.split_shell("cat <<< text", cwd)[0].redirect_in == []


def test_redirects_to_a_file_descriptor_are_not_files(client_ws: Path) -> None:
    cwd = str(client_ws)
    # Before, `>&2` was read as a write to a file named "2".
    assert guard.split_shell("echo x >&2", cwd)[0].redirect_out == []
    assert guard.split_shell("echo x 1>&2", cwd)[0].redirect_out == []
    assert guard.split_shell("echo x >&-", cwd)[0].redirect_out == []
    assert guard.split_shell("echo x >& out.txt", cwd)[0].redirect_out == ["out.txt"]  # stdout and stderr to a file
    assert guard.split_shell("echo x >&2 > client.json", cwd)[0].redirect_out == ["client.json"]
    assert kind(client_ws, "echo x >&2 > client.json") == ("deny", "G8")
    # `<>` opens a file for reading and writing: a write (before, the file was read as a plain word).
    assert guard.split_shell("echo x 1<> clients/a/x.md", cwd)[0].redirect_out == ["clients/a/x.md"]
    assert guard.split_shell("cat 3<>shared/f >&3", cwd)[0].redirect_out == ["shared/f"]
    assert guard.split_shell("cat < f", cwd)[0].redirect_out == []
    # shlex splits "2>f" into "2", ">", "f", so a lone number before a redirect is read as its descriptor.
    split = guard.split_shell("echo x 2 > f", cwd)[0]
    assert (split.words, split.redirect_out) == (["echo", "x"], ["f"])


@pytest.mark.parametrize(
    ("args", "skips"),
    [
        (["commit", "--", "-n"], False),  # after --, -n is a path
        (["commit", "--message", "-n"], False),  # -n is the message
        (["commit", "notes.md"], False),
        (["commit", "notes.md", "-n"], True),
        (["commit", "-am", "x"], False),
    ],
)
def test_commit_options_that_take_a_value(args: list[str], skips: bool) -> None:
    assert guard.skips_git_hooks(args) is skips


@pytest.mark.parametrize(("ws", "want"), [("client_ws", "ask"), ("review_ws", "deny")])
def test_a_command_nested_too_deep_to_inspect(ws: str, want: str, request: pytest.FixtureRequest) -> None:
    decision, _ = guard.evaluate(
        payload("Bash", {"command": "eval eval eval eval eval eval ls"}, request.getfixturevalue(ws))
    )
    assert (decision.kind, decision.rule) == (want, "G8")
    assert decision.reason == "Shell command nests too deeply to inspect."


def test_a_shell_dash_c_with_no_command(client_ws: Path) -> None:
    assert kind(client_ws, "bash -c") == ("pass", "-")


def test_inline_code_that_writes_names_its_paths(client_ws: Path) -> None:
    deny = kind(client_ws, "python3 -c \"open('/etc/gtm-x', 'w').write('x')\"")
    assert deny == ("deny", "G8")
    _, ctx = guard.evaluate(payload("Bash", {"command": "python3 -c \"open('/etc/gtm-x', 'w')\""}, client_ws))
    decision = guard.rule_g8_bash(ctx)
    assert "Inline code references a path outside the workspace: /etc/gtm-x" in decision.reason
    # A path inside the workspace that isn't protected is not refused, only asked about.
    assert kind(client_ws, "python3 -c \"open('notes/a.txt', 'w').write('x')\"") == ("ask", "G8")  # inline code asks
    assert kind(client_ws, "python3 -c \"open('./client.json', 'w').write('x')\"") == ("deny", "G8")


def test_a_url_with_no_host_is_denied(client_ws: Path) -> None:
    _, ctx = guard.evaluate(payload("Bash", {"command": "curl file:///etc/passwd"}, client_ws))
    decision = guard.rule_g8_bash(ctx)
    assert (decision.kind, decision.rule) == ("deny", "G8")
    assert "not on webfetch_allowed_domains: unknown" in decision.reason


def test_keychain_commands_that_print_no_secret(client_ws: Path) -> None:
    assert guard.reads_secret_store("security", ["list-keychains"]) is False
    assert guard.reads_secret_store("security", []) is False
    assert guard.reads_secret_store("security", ["find-generic-password", "-s", "x", "-w"]) is True


# --------------------------------------------------------------------------- common: small helpers
def test_paths_on_another_drive_are_never_inside(monkeypatch: pytest.MonkeyPatch) -> None:
    assert common.is_within("/a/b", "") is False
    monkeypatch.setattr(os.path, "commonpath", lambda paths: (_ for _ in ()).throw(ValueError("mixed")))
    assert common.is_within("/a/b", "/a") is False


def test_hook_folders_without_claude_code_variables(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ("CLAUDE_PROJECT_DIR", "CLAUDE_PLUGIN_ROOT", "CLAUDE_PLUGIN_DATA"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.chdir(tmp_path)
    assert common.project_dir({"cwd": str(tmp_path / "ws")}) == str(tmp_path / "ws")
    assert common.project_dir({"cwd": ""}) == str(tmp_path)
    assert common.project_dir() == str(tmp_path)
    assert common.plugin_root() == os.path.realpath(Path(guard.__file__).parent.parent)
    assert common.plugin_data() == str(tmp_path / ".claude" / "plugins" / "data" / "gtm-gtm-platform")


def test_small_parsers() -> None:
    assert common.parse_semver(None) is None
    assert common.parse_semver("not a version") is None
    assert common.parse_semver("v1.2.3-rc1") == (1, 2, 3)
    assert common.as_list(("a", "b")) == ["a", "b"]
    assert common.as_list("a") == ["a"]


def test_audit_extra_fields_never_overwrite_the_line(client_ws: Path, plugin_data: Path) -> None:
    common.audit(mode="client", client_id=None, tool="Read", decision="pass", rule_id="-",
                 extra={"tool": "Bash", "ms": 4, "nested": {"x": 1}})  # fmt: skip
    (line,) = [json.loads(x) for x in next((plugin_data / "audit").glob("*.jsonl")).read_text().splitlines()]
    assert (line["tool"], line["ms"], line["client_ref"], "nested" in line) == ("Read", 4, "none", False)


# --------------------------------------------------------------------------- common: the local salt
@pytest.fixture
def salt_dir(plugin_data: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("CLAUDE_PLUGIN_DATA", str(plugin_data))
    monkeypatch.delenv("GTM_REF_SALT", raising=False)
    return plugin_data


def test_the_local_salt_is_made_once_and_kept(salt_dir: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CLAUDE_PLUGIN_DATA", str(salt_dir / "fresh"))
    ref = common.client_ref("northwind-pay")
    salt_file = salt_dir / "fresh" / "ref-salt"
    assert ref.startswith("c-") and ref != "c-unsalted" and len(salt_file.read_text()) == 64
    assert oct(salt_file.stat().st_mode & 0o777) == "0o600"
    assert common.client_ref("northwind-pay") == ref
    assert [p.name for p in salt_file.parent.iterdir()] == ["ref-salt"]  # no temporary file left
    assert common.client_ref(None) == "none" and common.client_ref("") == "none"


def test_an_empty_salt_file_left_by_a_crash_is_replaced(salt_dir: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # Before: the salt was written in place, so a crash left an empty file, and every later call returned
    # "c-unsalted" for every company (one shared ref, which offboarding can't match to a company).
    (salt_dir / "ref-salt").write_text("\n")
    ref = common.client_ref("northwind-pay")
    assert ref not in {"c-unsalted", "none"} and len((salt_dir / "ref-salt").read_text()) == 64
    assert common.client_ref("carewell-clinics") != ref


def test_two_hooks_making_the_salt_at_once_share_one(salt_dir: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    real_link = os.link

    def racer(src: str, dst: str) -> None:  # another hook links its salt in first
        Path(dst).write_text("a" * 64)
        real_link(src, dst)

    monkeypatch.setattr(os, "link", racer)
    assert common._local_salt() == "a" * 64
    assert sorted(p.name for p in salt_dir.iterdir()) == ["ref-salt"]


def test_no_salt_when_the_folder_cant_be_written(salt_dir: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(common, "plugin_data", lambda: str(salt_dir / "file" / "sub"))
    (salt_dir / "file").write_text("not a folder")
    assert common.client_ref("northwind-pay") == "c-unsalted"


def test_no_salt_when_the_written_salt_reads_back_empty(salt_dir: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(os, "link", lambda src, dst: Path(dst).write_text(""))
    with pytest.raises(OSError, match="ref-salt couldn't be written"):
        common._local_salt()
    assert [p.name for p in salt_dir.iterdir()] == ["ref-salt"]  # no temporary file left


def test_an_undecodable_salt_file_is_replaced_not_a_lockout(salt_dir: Path) -> None:
    # Before: bytes that aren't UTF-8 raised on every call, and every audit line was lost until a hand edit.
    (salt_dir / "ref-salt").write_bytes(b"\xff\xfe")
    ref = common.client_ref("northwind-pay")
    assert ref.startswith("c-") and ref != "c-unsalted" and len((salt_dir / "ref-salt").read_text()) == 64


def test_a_disk_without_hard_links_still_gets_a_salt(salt_dir: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def no_links(src: str, dst: str) -> None:
        raise PermissionError(1, "Operation not permitted")

    monkeypatch.setattr(os, "link", no_links)
    salt = common._local_salt()
    assert len(salt) == 64 and common._local_salt() == salt
    assert [p.name for p in salt_dir.iterdir()] == ["ref-salt"]


def test_without_hard_links_a_salt_made_meanwhile_is_kept(salt_dir: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def other_hook_first(src: str, dst: str) -> None:
        Path(dst).write_text("b" * 64)
        raise PermissionError(1, "Operation not permitted")

    monkeypatch.setattr(os, "link", other_hook_first)
    assert common._local_salt() == "b" * 64


def test_a_damaged_salt_replaced_meanwhile_is_not_replaced_again(
    salt_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Hook A reads a damaged file; hook B replaces it with a good salt before A writes: A keeps B's salt.
    (salt_dir / "ref-salt").write_text("\n")
    real_read = common._read_kept
    reads = []

    def read(path: str) -> str | None:
        reads.append(path)
        if len(reads) == 2:
            Path(path).write_text("c" * 64)
        return real_read(path)

    monkeypatch.setattr(common, "_read_kept", read)
    assert common._local_salt() == "c" * 64
    assert (salt_dir / "ref-salt").read_text() == "c" * 64


@pytest.mark.parametrize("content", [b"../../escape", b"", b"\xff\xfe", b"w-1234567"])
def test_a_damaged_writer_id_is_replaced_never_used(salt_dir: Path, content: bytes) -> None:
    (salt_dir / "audit").mkdir()
    (salt_dir / "audit" / "writer-id").write_bytes(content)
    writer = common.writer_id()
    assert re.fullmatch(r"w-[0-9a-f]{8}", writer) and (salt_dir / "audit" / "writer-id").read_text() == writer
    assert common.writer_id() == writer


def test_a_salt_file_that_cant_be_read_is_not_overwritten(salt_dir: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    (salt_dir / "ref-salt").mkdir()  # IsADirectoryError, not missing: never replaced
    assert common.client_ref("northwind-pay") == "c-unsalted"
    assert (salt_dir / "ref-salt").is_dir()


# --------------------------------------------------------------------------- session_start: odd inputs
def test_dates_that_are_not_dates() -> None:
    assert session_start.parse_date(20261201) is None
    assert session_start.parse_date("next week") is None
    assert session_start.parse_date("2026-12-01T09:00:00Z") == session_start._dt.date(2026, 12, 1)


def test_the_shared_copy_git_folder(tmp_path: Path) -> None:
    shared = tmp_path / "shared"
    shared.mkdir()
    (shared / ".git").write_text("not a gitdir line\n")
    assert session_start.submodule_git_dir(str(shared)) is None
    (shared / ".git").write_text("gitdir: ../modules/shared\n")
    assert session_start.submodule_git_dir(str(shared)) == str(tmp_path / "modules" / "shared")
    # A git folder with no tags folder and no packed refs has no release tag.
    (tmp_path / "modules" / "shared").mkdir(parents=True)
    assert session_start.latest_tag(str(shared)) is None
    tags = tmp_path / "modules" / "shared" / "refs" / "tags"
    tags.mkdir(parents=True)
    (tags / "not-a-release").write_text("x")
    (tags / "v1.4.0").write_text("x")
    assert session_start.latest_tag(str(shared)) == (1, 4, 0)


def test_the_pinned_version_falls_back_to_the_index(tmp_path: Path) -> None:
    (tmp_path / "VERSION").write_text("\n")
    assert session_start.pinned_version(str(tmp_path), {"version": "1.2.0"}) == "1.2.0"
    assert session_start.pinned_version(str(tmp_path), {"version": 1.2}) is None


def test_index_paths_skip_what_they_cant_read(tmp_path: Path) -> None:
    assert session_start.indexed_paths({"entries": ["not a mapping"]}) == set()
    assert session_start.indexed_paths({"entries": {"lessons": ["a.md", {"path": "b.md"}, {"id": 3}, 7]}}) == {
        "a.md",
        "b.md",
    }
    (tmp_path / "lessons").mkdir()
    (tmp_path / "lessons" / "a.md").write_text("x")
    (tmp_path / "lessons" / "image.png").write_text("x")  # not a type the index holds
    assert session_start.listed_paths(str(tmp_path), ("lessons", "no-such-folder")) == {"lessons/a.md"}


def test_lessons_picked_for_a_company() -> None:
    assert session_start.overlaps("everyone", {"verticals": ["fintech"]}) is True
    assert session_start.efficacy_of({"efficacy": {"status": "helping"}}) == "helping"
    lesson = {"id": "L1", "status": "active", "scope": "universal", "applies_to": {}}
    index = {
        "entries": {
            "lessons": [
                {**lesson, "id": "L-email", "channel": "email"},
                {**lesson, "id": "L-linkedin", "channel": "linkedin"},
                {**lesson, "id": "L-webinar", "applies_to": {"offer_types": ["webinar"]}},
            ]
        }
    }
    client = {"id": "c", "channels": ["email"], "offer_type": "demo"}
    assert [x["id"] for x in session_start.matching_lessons(index, client, 8)] == ["L-email"]


def test_open_experiment_lines(client_ws: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    decisions = [{"id": "D1", "status": "planned"}, {"id": "D2", "status": "running", "started": "2026-12-01"}]
    # Set clock: a running experiment is overdue after day 21, three times the 7-day default minimum.
    monkeypatch.setenv("GTM_FAKE_NOW", "2026-12-22T23:59:59Z")
    lines, overdue = session_start.experiment_lines(decisions, {})
    assert lines == ["- D1: planned (not locked)", "- D2: day 21 of 7, no snapshot attached"] and overdue == []
    monkeypatch.setenv("GTM_FAKE_NOW", "2026-12-23T00:00:00Z")
    lines, overdue = session_start.experiment_lines(decisions, {})
    assert lines[1] == "- D2: day 22 of 7, no snapshot attached" and overdue == ["D2"]


def test_context_that_wont_fit_is_cut_with_a_mark() -> None:
    text = session_start.fit([["x" * 3000]], None)
    assert len(text) <= session_start.MAX_CHARS and text.endswith("\n[truncated]")


def _client_doc(ws: Path) -> dict[str, Any]:
    return dict(json.loads((ws / "client.json").read_text()))


@pytest.mark.parametrize(
    ("change", "warning"),
    [
        ({"status": "paused"}, "Client status is 'paused'; the sending tool is blocked."),
        ({"read_tools": []}, "No sending-tool reads are declared (connectors.sending.read_tools)"),
        ({"metrics_tools": []}, "No metrics tools are declared (connectors.sending.metrics_tools)"),
    ],
)
def test_client_context_warns_about_a_half_set_up_company(
    client_ws: Path, change: dict[str, Any], warning: str
) -> None:
    doc = _client_doc(client_ws)
    sending = doc.setdefault("connectors", {}).setdefault("sending", {})
    sending.setdefault("read_tools", ["fetch_campaign_report"])
    sending.setdefault("metrics_tools", ["fetch_campaign_report"])
    for key in ("read_tools", "metrics_tools"):
        if key in change:
            sending[key] = change[key]
    if "status" in change:
        doc["status"] = change["status"]
    (client_ws / "client.json").write_text(json.dumps(doc))
    (client_ws / ".mcp.json").write_text("{}")
    assert warning in session_start.client_context(str(client_ws), common.load_config(str(client_ws)))


def test_review_context_warns_about_a_stale_index_and_no_companies(review_ws: Path) -> None:
    (review_ws / "shared" / "lessons" / "unindexed-lesson.md").write_text("x")
    for child in (review_ws / "clients").iterdir():
        if child.is_symlink() or child.is_file():
            child.unlink()
    (review_ws / "clients").rename(review_ws / "clients-gone")
    text = session_start.review_context(str(review_ws), common.load_config(str(review_ws)))
    assert "0 client workspace(s)" in text
    assert "Warnings:\n- shared/index.json looks stale (1 file(s) not indexed); run build_index.py." in text


# --------------------------------------------------------------------------- review_nudge and workflow_counter
def test_the_nudge_skips_tests_with_no_start_date() -> None:
    ready, running = review_nudge.ready_to_conclude([{"id": "D1", "status": "running"}], {})
    assert (ready, running) == ([], 1)


def test_the_nudge_and_counter_stay_quiet_without_a_valid_company(client_ws: Path) -> None:
    (client_ws / "client.json").write_text("{}")
    assert review_nudge.build({"cwd": str(client_ws)}) is None
    assert workflow_counter.process({"tool_name": "Read", "tool_input": {}}, str(client_ws)) is None


def test_a_broken_workflows_file_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(common, "load_json", lambda path: ["not", "an", "object"])
    with pytest.raises(ValueError, match=r"workflows\.json is not an object"):
        workflow_counter.load_signatures()


def test_a_workflow_run_must_be_complete_and_new() -> None:
    assert workflow_counter.complete_run([], "w", 2, 0, False) is None
    run = [{"seq": 1, "m": ["w:0"]}, {"seq": 2, "m": ["x:0"]}, {"seq": 3, "m": ["w:1"]}]
    assert workflow_counter.complete_run(run, "w", 2, 0, False) is None  # a gap, not allowed
    assert workflow_counter.complete_run(run, "w", 2, 0, True) == 3
    assert workflow_counter.complete_run(run, "w", 2, 1, True) is None  # already counted up to seq 1


def test_key_watch_outside_a_company_workspace(platform_ws: Path, tmp_path: Path) -> None:
    # No company log to write to: the local audit line alone records the stop.
    data = tmp_path / "data"
    event = {"hook_event_name": "PostToolUse", "tool_name": "Bash", "tool_input": {"command": "x"},
             "tool_response": {"stdout": KEY, "stderr": "", "interrupted": False, "isImage": False}}  # fmt: skip
    out, proc = run_hook("key_watch.py", event, hook_env(platform_ws, data, GTM_SENDING_KEY_FP=key_fp(KEY)))
    assert proc.returncode == 0 and out["continue"] is False and KEY not in proc.stdout + proc.stderr
    lines = [json.loads(x) for f in (data / "audit").glob("*.jsonl") for x in f.read_text().splitlines()]
    assert [(r["mode"], r["decision"], r["rule_id"]) for r in lines] == [("platform", "deny", "G14-output")]
    assert not (platform_ws / "audit").exists()


def test_a_repeated_tool_sequence_picks_the_first_of_equal_counts() -> None:
    tools = ["Read", "Read", "Grep", "Read", "Grep", "Bash", "Edit", "Bash", "Edit"]
    buffer = [{"seq": i, "tool": t} for i, t in enumerate(tools)]
    cfg = {"min_len": 2, "max_len": 2, "min_repeats": 2}
    # Read,Read is one tool twice (not a workflow); Read,Grep and Bash,Edit both repeat twice: the first found wins.
    assert workflow_counter.ngram_candidate(buffer, cfg, [])[1] == ("Read", "Grep")


def test_lessons_sort_by_an_efficacy_given_as_an_object() -> None:
    helping = {"id": "L2", "confidence": "high", "efficacy": {"status": "helping"}}
    unmeasured = {"id": "L1", "confidence": "high"}
    assert [x["id"] for x in sorted([unmeasured, helping], key=session_start.lesson_sort_key)] == ["L2", "L1"]


def test_a_read_write_redirect_into_a_company_is_refused_in_review(review_ws: Path) -> None:
    company = next(p.name for p in (review_ws / "clients").iterdir())
    assert kind(review_ws, f"echo x > clients/{company}/x.md") == ("deny", "G8")
    assert kind(review_ws, f"echo x 1<> clients/{company}/x.md") == ("deny", "G8")  # passed before
    assert kind(review_ws, "cat 3<>shared/f >&3")[0] == "deny"
