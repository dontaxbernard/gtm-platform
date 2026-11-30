"""Compliance lint: banned tactics, taxonomy membership, playbook compliance block (spec §3.7, §5.1)."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import Any

from gtm.core.util import read_json

# Used only when no taxonomy/banned.json is reachable (e.g. platform dev).
DEFAULT_BANNED: dict[str, str] = {
    "subject_line.fake_reply_prefix": "Fake RE:/FWD: prefix implying a prior conversation",
    "angle.false_urgency": "False deadline or scarcity claim",
    "angle.false_legal_claim": "False legal, regulatory, or compliance threat",
    "personalization.impersonation": "Impersonating a person, brand, or authority",
    "deliverability.hidden_opt_out": "Hidden, broken, or missing opt-out",
    "targeting.purchased_consumer_list": "Purchased consumer (B2C) email lists",
}

REQUIRED_TRUE = ("opt_out_mechanism", "physical_address", "suppression_honored")
TRACKING_KEYS = ("opens", "links")


def _find(root: Path, rel: str) -> Path | None:
    for candidate in (root / rel, root / "shared" / rel):
        if candidate.is_file():
            return candidate
    return None


def load_banned(root: Path | None) -> dict[str, str]:
    """Banned keys -> reason. Accepts `{"banned": [{"key", "reason"}]}` or a key->reason map."""
    path = _find(root, "taxonomy/banned.json") if root else None
    if path is None:
        return dict(DEFAULT_BANNED)
    data = read_json(path)
    items = data.get("banned", data) if isinstance(data, dict) else data
    out: dict[str, str] = {}
    if isinstance(items, list):
        for item in items:
            if isinstance(item, Mapping) and "key" in item:
                out[str(item["key"])] = str(item.get("reason", ""))
    elif isinstance(items, Mapping):
        out = {str(k): str(v) for k, v in items.items() if k != "schema_version"}
    return out


def load_taxonomy_keys(root: Path | None) -> set[str] | None:
    """All `family.key` names, or None if no taxonomy is reachable."""
    path = _find(root, "taxonomy/patterns.json") if root else None
    if path is None:
        return None
    data = read_json(path)
    keys: set[str] = set()
    for family, body in (data.get("families") or {}).items():
        for key in (body.get("keys") or {}) if isinstance(body, Mapping) else []:
            keys.add(f"{family}.{key}")
    return keys


def check_pattern_keys(keys: Iterable[Any], banned: Mapping[str, str], taxonomy: set[str] | None = None) -> list[str]:
    errors: list[str] = []
    for key in keys or []:
        key = str(key)
        if key in banned:
            errors.append(f"pattern key '{key}' is banned: {banned[key]}")
        elif taxonomy is not None and key not in taxonomy:
            errors.append(f"pattern key '{key}' is not in taxonomy/patterns.json")
    return errors


def check_playbook_compliance(playbook: Mapping[str, Any], shared: bool | None = None) -> list[str]:
    """Compliance lint for playbooks (spec §3.7, IMPLEMENTATION_NOTES A1).

    Every playbook needs the compliance block. Shared playbooks additionally
    must not track opens or links and must carry no client-scoped references.
    """
    if shared is None:
        shared = playbook.get("scope") == "shared"
    block = playbook.get("compliance")
    if not isinstance(block, Mapping):
        return ["playbook is missing its compliance block"]
    errors: list[str] = []
    for key in REQUIRED_TRUE:
        if block.get(key) is not True:
            errors.append(f"compliance.{key} must be true")
    tracking = block.get("tracking")
    if not isinstance(tracking, Mapping) or any(not isinstance(tracking.get(k), bool) for k in TRACKING_KEYS):
        errors.append("compliance.tracking must declare opens and links as true or false")
        tracking = None
    deliv = (playbook.get("deliverability") or {}).get("tracking")
    if (
        tracking is not None
        and isinstance(deliv, Mapping)
        and any(deliv.get(k) != tracking.get(k) for k in TRACKING_KEYS)
    ):
        errors.append("compliance.tracking must equal deliverability.tracking")
    if shared:
        if tracking is not None and any(tracking.get(k) for k in TRACKING_KEYS):
            errors.append("shared playbooks must not track opens or links")
        source = playbook.get("source") or {}
        if source.get("campaign_ref"):
            errors.append("shared playbooks must not carry source.campaign_ref")
        if playbook.get("performance_refs"):
            errors.append("shared playbooks must not carry performance_refs")
        for step in playbook.get("sequence") or []:
            for variant in step.get("variants") or []:
                if variant.get("body_template_ref"):
                    errors.append(
                        f"step {step.get('step')} variant {variant.get('id')}: shared playbooks inline "
                        "body_template instead of body_template_ref"
                    )
    elif (playbook.get("source") or {}).get("client_refs"):
        errors.append("client playbooks must not carry source.client_refs")
    return errors


def playbook_pattern_keys(playbook: Mapping[str, Any]) -> list[str]:
    """All pattern keys a playbook declares, at top level and per variant."""
    keys = list(playbook.get("pattern_keys") or [])
    for step in playbook.get("sequence") or []:
        for variant in step.get("variants") or []:
            keys.extend(variant.get("pattern_keys") or [])
    return list(dict.fromkeys(str(k) for k in keys))
