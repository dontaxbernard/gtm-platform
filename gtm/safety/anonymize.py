"""Anonymization and leak detection (spec §3.6, §3.8.5, §9.3).

- `client_ref`: salted HMAC so refs can't be reversed by hashing guessed names.
- Denylist matching for client identifiers (ids, names, aliases, domains).
- PII patterns (emails, phone numbers) with a placeholder allowlist.
- Key-like secret detection.
"""

from __future__ import annotations

import copy
import functools
import hashlib
import hmac
import json
import math
import os
import re
from collections import Counter
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Any

SALT_ENV = "GTM_REF_SALT"
DENYLIST_ENV = "CLIENT_DENYLIST"


class AnonymizeError(ValueError):
    pass


def client_ref(client_id: str, salt: str | None = None) -> str:
    """`c-` + first 8 hex chars of HMAC-SHA256(client_id, salt)."""
    salt = salt if salt is not None else os.environ.get(SALT_ENV)
    if not salt:
        raise AnonymizeError(f"{SALT_ENV} is required to compute client_ref")
    digest = hmac.new(salt.encode("utf-8"), client_id.encode("utf-8"), hashlib.sha256).hexdigest()
    return "c-" + digest[:8]


# --------------------------------------------------------------------------- #
# Denylist
# --------------------------------------------------------------------------- #

# Terms too short to deny on their own (would flag ordinary prose).
_MIN_TERM_LEN = 3
# Words too common to deny when they are only the first word of a name or a domain stem. A company
# called "Blue Harbor" is still caught as "Blue Harbor"; it just doesn't turn every "blue" into a leak.
GENERIC_WORDS = frozenset(
    {
        "the",
        "and",
        "for",
        "all",
        "one",
        "our",
        "you",
        "your",
        "get",
        "try",
        "use",
        "app",
        "hey",
        "new",
        "big",
        "top",
        "pro",
        "max",
        "now",
        "first",
        "global",
        "united",
        "american",
        "national",
        "international",
        "general",
        "open",
        "smart",
        "digital",
        "data",
        "cloud",
        "health",
        "care",
        "labs",
        "lab",
        "group",
        "company",
        "systems",
        "solutions",
        "tech",
        "technologies",
        "software",
        "services",
        "partners",
        "capital",
        "bank",
        "pay",
        "blue",
        "red",
        "green",
        "black",
        "white",
        "gold",
        "silver",
        "north",
        "south",
        "east",
        "west",
        "next",
        "prime",
        "true",
        "real",
        "best",
        "good",
        "great",
        "simple",
        "bright",
        "clear",
        "direct",
        "mobile",
        "online",
        "web",
        "net",
        "home",
        "life",
        "work",
        "team",
        "hello",
        "meet",
        "join",
    }
)


def _short_names(c: Mapping[str, Any]) -> set[str]:
    """How people usually shorten a company: the first word of its name and the stem of each domain."""
    out: set[str] = set()
    words = re.split(r"[\s,]+", str(c.get("display_name") or "").strip())
    if len(words) > 1 and words[0]:
        out.add(words[0])
    for domain in c.get("domains") or []:
        out.add(str(domain).lower().split(".")[0])
    return {t for t in out if len(t) >= _MIN_TERM_LEN and t.lower() not in GENERIC_WORDS}


def denylist_from_clients(clients: Iterable[Mapping[str, Any]]) -> list[str]:
    """Identifiers from client.json or registry entries: id, name, aliases, domains and short names."""
    terms: set[str] = set()
    for c in clients:
        # Guessing here would drop a name from every later check without a word.
        if not isinstance(c, Mapping):
            raise AnonymizeError(f"a company's details must be listed by name, not as a {type(c).__name__}")
        for key in ("aliases", "domains"):
            if not isinstance(c.get(key) or [], list):
                who = f"company {c.get('id') or 'with no id'}"
                raise AnonymizeError(f"{who}: '{key}' must be a list, not a {type(c[key]).__name__}")
        for key in ("id", "display_name"):
            if c.get(key):
                terms.add(str(c[key]))
        for alias in c.get("aliases") or []:
            terms.add(str(alias))
        for domain in c.get("domains") or []:
            terms.add(str(domain).lower())
        terms |= _short_names(c)
    return sorted(t for t in (t.strip() for t in terms) if len(t) >= _MIN_TERM_LEN)


def denylist_from_registry(registry: Mapping[str, Any] | list[Any]) -> list[str]:
    clients = registry.get("clients", []) if isinstance(registry, Mapping) else registry
    if not isinstance(clients, list):
        raise AnonymizeError(f"the list of companies must be a list, not a {type(clients).__name__}")
    return denylist_from_clients(c for c in clients if isinstance(c, Mapping))


def denylist_from_env(value: str | None = None) -> list[str]:
    """CLIENT_DENYLIST secret: comma- or newline-separated terms."""
    raw = value if value is not None else os.environ.get(DENYLIST_ENV, "")
    terms = {t.strip() for t in re.split(r"[,\n]", raw)}
    return sorted(t for t in terms if len(t) >= _MIN_TERM_LEN)


# Look-alike characters a company name may be written with: digits and symbols that read as letters,
# Cyrillic and Greek letters that look Latin, full-width forms, and invisible characters inside a name
# ("N0rthwind", "Nοrthwind" with a Greek omicron, "North\u200bwind"; audit 2026-12-17). Each pair is
# "<look-alike><letter>". Names are matched on the original text, so separators such as "|" and "$" still
# count as word boundaries, and the plain letter is matched exactly as before: a look-alike only adds
# matches. A match with no letter in it ("501" for a name "Sol") is ignored unless the name has no letter.
# Kept equal to hooks/common.py (tests check).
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


@functools.lru_cache(maxsize=1024)
def _term_regex(term: str) -> re.Pattern[str]:
    # Separators in names ("acme-health", "Acme Health") match any run of space/-/_.
    body = lookalike_pattern(term, r"[\s_-]*")
    return re.compile(rf"(?<![a-z0-9]){body}(?![a-z0-9])", re.IGNORECASE)


@dataclass(frozen=True)
class Finding:
    kind: str  # identifier | email | phone | secret
    match: str
    line: int

    def redacted(self) -> str:
        if self.kind == "identifier":
            return self.match
        if len(self.match) <= 4:
            return "****"
        return self.match[:2] + "…" + self.match[-2:]


def _line_of(text: str, pos: int) -> int:
    return text.count("\n", 0, pos) + 1


def _identifier_spans(text: str, denylist: Iterable[str]) -> list[tuple[int, int, str]]:
    """(start, end, matched text) of every denylist match, look-alikes included."""
    return [
        (m.start(), m.end(), m.group())
        for term in denylist
        for m in _term_regex(term).finditer(text)
        if counts_as_match(m.group(), term)
    ]


def find_identifiers(text: str, denylist: Iterable[str]) -> list[Finding]:
    """Denylist matches; a match inside a longer match ("Acme" in "Acme Health") is reported once."""
    spans = _identifier_spans(text, denylist)
    spans.sort(key=lambda s: (s[0], -(s[1] - s[0])))
    found: list[Finding] = []
    covered_until = -1
    for start, end, match in spans:
        if end <= covered_until:
            continue
        found.append(Finding("identifier", match, _line_of(text, start)))
        covered_until = max(covered_until, end)
    return found


LEGAL_SUFFIX_RE = r",?\s+(?:Inc|LLC|L\.L\.C|Ltd|Limited|GmbH|AG|SA|S\.A|BV|B\.V|Corp|Corporation|Co|PLC|Pty)\b\.?"


def redact(text: str, denylist: Iterable[str], placeholder: str = "{{company}}") -> str:
    """Replace every denylisted name with the placeholder, longest first, swallowing a legal suffix
    ("Acme Health Inc." becomes "{{company}}", not "{{company}} Inc.")."""
    for term in sorted(denylist, key=len, reverse=True):
        for start, end, _ in sorted(_identifier_spans(text, [term]), reverse=True):
            text = text[:start] + placeholder + text[end:]
    return re.sub(re.escape(placeholder) + LEGAL_SUFFIX_RE, placeholder, text)


# --------------------------------------------------------------------------- #
# PII
# --------------------------------------------------------------------------- #

EMAIL_RE = re.compile(r"(?<![\w.+-])[\w.+-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,}(?![\w-])")
PHONE_RE = re.compile(
    r"(?<![\w.])(?:\+\d{1,3}[\s.-]?)?(?:\(\d{2,4}\)[\s.-]?|\d{2,4}[\s.-])\d{3,4}[\s.-]\d{3,4}(?!\w|\.\d)"
)
PLACEHOLDER_DOMAINS = ("example.com", "example.org", "example.net")
PLACEHOLDER_TLDS = (".example", ".test", ".invalid", ".localhost")
_FICTIONAL_PHONE = re.compile(r"555[\s.-]?01\d\d")


def is_placeholder_email(addr: str) -> bool:
    local, _, domain = addr.lower().rpartition("@")
    if "{{" in local or domain in PLACEHOLDER_DOMAINS:
        return True
    return domain.endswith(tuple("." + d for d in PLACEHOLDER_DOMAINS) + PLACEHOLDER_TLDS)


def is_placeholder_phone(number: str) -> bool:
    return bool(_FICTIONAL_PHONE.search(number))


def find_pii(text: str) -> list[Finding]:
    found: list[Finding] = []
    for m in EMAIL_RE.finditer(text):
        if not is_placeholder_email(m.group(0)):
            found.append(Finding("email", m.group(0), _line_of(text, m.start())))
    for m in PHONE_RE.finditer(text):
        if not is_placeholder_phone(m.group(0)):
            found.append(Finding("phone", m.group(0), _line_of(text, m.start())))
    return found


# --------------------------------------------------------------------------- #
# Secrets
# --------------------------------------------------------------------------- #

KNOWN_SECRET_RE = re.compile(
    r"(?:sk-[A-Za-z0-9_-]{16,}|gh[pousr]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,}"
    r"|xox[abprs]-[A-Za-z0-9-]{10,}|AKIA[0-9A-Z]{16}|-----BEGIN [A-Z ]*PRIVATE KEY-----)"
)
_TOKEN_RE = re.compile(r"[A-Za-z0-9_\-+/=]{24,}")
_HEX_RE = re.compile(r"^[0-9a-f]+\Z")
# GTM entry ids (snap-20261121T2104Z-..., dec-..., les-...) are structured, not secrets.
_GTM_ID_RE = re.compile(r"^(?:snap|dec|win|anti|les|pat|pb|fw)-\d{8}(?:T\d{4}Z)?-[a-z0-9-]+\Z")
SECRET_REF_RE = re.compile(r"^(?:op://[^\s]+|vault:[^\s]+|env:[A-Z_][A-Z0-9_]*|keychain:[A-Za-z0-9._-]+)\Z")


def shannon_entropy(s: str) -> float:
    if not s:
        return 0.0
    counts = Counter(s)
    n = len(s)
    return -sum(c / n * math.log2(c / n) for c in counts.values())


def looks_like_secret(token: str) -> bool:
    if KNOWN_SECRET_RE.search(token):
        return True
    if len(token) < 24 or _HEX_RE.match(token) or _GTM_ID_RE.match(token):
        return False
    segments = [seg for seg in re.split(r"[-/_]", token) if seg]
    if len(segments) >= 3 and max(len(seg) for seg in segments) <= 16:
        return False  # structured identifier or path (ids, file names), not a random key
    classes = sum(
        (any(ch.islower() for ch in token), any(ch.isupper() for ch in token), any(ch.isdigit() for ch in token))
    )
    return classes == 3 and shannon_entropy(token) >= 3.5


# --------------------------------------------------------------------------- #
# The sending key is never in the session (audit H4): `gtm start` passes only its fingerprint, its length in
# bytes and its SHA-256, so the guard and the secret scan can still spot the key in text without holding it.
# Kept equal to hooks/common.py (tests check).
# --------------------------------------------------------------------------- #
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


SESSION_KEY_VAR = "GTM_SENDING_KEY"  # same name as gtm.setup.bootstrap.SENDING_KEY_VAR


def find_secrets(text: str) -> list[Finding]:
    found = [Finding("secret", m.group(0), _line_of(text, m.start())) for m in KNOWN_SECRET_RE.finditer(text)]
    # The session's own sending key, whatever its shape (an all-hex key would pass the checks below).
    key = os.environ.get(SESSION_KEY_VAR, "")
    fingerprint = parse_fingerprint(os.environ.get(KEY_FP_VAR))
    if len(key) < MIN_KEY_BYTES or key not in text:
        key = (find_key(text, fingerprint) if fingerprint else None) or ""
    if key and key in text:
        found.append(Finding("secret", key, _line_of(text, text.index(key))))
    seen = {f.match for f in found}
    for m in _TOKEN_RE.finditer(text):
        tok = m.group(0)
        if tok not in seen and not any(tok in s or s in tok for s in seen) and looks_like_secret(tok):
            found.append(Finding("secret", tok, _line_of(text, m.start())))
    return found


def is_valid_secret_ref(value: str) -> bool:
    return bool(SECRET_REF_RE.match(value)) and not looks_like_secret(value.split("/")[-1])


# --------------------------------------------------------------------------- #
# Playbook anonymization (IMPLEMENTATION_NOTES A1)
# --------------------------------------------------------------------------- #


def assert_clean(text: str, denylist: Iterable[str], where: str = "text") -> None:
    """Raise if `text` still contains a client identifier, PII, or a key-like value."""
    problems = [*find_identifiers(text, denylist), *find_pii(text), *find_secrets(text)]
    if problems:
        kinds = ", ".join(sorted({f"{f.kind} '{f.redacted()}'" for f in problems}))
        raise AnonymizeError(f"{where} still contains {kinds}")


def anonymize_playbook(
    playbook: Mapping[str, Any],
    *,
    client_id: str,
    denylist: Iterable[str],
    bodies: Mapping[str, str] | None = None,
    salt: str | None = None,
    placeholder: str = "{{company}}",
    ref: str | None = None,
) -> dict[str, Any]:
    """Build the shared (anonymized) version of a client playbook.

    Drops `campaign_ref`, `performance_refs` and `body_template_ref`; replaces
    client refs with salted `client_refs`; redacts identifiers into
    `{{placeholders}}`; inlines generalized `body_template`s from `bodies`
    (ref -> text). Refuses output that still matches the denylist or PII.
    """
    terms = list(denylist)
    bodies = bodies or {}
    out: dict[str, Any] = copy.deepcopy(dict(playbook))
    out["scope"] = "shared"
    out["status"] = "candidate"
    out.pop("performance_refs", None)
    source = dict(out.get("source") or {})
    source.pop("campaign_ref", None)
    source["client_refs"] = [ref or client_ref(client_id, salt)]
    out["source"] = source
    if isinstance(out.get("title"), str):
        out["title"] = redact(out["title"], terms, placeholder)
    for step in out.get("sequence") or []:
        for variant in step.get("variants") or []:
            ref = variant.pop("body_template_ref", None)
            if ref is not None:
                if ref not in bodies:
                    raise AnonymizeError(f"body template '{ref}' was not provided")
                variant["body_template"] = redact(bodies[ref], terms, placeholder)
            for key in ("subject", "body_template"):
                if isinstance(variant.get(key), str):
                    variant[key] = redact(variant[key], terms, placeholder)
    tracking = {"opens": False, "links": False}
    out.setdefault("compliance", {})
    out["compliance"] = {**out["compliance"], "tracking": dict(tracking)}
    if isinstance(out.get("deliverability"), dict):
        out["deliverability"] = {**out["deliverability"], "tracking": dict(tracking)}
    assert_clean(json.dumps(out, ensure_ascii=False), terms, where="shared playbook")
    return out
