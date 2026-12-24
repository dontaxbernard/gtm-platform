"""Load `config/gtm.json` with spec defaults (spec §5)."""

from __future__ import annotations

import copy
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from gtm.core.util import read_json

DEFAULT_CONFIG: dict[str, Any] = {
    "schema_version": 1,
    "timezone": "America/Los_Angeles",
    "review_day": "Friday",
    "review_local_time": "13:00",
    "thresholds": {
        "min_delivered_per_arm": 300,
        "min_positive_events_per_arm": 5,
        "min_days": 7,
        "low": {"p_beat": 0.80, "min_delivered_per_arm": 300},
        "medium": {"p_beat": 0.90, "min_delivered_per_arm": 500},
        "high": {"p_beat": 0.95, "min_delivered_per_arm": 1000},
        "max_bounce_rate": 0.03,
        "max_spam_complaint_rate": 0.001,
        "max_unsubscribe_rate": 0.01,
    },
    "promotion": {
        "min_clients_segment": 2,
        "min_clients_universal": 3,
        "min_verticals_universal": 2,
        "min_confidence": "medium",
        "max_effect_ratio": 5,
        "manual_provenance_cap": "low",
    },
    "efficacy_min_applications": 8,
    "lesson_review_days": 90,
    # Days a hold started by one company lasts unless new results back it up (two companies keep it until decided).
    "hold_days": 14,
    "session_context_max_lessons": 8,
    "allowed_mcp_servers": ["sending"],
}


# Per-company limits, set in that company's client.json under "limits" (the operator tunes them per company).
DEFAULT_LIMITS: dict[str, int] = {
    # Most emails all running campaigns together may send in one day; `lock` refuses a launch that goes over.
    "daily_send_cap": 350,
    # Fewest delivered sends an arm needs before a bounce, spam or unsubscribe breach may stop a test early.
    "guardrail_min_delivered": 100,
}
# Breaches this bad stop a test whatever the sample: rate -> (counter, at least this many, times the limit).
# Validation re-checks concluded decisions with these, so changing them changes how past early stops are judged.
EXTREME_BREACHES: dict[str, tuple[str, int, int]] = {
    "spam_complaint_rate": ("spam_complaints", 3, 10),  # 3+ complaints and a rate of 1% or more
    "bounce_rate": ("bounces", 10, 3),  # 10+ bounces and a rate of 9% or more
}


def client_limits(client: Mapping[str, Any]) -> dict[str, int]:
    """The company's limits from client.json, with defaults for any it leaves out."""
    return {**DEFAULT_LIMITS, **(client.get("limits") or {})}


def _merge(base: dict[str, Any], override: dict[str, Any]) -> dict[str, Any]:
    out = copy.deepcopy(base)
    for key, value in override.items():
        if isinstance(value, dict) and isinstance(out.get(key), dict):
            out[key] = _merge(out[key], value)
        else:
            out[key] = copy.deepcopy(value)
    return out


def config_path(root: Path) -> Path | None:
    """Locate gtm.json for a shared brain, client repo, or review workspace."""
    for candidate in (root / "config" / "gtm.json", root / "shared" / "config" / "gtm.json"):
        if candidate.is_file():
            return candidate
    return None


def load_config(root: Path | None = None) -> dict[str, Any]:
    if root is None:
        return copy.deepcopy(DEFAULT_CONFIG)
    path = config_path(root)
    if path is None:
        return copy.deepcopy(DEFAULT_CONFIG)
    found = read_json(path)
    if not isinstance(found, dict):
        raise ValueError(f"{path} must hold settings by name, not a {type(found).__name__}")
    return _merge(DEFAULT_CONFIG, found)
