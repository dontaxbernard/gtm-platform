"""The company's own audit log (engine audit 2026-12-17, M3).

In a company workspace the engine's hooks append to `audit/<writer>/YYYY-MM.jsonl`: the guard's decision before
each tool call it checks, `prompted` when Claude Code shows the operator a permission prompt, and `ran` or
`failed` after the tool. `<writer>` is one install of the engine (a random id), so each computer keeps its own
chain. Each line carries the SHA-256 of the line before it (`prev`) and a running number (`seq`), so an edited,
inserted or deleted line breaks the chain. This module checks every chain and counts what happened to each asked
call.

A `break` line is written by the hooks themselves when the last line was damaged (a crash mid-write): the chain
goes on from it, and the check reports it as a warning, not as a change.

The writer is `hooks/common.py` (`company_audit`); `chain_hash`, `CHAIN_START` and `COMPANY_FIELDS` are kept equal
to it (tests check).
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sys
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from gtm.core.util import utcnow, write_text

COMPANY_AUDIT_DIR = "audit"
CHAIN_START = "0" * 64
COMPANY_FIELDS = (
    "seq", "ts", "tool", "tool_use_id", "call_ref", "decision", "rule_id", "permission_mode", "operator", "prev"
)
ACCEPTED_FILE = "accepted.json"
MONTH_FILE = re.compile(r"([0-9]{4}-[0-9]{2})\.jsonl\Z")
WRITER_DIR = re.compile(r"w-[0-9a-f]{8}\Z")
MAX_PROBLEMS = 20


def chain_hash(line: str) -> str:
    """SHA-256 of one log line as written (without its newline): the next line's `prev`."""
    return hashlib.sha256(line.encode("utf-8", "surrogateescape")).hexdigest()


@dataclass
class Report:
    lines: int = 0
    asked: int = 0
    prompted_ran: int = 0
    ran_unprompted: int = 0
    other_prompts: int = 0
    failed: int = 0
    denied: int = 0
    key_removed: int = 0
    heads: dict[str, tuple[int, str]] = field(default_factory=dict)
    problems: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    keys: list[str] = field(default_factory=list)  # one per problem: its text and the line's hash
    accepted: dict[str, str] = field(default_factory=dict)  # key -> the operator's reason (gtm audit --accept)

    @property
    def not_run(self) -> int:
        return self.asked - self.prompted_ran - self.ran_unprompted - self.failed

    def problem(self, text: str, raw: str | None = None) -> None:
        key = text if raw is None else f"{text} [{chain_hash(raw)}]"
        if key in self.accepted:
            self.warnings.append(f"{text} (accepted earlier: {self.accepted[key]})")
            return
        self.keys.append(key)
        if len(self.problems) < MAX_PROBLEMS:
            self.problems.append(text)
        elif len(self.problems) == MAX_PROBLEMS:
            self.problems.append("more problems not listed")


@dataclass
class _Calls:
    asked: dict[str, Any] = field(default_factory=dict)  # tool_use_id -> call_ref
    asked_without_id: int = 0
    prompted: set[str] = field(default_factory=set)  # call_refs: a permission prompt carries no tool_use_id
    ran: set[str] = field(default_factory=set)
    failed: set[str] = field(default_factory=set)
    deny: set[str] = field(default_factory=set)
    denied: int = 0
    key_removed: int = 0


def _record(raw: str) -> dict[str, Any] | str:
    """The parsed line, or why it isn't one."""
    try:
        rec = json.loads(raw)
    except (ValueError, RecursionError):
        return "not a JSON line"
    if not isinstance(rec, dict) or tuple(rec) != COMPANY_FIELDS:
        return f"fields are not {', '.join(COMPANY_FIELDS)}"
    if not isinstance(rec["seq"], int) or isinstance(rec["seq"], bool):
        return "has no line number"
    return rec


def _check_chain(report: Report, writer: Path, calls: _Calls) -> None:
    months = []
    for path in sorted(writer.iterdir()):
        m = MONTH_FILE.match(path.name)
        if m and path.is_file():
            months.append((m.group(1), path))
        else:
            report.problem(f"audit/{writer.name}/{path.name}: not part of the log (only YYYY-MM.jsonl files)")
    prev, seq, count = CHAIN_START, 1, 0
    pending: list[tuple[str, str]] = []  # (problem, raw line) that a following `break` line explains
    for month, path in months:
        name = f"audit/{writer.name}/{path.name}"
        try:
            data = path.read_bytes()
        except OSError as exc:
            report.problem(f"{name}: can't be read ({type(exc).__name__})")
            return
        lines = data.split(b"\n")
        if lines[-1]:
            pending.append((f"{name}: the last line is cut off", ""))
        else:
            lines.pop()
        for number, line in enumerate(lines, start=1):
            raw = line.decode("utf-8", "surrogateescape")
            where = f"{name} line {number}"
            rec = _record(raw)
            report.lines += 1
            count += 1
            here = chain_hash(raw)
            if isinstance(rec, str):
                pending.append((f"{where}: {rec}", raw))
                prev, seq = here, seq + 1
                continue
            if rec["decision"] == "break" and pending and rec["prev"] == prev and rec["seq"] == seq:
                report.warnings.append(
                    f"{where}: the line before was damaged (a write cut off); the hooks recorded a break and went on"
                )
                report.warnings.extend(text for text, _ in pending)
                pending.clear()
                prev, seq = here, seq + 1
                continue
            for text, bad in pending:
                report.problem(text, bad)
            pending.clear()
            if rec["decision"] == "break":
                report.problem(f"{where}: a break line with no damaged line just before it", raw)
            if rec["seq"] != seq:
                report.problem(
                    f"{where}: line number {rec['seq']!r}, expected {seq} (a line was added or removed)", raw
                )
            if rec["prev"] != prev:
                report.problem(f"{where}: does not follow the line before it (a line was changed, added or removed)",
                               raw)  # fmt: skip
            if not isinstance(rec["ts"], str) or rec["ts"][:7] > month:
                report.problem(f"{where}: time {rec['ts']!r} is after {month}", raw)
            _count(rec, calls)
            prev, seq = here, rec["seq"] + 1  # one missing line is reported once, not on every line after it
    for text, bad in pending:
        report.problem(text, bad)
    report.heads[writer.name] = (count, prev)


def _count(rec: dict[str, Any], calls: _Calls) -> None:
    call, decision = rec["tool_use_id"], rec["decision"]
    if rec["rule_id"] == "G14-output":  # the tool ran; the key was removed from its output
        calls.key_removed += 1
    elif decision == "ask":
        if isinstance(call, str):
            calls.asked[call] = rec["call_ref"]
        else:
            calls.asked_without_id += 1
    elif decision == "prompted" and isinstance(rec["call_ref"], str):
        calls.prompted.add(rec["call_ref"])
    elif decision == "deny":
        calls.denied += 1
        if isinstance(call, str):
            calls.deny.add(call)
    elif decision in ("ran", "failed") and isinstance(call, str):
        (calls.ran if decision == "ran" else calls.failed).add(call)


def _load_accepted(directory: Path, report: Report) -> None:
    path = directory / ACCEPTED_FILE
    if not path.is_file():
        return
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, RecursionError) as exc:
        report.problem(f"audit/{ACCEPTED_FILE}: can't be read ({type(exc).__name__})")
        return
    if not isinstance(data, dict) or not all(isinstance(v, str) for v in data.values()):
        report.problem(f"audit/{ACCEPTED_FILE}: must map each accepted problem to the reason it was accepted")
        return
    report.accepted = data


def verify(root: Path) -> Report:
    """Check every chain in `root/audit/` and count what happened to each call that asked for a yes."""
    report = Report()
    directory = root / COMPANY_AUDIT_DIR
    if not directory.is_dir():
        return report
    _load_accepted(directory, report)
    calls = _Calls()
    for path in sorted(directory.iterdir()):
        if path.is_dir() and WRITER_DIR.match(path.name):
            _check_chain(report, path, calls)
        elif path.name not in ("README.md", ACCEPTED_FILE):
            report.problem(f"audit/{path.name}: not part of the log (only one folder per computer and README.md)")
    ran = calls.asked.keys() & calls.ran
    shown = {c for c in ran if calls.asked[c] in calls.prompted}
    report.asked = len(calls.asked) + calls.asked_without_id
    report.prompted_ran = len(shown)
    report.ran_unprompted = len(ran) - len(shown)
    report.failed = len((calls.asked.keys() & calls.failed) - calls.ran)
    report.other_prompts = len(calls.prompted - set(calls.asked.values()))
    report.denied, report.key_removed = calls.denied, calls.key_removed
    for call in sorted(calls.deny & (calls.ran | calls.failed)):
        report.problem(f"tool call {call} ran after the guard denied it")
    return report


def accept(root: Path, reason: str) -> int:
    """Record the operator's reason for every problem the check finds now, so later checks show them as warnings.
    A problem that appears later is still an error. Returns how many were accepted."""
    report = verify(root)
    operator = os.environ.get("GTM_OPERATOR") or "unknown"
    stamped = f"{reason} (accepted {utcnow():%Y-%m-%d} by {operator})"  # the commit of this file keeps it on record
    entries = {**report.accepted, **dict.fromkeys(report.keys, stamped)}
    write_text(root / COMPANY_AUDIT_DIR / ACCEPTED_FILE, json.dumps(entries, indent=2, sort_keys=True) + "\n")
    return len(report.keys)


def summary(report: Report) -> str:
    text = (
        f"{report.lines} lines. {report.asked} calls asked for a yes: {report.prompted_ran} ran after the operator "
        f"was shown the prompt, {report.ran_unprompted} ran with no prompt shown (a permission rule or mode "
        f"answered), {report.failed} failed after the ask, {report.not_run} did not run (declined, or stopped). "
        f"{report.other_prompts} other prompts shown by Claude Code itself. {report.denied} refused by the guard. "
        f"{report.key_removed} with the sending key removed from the output."
    )
    for writer, (count, head) in sorted(report.heads.items()):
        text += f"\n{writer}: {count} lines, last line {head}"
    return text


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Check a company workspace's audit log (audit/).", allow_abbrev=False)
    parser.add_argument("workspace", type=Path)
    parser.add_argument("--accept", metavar="REASON", help="record why the problems found now are expected")
    args = parser.parse_args(argv)
    if not (args.workspace / "client.json").is_file():
        print(f"error: {args.workspace} is not a company workspace (no client.json)", file=sys.stderr)
        return 2
    if args.accept is not None:
        if not args.accept.strip():
            print("error: --accept needs a reason, for example: --accept 'merge conflict on 18 Dec, see ticket'",
                  file=sys.stderr)  # fmt: skip
            return 2
        count = accept(args.workspace, args.accept.strip())
        print(f"accepted {count} problem(s) in audit/{ACCEPTED_FILE}; commit it with the log")
    report = verify(args.workspace)
    for warning in report.warnings:
        print(f"warning: {warning}", file=sys.stderr)
    for problem in report.problems:
        print(f"error: {problem}", file=sys.stderr)
    print(summary(report))
    if report.problems:
        print(
            "The audit log doesn't match how the hooks write it: a line was changed, added or removed after it "
            "was written. What to do: docs/runbooks/audit-log.md",
            file=sys.stderr,
        )
        return 1
    return 0
