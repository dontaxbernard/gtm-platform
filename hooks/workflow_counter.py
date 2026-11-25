#!/usr/bin/env python3
"""PostToolUse workflow counter (spec §6.3, addendum A2).

Counts completed, in-order runs of the named workflows in ``hooks/workflows.json`` inside a
40-call / 120-minute window, mines unnamed repeats (tool-name n-grams of length 3 to 6), and
suggests ``/gtm:crystallize`` once per workflow per client and at most once per session.

State lives at ``${CLAUDE_PLUGIN_DATA}/workflow/<client_ref>.json`` and never holds tool
content: each buffered call keeps its tool name, a short digest of the matched input fields,
and which workflow steps it matched. Client mode only. Fails open: any error exits 0 silently.
"""

from __future__ import annotations

import contextlib
import fcntl
import hashlib
import json
import os
import re
import sys
from collections.abc import Iterator, Mapping
from typing import Any

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import common

STATE_VERSION = 1


def load_signatures() -> dict[str, Any]:
    path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "workflows.json")
    data = common.load_json(path)
    if not isinstance(data, dict):
        raise ValueError("workflows.json is not an object")
    return data


def step_matches(step: Mapping[str, Any], tool: str, tool_input: Mapping[str, Any]) -> bool:
    if not re.search(str(step.get("tool", "")), tool):
        return False
    for field, pattern in (step.get("input_match") or {}).items():
        value = tool_input.get(field)
        if not isinstance(value, str) or not re.search(str(pattern), value):
            return False
    return True


def input_digest(steps_hit: list[tuple[Mapping[str, Any], str]], tool_input: Mapping[str, Any]) -> str:
    fields = sorted({f for step, _ in steps_hit for f in (step.get("input_match") or {})})
    blob = json.dumps({f: tool_input.get(f) for f in fields}, sort_keys=True, default=str)
    return hashlib.sha256(blob.encode()).hexdigest()[:12]


@contextlib.contextmanager
def locked(path: str) -> Iterator[None]:
    os.makedirs(os.path.dirname(path), mode=0o700, exist_ok=True)
    with open(path + ".lock", "a", encoding="utf-8") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(lock, fcntl.LOCK_UN)


def load_state(path: str) -> dict[str, Any]:
    state = common.load_json_or(path, None)
    if not isinstance(state, dict) or state.get("version") != STATE_VERSION:
        state = {"version": STATE_VERSION, "seq": 0, "buffer": [], "workflows": {}, "ngrams": {}, "session": None}
    return state


def save_state(path: str, state: Mapping[str, Any]) -> None:
    tmp = f"{path}.{os.getpid()}.tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        json.dump(state, fh, separators=(",", ":"))
    os.replace(tmp, path)


def prune(buffer: list[dict[str, Any]], now: float, max_calls: int, max_minutes: float) -> list[dict[str, Any]]:
    kept = [e for e in buffer if now - float(e.get("ts", 0)) <= max_minutes * 60]
    return kept[-max_calls:]


def complete_run(
    buffer: list[dict[str, Any]], wf_id: str, n_steps: int, after_seq: int, allow_gaps: bool
) -> int | None:
    """Seq of the last call of a newly completed run ending at the newest call, else None."""
    if not buffer:
        return None
    newest = buffer[-1]
    if f"{wf_id}:{n_steps - 1}" not in newest.get("m", []):
        return None
    want = n_steps - 2
    idx = len(buffer) - 2
    while want >= 0 and idx >= 0:
        entry = buffer[idx]
        if int(entry["seq"]) <= after_seq:
            return None
        if f"{wf_id}:{want}" in entry.get("m", []):
            want -= 1
        elif not allow_gaps:
            return None
        idx -= 1
    return int(newest["seq"]) if want < 0 else None


def ngram_candidate(
    buffer: list[dict[str, Any]], cfg: Mapping[str, Any], signatures: list[Mapping[str, Any]]
) -> tuple[str, tuple[str, ...]] | None:
    ignore = [re.compile(p) for p in common.as_list(cfg.get("ignore_tools"))]
    tools = [str(e["tool"]) for e in buffer if not any(p.search(str(e["tool"])) for p in ignore)]
    min_len, max_len = int(cfg.get("min_len", 3)), int(cfg.get("max_len", 6))
    min_repeats = int(cfg.get("min_repeats", 5))
    best: tuple[int, int, tuple[str, ...]] | None = None
    for n in range(max_len, min_len - 1, -1):
        counts: dict[tuple[str, ...], int] = {}
        last_end: dict[tuple[str, ...], int] = {}
        for i in range(len(tools) - n + 1):
            gram = tuple(tools[i : i + n])
            if len(set(gram)) < 2:
                continue
            if i >= last_end.get(gram, 0):  # non-overlapping occurrences
                counts[gram] = counts.get(gram, 0) + 1
                last_end[gram] = i + n
        for gram, count in counts.items():
            if count >= min_repeats and not covered_by_signature(gram, signatures):
                key = (count, n, gram)
                if best is None or key[:2] > best[:2]:
                    best = key
    if best is None:
        return None
    gram = best[2]
    return "ng-" + hashlib.sha256("\x1f".join(gram).encode()).hexdigest()[:12], gram


def covered_by_signature(gram: tuple[str, ...], signatures: list[Mapping[str, Any]]) -> bool:
    """True if every tool in the n-gram is a step of one named workflow (any rotation of it)."""
    for wf in signatures:
        steps = [str(s.get("tool", "")) for s in common.as_list(wf.get("steps")) if isinstance(s, Mapping)]
        if steps and all(any(re.search(step, tool) for step in steps) for tool in gram):
            return True
    return False


def process(payload: Mapping[str, Any], root: str) -> str | None:
    """Update state for one PostToolUse call; return additionalContext text or None."""
    client = common.load_client(root)
    if client is None:
        return None
    tool = str(payload.get("tool_name") or "")
    tool_input = payload.get("tool_input") if isinstance(payload.get("tool_input"), Mapping) else {}
    session = str(payload.get("session_id") or "")
    sigs = load_signatures()
    window = sigs.get("window", {})
    max_calls, max_minutes = int(window.get("max_calls", 40)), float(window.get("max_minutes", 120))
    suggest_after = int(sigs.get("suggest_after", 5))
    workflows = [w for w in common.as_list(sigs.get("workflows")) if isinstance(w, Mapping) and w.get("id")]

    hits: list[tuple[Mapping[str, Any], str]] = []
    for wf in workflows:
        for i, step in enumerate(common.as_list(wf.get("steps"))):
            if isinstance(step, Mapping) and step_matches(step, tool, tool_input or {}):
                hits.append((step, f"{wf['id']}:{i}"))

    ref = common.client_ref(client["id"])
    path = os.path.join(common.plugin_data(), "workflow", f"{ref}.json")
    now = common.utcnow().timestamp()
    message: str | None = None
    with locked(path):
        state = load_state(path)
        state["seq"] = int(state["seq"]) + 1
        state["buffer"].append(
            {
                "seq": state["seq"],
                "ts": now,
                "tool": tool,
                "d": input_digest(hits, tool_input or {}),
                "m": [key for _, key in hits],
            }
        )
        state["buffer"] = prune(state["buffer"], now, max_calls, max_minutes)

        for wf in workflows:
            wf_id = str(wf["id"])
            wstate = state["workflows"].setdefault(wf_id, {"count": 0, "last_seq": 0, "suggested": False})
            end = complete_run(
                state["buffer"],
                wf_id,
                len(common.as_list(wf.get("steps"))),
                int(wstate["last_seq"]),
                bool(wf.get("allow_gaps", True)),
            )
            if end is None:
                continue
            wstate["count"] = int(wstate["count"]) + 1
            wstate["last_seq"] = end
            common.audit(
                mode=common.MODE_CLIENT,
                client_id=client["id"],
                tool=tool,
                decision="count",
                rule_id="WF",
                extra={"workflow_id": wf_id, "count": wstate["count"]},
            )
            if wstate["count"] >= suggest_after and not wstate["suggested"] and state.get("session") != session:
                wstate["suggested"] = True
                state["session"] = session
                message = (
                    f"Workflow '{wf.get('name', wf_id)}' has completed {wstate['count']} times for this client. "
                    "/gtm:crystallize can turn it into a skill if the operator agrees; nothing is created without "
                    "their consent."
                )
                common.audit(
                    mode=common.MODE_CLIENT,
                    client_id=client["id"],
                    tool=tool,
                    decision="suggest",
                    rule_id="WF-SUGGEST",
                    extra={"workflow_id": wf_id, "count": wstate["count"]},
                )

        ngram_cfg = sigs.get("ngram") if isinstance(sigs.get("ngram"), Mapping) else None
        if message is None and ngram_cfg and state.get("session") != session:
            found = ngram_candidate(state["buffer"], ngram_cfg, workflows)
            if found and not state["ngrams"].get(found[0]):
                key, gram = found
                state["ngrams"][key] = True
                state["session"] = session
                message = (
                    f"An unnamed workflow repeated {int(ngram_cfg.get('min_repeats', 5))} or more times for this "
                    f"client: {' -> '.join(gram)}. /gtm:crystallize can turn it into a skill if the operator agrees."
                )
                common.audit(
                    mode=common.MODE_CLIENT,
                    client_id=client["id"],
                    tool=tool,
                    decision="suggest",
                    rule_id="WF-SUGGEST",
                    extra={"workflow_id": key, "count": len(gram)},
                )
        save_state(path, state)
    return message


def main() -> int:
    try:
        payload = common.read_payload()
        root = common.project_dir(payload)
        if common.detect_mode(root) != common.MODE_CLIENT:
            return 0
        message = process(payload, root)
        if message:
            common.emit(common.additional_context("PostToolUse", message))
    except Exception:
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
