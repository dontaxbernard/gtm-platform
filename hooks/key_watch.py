#!/usr/bin/env python3
"""PostToolUse key watch (audit 2026-12-17, H4).

The sending key is never in the session, and the guard (G14) refuses the commands it knows could fetch it. A command
it doesn't recognize could still print the key. This hook looks for the key's value in what every tool returned,
using the fingerprint `gtm start` gives the session (`GTM_SENDING_KEY_FP`). On a match it replaces the key in the
output (`updatedToolOutput`, which Claude Code documents as replacing the result before it is sent to
the assistant: code.claude.com/docs/en/hooks, read 18 Dec 2026), stops Claude (`continue: false` ends the turn; the
operator closes the session), and tells the operator to rotate
the key. Not yet checked against a live Claude Code session.

Does nothing in a session without a fingerprint. Fails closed: if the check can't run, Claude stops.
"""

from __future__ import annotations

import os
import sys
from typing import Any

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import common

REDACTED = "[sending key removed]"
WITHHELD = "[output withheld: too large to check for the sending key]"
# shortcut: output bigger than this is withheld and Claude stops, instead of being searched (about 0.3 s per MB,
# and the hook has 10 s); revisit if a normal command's output ever gets that big.
MAX_SCAN_BYTES = 8 * 1024 * 1024


def strings(value: Any) -> list[str]:
    if isinstance(value, str):
        return [value]
    if isinstance(value, dict):
        return [s for k, v in value.items() for s in (str(k), *strings(v))]
    if isinstance(value, list):
        return [s for v in value for s in strings(v)]
    return []


def scrub(value: Any, key: str) -> Any:
    """`value` with every copy of `key` replaced, keeping its shape (the tool's output shape must not change)."""
    if isinstance(value, str):
        return value.replace(key, REDACTED)
    if isinstance(value, dict):
        return {scrub(k, key): scrub(v, key) for k, v in value.items()}
    if isinstance(value, list):
        return [scrub(v, key) for v in value]
    return value


def withhold(value: Any) -> Any:
    """`value` with every text replaced by WITHHELD, keeping its shape."""
    if isinstance(value, str):
        return WITHHELD
    if isinstance(value, dict):
        return {k: withhold(v) for k, v in value.items()}
    if isinstance(value, list):
        return [withhold(v) for v in value]
    return value


def stop(reason: str, output: Any = None) -> dict[str, Any]:
    out: dict[str, Any] = {"continue": False, "stopReason": reason}
    if output is not None:
        out["hookSpecificOutput"] = {"hookEventName": "PostToolUse", "updatedToolOutput": output}
    return out


def check(payload: dict[str, Any]) -> tuple[dict[str, Any], str]:
    """(hook output, audit decision) for one finished tool call."""
    fingerprint = common.parse_fingerprint(os.environ.get(common.KEY_FP_VAR))
    if fingerprint is None:
        return {}, "pass"
    response = payload.get("tool_response")
    text = "\n".join(strings(response))
    client = os.environ.get("GTM_CLIENT") or "<company-id>"
    if len(text.encode("utf-8", "surrogatepass")) > MAX_SCAN_BYTES:
        return stop(
            "A tool returned more output than gtm can check for the sending key, so it was withheld and Claude "
            "stopped. Ask for smaller output; if you aren't sure the key wasn't in it, close the session and run "
            "gtm start again.",
            withhold(response),
        ), "deny"
    key = common.find_key(text, fingerprint)
    if key is None:
        return {}, "pass"
    return stop(
        "The sending key appeared in a tool's output. It was removed before the assistant saw it and Claude "
        "stopped. Close this session. Treat the key as exposed: make a new one in the sending tool, save it with "
        f"gtm key {client}, and revoke the old one (docs/runbooks/key-leak.md).",
        scrub(response, key),
    ), "deny"


def main() -> int:
    watching = common.parse_fingerprint(os.environ.get(common.KEY_FP_VAR)) is not None
    tool = "unknown"
    payload: dict[str, Any] = {}
    out: dict[str, Any] = {}
    decision = "pass"
    try:
        if os.environ.get("GTM_KEY_WATCH_TEST_RAISE") == "1":  # tests: exercise the failure path
            raise RuntimeError("forced failure")
        payload = common.read_payload()
        tool = str(payload.get("tool_name") or "unknown")
        if watching:
            out, decision = check(payload)
    except Exception as exc:
        if not watching:
            print(f"gtm: company audit line not recorded (unreadable hook input: {type(exc).__name__})",
                  file=sys.stderr)  # fmt: skip
        if watching:
            out = stop(f"gtm couldn't check a tool's output for the sending key ({type(exc).__name__}), so Claude "
                       "stopped. Close this session and run gtm start again.")  # fmt: skip
            decision = "deny"
    common.emit(out)
    root = common.client_root(payload)
    if root:  # the company's log records that the tool ran
        common.company_record(root, payload, tool, "ran", "-")
    if decision != "pass":
        if root:
            common.company_record(root, payload, tool, "deny", "G14-output")
        common.audit(
            mode=common.detect_mode(common.project_dir()),
            client_id=os.environ.get("GTM_CLIENT"),
            tool=tool,
            decision=decision,
            rule_id="G14-output",
        )
    return 0


if __name__ == "__main__":
    sys.exit(main())
