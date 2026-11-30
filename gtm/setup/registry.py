"""The operator's company registry (`gtm-review/registry/clients.json`).

One entry per company the operator has worked at. It is the identity denylist for the shared
brain, records each company's `client_ref` (so offboarding never needs the salt) and holds the
`share_lessons` opt-in. Entries are never removed: a company the operator left is `inactive`.
"""

from __future__ import annotations

import secrets
from collections.abc import Sequence
from datetime import datetime
from pathlib import Path
from typing import Any

from gtm.core.schema import validate as schema_validate
from gtm.core.util import fmt_ts, read_json, utcnow, write_json

REGISTRY_REL = Path("registry") / "clients.json"


class RegistryError(ValueError):
    pass


def path_for(review: Path) -> Path:
    return review / REGISTRY_REL


def load(review: Path) -> dict[str, Any]:
    path = path_for(review)
    if not path.is_file():
        return {"schema_version": 1, "clients": []}
    data = read_json(path)
    if not isinstance(data, dict):
        raise RegistryError(f"{path} is not a JSON object")
    return data


def save(review: Path, data: dict[str, Any]) -> None:
    errors = schema_validate("registry", data)
    if errors:
        raise RegistryError("registry would be invalid: " + "; ".join(errors))
    write_json(path_for(review), data)


def get(review: Path, client_id: str) -> dict[str, Any] | None:
    for entry in load(review).get("clients", []):
        if entry.get("id") == client_id:
            return dict(entry)
    return None


def _fresh_ref(taken: set[str]) -> str:
    """A new random anonymous code no company has had. Recorded here, so nothing needs to derive it."""
    ref = ""
    while not ref or ref in taken:
        ref = f"c-{secrets.token_hex(4)}"
    return ref


def add(review: Path, entry: dict[str, Any], now: datetime | None = None) -> dict[str, Any]:
    """Add a new company, or onboard an offboarded one again as a clean start.

    Onboarding again restores nothing: the entry keeps only the company's id and every old name (they stay on
    the denylist), gets a new anonymous code, and lists the old codes in ``former_refs`` so nothing filed
    under them can come back. Old key records and dates are dropped."""
    data = load(review)
    clients: list[dict[str, Any]] = data.setdefault("clients", [])
    for i, existing in enumerate(clients):
        if existing.get("id") == entry["id"]:
            if existing.get("status") != "inactive":
                raise RegistryError(f"'{entry['id']}' is already registered ({existing.get('status')})")
            old = [existing["client_ref"]] if existing.get("client_ref") else []
            former = sorted({*(existing.get("former_refs") or []), *old})
            taken = {str(e.get("client_ref")) for e in clients}
            taken |= {r for e in clients for r in e.get("former_refs") or []}
            merged = {**entry}
            for key in ("aliases", "domains"):
                merged[key] = sorted(set(existing.get(key) or []) | set(entry.get(key) or []))
            if not merged.get("client_ref") or merged["client_ref"] in taken:
                merged["client_ref"] = _fresh_ref(taken)
            # shortcut: old codes are kept in plain text (hashing them is a follow-up); the registry is private.
            merged["former_refs"] = former
            merged["onboarded_at"] = fmt_ts(now or utcnow())
            clients[i] = merged
            save(review, data)
            return merged
    clients.append(entry)
    save(review, data)
    return entry


def update(review: Path, client_id: str, **fields: Any) -> dict[str, Any]:
    data = load(review)
    for entry in data.get("clients", []):
        if entry.get("id") == client_id:
            entry.update(fields)
            save(review, data)
            return dict(entry)
    raise RegistryError(f"'{client_id}' is not in {path_for(review)}")


def ids(review: Path, statuses: Sequence[str] = ("active", "paused", "inactive")) -> list[str]:
    return [str(e["id"]) for e in load(review).get("clients", []) if e.get("status") in statuses]
