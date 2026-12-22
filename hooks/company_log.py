#!/usr/bin/env python3
"""Company audit log events the guard and key watch don't see (audit 2026-12-17, M3).

- PermissionRequest: Claude Code is about to show the operator a permission prompt. Logged as `prompted`; this hook
  answers nothing, so the operator's own prompt still decides.
- PostToolUseFailure: the tool started and failed. Logged as `failed`, so an approved call that errored is not
  mistaken for one the operator declined.

Event shapes: code.claude.com/docs/en/hooks (read 18 Dec 2026). Not yet checked against a live Claude Code session.
Writes only in a company workspace; never blocks (a line it can't write is reported on stderr).
"""

from __future__ import annotations

import os
import sys
from typing import Any

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import common

EVENTS = {"PermissionRequest": "prompted", "PostToolUseFailure": "failed"}


def main() -> int:
    payload: dict[str, Any] = {}
    try:
        payload = common.read_payload()
    except Exception as exc:
        print(f"gtm: company audit line not recorded (unreadable hook input: {type(exc).__name__})", file=sys.stderr)
        return 0
    decision = EVENTS.get(str(payload.get("hook_event_name")))
    root = common.client_root(payload)
    if decision and root:
        common.company_record(root, payload, str(payload.get("tool_name") or "unknown"), decision, "-")
    return 0


if __name__ == "__main__":
    sys.exit(main())
