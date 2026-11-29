"""Shared helpers: canonical JSON, hashing, frontmatter IO, time, ids, segments."""

from __future__ import annotations

import contextlib
import errno
import fcntl
import hashlib
import json
import os
import re
import secrets
import stat
import string
import threading
import time
from collections.abc import Iterable, Iterator, Mapping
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


TEMP_GLOB = ".*.tmp"  # write_text's temporary files: never committed, copied or counted as data


def is_temp(path: Path) -> bool:
    return path.name.startswith(".") and path.name.endswith(".tmp")


def write_text(path: Path, data: str | bytes, *, mode: int | None = None) -> None:
    """Write a file whole or not at all, so a full disk or a stopped program can't leave half a file (stress
    trial 2, problem 8: a decision file was cut off at 739 of 1,105 bytes). The data goes to a temporary file
    next to the target, is fsynced, then os.replace swaps it in: a reader sees the old file or the new one.

    A symlink is written through, as ``Path.write_text`` did. A file that already exists keeps its permission
    bits and must be writable by its owner (os.replace alone would overwrite a read-only file); ``mode`` sets
    the bits instead (0o600 for a file only its owner should read). A new file gets the usual umask default."""
    # shortcut: what this doesn't do, none of it needed for problem 8:
    # - no fsync of the folder after the swap, and plain fsync (not F_FULLFSYNC) on macOS, so a power cut right
    #   after a save can bring back the old file (never half of one);
    # - ownership, hard links and setgid/sticky bits are not kept;
    # - a hard kill (kill -9, power cut) leaves the hidden `.<name>.<random>.tmp` behind: git, copies and the
    #   data breakdown skip it (TEMP_GLOB), but nothing sweeps it away yet;
    # - appends are not covered (loop.lock is a lock file, not data); hooks/ has its own writers;
    # - lines another program appends to the file while it is rewritten (Claude Code's history.jsonl) are lost.
    target = Path(os.path.realpath(path))
    raw = data.encode("utf-8") if isinstance(data, str) else data
    try:
        current = target.stat().st_mode
    except FileNotFoundError:
        current = None
    if current is not None and not current & stat.S_IWUSR:
        raise PermissionError(errno.EACCES, "the file is read-only, so it was left as it is", str(path))
    if mode is None and current is not None:
        mode = current & 0o777
    tmp = target.with_name(f".{target.name}.{secrets.token_hex(4)}.tmp")
    # A new file is created 0o666 minus the umask, like any other; an explicit or kept mode is set below.
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o666 if mode is None else 0o600)
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(raw)
            fh.flush()
            os.fsync(fh.fileno())
        if mode is not None:
            os.chmod(tmp, mode)
        os.replace(tmp, target)
    except BaseException:
        with contextlib.suppress(FileNotFoundError):
            os.unlink(tmp)
        raise


class WorkspaceBusy(RuntimeError):
    pass


_HELD = threading.local()
LOCK_WAIT = 10.0  # seconds a change waits for another one in the same workspace


@contextlib.contextmanager
def workspace_lock(root: Path, wait: float | None = None) -> Iterator[None]:
    """One change to a company's tests at a time (stress trial 2, problem 6: launches fired at the same moment
    from two sessions all passed the overlap and send-cap checks, since each read the tests before the others
    wrote). The lock is ``.gtm/decisions.lock`` in the workspace; a second change waits for the first, then reads
    what it wrote. Nested use in one thread is a no-op, so a locked step can call another."""
    # shortcut: what this doesn't do:
    # - it serializes gtm's own commands in one checkout only: two sessions in separate git worktrees or clones of
    #   the company repo each have their own lock and their own decisions, and the clash shows only at merge;
    # - a hand edit (which the guard blocks), a git pull, `plan` and importing pulls of one campaign aren't locked;
    # - flock is advisory and local: two computers sharing the folder over a network drive aren't covered;
    # - it guards gtm's record, not the sending tool: a send started there by hand isn't stopped;
    # - a change still waiting after LOCK_WAIT seconds stops with a message rather than waiting longer;
    # - tested on Linux only (CI); flock works the same on macOS.
    key = os.path.realpath(root)
    held: set[str] = getattr(_HELD, "roots", set())
    if key in held:
        yield
        return
    path = Path(key) / ".gtm" / "decisions.lock"
    path.parent.mkdir(parents=True, exist_ok=True)
    deadline = time.monotonic() + (LOCK_WAIT if wait is None else wait)
    with path.open("a") as handle:
        while True:
            try:
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() >= deadline:
                    raise WorkspaceBusy(
                        "another gtm command is changing this company's tests right now; run this again when it"
                        " finishes. Nothing was changed"
                    ) from None
                # The wait between tries for the lock is intended: it is how a second session waits its turn.
                # nosemgrep: python.lang.best-practice.arbitrary-sleep
                time.sleep(0.05)
        _HELD.roots = held | {key}
        try:
            yield
        finally:
            _HELD.roots = held
            fcntl.flock(handle, fcntl.LOCK_UN)


def write_json(path: Path, obj: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    write_text(path, dump_json(obj))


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
    write_text(path, render_frontmatter(data, body))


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
