"""The operator's company registry (`gtm-review/registry/clients.json`).

One entry per company the operator has worked at. It is the identity denylist for the shared
brain, records each company's `client_ref` (so offboarding never needs the salt) and holds the
`share_lessons` opt-in. Entries are never removed: a company the operator left is `inactive`.
"""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path
from typing import Any

from gtm.schema import validate as schema_validate
from gtm.util import read_json, write_json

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


def add(review: Path, entry: dict[str, Any]) -> dict[str, Any]:
    """Add a new company, or reactivate an inactive one with fresh details."""
    data = load(review)
    clients: list[dict[str, Any]] = data.setdefault("clients", [])
    for i, existing in enumerate(clients):
        if existing.get("id") == entry["id"]:
            if existing.get("status") != "inactive":
                raise RegistryError(f"'{entry['id']}' is already registered ({existing.get('status')})")
            # Reactivation keeps every old name in the denylist.
            merged = {**existing, **entry}
            for key in ("aliases", "domains"):
                merged[key] = sorted(set(existing.get(key) or []) | set(entry.get(key) or []))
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
