"""Shared helpers: canonical JSON, hashing, frontmatter IO, time, ids, segments."""

from __future__ import annotations

import hashlib
import json
import os
import re
import secrets
import string
from collections.abc import Iterable, Mapping
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

import yaml

SCHEMA_VERSION = 1

# --------------------------------------------------------------------------- #
# Canonical JSON and hashing
# --------------------------------------------------------------------------- #


def canonical_json(obj: Any) -> str:
    """Stable JSON text: sorted keys, no whitespace, UTF-8 kept as-is."""
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_obj(obj: Any) -> str:
    return sha256_text(canonical_json(obj))


def dump_json(obj: Any) -> str:
    """Pretty, stable JSON for files in a repo (trailing newline)."""
    return json.dumps(obj, indent=2, sort_keys=False, ensure_ascii=False) + "\n"


def read_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def write_json(path: Path, obj: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(dump_json(obj), encoding="utf-8")


# --------------------------------------------------------------------------- #
# YAML frontmatter
# --------------------------------------------------------------------------- #


class _Loader(yaml.SafeLoader):
    """SafeLoader that keeps dates and timestamps as plain strings.

    Keeping them as strings makes hashing stable and schemas simple.
    """


_Loader.yaml_implicit_resolvers = {
    key: [(tag, rx) for tag, rx in resolvers if tag != "tag:yaml.org,2002:timestamp"]
    for key, resolvers in yaml.SafeLoader.yaml_implicit_resolvers.items()
}


class _Dumper(yaml.SafeDumper):
    pass


def _str_presenter(dumper: yaml.SafeDumper, value: str) -> yaml.ScalarNode:
    if "\x85" in value:
        # PyYAML reads an unescaped U+0085 (next line) back as a line break, so escape it with double quotes.
        return dumper.represent_scalar("tag:yaml.org,2002:str", value, style='"')
    if "\n" in value:
        return dumper.represent_scalar("tag:yaml.org,2002:str", value, style="|")
    return dumper.represent_scalar("tag:yaml.org,2002:str", value)


_Dumper.add_representer(str, _str_presenter)


class FrontmatterError(ValueError):
    pass


_FM_RE = re.compile(r"\A---\r?\n(.*?)\r?\n---\r?\n?(.*)\Z", re.DOTALL)


def parse_frontmatter(text: str) -> tuple[dict[str, Any], str]:
    """Split a Markdown file into (frontmatter dict, body)."""
    m = _FM_RE.match(text)
    if not m:
        raise FrontmatterError("missing YAML frontmatter delimited by '---'")
    try:
        # _Loader subclasses SafeLoader, so this load is safe.
        data = yaml.load(m.group(1), Loader=_Loader)  # nosec B506
    except yaml.YAMLError as exc:
        raise FrontmatterError(f"invalid YAML frontmatter: {exc}") from exc
    if not isinstance(data, dict):
        raise FrontmatterError("frontmatter must be a mapping")
    return data, m.group(2)


def load_yaml(text: str) -> Any:
    # _Loader subclasses SafeLoader, so this load is safe.
    return yaml.load(text, Loader=_Loader)  # nosec B506


def dump_yaml(data: Mapping[str, Any]) -> str:
    return str(yaml.dump(dict(data), Dumper=_Dumper, sort_keys=False, allow_unicode=True, width=1000))


def render_frontmatter(data: Mapping[str, Any], body: str = "") -> str:
    fm = dump_yaml(data)
    body = body if body.startswith("\n") or not body else "\n" + body
    return f"---\n{fm}---\n{body}" if body else f"---\n{fm}---\n"


def read_frontmatter(path: Path) -> tuple[dict[str, Any], str]:
    return parse_frontmatter(path.read_text(encoding="utf-8"))


def write_frontmatter(path: Path, data: Mapping[str, Any], body: str = "") -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(render_frontmatter(data, body), encoding="utf-8")


# --------------------------------------------------------------------------- #
# Time
# --------------------------------------------------------------------------- #


def utcnow() -> datetime:
    return datetime.now(UTC).replace(microsecond=0)


TEST_CLOCK_ENV = "GTM_TEST_CLOCK"
NOW_HELP = "==SUPPRESS=="  # argparse.SUPPRESS: --now is hidden from --help


def override_clock(value: str | None) -> datetime | None:
    """Parse a `--now` override, which only the test suite may use.

    A fake clock could backdate a pre-registration lock or post-date a
    conclusion and defeat the `min_days` rule, so it works only when the
    test-suite variable is set (the guard refuses commands that name it).
    """
    if not value:
        return None
    if os.environ.get(TEST_CLOCK_ENV) != "1":
        raise SystemExit("--now sets a fake clock for the test suite and is turned off outside it.")
    return parse_ts(value)


def parse_ts(value: str | datetime) -> datetime:
    """Parse an ISO-8601 timestamp; naive values are treated as UTC."""
    dt = value if isinstance(value, datetime) else datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC)


def parse_date(value: str | date) -> date:
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    return date.fromisoformat(str(value)[:10])


def fmt_ts(dt: datetime) -> str:
    return dt.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


# --------------------------------------------------------------------------- #
# Ids and slugs
# --------------------------------------------------------------------------- #

_ALPHABET = string.ascii_lowercase + string.digits


def rand4() -> str:
    """4-char random suffix that keeps ids from colliding between operators."""
    return "".join(secrets.choice(_ALPHABET) for _ in range(4))


_SLUG_RE = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*\Z")


def slugify(text: str, max_len: int = 48) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")
    slug = slug[:max_len].strip("-")
    if not slug:
        raise ValueError("slug is empty after normalization")
    return slug


def is_slug(text: str) -> bool:
    return bool(_SLUG_RE.match(text))


# --------------------------------------------------------------------------- #
# Segments
# --------------------------------------------------------------------------- #

SEGMENT_DIMENSIONS = ("verticals", "personas", "company_sizes", "geos", "offer_types")
_SINGULAR = {
    "vertical": "verticals",
    "persona": "personas",
    "company_size": "company_sizes",
    "geo": "geos",
    "offer_type": "offer_types",
}


def normalize_segment(seg: Mapping[str, Any] | None) -> dict[str, set[str]]:
    """Normalize singular/plural, scalar/list segment dicts to {dim: set(lower)}."""
    out: dict[str, set[str]] = {}
    if not seg:
        return out
    for key, value in seg.items():
        dim = _SINGULAR.get(key, key)
        if dim not in SEGMENT_DIMENSIONS or value in (None, "", []):
            continue
        values: Iterable[Any] = value if isinstance(value, list | tuple | set) else [value]
        norm = {str(v).strip().lower() for v in values if str(v).strip()}
        if norm:
            out.setdefault(dim, set()).update(norm)
    return out


def segments_overlap(a: Mapping[str, Any] | None, b: Mapping[str, Any] | None) -> bool:
    """Two segments overlap unless some dimension specified on both sides is disjoint.

    An unspecified dimension means "any", so it never blocks overlap.
    """
    na, nb = normalize_segment(a), normalize_segment(b)
    return all(not (na[dim] and nb[dim]) or (na[dim] & nb[dim]) for dim in na.keys() & nb.keys())
