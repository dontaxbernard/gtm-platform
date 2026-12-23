"""Shared helpers for the gtm plugin hooks.

Standard library only (spec §0.2): hooks must start fast and must not depend on the
pinned packages that scripts use. Every hook reads one JSON object on stdin and prints
at most one JSON object on stdout.

Workspace modes (spec §6):
  client    the workspace root has a client.json
  review    GTM_MODE=review and the workspace has clients/ and shared/
  platform  anything else (development of the platform itself)
"""

from __future__ import annotations

import contextlib
import datetime as _dt
import fcntl
import hashlib
import hmac
import json
import os
import re
import secrets
import subprocess
import sys
import time
from collections.abc import Callable, Iterable, Mapping
from typing import Any

MODE_CLIENT = "client"
MODE_REVIEW = "review"
MODE_PLATFORM = "platform"

# Mirrors gtm/core/config.py DEFAULT_CONFIG (spec §5 plus addenda A3). Hooks cannot import the
# package, so tests/test_hooks.py checks that the two stay in sync.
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
    "hold_days": 14,
    "session_context_max_lessons": 8,
    "allowed_mcp_servers": ["sending"],
    "webfetch_allowed_domains": ["code.claude.com"],
}

# ---------------------------------------------------------------------------
# Look-alike characters a company name may be written with: digits and symbols that read as letters,
# Cyrillic and Greek letters that look Latin, full-width forms, and invisible characters inside a name
# ("N0rthwind", "Nοrthwind" with a Greek omicron, "North\u200bwind"; audit 2026-12-17). Each pair is
# "<look-alike><letter>". Names are matched on the original text, so separators such as "|" and "$" still
# count as word boundaries, and the plain letter is matched exactly as before: a look-alike only adds
# matches. A match with no letter in it ("501" for a name "Sol") is ignored unless the name has no letter.
# Kept equal to gtm/safety/anonymize.py (tests check).
# shortcut: a hand-picked list, not Unicode's full confusables table; accented letters written as one
# character ("ȯ"), "vv" for "w" and letters split by dots or dashes are still missed; extend it when a
# real miss shows up.
LOOKALIKES = (
    "0o 1l 1i |l !i Il 3e 4a @a 5s $s 7t "
    "аa еe оo рp сc уy хx іi јj ѕs ԁd ӏl Аa Вb Еe Кk Мm Нh Оo Рp Сc Тt Хx Іi Іl Јj Ѕs "
    "αa οo ρp νv ιi κk υu χx Αa Βb Εe Ζz Ηh Ιi Ιl Κk Μm Νn Οo Ρp Τt Υy Χx"
)
_INVISIBLE = "[\u00ad\u034f\u061c\u180b-\u180f\u200b-\u200f\u202a-\u202e\u2060-\u206f\ufeff\u0300-\u036f]*"


def _wide(chars: str) -> str:
    """`chars` plus the full-width form of each printable ASCII one."""
    return chars + "".join(chr(ord(c) + 0xFEE0) for c in chars if "!" <= c <= "~")


def _lookalikes() -> dict[str, str]:
    table: dict[str, str] = {}
    for pair in LOOKALIKES.split():
        table[pair[1]] = table.get(pair[1], "") + pair[0]
    return table


_LOOKS = _lookalikes()


def lookalike_pattern(term: str, separator: str) -> str:
    """Regex body for `term`, compiled with re.IGNORECASE: each letter also matches its look-alikes, with
    case kept for those (a capital "I" may stand for "l", a small "i" may not), and invisible characters
    may sit between letters. Each space, "_" or "-" in the term becomes `separator`."""
    parts = []
    for ch in term.strip(" \t\n_-"):
        if ch in " \t\n_-":
            parts.append(separator)
            continue
        cases = "".join(c for c in (ch.lower(), ch.upper()) if len(c) == 1)
        extra = _wide(cases + _LOOKS.get(ch.lower(), "")) if ch.isalpha() else _wide(ch)
        parts.append("(?:" + re.escape(ch) + "|(?-i:[" + re.escape(extra) + "]))" + _INVISIBLE)
    return "".join(parts)


def counts_as_match(found: str, term: str) -> bool:
    """False for a match with no letter in it when the term has letters ("501" for "Sol")."""
    return any(c.isalpha() for c in found) or not any(c.isalpha() for c in term)


# PII patterns (G6). Same patterns as gtm/safety/anonymize.py (tests check); placeholders are allowed.
# ---------------------------------------------------------------------------
EMAIL_RE = re.compile(r"(?<![\w.+-])[\w.+-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,}(?![\w-])")
PHONE_RE = re.compile(
    r"(?<![\w.])(?:\+\d{1,3}[\s.-]?)?(?:\(\d{2,4}\)[\s.-]?|\d{2,4}[\s.-])\d{3,4}[\s.-]\d{3,4}(?!\w|\.\d)"
)
PLACEHOLDER_DOMAINS = ("example.com", "example.org", "example.net")
PLACEHOLDER_TLDS = (".example", ".test", ".invalid", ".localhost")
_FICTIONAL_PHONE = re.compile(r"555[\s.-]?01\d\d")
# Hook-only additions: commit trailers use these and they identify no prospect. Any noreply@ / no-reply@
# address counts, on any domain; a GitHub noreply address needs the whole users.noreply.github.com domain.
_NOREPLY = re.compile(r"no-?reply@.*|[\w.+-]+@users\.noreply\.github\.com", re.IGNORECASE)


def is_placeholder_email(addr: str) -> bool:
    local, _, domain = addr.lower().rpartition("@")
    if "{{" in local or domain in PLACEHOLDER_DOMAINS or _NOREPLY.fullmatch(addr):
        return True
    return domain.endswith(tuple("." + d for d in PLACEHOLDER_DOMAINS) + PLACEHOLDER_TLDS)


def find_pii(text: str) -> list[str]:
    """Emails and phone numbers that are not placeholders (patterns as gtm/safety/anonymize.py)."""
    if not text:
        return []
    hits = [m.group(0) for m in EMAIL_RE.finditer(text) if not is_placeholder_email(m.group(0))]
    hits += [m.group(0) for m in PHONE_RE.finditer(text) if not _FICTIONAL_PHONE.search(m.group(0))]
    return hits


def redact(value: str) -> str:
    """Mask all but the shape of a PII hit so reasons and logs never echo it."""
    if "@" in value:
        local, _, domain = value.partition("@")
        return f"{local[:1]}***@{domain[:1]}***"
    return re.sub(r"\d", "#", value)


# ---------------------------------------------------------------------------
# The sending key is never in the session (audit H4): `gtm start` passes only its fingerprint, its length in
# bytes and its SHA-256, so the guard and the secret scan can still spot the key in text without holding it.
# Kept equal to gtm/safety/anonymize.py (tests check).
# ---------------------------------------------------------------------------
KEY_FP_VAR = "GTM_SENDING_KEY_FP"
_FP_RE = re.compile(r"([0-9]{1,4}):([0-9a-f]{64})\Z")
MIN_KEY_BYTES = 8


def key_fingerprint(key: str) -> str:
    """'<length in bytes>:<sha256 hex>' of a key, as `gtm start` computes it."""
    data = key.encode("utf-8")
    return f"{len(data)}:{hashlib.sha256(data).hexdigest()}"


def parse_fingerprint(value: str | None) -> tuple[int, str] | None:
    """(length, digest) of a well-formed fingerprint of a key at least MIN_KEY_BYTES long, else None."""
    m = _FP_RE.match(value or "")
    if not m or int(m.group(1)) < MIN_KEY_BYTES:
        return None
    return int(m.group(1)), m.group(2)


def find_key(text: str, fingerprint: tuple[int, str]) -> str | None:
    """The key, if `text` contains it: hashes every run of that many bytes and compares it with the digest.
    shortcut: one hash per byte of text (about 0.3 s per MB); fine for tool inputs and commits, revisit if the
    scan ever runs over whole repositories."""
    length, digest = fingerprint
    data = text.encode("utf-8", "surrogatepass")
    for start in range(len(data) - length + 1):
        window = data[start : start + length]
        if hashlib.sha256(window).hexdigest() == digest:
            return window.decode("utf-8", "replace")
    return None


# ---------------------------------------------------------------------------
# Hook I/O
# ---------------------------------------------------------------------------
class HookInputError(ValueError):
    """Raised when stdin is not a JSON object."""


def read_payload(stream: Any = None) -> dict[str, Any]:
    raw = (stream or sys.stdin).read()
    try:
        data = json.loads(raw)
    except (TypeError, ValueError) as exc:
        raise HookInputError(f"stdin is not JSON: {exc}") from exc
    if not isinstance(data, dict):
        raise HookInputError("stdin JSON is not an object")
    return data


def emit(obj: Mapping[str, Any]) -> None:
    sys.stdout.write(json.dumps(obj, separators=(",", ":")))
    sys.stdout.flush()


def additional_context(event: str, text: str) -> dict[str, Any]:
    return {"hookSpecificOutput": {"hookEventName": event, "additionalContext": text}}


# ---------------------------------------------------------------------------
# Paths and workspace
# ---------------------------------------------------------------------------
def canon(path: str, base: str | None = None) -> str:
    """Canonicalize a path with os.path.realpath, resolving ``~`` and relatives against base."""
    path = os.path.expanduser(path)
    if not os.path.isabs(path):
        path = os.path.join(base or os.getcwd(), path)
    return os.path.realpath(path)


def is_within(path: str, root: str) -> bool:
    """True if canonical ``path`` is ``root`` or inside it."""
    if not root:
        return False
    try:
        return os.path.commonpath([path, root]) == root
    except ValueError:
        return False


def project_dir(payload: Mapping[str, Any] | None = None) -> str:
    env = os.environ.get("CLAUDE_PROJECT_DIR")
    if env:
        return canon(env)
    if payload and isinstance(payload.get("cwd"), str) and payload["cwd"]:
        return canon(payload["cwd"])
    return canon(os.getcwd())


def plugin_root() -> str:
    env = os.environ.get("CLAUDE_PLUGIN_ROOT")
    if env:
        return canon(env)
    return canon(os.path.join(os.path.dirname(os.path.abspath(__file__)), os.pardir))


def plugin_data() -> str:
    env = os.environ.get("CLAUDE_PLUGIN_DATA")
    if env:
        return canon(env)
    return canon("~/.claude/plugins/data/gtm-gtm-platform")


def detect_mode(root: str) -> str:
    if os.path.isfile(os.path.join(root, "client.json")):
        return MODE_CLIENT
    if (
        os.environ.get("GTM_MODE") == "review"
        and os.path.isdir(os.path.join(root, "clients"))
        and os.path.isdir(os.path.join(root, "shared"))
    ):
        return MODE_REVIEW
    return MODE_PLATFORM


def load_json(path: str) -> Any:
    with open(path, encoding="utf-8") as fh:
        return json.load(fh)


def load_json_or(path: str, default: Any) -> Any:
    try:
        return load_json(path)
    except (OSError, ValueError):
        return default


SENDING_PREFIX = "mcp__sending__"
CAPTURE_PATH_RE = re.compile(r"gtm[/\\]+pulls", re.IGNORECASE)


def capture_root(client_id: str) -> str:
    """Where hooks/pull_capture.py keeps one company's verbatim sending-tool responses (D24).

    Outside every workspace, under the account's real home folder (not $HOME, which a command can
    override), so Claude's tools can't write there: the guard denies Write, Edit and shell paths
    outside the workspace. gtm/sending/connector.py resolves the same folder.
    """
    import pwd

    return os.path.join(pwd.getpwuid(os.getuid()).pw_dir, ".config", "gtm", "pulls", client_id)


# Verbs that mark a sending-tool call as one that changes something. Such a tool is never a read, whatever
# client.json declares: relabeling "start_campaign" as a read would have let it run without a prompt (audit H3).
# Kept equal to gtm/sending/connector.py (tests check).
# shortcut: matched on the name's words only; a write tool with a neutral name ("campaign_state") still needs
# the operator to leave it off the read list; extend the verbs when a real tool shows up with a new one.
_WRITE_VERB_WORDS = (
    "activate add approve archive assign attach block cancel change clone connect copy create deactivate delete "
    "detach disable disconnect duplicate edit enable enroll execute forward import insert launch mark merge modify "
    "move patch pause post push put reject remove rename reply resume run save schedule send set start stop "
    "subscribe trigger unarchive unblock unenroll unsubscribe update upload upsert write"
)
WRITE_VERBS = frozenset(_WRITE_VERB_WORDS.split())
# A name that opens with one of these only reads, whatever follows ("get_send_metrics").
_READ_VERB_WORDS = "count describe download export fetch find get list lookup query read search show stat view"
READ_VERBS = frozenset(_READ_VERB_WORDS.split())


def named_like_write(tool: str) -> bool:
    """True if a tool's name has a write verb as one of its words ("start_campaign", "sendEmail", "leads.add"),
    unless it opens with a read verb and joins no second action ("get_reply_stats" reads; "get_or_create_lead"
    and "fetch_and_send" don't)."""
    words = [w for w in re.split(r"[^a-z]+", re.sub(r"([a-z0-9])([A-Z])", r"\1_\2", tool).lower()) if w]
    if words and words[0] in READ_VERBS and not {"and", "or", "then"} & set(words):
        return False
    return any(word in WRITE_VERBS for word in words)


def sending_read_tools(client: Mapping[str, Any] | None, key: str = "read_tools") -> frozenset[str]:
    """Exact tool names the workspace declares under `connectors.sending.<key>` (bare or prefixed), less any
    named like a write (audit H3)."""
    connectors = (client or {}).get("connectors")
    sending = connectors.get("sending") if isinstance(connectors, Mapping) else None
    tools = sending.get(key) if isinstance(sending, Mapping) else None
    names = (t.removeprefix(SENDING_PREFIX) for t in as_list(tools) if isinstance(t, str))
    return frozenset(t for t in names if t and not named_like_write(t))


def sending_metrics_tools(client: Mapping[str, Any] | None) -> frozenset[str]:
    """Declared reads that return campaign reports; only their responses are captured for import."""
    return sending_read_tools(client, "metrics_tools") & sending_read_tools(client)


def load_client(root: str) -> dict[str, Any] | None:
    data = load_json_or(os.path.join(root, "client.json"), None)
    if isinstance(data, dict) and isinstance(data.get("id"), str) and data["id"]:
        return data
    return None


def _deep_merge(base: dict[str, Any], over: Mapping[str, Any]) -> dict[str, Any]:
    out: dict[str, Any] = json.loads(json.dumps(base))
    for key, value in over.items():
        if isinstance(value, Mapping) and isinstance(out.get(key), dict):
            out[key] = _deep_merge(out[key], value)
        else:
            out[key] = value
    return out


def load_config(root: str) -> dict[str, Any]:
    """Merge config/gtm.json or shared/config/gtm.json over the defaults (as gtm/core/config.py)."""
    for rel in ("config/gtm.json", "shared/config/gtm.json"):
        data = load_json_or(os.path.join(root, rel), None)
        if isinstance(data, dict):
            return _deep_merge(DEFAULT_CONFIG, data)
    return _deep_merge(DEFAULT_CONFIG, {})


# ---------------------------------------------------------------------------
# client_ref
# ---------------------------------------------------------------------------
def _read_kept(path: str) -> str | None:
    """A kept file's text, stripped; None if missing, "" if it can't be decoded (damaged)."""
    try:
        with open(path, encoding="utf-8") as fh:
            return fh.read().strip()
    except FileNotFoundError:
        return None
    except UnicodeDecodeError:
        return ""


def kept_value(path: str, make: Callable[[], str], valid: Callable[[str], bool]) -> str:
    """A small value made once and kept in `path` (the anonymizing salt, the audit writer id).

    The file appears whole or not at all: the value is written aside, then linked into place, so a crash never
    leaves it half-written. A missing file is created (the first of two hooks wins and both use its value). An
    empty, undecodable or invalid file, left by an older version's crash or by a hand edit, is replaced, never
    used and never a reason to stop (no hand edit needed). Anything else that stops the write raises OSError.
    """
    found = _read_kept(path)
    if found is not None and valid(found):
        return found
    os.makedirs(os.path.dirname(path), mode=0o700, exist_ok=True)
    tmp = f"{path}.{os.getpid()}.{secrets.token_hex(4)}"
    try:
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(make())
        if found is None:
            try:
                os.link(tmp, path)
            except FileExistsError:
                pass  # another hook got there first: use its value
            except OSError:  # a disk without hard links (FAT, some network mounts)
                if _read_kept(path) is None:
                    os.replace(tmp, path)
        else:
            current = _read_kept(path)
            if current is None or not valid(current):  # read again: another hook may have replaced it already
                # shortcut: two hooks replacing a damaged file in the same instant can each use their own value for
                # that one call; the file keeps one of them. Revisit if a value used once must never differ.
                os.replace(tmp, path)
    finally:
        with contextlib.suppress(OSError):
            os.unlink(tmp)
    found = _read_kept(path)
    if found is None or not valid(found):
        raise OSError(f"{path} couldn't be written")
    return found


def _local_salt() -> str:
    """Per-install salt for operator machines, which never hold GTM_REF_SALT (spec §3.6).

    Local refs key hook state and audit lines only; they never reach the shared brain.
    """
    return kept_value(os.path.join(plugin_data(), "ref-salt"), lambda: secrets.token_hex(32), bool)


def client_ref(client_id: str | None) -> str:
    """``c-`` + first 8 hex of HMAC-SHA256(key=salt, msg=client_id), as gtm/safety/anonymize.py."""
    if not client_id:
        return "none"
    salt = os.environ.get("GTM_REF_SALT")
    if not salt:
        try:
            salt = _local_salt()
        except OSError:
            return "c-unsalted"
    digest = hmac.new(salt.encode(), client_id.encode(), hashlib.sha256).hexdigest()
    return "c-" + digest[:8]


# ---------------------------------------------------------------------------
# Audit (spec §6): JSON lines with no tool content; optional detached webhook post.
# ---------------------------------------------------------------------------
_WEBHOOK_SNIPPET = (
    "import sys,urllib.request\n"
    "try:\n"
    " r=urllib.request.Request(sys.argv[1],data=sys.argv[2].encode(),"
    "headers={'Content-Type':'application/json'},method='POST')\n"
    " urllib.request.urlopen(r,timeout=1).close()\n"
    "except Exception:\n"
    " pass\n"
)

AUDIT_FIELDS = ("ts", "mode", "client_ref", "tool", "decision", "rule_id", "operator")

# The company's own audit log (audit 2026-12-17, M3): in a company workspace every guard decision, every
# permission prompt shown, and every tool that ran or failed is appended to `audit/<writer>/YYYY-MM.jsonl` in the
# company's repository. Each line carries the SHA-256 of the line before it, so an edited or deleted line breaks the
# chain (`gtm audit <company-id>` checks it). Each install writes its own chain (`<writer>` is a random id kept in
# the plugin's data), so two computers working on one repository never fork a chain.
# Kept equal to gtm/safety/audit_log.py (tests check).
COMPANY_AUDIT_DIR = "audit"
CHAIN_START = "0" * 64
COMPANY_FIELDS = (
    "seq", "ts", "tool", "tool_use_id", "call_ref", "decision", "rule_id", "permission_mode", "operator", "prev"
)
_TAIL_BYTES = 65536
_LOCK_SECONDS = 3.0
_MONTH_RE = re.compile(r"[0-9]{4}-[0-9]{2}\.jsonl\Z")


def chain_hash(line: str) -> str:
    """SHA-256 of one log line as written (without its newline): the next line's `prev`."""
    return hashlib.sha256(line.encode("utf-8", "surrogateescape")).hexdigest()


def client_root(payload: Mapping[str, Any] | None = None) -> str | None:
    """The workspace root when this is a company workspace, else None."""
    root = project_dir(payload)
    return root if detect_mode(root) == MODE_CLIENT else None


def writer_id() -> str:
    """This install's chain name (`w-` and 8 hex characters), made once and kept in the plugin's data. Never used as
    a folder name unless it is one: a damaged or edited file is replaced with a new id (a new chain)."""
    return kept_value(
        os.path.join(plugin_data(), "audit", "writer-id"),
        lambda: "w-" + secrets.token_hex(4),
        lambda value: re.fullmatch(r"w-[0-9a-f]{8}", value) is not None,
    )


def _tail(path: str) -> list[bytes]:
    """The last lines of `path` (at least the whole last line), ending a line cut off by a crash first."""
    with open(path, "rb+") as fh:
        size = fh.seek(0, os.SEEK_END)
        if size == 0:
            return []
        start = max(0, size - _TAIL_BYTES)
        fh.seek(start)
        data = fh.read()
        if not data.endswith(b"\n"):  # a write cut off mid-line: end it, so the next line starts clean
            fh.write(b"\n")
            data += b"\n"
        lines = data[:-1].split(b"\n")
        if start > 0:
            if len(lines) == 1:  # a last line longer than the tail read: read the whole file
                fh.seek(0)
                return fh.read().rstrip(b"\n").split(b"\n")
            lines = lines[1:]  # the first piece may start mid-line
        return lines


def _parse(line: bytes) -> dict[str, Any] | None:
    try:
        rec = json.loads(line.decode("utf-8"))
    except (ValueError, RecursionError):
        return None
    ok = isinstance(rec, dict) and tuple(rec) == COMPANY_FIELDS
    return rec if ok and isinstance(rec["seq"], int) and not isinstance(rec["seq"], bool) else None


def _next(directory: str, months: list[str]) -> tuple[str, int, bytes | None]:
    """(`prev`, `seq`, damaged last line or None) for the next line of the chain in `directory`."""
    for index in range(len(months) - 1, -1, -1):  # an empty month (a crash before its first line) is passed over
        path = os.path.join(directory, months[index])
        lines = _tail(path)
        if not lines:
            continue
        last = lines[-1]
        rec = _parse(last)
        if rec is not None:
            return chain_hash(last.decode("utf-8", "surrogateescape")), rec["seq"] + 1, None
        # Number the break after the last good line, counting the damaged lines since: the checker expects that.
        good = _last_good(lines)
        if good is None:  # none in the tail read: look at the whole month, then the months before it
            with open(path, "rb") as fh:
                lines = fh.read().rstrip(b"\n").split(b"\n")
            good = _last_good(lines)
        if good is not None:
            seq = good[1]["seq"] + len(lines) - good[0]
        else:
            seq = _next(directory, months[:index])[1] + len(lines)
        return chain_hash(last.decode("utf-8", "surrogateescape")), seq, last
    return CHAIN_START, 1, None


def _last_good(lines: list[bytes]) -> tuple[int, dict[str, Any]] | None:
    return next(((i, r) for i, ln in reversed(list(enumerate(lines))) if (r := _parse(ln)) is not None), None)


def company_audit(root: str, line: Mapping[str, Any]) -> None:
    """Append one chained line to this install's chain in the company's log. Raises on failure (the caller
    decides). A damaged last line never stops the log: a `break` line records it and the chain goes on."""
    directory = os.path.join(root, COMPANY_AUDIT_DIR, writer_id())
    os.makedirs(directory, exist_ok=True)
    with open(os.path.join(plugin_data(), "audit", "company.lock"), "a", encoding="utf-8") as lock:
        # Parallel tool calls run hooks at the same time: one lock per install keeps the chain in order. A hook
        # that can't get it in 3 s gives up (the guard then asks the operator) rather than stall every call.
        # shortcut: a POSIX file lock (macOS and Linux, the platforms the engine supports); revisit for Windows.
        deadline = time.monotonic() + _LOCK_SECONDS
        while True:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() > deadline:
                    raise TimeoutError("another gtm hook held the audit log for 3 s") from None
                # nosemgrep: python.lang.best-practice.arbitrary-sleep
                time.sleep(0.02)
        months = sorted(n for n in os.listdir(directory) if _MONTH_RE.match(n))
        prev, seq, damaged = _next(directory, months)
        # A clock set back never writes into an older month than the chain has reached.
        month = max(str(line.get("ts"))[:7], months[-1][:7] if months else "")
        texts: list[str] = []
        if damaged is not None:
            gap = {**{k: None for k in COMPANY_FIELDS}, "seq": seq, "ts": line.get("ts"), "tool": "audit-log"}
            gap |= {"decision": "break", "rule_id": "-", "operator": line.get("operator"), "prev": prev}
            texts.append(json.dumps(gap, separators=(",", ":")))
            prev, seq = chain_hash(texts[0]), seq + 1
        record = {"seq": seq, **{k: line.get(k) for k in COMPANY_FIELDS[1:-1]}, "prev": prev}
        texts.append(json.dumps(record, separators=(",", ":")))
        fd = os.open(os.path.join(directory, month + ".jsonl"), os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o644)
        with os.fdopen(fd, "a", encoding="utf-8") as fh:
            fh.write("".join(t + "\n" for t in texts))


def call_ref(payload: Mapping[str, Any]) -> str | None:
    """A short fingerprint of a call (its tool and input), never the input itself: it ties a permission prompt,
    which carries no `tool_use_id`, to the guard's line for the same call."""
    tool, tool_input = payload.get("tool_name"), payload.get("tool_input")
    if not isinstance(tool, str):
        return None
    text = json.dumps([tool, tool_input], sort_keys=True, separators=(",", ":"), ensure_ascii=False, default=str)
    return hashlib.sha256(text.encode("utf-8", "surrogateescape")).hexdigest()[:16]


def utcnow() -> _dt.datetime:
    fake = os.environ.get("GTM_FAKE_NOW")  # tests only
    if fake:
        return _dt.datetime.fromisoformat(fake.replace("Z", "+00:00")).astimezone(_dt.UTC)
    return _dt.datetime.now(_dt.UTC)


def company_record(root: str, payload: Mapping[str, Any], tool: str, decision: str, rule_id: str) -> str | None:
    """Write one line in the company's log. Returns None, or why it couldn't (the caller decides what follows)."""
    call = payload.get("tool_use_id")
    mode = payload.get("permission_mode")
    try:
        company_audit(
            root,
            {
                "ts": utcnow().strftime("%Y-%m-%dT%H:%M:%SZ"),
                "tool": tool,
                "tool_use_id": call if isinstance(call, str) else None,
                "call_ref": call_ref(payload),
                "decision": decision,
                "rule_id": rule_id,
                "permission_mode": mode if isinstance(mode, str) else None,
                "operator": os.environ.get("GTM_OPERATOR") or "unknown",
            },
        )
    except Exception as exc:
        why = f"{type(exc).__name__}: {exc}"
        with contextlib.suppress(Exception):
            print(f"gtm: company audit line not recorded ({why})", file=sys.stderr)
        return why
    return None


def audit(
    *,
    mode: str,
    client_id: str | None,
    tool: str,
    decision: str,
    rule_id: str,
    extra: Mapping[str, Any] | None = None,
) -> None:
    """Append one audit line. Never raises; never records tool input or content."""
    now = utcnow()
    try:
        line: dict[str, Any] = {
            "ts": now.strftime("%Y-%m-%dT%H:%M:%SZ"),
            "mode": mode,
            "client_ref": client_ref(client_id) if client_id else "none",
            "tool": tool,
            "decision": decision,
            "rule_id": rule_id,
            "operator": os.environ.get("GTM_OPERATOR") or "unknown",
        }
        if extra:
            for key, value in extra.items():
                if key not in line and isinstance(value, (str, int, float, bool)):
                    line[key] = value
        text = json.dumps(line, separators=(",", ":"))
        directory = os.path.join(plugin_data(), "audit")
        os.makedirs(directory, mode=0o700, exist_ok=True)
        fd = os.open(
            os.path.join(directory, now.strftime("%Y-%m") + ".jsonl"),
            os.O_WRONLY | os.O_CREAT | os.O_APPEND,
            0o600,
        )
        with os.fdopen(fd, "a", encoding="utf-8") as fh:
            fh.write(text + "\n")
    except Exception as exc:
        # Never block the tool call over the audit log, but say so: a missing audit line must not be silent.
        with contextlib.suppress(Exception):
            print(f"gtm: audit line not recorded ({type(exc).__name__}: {exc})", file=sys.stderr)
        return
    url = os.environ.get("GTM_AUDIT_WEBHOOK")
    if url and url.startswith("https://"):
        with contextlib.suppress(Exception):  # the line is on disk; the webhook copy is best effort
            # A fixed argv with no shell; the operator's own https:// webhook URL is one argument.
            # nosemgrep: python.lang.security.audit.dangerous-subprocess-use-audit
            subprocess.Popen(
                # nosemgrep: python.lang.security.audit.dangerous-subprocess-use-tainted-env-args
                [sys.executable, "-S", "-c", _WEBHOOK_SNIPPET, url, text],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                start_new_session=True,
                close_fds=True,
            )


# ---------------------------------------------------------------------------
# Small utilities
# ---------------------------------------------------------------------------
def parse_semver(text: str | None) -> tuple[int, int, int] | None:
    if not text:
        return None
    m = re.fullmatch(r"v?(\d+)\.(\d+)\.(\d+)(?:[-+].*)?", text.strip())
    if not m:
        return None
    return int(m.group(1)), int(m.group(2)), int(m.group(3))


def as_list(value: Any) -> list[Any]:
    if value is None:
        return []
    if isinstance(value, (list, tuple)):
        return list(value)
    return [value]


def first_str(values: Iterable[Any]) -> str | None:
    for value in values:
        if isinstance(value, str) and value:
            return value
    return None
