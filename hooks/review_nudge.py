#!/usr/bin/env python3
"""Stop hook: interactive review nudge (spec §6.4).

The scheduled review in gtm-review is the primary trigger; this is a fallback reminder for
operators. It exits immediately when ``stop_hook_active`` is true, in review or platform mode,
or in a non-interactive session. Claude Code documents no headless signal for hooks (D7), so
``GTM_HEADLESS=1`` (for your own ``claude -p`` scripts), ``CI`` and ``GITHUB_ACTIONS`` count as headless.

Otherwise, on the configured review day (or with ``GTM_FORCE_FRIDAY=1``) and at most once per
ISO week per client, it returns ``additionalContext`` (D8) listing open experiments ready to
conclude and noting when the weekly review runs. It never asks Claude to run the review.
Fails open.
"""

from __future__ import annotations

import json
import os
import sys
from collections.abc import Mapping
from typing import Any
from zoneinfo import ZoneInfo

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import common
import session_start

HEADLESS_ENV = ("GTM_HEADLESS", "CI", "GITHUB_ACTIONS")


def is_headless() -> bool:
    return any(os.environ.get(name) not in (None, "", "0", "false") for name in HEADLESS_ENV)


def ready_to_conclude(decisions: list[dict[str, Any]], config: Mapping[str, Any]) -> tuple[list[str], int]:
    thresholds = config.get("thresholds", {})
    ready: list[str] = []
    running = 0
    for d in decisions:
        if d.get("status") != "running":
            continue
        running += 1
        started = session_start.parse_date(d.get("started"))
        if not started:
            continue
        days = (session_start.today() - started).days
        min_days = int(d.get("min_days") or thresholds.get("min_days") or 7)
        need = int(d.get("min_delivered_per_arm") or thresholds.get("min_delivered_per_arm") or 0)
        progress = d.get("arm_progress")
        if (
            days >= min_days
            and isinstance(progress, Mapping)
            and progress
            and all(int(v or 0) >= need for v in progress.values())
        ):
            ready.append(str(d.get("id")))
    return ready, running


def build(payload: Mapping[str, Any]) -> str | None:
    if payload.get("stop_hook_active") or is_headless():
        return None
    root = common.project_dir(payload)
    if common.detect_mode(root) != common.MODE_CLIENT:
        return None
    client = common.load_client(root)
    if client is None:
        return None
    config = common.load_config(root)
    tz = ZoneInfo(str(config.get("timezone") or "America/Los_Angeles"))
    local = common.utcnow().astimezone(tz)
    review_day = str(config.get("review_day") or "Friday")
    if os.environ.get("GTM_FORCE_FRIDAY") != "1" and local.strftime("%A") != review_day:
        return None

    index = session_start.load_index(os.path.join(root, "index.json"))
    ready, running = ready_to_conclude(session_start.entries(index, "decisions"), config)
    if running == 0:
        return None

    iso = local.isocalendar()
    week = f"{iso[0]}-W{iso[1]:02d}"
    path = os.path.join(common.plugin_data(), "nudge", f"{common.client_ref(client['id'])}.json")
    state = common.load_json_or(path, {})
    if isinstance(state, dict) and state.get("week") == week:
        return None
    os.makedirs(os.path.dirname(path), mode=0o700, exist_ok=True)
    tmp = f"{path}.{os.getpid()}.tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump({"week": week}, fh)
    os.replace(tmp, path)

    when = f"{review_day} {config.get('review_local_time', '13:00')} {config.get('timezone')}"
    if ready:
        head = (
            f"Weekly check-in for {client['id']}: {len(ready)} running experiment(s) have reached min_days and the "
            f"minimum sample and are ready to conclude with /gtm:experiment: {', '.join(ready[:6])}."
        )
    else:
        head = (
            f"Weekly check-in for {client['id']}: {running} experiment(s) are running; none has reached both "
            "min_days and the minimum sample yet."
        )
    return (
        head + f" Tell the operator. The cross-client weekly review runs automatically ({when}); "
        "it is not run from this session."
    )


def main() -> int:
    try:
        payload = common.read_payload()
        text = build(payload)
        if text:
            common.emit(common.additional_context("Stop", text))
    except Exception:
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
