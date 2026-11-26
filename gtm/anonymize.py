"""Anonymization and leak detection (spec §3.6, §3.8.5, §9.3).

- `client_ref`: salted HMAC so refs can't be reversed by hashing guessed names.
- Denylist matching for client identifiers (ids, names, aliases, domains).
- PII patterns (emails, phone numbers) with a placeholder allowlist.
- Key-like secret detection.
"""

from __future__ import annotations

import copy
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

# Terms too generic to deny on their own (would flag ordinary prose).
_MIN_TERM_LEN = 3


def denylist_from_clients(clients: Iterable[Mapping[str, Any]]) -> list[str]:
    """Identifiers from client.json or registry entries."""
    terms: set[str] = set()
    for c in clients:
        for key in ("id", "display_name"):
            if c.get(key):
                terms.add(str(c[key]))
        for alias in c.get("aliases") or []:
            terms.add(str(alias))
        for domain in c.get("domains") or []:
            domain = str(domain).lower()
            terms.add(domain)
            stem = domain.split(".")[0]
            if len(stem) >= 5:
                terms.add(stem)
    return sorted(t for t in (t.strip() for t in terms) if len(t) >= _MIN_TERM_LEN)


def denylist_from_registry(registry: Mapping[str, Any] | list[Any]) -> list[str]:
    clients = registry.get("clients", []) if isinstance(registry, Mapping) else registry
    return denylist_from_clients(c for c in clients if isinstance(c, Mapping))


def denylist_from_env(value: str | None = None) -> list[str]:
    """CLIENT_DENYLIST secret: comma- or newline-separated terms."""
    raw = value if value is not None else os.environ.get(DENYLIST_ENV, "")
    terms = {t.strip() for t in re.split(r"[,\n]", raw)}
    return sorted(t for t in terms if len(t) >= _MIN_TERM_LEN)


def _term_regex(term: str) -> re.Pattern[str]:
    # Separators in names ("acme-health", "Acme Health") match any of space/-/_.
    parts = [re.escape(p) for p in re.split(r"[\s_-]+", term) if p]
    body = r"[\s_-]*".join(parts)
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


def find_identifiers(text: str, denylist: Iterable[str]) -> list[Finding]:
    """Denylist matches; a match inside a longer match ("Acme" in "Acme Health") is reported once."""
    spans: list[tuple[int, int, str]] = []
    for term in denylist:
        spans.extend((m.start(), m.end(), m.group(0)) for m in _term_regex(term).finditer(text))
    spans.sort(key=lambda s: (s[0], -(s[1] - s[0])))
    found: list[Finding] = []
    covered_until = -1
    for start, end, match in spans:
        if end <= covered_until:
            continue
        found.append(Finding("identifier", match, _line_of(text, start)))
        covered_until = max(covered_until, end)
    return found


def redact(text: str, denylist: Iterable[str], placeholder: str = "{{company}}") -> str:
    for term in sorted(denylist, key=len, reverse=True):
        text = _term_regex(term).sub(placeholder, text)
    return text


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
_HEX_RE = re.compile(r"^[0-9a-f]+$")
# GTM entry ids (snap-20261121T2104Z-..., dec-..., les-...) are structured, not secrets.
_GTM_ID_RE = re.compile(r"^(?:snap|dec|win|anti|les|pat|pb|fw)-\d{8}(?:T\d{4}Z)?-[a-z0-9-]+$")
SECRET_REF_RE = re.compile(r"^(?:op://[^\s]+|vault:[^\s]+|env:[A-Z_][A-Z0-9_]*|keychain:[A-Za-z0-9._-]+)$")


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


SESSION_KEY_VAR = "GTM_SENDING_KEY"  # same name as gtm.bootstrap.SENDING_KEY_VAR


def find_secrets(text: str) -> list[Finding]:
    found = [Finding("secret", m.group(0), _line_of(text, m.start())) for m in KNOWN_SECRET_RE.finditer(text)]
    # The session's own sending key, whatever its shape (an all-hex key would pass the checks below).
    key = os.environ.get(SESSION_KEY_VAR, "")
    if len(key) >= 8 and key in text:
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
    source["client_refs"] = [client_ref(client_id, salt)]
    out["source"] = source
    for key in ("title",):
        if isinstance(out.get(key), str):
            out[key] = redact(out[key], terms, placeholder)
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
