"""Audit 2026-12-17, pull request 3 (M3): the company's own audit log, chained, in its repository.

All names are fictional. The hooks run as subprocesses, the way Claude Code runs them.
"""

# ruff: noqa: F811  (the workspace fixtures come from test_hooks, as in test_guard_hardening)
from __future__ import annotations

import fcntl
import inspect
import json
import subprocess
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import common  # type: ignore[import-not-found]
import pytest
from hook_helpers import TEST_KEY, TEST_KEY_FP, hook_env, payload, run_hook
from test_hooks import client_ws, decide, platform_ws, plugin_data, review_ws  # noqa: F401  (fixtures)

from gtm.safety import audit_log
from gtm.setup import bootstrap

ENV = {"GTM_CLIENT": "northwind-pay", "GTM_SENDING_KEY_FP": TEST_KEY_FP, "GTM_FAKE_NOW": "2026-12-18T10:00:00Z"}
WRITER = "w-0000abcd"


def guard_call(ws: Path, data: Path, tool: str, tool_input: dict[str, Any], call: str, **env: str) -> dict[str, Any]:
    server = {"mcp_server": {"name": "sending", "source": "project"}} if tool.startswith("mcp__sending__") else {}
    event = payload(tool, tool_input, ws, tool_use_id=call, permission_mode="default", **server)
    out, proc = run_hook("guard.py", event, hook_env(ws, data, **env))
    assert proc.returncode == 0, proc.stderr
    return out


def after(ws: Path, data: Path, event: str, tool: str, call: str, response: Any = "ok", **env: str) -> dict[str, Any]:
    body = {"hook_event_name": event, "tool_name": tool, "tool_input": {}, "tool_use_id": call, "cwd": str(ws),
            "permission_mode": "default"}  # fmt: skip
    if event == "PermissionRequest":
        del body["tool_use_id"]  # Claude Code sends none with a permission prompt
    if event == "PostToolUse":
        body["tool_response"] = response
    script = "key_watch.py" if event == "PostToolUse" else "company_log.py"
    out, proc = run_hook(script, body, hook_env(ws, data, **env))
    assert proc.returncode == 0, proc.stderr
    return out


def lines(ws: Path) -> list[dict[str, Any]]:
    return [json.loads(x) for f in sorted((ws / "audit").glob("w-*/*.jsonl")) for x in f.read_text().splitlines()]


def chain_dir(ws: Path) -> Path:
    (found,) = (ws / "audit").glob("w-*")
    return found


# --------------------------------------------------------------------------- writing
def test_every_decision_prompt_and_outcome_is_chained(client_ws: Path, plugin_data: Path) -> None:
    guard_call(client_ws, plugin_data, "Read", {"file_path": str(client_ws / "client.json")}, "t1", **ENV)
    after(client_ws, plugin_data, "PostToolUse", "Read", "t1", **ENV)
    out = guard_call(client_ws, plugin_data, "mcp__sending__start_campaign", {}, "t2", **ENV)
    assert out["hookSpecificOutput"]["permissionDecision"] == "ask"
    after(client_ws, plugin_data, "PermissionRequest", "mcp__sending__start_campaign", "t2", **ENV)
    after(client_ws, plugin_data, "PostToolUse", "mcp__sending__start_campaign", "t2", **ENV)
    guard_call(client_ws, plugin_data, "mcp__sending__pause_campaign", {}, "t3", **ENV)  # asked, never ran
    guard_call(client_ws, plugin_data, "mcp__sending__add_leads", {}, "t5", **ENV)
    after(client_ws, plugin_data, "PostToolUseFailure", "mcp__sending__add_leads", "t5", **ENV)  # yes, then failed
    guard_call(client_ws, plugin_data, "Read", {"file_path": "/etc/hosts"}, "t4", **ENV)  # outside: denied
    recs = lines(client_ws)
    assert [r["seq"] for r in recs] == list(range(1, 10))
    assert [r["decision"] for r in recs] == ["pass", "ran", "ask", "prompted", "ran", "ask", "ask", "failed", "deny"]
    assert list(recs[0]) == list(common.COMPANY_FIELDS) and recs[0]["prev"] == common.CHAIN_START
    assert recs[0]["operator"] == "@alex-operator" and recs[0]["ts"] == "2026-12-18T10:00:00Z"
    assert {r["permission_mode"] for r in recs} == {"default"}
    assert [r["tool_use_id"] for r in recs] == ["t1", "t1", "t2", None, "t2", "t3", "t5", "t5", "t4"]
    assert recs[2]["call_ref"] == recs[3]["call_ref"] == recs[4]["call_ref"] != recs[0]["call_ref"]
    raw = (chain_dir(client_ws) / "2026-12.jsonl").read_text().splitlines()
    assert all(recs[i + 1]["prev"] == common.chain_hash(raw[i]) for i in range(8))
    assert "client.json" not in "".join(raw)  # no tool input recorded
    report = audit_log.verify(client_ws)
    assert report.problems == [] and report.warnings == [] and report.lines == 9
    assert (report.asked, report.prompted_ran, report.ran_unprompted, report.failed, report.not_run) == (3, 1, 0, 1, 1)
    assert report.denied == 1 and report.heads == {chain_dir(client_ws).name: (9, common.chain_hash(raw[-1]))}
    text = audit_log.summary(report)
    assert "3 calls asked for a yes: 1 ran after the operator was shown the prompt" in text
    assert "1 failed after the ask, 1 did not run" in text and f"9 lines, last line {common.chain_hash(raw[-1])}" in text


def test_an_ask_answered_without_a_prompt_is_counted_apart(client_ws: Path, plugin_data: Path) -> None:
    guard_call(client_ws, plugin_data, "mcp__sending__start_campaign", {}, "t1", **ENV)
    after(client_ws, plugin_data, "PostToolUse", "mcp__sending__start_campaign", "t1", **ENV)  # a rule answered
    report = audit_log.verify(client_ws)
    assert (report.prompted_ran, report.ran_unprompted) == (0, 1)


def test_no_company_log_outside_a_company_workspace(review_ws: Path, platform_ws: Path, plugin_data: Path) -> None:
    for ws in (review_ws, platform_ws):
        env = {"GTM_MODE": "review"} if ws == review_ws else {}
        guard_call(ws, plugin_data, "Read", {"file_path": str(ws / "x.md")}, "t1", **env)
        for event in ("PostToolUse", "PermissionRequest", "PostToolUseFailure"):
            after(ws, plugin_data, event, "Read", "t1", **env)
        assert not (ws / "audit").exists()


def test_other_events_and_bad_input_write_nothing(client_ws: Path, plugin_data: Path) -> None:
    after(client_ws, plugin_data, "Notification", "Read", "t1", **ENV)
    out, proc = run_hook("company_log.py", "not json", hook_env(client_ws, plugin_data, **ENV))
    assert proc.returncode == 0 and out == {} and "unreadable hook input" in proc.stderr
    assert lines(client_ws) == []


def test_a_run_line_is_written_without_a_sending_key(client_ws: Path, plugin_data: Path) -> None:
    after(client_ws, plugin_data, "PostToolUse", "Read", "t9", GTM_CLIENT="northwind-pay")  # key watch off
    assert [r["decision"] for r in lines(client_ws)] == ["ran"]


def test_key_in_output_is_logged_without_counting_as_a_denied_run(client_ws: Path, plugin_data: Path) -> None:
    out = after(client_ws, plugin_data, "PostToolUse", "Bash", "t1", {"stdout": TEST_KEY, "stderr": ""}, **ENV)
    assert out["continue"] is False
    assert [(r["decision"], r["rule_id"]) for r in lines(client_ws)] == [("ran", "-"), ("deny", "G14-output")]
    report = audit_log.verify(client_ws)
    assert report.problems == [] and report.key_removed == 1 and report.denied == 0


def test_a_failed_guard_still_logs_its_deny(client_ws: Path, plugin_data: Path) -> None:
    out = guard_call(client_ws, plugin_data, "Read", {}, "t1", GTM_GUARD_TEST_RAISE="1", **ENV)
    assert out["hookSpecificOutput"]["permissionDecision"] == "deny"
    assert [(r["decision"], r["rule_id"], r["tool_use_id"]) for r in lines(client_ws)] == [("deny", "G0", None)]


def test_a_failed_key_check_still_logs_the_run(client_ws: Path, plugin_data: Path) -> None:
    out, proc = run_hook("key_watch.py", "{}", hook_env(client_ws, plugin_data, GTM_KEY_WATCH_TEST_RAISE="1", **ENV))
    assert out["continue"] is False and proc.returncode == 0
    assert [(r["decision"], r["tool"]) for r in lines(client_ws)] == [("ran", "unknown"), ("deny", "unknown")]


def test_a_call_the_log_cant_record_is_asked_not_waved_through(client_ws: Path, plugin_data: Path) -> None:
    (plugin_data / "audit").mkdir()
    (plugin_data / "audit" / "writer-id").write_text(WRITER)
    (client_ws / "audit").mkdir(exist_ok=True)
    (client_ws / "audit" / WRITER).write_text("a file where the folder should be")
    out = guard_call(client_ws, plugin_data, "Read", {"file_path": str(client_ws / "client.json")}, "t1", **ENV)
    assert out["hookSpecificOutput"]["permissionDecision"] == "ask"
    assert "[gtm AUDIT] The company's audit log couldn't record this call" in out["hookSpecificOutput"][
        "permissionDecisionReason"]  # fmt: skip
    denied = guard_call(client_ws, plugin_data, "Read", {"file_path": "/etc/hosts"}, "t2", **ENV)
    assert denied["hookSpecificOutput"]["permissionDecision"] == "deny"  # a deny stays a deny


def test_parallel_tool_calls_keep_one_unbroken_chain(client_ws: Path, plugin_data: Path) -> None:
    def one(n: int) -> None:
        guard_call(client_ws, plugin_data, "Read", {"file_path": str(client_ws / "client.json")}, f"p{n}", **ENV)

    with ThreadPoolExecutor(max_workers=8) as pool:
        list(pool.map(one, range(24)))
    report = audit_log.verify(client_ws)
    assert report.problems == [] and report.lines == 24
    assert sorted(r["tool_use_id"] for r in lines(client_ws)) == sorted(f"p{n}" for n in range(24))


def test_two_computers_keep_separate_chains(client_ws: Path, plugin_data: Path, tmp_path: Path) -> None:
    other = tmp_path / "other-computer"
    other.mkdir()
    guard_call(client_ws, plugin_data, "Read", {}, "a1", **ENV)
    guard_call(client_ws, other, "Read", {}, "b1", **ENV)
    guard_call(client_ws, plugin_data, "Read", {}, "a2", **ENV)
    chains = sorted(p.name for p in (client_ws / "audit").iterdir())
    assert len(chains) == 2 and all(c.startswith("w-") for c in chains)
    report = audit_log.verify(client_ws)
    assert report.problems == [] and sorted(n for n, _ in report.heads.values()) == [1, 2]


def test_the_chain_continues_into_a_new_month_and_never_back(client_ws: Path, plugin_data: Path) -> None:
    guard_call(client_ws, plugin_data, "Read", {}, "t1", **ENV)
    guard_call(client_ws, plugin_data, "Read", {}, "t2", **{**ENV, "GTM_FAKE_NOW": "2027-01-01T00:00:01Z"})
    guard_call(client_ws, plugin_data, "Read", {}, "t3", **{**ENV, "GTM_FAKE_NOW": "2026-12-31T23:59:00Z"})  # clock back
    folder = chain_dir(client_ws)
    assert sorted(p.name for p in folder.iterdir()) == ["2026-12.jsonl", "2027-01.jsonl"]
    first = (folder / "2026-12.jsonl").read_text().splitlines()[0]
    january = [json.loads(x) for x in (folder / "2027-01.jsonl").read_text().splitlines()]
    assert january[0]["prev"] == common.chain_hash(first) and [r["tool_use_id"] for r in january] == ["t2", "t3"]
    assert audit_log.verify(client_ws).problems == []


@pytest.mark.parametrize("last", ["not json", '{"seq": "seven"}', "{}", '{"seq": 3, "ts": "x"', "\udcff"])
def test_a_damaged_last_line_is_recorded_as_a_break_and_logging_goes_on(
    client_ws: Path, plugin_data: Path, last: str
) -> None:
    guard_call(client_ws, plugin_data, "Read", {}, "t1", **ENV)
    month = chain_dir(client_ws) / "2026-12.jsonl"
    with month.open("ab") as fh:  # a crash mid-write: no newline at the end
        fh.write(last.encode("utf-8", "surrogateescape"))
    out = guard_call(client_ws, plugin_data, "Read", {"file_path": str(client_ws / "client.json")}, "t2", **ENV)
    assert out == {}  # decided as usual
    raw = month.read_bytes().split(b"\n")
    assert raw[1] == last.encode("utf-8", "surrogateescape")  # the damaged line is kept, now ended
    brk, nxt = json.loads(raw[2]), json.loads(raw[3])
    assert brk["decision"] == "break" and brk["prev"] == common.chain_hash(last) and nxt["seq"] == brk["seq"] + 1
    report = audit_log.verify(client_ws)
    assert report.problems == [] and report.lines == 4 and next(iter(report.heads.values()))[0] == 4
    assert any("the hooks recorded a break and went on" in w for w in report.warnings)
    assert any("line 2" in w for w in report.warnings)


def test_a_long_damaged_line_is_read_whole(tmp_path: Path, plugin_data: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CLAUDE_PLUGIN_DATA", str(plugin_data))
    monkeypatch.setattr(common, "_TAIL_BYTES", 16)
    common.company_audit(str(tmp_path), {"ts": "2026-12-01T00:00:00Z", "tool": "Read", "decision": "pass"})
    month = next((tmp_path / "audit").glob("w-*/2026-12.jsonl"))
    with month.open("a") as fh:
        fh.write("x" * 100 + "\n")
    common.company_audit(str(tmp_path), {"ts": "2026-12-01T00:00:01Z", "tool": "Read", "decision": "pass"})
    assert json.loads(month.read_text().splitlines()[2])["prev"] == common.chain_hash("x" * 100)
    assert audit_log.verify(tmp_path).problems == []


def test_writer_passes_over_an_empty_month(tmp_path: Path, plugin_data: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CLAUDE_PLUGIN_DATA", str(plugin_data))
    writer = common.writer_id()
    assert writer == common.writer_id()  # made once, then kept
    (tmp_path / "audit" / writer).mkdir(parents=True)
    (tmp_path / "audit" / writer / "2026-12.jsonl").write_text("")
    common.company_audit(str(tmp_path), {"ts": "2026-12-01T00:00:00Z", "tool": "Read", "decision": "pass"})
    assert json.loads((tmp_path / "audit" / writer / "2026-12.jsonl").read_text())["seq"] == 1


def test_a_tampered_writer_id_is_never_used(plugin_data: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CLAUDE_PLUGIN_DATA", str(plugin_data))
    (plugin_data / "audit").mkdir()
    (plugin_data / "audit" / "writer-id").write_text("../../escape")
    assert common.writer_id() != "../../escape"  # replaced with a new id (a new chain), no hand edit needed
    assert not (plugin_data.parent / "escape").exists()


def test_a_held_lock_gives_up_in_seconds(tmp_path: Path, plugin_data: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CLAUDE_PLUGIN_DATA", str(plugin_data))
    monkeypatch.setattr(common, "_LOCK_SECONDS", 0.1)
    common.writer_id()
    with (plugin_data / "audit" / "company.lock").open("a") as held:
        fcntl.flock(held, fcntl.LOCK_EX)
        with pytest.raises(TimeoutError, match="held the audit log"):
            common.company_audit(str(tmp_path), {"ts": "2026-12-01T00:00:00Z"})
        assert "TimeoutError" in str(common.company_record(str(tmp_path), {}, "Read", "pass", "-"))


# --------------------------------------------------------------------------- the assistant can't touch it
@pytest.mark.parametrize(
    ("tool", "tool_input"),
    [
        ("Write", {"file_path": f"audit/{WRITER}/2026-12.jsonl", "content": "x"}),
        ("Edit", {"file_path": f"audit/{WRITER}/2026-12.jsonl", "old_string": "a", "new_string": "b"}),
        ("Write", {"file_path": "Audit/README.md", "content": "x"}),
        ("Bash", {"command": f"echo x >> audit/{WRITER}/2026-12.jsonl"}),
        ("Bash", {"command": "rm -r audit"}),
        ("Bash", {"command": f"sed -i 1d audit/{WRITER}/2026-12.jsonl"}),
        ("Bash", {"command": f"git rm -q audit/{WRITER}/2026-12.jsonl"}),
    ],
)
def test_the_assistant_cant_change_the_log(client_ws: Path, tool: str, tool_input: dict[str, Any]) -> None:
    if "file_path" in tool_input:
        tool_input = {**tool_input, "file_path": str(client_ws / tool_input["file_path"])}
    assert decide(client_ws, tool, tool_input)[0] == "deny"


def test_the_assistant_can_read_it(client_ws: Path) -> None:
    assert decide(client_ws, "Bash", {"command": f"cat audit/{WRITER}/2026-12.jsonl"}) == ("pass", "-")


# --------------------------------------------------------------------------- checking
def write_log(ws: Path, recs: list[dict[str, Any]], month: str = "2026-12", writer: str = WRITER) -> list[str]:
    (ws / "audit" / writer).mkdir(parents=True, exist_ok=True)
    raw, prev = [], audit_log.CHAIN_START
    for n, rec in enumerate(recs, start=1):
        full = {"seq": n, "ts": f"{month}-01T00:00:00Z", "tool": "Read", "tool_use_id": f"t{n}", "call_ref": None,
                "decision": "pass",
                "rule_id": "-", "permission_mode": "default", "operator": "@alex-operator", **rec,
                "prev": prev}  # fmt: skip
        text = json.dumps(full, separators=(",", ":"))
        raw.append(text)
        prev = audit_log.chain_hash(text)
    (ws / "audit" / writer / f"{month}.jsonl").write_text("".join(x + "\n" for x in raw))
    return raw


def rewrite(ws: Path, raw: list[str]) -> None:
    (ws / "audit" / WRITER / "2026-12.jsonl").write_text("".join(x + "\n" for x in raw))


def test_an_intact_log_and_a_missing_one_pass(tmp_path: Path) -> None:
    assert audit_log.verify(tmp_path).problems == [] and audit_log.verify(tmp_path).lines == 0
    write_log(tmp_path, [{}, {}])
    assert audit_log.verify(tmp_path).problems == []


def _break_after_wrong_line(raw: list[str]) -> list[str]:
    return [raw[0], json.dumps({**json.loads(raw[1]), "decision": "break", "prev": "f" * 64}), raw[2]]


@pytest.mark.parametrize(
    ("change", "message"),
    [
        (lambda raw: [raw[0], raw[1].replace('"pass"', '"ask"'), raw[2]], "does not follow the line before it"),
        (lambda raw: [raw[0], raw[2]], "expected 2 (a line was added or removed)"),
        (lambda raw: [raw[1], raw[0], raw[2]], "line number 2, expected 1"),
        (lambda raw: [*raw, raw[2]], "expected 4"),
        (lambda raw: [raw[0], "not json", raw[2]], "line 2: not a JSON line"),
        (lambda raw: [raw[0], "[1]", raw[2]], "fields are not seq"),
        (lambda raw: [raw[0], raw[1].replace('"seq":2', '"seq":"2"'), raw[2]], "line 2: has no line number"),
        (lambda raw: [raw[0], raw[1].replace('"rule_id":"-",', ""), raw[2]], "fields are not seq"),
        (lambda raw: [raw[0], raw[1], raw[2].replace("2026-12-01", "2027-01-30")], "is after 2026-12"),
        (lambda raw: [raw[0], "", raw[2]], "line 2: not a JSON line"),
        (_break_after_wrong_line, "does not follow"),  # a break line must still follow the line before it
    ],
)
def test_a_changed_log_is_caught(tmp_path: Path, change: Any, message: str) -> None:
    raw = write_log(tmp_path, [{}, {}, {}])
    rewrite(tmp_path, change(raw))
    problems = audit_log.verify(tmp_path).problems
    assert any(message in p for p in problems), problems


def test_a_cut_off_line_with_no_break_after_it_and_stray_files_are_caught(tmp_path: Path) -> None:
    raw = write_log(tmp_path, [{}, {}])
    (tmp_path / "audit" / WRITER / "2026-12.jsonl").write_text(raw[0] + "\n" + raw[1][:20])
    (tmp_path / "audit" / WRITER / "notes.txt").write_text("x")
    (tmp_path / "audit" / "notes.txt").write_text("x")
    (tmp_path / "audit" / "README.md").write_text("allowed")
    problems = audit_log.verify(tmp_path).problems
    assert any("the last line is cut off" in p for p in problems)
    assert any(f"audit/{WRITER}/notes.txt: not part of the log" in p for p in problems)
    assert any("audit/notes.txt: not part of the log (only one folder per computer" in p for p in problems)


def test_a_month_that_cant_be_opened_is_reported(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    write_log(tmp_path, [{}])

    def refuse(_: Path) -> bytes:
        raise PermissionError("no")

    monkeypatch.setattr(Path, "read_bytes", refuse)
    assert audit_log.verify(tmp_path).problems == [f"audit/{WRITER}/2026-12.jsonl: can't be read (PermissionError)"]


def test_a_run_after_a_deny_is_caught(tmp_path: Path) -> None:
    write_log(tmp_path, [{"decision": "deny", "tool_use_id": "x"}, {"decision": "ran", "tool_use_id": "x"}])
    assert audit_log.verify(tmp_path).problems == ["tool call x ran after the guard denied it"]


def test_calls_without_an_id_are_counted_but_not_paired(tmp_path: Path) -> None:
    write_log(tmp_path, [{"decision": d, "tool_use_id": None} for d in ("ask", "prompted", "ran", "deny", "ran")])
    report = audit_log.verify(tmp_path)
    assert (report.asked, report.prompted_ran, report.denied, report.not_run, report.problems) == (1, 0, 1, 1, [])


def test_a_failed_call_that_ran_on_retry_counts_once(tmp_path: Path) -> None:
    write_log(tmp_path, [{"decision": d, "tool_use_id": "x"} for d in ("ask", "failed", "ran")])
    report = audit_log.verify(tmp_path)
    assert (report.ran_unprompted, report.failed, report.not_run) == (1, 0, 0)


def test_problems_are_capped(tmp_path: Path) -> None:
    (tmp_path / "audit" / WRITER).mkdir(parents=True)
    (tmp_path / "audit" / WRITER / "2026-12.jsonl").write_text("x\n" * 30)
    problems = audit_log.verify(tmp_path).problems
    assert len(problems) == audit_log.MAX_PROBLEMS + 1 and problems[-1] == "more problems not listed"


def test_the_check_command(client_ws: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert audit_log.main([str(tmp_path)]) == 2
    assert "not a company workspace" in capsys.readouterr().err
    raw = write_log(client_ws, [{"decision": "ask"}, {"decision": "ran", "tool_use_id": "t1"}])
    assert audit_log.main([str(client_ws)]) == 0
    assert "1 calls asked for a yes: 0 ran after the operator was shown the prompt, 1 ran with no prompt" in (
        capsys.readouterr().out)  # fmt: skip
    brk = {**json.loads(raw[1]), "seq": 3, "decision": "break", "prev": audit_log.chain_hash("cut")}
    rewrite(client_ws, [raw[0], "cut", json.dumps(brk, separators=(",", ":"))])
    assert audit_log.main([str(client_ws)]) == 0
    assert f"warning: audit/{WRITER}/2026-12.jsonl line 3: the line before was damaged" in capsys.readouterr().err
    rewrite(client_ws, [raw[1]])
    assert audit_log.main([str(client_ws)]) == 1
    err = capsys.readouterr().err
    assert f"error: audit/{WRITER}/2026-12.jsonl line 1" in err and "docs/runbooks/audit-log.md" in err


def test_writer_and_checker_agree() -> None:
    assert common.CHAIN_START == audit_log.CHAIN_START and common.COMPANY_FIELDS == audit_log.COMPANY_FIELDS
    assert common.COMPANY_AUDIT_DIR == audit_log.COMPANY_AUDIT_DIR
    assert inspect.getsource(common.chain_hash) == inspect.getsource(audit_log.chain_hash)


# --------------------------------------------------------------------------- committing
def git(ws: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(ws), *args], capture_output=True, text=True, check=True).stdout


def repo(ws: Path) -> Path:
    ws.mkdir(parents=True, exist_ok=True)
    git(ws, "init", "-q", "-b", "main")
    git(ws, "config", "user.name", "t")
    git(ws, "config", "user.email", "t@example.com")
    git(ws, "commit", "-q", "--allow-empty", "-m", "init")
    return ws


def test_start_commits_only_the_log_and_pins_its_end(tmp_path: Path) -> None:
    ws = repo(tmp_path / "ws")
    assert bootstrap.commit_audit(ws) is False  # no log yet
    raw = write_log(ws, [{}, {}])
    (ws / "notes.md").write_text("unfinished")
    assert bootstrap.commit_audit(ws) is True
    assert git(ws, "show", "--name-only", "--format=", "HEAD").split() == [f"audit/{WRITER}/2026-12.jsonl"]
    message = git(ws, "log", "-1", "--format=%B")
    assert message.startswith("chore: company audit log\n\n")
    assert f"{WRITER}: 2 lines, last line {audit_log.chain_hash(raw[1])}" in message
    assert "notes.md" in git(ws, "status", "--porcelain")
    assert bootstrap.commit_audit(ws) is False  # nothing new


def test_no_commit_outside_a_repository(tmp_path: Path) -> None:
    write_log(tmp_path, [{}])
    assert bootstrap.commit_audit(tmp_path) is False


def test_a_failed_commit_says_how_to_finish(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    ws = repo(tmp_path / "ws")
    write_log(ws, [{}])

    def fail(*_: Any, **__: Any) -> bool:
        raise bootstrap.BootstrapError("git failed")

    monkeypatch.setattr(bootstrap, "commit_file", fail)
    with pytest.raises(bootstrap.BootstrapError, match=r"(?s)audit log in .* was not committed.*-- audit"):
        bootstrap.commit_audit(ws)


def test_commit_audit_command(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    ws = repo(tmp_path / "ws")
    assert bootstrap.main(["commit-audit", str(ws)]) == 0
    assert capsys.readouterr().out.strip() == "current"
    write_log(ws, [{}])
    assert bootstrap.main(["commit-audit", str(ws)]) == 0
    assert capsys.readouterr().out.strip() == "committed"


def test_new_workspaces_explain_the_log() -> None:
    readme = Path(bootstrap.__file__).resolve().parents[2] / "templates" / "client-repo" / "audit" / "README.md"
    assert "gtm audit <company-id>" in readme.read_text()


# --------------------------------------------------------------------------- second review round
def test_an_empty_newest_month_continues_the_chain(client_ws: Path, plugin_data: Path) -> None:
    guard_call(client_ws, plugin_data, "Read", {}, "t1", **ENV)
    (chain_dir(client_ws) / "2027-01.jsonl").write_text("")  # a crash after the file was made, before its line
    guard_call(client_ws, plugin_data, "Read", {}, "t2", **{**ENV, "GTM_FAKE_NOW": "2027-01-02T00:00:00Z"})
    assert [r["seq"] for r in lines(client_ws)] == [1, 2]
    assert audit_log.verify(client_ws).problems == []


def test_a_break_after_lines_cut_at_the_tail_window_is_numbered_in_place(
    tmp_path: Path, plugin_data: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("CLAUDE_PLUGIN_DATA", str(plugin_data))
    for n in range(3):
        common.company_audit(str(tmp_path), {"ts": f"2026-12-01T00:00:0{n}Z", "tool": "Read", "decision": "pass"})
    month = next((tmp_path / "audit").glob("w-*/2026-12.jsonl"))
    with month.open("a") as fh:
        fh.write("bad one\nbad two\n")
    common.company_audit(str(tmp_path), {"ts": "2026-12-01T00:00:09Z", "tool": "Read", "decision": "pass"})
    recs = [json.loads(x) for x in month.read_text().splitlines() if x.startswith("{")]
    assert [(r["seq"], r["decision"]) for r in recs[-2:]] == [(6, "break"), (7, "pass")]
    report = audit_log.verify(tmp_path)
    assert report.problems == [] and next(iter(report.heads.values()))[0] == 7


def test_a_tail_of_only_damaged_lines_is_numbered_from_them(
    tmp_path: Path, plugin_data: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("CLAUDE_PLUGIN_DATA", str(plugin_data))
    folder = tmp_path / "audit" / common.writer_id()
    folder.mkdir(parents=True)
    (folder / "2026-12.jsonl").write_text("junk\n" + "[" * 100_000 + "\n")  # deep nesting: not a line either
    common.company_audit(str(tmp_path), {"ts": "2026-12-01T00:00:00Z", "tool": "Read", "decision": "pass"})
    recs = [json.loads(x) for x in (folder / "2026-12.jsonl").read_text().splitlines()[2:]]
    assert [(r["seq"], r["decision"]) for r in recs] == [(3, "break"), (4, "pass")]
    report = audit_log.verify(tmp_path)
    assert report.problems == [] and len(report.warnings) == 3


@pytest.mark.parametrize("next_month", [False, True])
def test_a_tail_window_of_only_damaged_lines_counts_from_the_last_good_line(
    tmp_path: Path, plugin_data: Path, monkeypatch: pytest.MonkeyPatch, next_month: bool
) -> None:
    monkeypatch.setenv("CLAUDE_PLUGIN_DATA", str(plugin_data))
    for n in range(3):
        common.company_audit(str(tmp_path), {"ts": f"2026-12-01T00:00:0{n}Z", "tool": "Read", "decision": "pass"})
    folder = next((tmp_path / "audit").glob("w-*"))
    damaged = folder / ("2027-01.jsonl" if next_month else "2026-12.jsonl")
    with damaged.open("a") as fh:
        fh.write("bad one\nbad two\nbad three\n")
    monkeypatch.setattr(common, "_TAIL_BYTES", 20)  # the read window holds only damaged lines
    common.company_audit(str(tmp_path), {"ts": damaged.name[:7] + "-01T00:00:09Z", "tool": "Read", "decision": "pass"})
    recs = [json.loads(x) for x in damaged.read_text().splitlines() if x.startswith("{")]
    assert [(r["seq"], r["decision"]) for r in recs[-2:]] == [(7, "break"), (8, "pass")]
    report = audit_log.verify(tmp_path)
    assert report.problems == [] and next(iter(report.heads.values()))[0] == 8


def test_a_break_with_nothing_damaged_before_it_is_an_error(tmp_path: Path) -> None:
    write_log(tmp_path, [{}, {"decision": "break"}])
    assert any("a break line with no damaged line just before it" in p for p in audit_log.verify(tmp_path).problems)


def test_a_call_asked_twice_counts_once(tmp_path: Path) -> None:
    write_log(tmp_path, [{"decision": d, "tool_use_id": "x"} for d in ("ask", "ask", "ran")])
    report = audit_log.verify(tmp_path)
    assert (report.asked, report.ran_unprompted, report.not_run) == (1, 1, 0)


def test_prompts_the_guard_didnt_ask_for_are_counted(tmp_path: Path) -> None:
    write_log(tmp_path, [{"decision": "pass", "call_ref": "aa"}, {"decision": "prompted", "tool_use_id": None,
                                                                  "call_ref": "aa"}])  # fmt: skip
    assert audit_log.verify(tmp_path).other_prompts == 1


def test_the_call_fingerprint_ignores_key_order_and_needs_a_tool() -> None:
    one = common.call_ref({"tool_name": "Bash", "tool_input": {"a": 1, "b": 2}})
    assert one == common.call_ref({"tool_name": "Bash", "tool_input": {"b": 2, "a": 1}}) and len(one) == 16
    assert common.call_ref({"tool_input": {}}) is None


def test_the_writer_id_appears_whole(plugin_data: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CLAUDE_PLUGIN_DATA", str(plugin_data))
    (plugin_data / "audit").mkdir()
    (plugin_data / "audit" / "writer-id").write_text("w-12345678")
    assert common.writer_id() == "w-12345678"  # an existing id is kept
    (plugin_data / "audit" / "writer-id").unlink()
    with ThreadPoolExecutor(max_workers=8) as pool:
        ids = set(pool.map(lambda _: common.writer_id(), range(16)))
    assert len(ids) == 1 and sorted(p.name for p in (plugin_data / "audit").iterdir()) == ["writer-id"]


def test_accepting_problems_turns_them_into_warnings(client_ws: Path, capsys: pytest.CaptureFixture[str]) -> None:
    raw = write_log(client_ws, [{}, {}, {}])
    rewrite(client_ws, [raw[0], raw[2]])
    assert audit_log.main([str(client_ws), "--accept", " "]) == 2
    assert "--accept needs a reason" in capsys.readouterr().err
    assert audit_log.main([str(client_ws), "--accept", "merge conflict on 18 Dec"]) == 0
    out = capsys.readouterr()
    assert "accepted 2 problem(s)" in out.out and "accepted earlier: merge conflict on 18 Dec" in out.err and "(accepted 20" in out.err
    assert audit_log.main([str(client_ws)]) == 0
    rewrite(client_ws, [raw[0], raw[2].replace('"pass"', '"ask"')])  # a new change is still an error
    assert audit_log.main([str(client_ws)]) == 1


@pytest.mark.parametrize("content", ["not json", "[1]", '{"x": 1}'])
def test_a_bad_accepted_file_is_an_error(tmp_path: Path, content: str) -> None:
    write_log(tmp_path, [{}])
    (tmp_path / "audit" / "accepted.json").write_text(content)
    assert any("accepted.json" in p for p in audit_log.verify(tmp_path).problems)


def test_a_damaged_log_is_committed_with_a_warning(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    ws = repo(tmp_path / "ws")
    raw = write_log(ws, [{}, {}])
    rewrite(ws, [raw[1]])
    assert bootstrap.commit_audit(ws) is True
    assert "check: 2 problem(s), see gtm audit" in git(ws, "log", "-1", "--format=%B")
    assert "fails its check: run gtm audit" in capsys.readouterr().err


@pytest.mark.parametrize(
    ("command", "asks"),
    [
        ("git reset --hard", True),
        ("git reset --hard HEAD~1", True),
        ("git stash", True),
        ("git stash push -m x", True),
        ("git checkout .", True),
        ("git checkout -f main", True),
        ("git restore .", True),
        ("git clean -fd", True),
        ("git reset HEAD notes.md", False),
        ("git stash list", False),
        ("git checkout main", False),
        ("git clean -n", False),
    ],
)
def test_git_commands_that_can_drop_uncommitted_lines_ask(client_ws: Path, command: str, asks: bool) -> None:
    assert (decide(client_ws, "Bash", {"command": command}) == ("ask", "G8")) is asks, command


def test_a_failed_read_with_no_sending_key_is_reported(client_ws: Path, plugin_data: Path) -> None:
    env = hook_env(client_ws, plugin_data, GTM_CLIENT="northwind-pay", GTM_KEY_WATCH_TEST_RAISE="1")
    out, proc = run_hook("key_watch.py", "{}", env)
    assert out == {} and "unreadable hook input: RuntimeError" in proc.stderr


@pytest.mark.parametrize(
    "command",
    [
        "gtm audit northwind-pay --accept 'looked into it'",
        "gtm audit --accept=ok",
        'GTM_X=1 gtm audit northwind-pay "--accept" ok',
        "~/gtm/cli/gtm audit northwind-pay --acc ok",
        "python3 scripts/audit_log.py . --accept ok",
        "python3 -m gtm.safety.audit_log . --accept ok",
        "bash -c 'gtm audit northwind-pay --accept ok'",
        "true && g\\tm au\\dit . --ac\\cept ok",
    ],
)
def test_the_assistant_cannot_accept_audit_problems(client_ws: Path, command: str) -> None:
    assert decide(client_ws, "Bash", {"command": command}) == ("deny", "G4"), command


def test_checking_the_audit_log_is_still_allowed(client_ws: Path, platform_ws: Path) -> None:
    assert decide(client_ws, "Bash", {"command": "gtm audit northwind-pay"})[0] != "deny"
    assert decide(platform_ws, "Bash", {"command": "python3 scripts/audit_log.py x --accept ok"}) != ("deny", "G4")


def test_accept_takes_no_abbreviation(client_ws: Path, capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as exit_info:
        audit_log.main([str(client_ws), "--acc", "ok"])
    assert exit_info.value.code == 2 and "unrecognized arguments" in capsys.readouterr().err
    assert not (client_ws / "audit" / "accepted.json").exists()
