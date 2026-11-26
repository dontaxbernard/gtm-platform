"""JSON Schema loading and validation for every GTM file type."""

from __future__ import annotations

import json
from functools import cache
from pathlib import Path
from typing import Any

from jsonschema import Draft202012Validator

SCHEMA_DIR = Path(__file__).resolve().parent / "schemas"

SCHEMA_NAMES = (
    "client",
    "snapshot",
    "decision",
    "winner",
    "client-anti-pattern",
    "lesson",
    "playbook",
    "framework",
    "config",
    "taxonomy-patterns",
    "taxonomy-banned",
    "registry",
    "index",
    "sending-adapter",
)


@cache
def _validator(name: str) -> Draft202012Validator:
    if name not in SCHEMA_NAMES:
        raise KeyError(f"unknown schema '{name}'")
    schema = json.loads((SCHEMA_DIR / f"{name}.schema.json").read_text(encoding="utf-8"))
    return Draft202012Validator(schema)


def validate(name: str, obj: Any) -> list[str]:
    """Return human-readable schema errors (empty when valid)."""
    errors = sorted(_validator(name).iter_errors(obj), key=lambda e: list(e.absolute_path))
    out = []
    for err in errors:
        where = ".".join(str(p) for p in err.absolute_path) or "<root>"
        out.append(f"schema[{name}] {where}: {err.message}")
    return out
