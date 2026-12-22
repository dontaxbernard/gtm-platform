"""Anonymization, denylists, PII and secret detection (spec §3.6, §3.8.5; acceptance #7)."""

from __future__ import annotations

import hashlib
import hmac
import re

import pytest
from conftest import client_fixture, examples
from hypothesis import given, settings
from hypothesis import strategies as st

from gtm.safety import anonymize as an


def test_client_ref_requires_salt_and_is_not_reproducible_without_it(monkeypatch: pytest.MonkeyPatch) -> None:
    with pytest.raises(an.AnonymizeError):
        an.client_ref("northwind-pay")
    ref = an.client_ref("northwind-pay", "s3cret-salt")
    assert ref.startswith("c-") and len(ref) == 10
    expected = hmac.new(b"s3cret-salt", b"northwind-pay", hashlib.sha256).hexdigest()[:8]
    assert ref == "c-" + expected
    # Guessing the client id without the salt does not reproduce the ref.
    assert ref != "c-" + hashlib.sha256(b"northwind-pay").hexdigest()[:8]
    assert an.client_ref("northwind-pay", "other-salt") != ref
    monkeypatch.setenv("GTM_REF_SALT", "s3cret-salt")
    assert an.client_ref("northwind-pay") == ref


def test_denylists() -> None:
    terms = an.denylist_from_clients([client_fixture("northwind-pay"), client_fixture("carewell-clinics")])
    assert {
        "northwind-pay",
        "Northwind Pay",
        "Northwind",
        "northwindpay.test",
        "northwindpay",
        "carewellclinics",
    } <= set(terms)
    reg = an.denylist_from_registry({"clients": [client_fixture("ledgerly"), "junk"]})
    assert "Ledgerly Labs" in reg
    assert an.denylist_from_registry([client_fixture("ledgerly")]) == reg
    assert an.denylist_from_env("Acme, Acme Health\nab\n") == ["Acme", "Acme Health"]


def test_find_identifiers_variants_and_boundaries() -> None:
    terms = ["Acme Health", "Acme", "acme-health"]
    text = "acme_health and ACME-Health and Acme.\nNot acmes or zacme."
    found = an.find_identifiers(text, terms)
    assert [f.match for f in found] == ["acme_health", "ACME-Health", "Acme"]
    assert found[-1].line == 1
    assert an.find_identifiers("nothing here", terms) == []


def test_redact() -> None:
    out = an.redact("Acme Health ships with Acme.", ["Acme", "Acme Health"])
    assert out == "{{company}} ships with {{company}}."


@pytest.mark.parametrize(
    ("text", "kinds"),
    [
        ("mail jordan@bigbank.com now", ["email"]),
        ("mail {{first_name}}@{{domain}} or x@example.com or y@mail.example.org or z@corp.test", []),
        ("call +1 415-555-2671.", ["phone"]),
        ("call (415) 555 2671", ["phone"]),
        ("fictional 555-0142 is fine", []),
        ("dates 2026-11-04 and versions 1.0.0 and counts 1170", []),
        ("+44 20 7946 0958", ["phone"]),
        ("npx @anthropic-ai/claude-code@2.1.332 and pkg@latest", []),
    ],
)
def test_find_pii(text: str, kinds: list[str]) -> None:
    assert [f.kind for f in an.find_pii(text)] == kinds


@pytest.mark.parametrize(
    ("token", "secret"),
    [
        ("sk-ant-api03-abcdefghijklmnopqrstuv", True),
        ("ghp_abcdefghijklmnopqrstuvwxyz0123", True),
        ("AKIAABCDEFGHIJKLMNOP", True),
        ("Xk9fQ2mZ7rTq4LpW8nVb3HsJ6dYc1Ga5", True),
        ("a" * 64, False),
        ("0f" * 32, False),  # sha256 hex
        ("snap-20261121T2104Z-sending-camp7f3", False),
        ("snapshots/2026-11-21T2104Z-sending-camp7f3", False),
        ("les-20261010-trigger-event-angle-q7d1", False),
        ("short", False),
        ("alllowercaseandlongbutnodigits", False),
    ],
)
def test_looks_like_secret(token: str, secret: bool) -> None:
    assert an.looks_like_secret(token) is secret


def test_find_secrets_dedupes_known_patterns() -> None:
    found = an.find_secrets(
        "key: sk-ant-api03-Xk9fQ2mZ7rTq4LpW8nVb3HsJ6dYc1Ga5\nother Zq8fQ2mZ7rTq4LpW8nVb3HsJ6dYc1Gx9"
    )
    assert [f.line for f in found] == [1, 2]
    assert found[0].redacted().startswith("sk") and "…" in found[0].redacted()
    assert an.Finding("email", "ab", 1).redacted() == "****"
    assert an.Finding("identifier", "Acme", 1).redacted() == "Acme"
    assert an.shannon_entropy("") == 0.0


@pytest.mark.parametrize(
    ("ref", "ok"),
    [
        ("op://GTM/acme-sending/credential", True),
        ("vault:secret/gtm/acme", True),
        ("env:GTM_SENDING_KEY", True),
        ("env:lowercase", False),
        ("Xk9fQ2mZ7rTq4LpW8nVb3HsJ6dYc1Ga5", False),
        ("op://GTM/Xk9fQ2mZ7rTq4LpW8nVb3HsJ6dYc1Ga5", False),
    ],
)
def test_secret_refs(ref: str, ok: bool) -> None:
    assert an.is_valid_secret_ref(ref) is ok


def _client_playbook() -> dict:
    return {
        "schema_version": 1,
        "id": "pb-20261121-audit-trigger-m4k8",
        "title": "Northwind Pay audit sequence",
        "scope": "client",
        "status": "active",
        "channel": "email",
        "connector_version": "1.0.0",
        "source": {"campaign_ref": "camp-7f3a91c2", "decision_refs": ["dec-20261104-question-subjects-k2p9"]},
        "applies_to": {"verticals": ["fintech"]},
        "pattern_keys": ["angle.trigger_event"],
        "sequence": [
            {"step": 1, "delay_days": 0, "variants": [
                {"id": "A", "subject": "Audit season at Northwind?", "body_template_ref": "bodies/step1-A.md"}]},
            {"step": 2, "delay_days": 3, "variants": [{"id": "A", "subject": None, "thread_reply": True}]},
        ],
        "deliverability": {"daily_cap_per_inbox": 30, "tracking": {"opens": True, "links": False}},
        "compliance": {"opt_out_mechanism": True, "physical_address": True, "suppression_honored": True,
                       "tracking": {"opens": True, "links": False}},
        "performance_refs": ["snap-20261121T2104Z-sending-camp7f3"],
        "created": "2026-11-21",
        "updated": "2026-11-21",
    }  # fmt: skip


def test_anonymize_playbook() -> None:
    terms = an.denylist_from_clients([client_fixture("northwind-pay")])
    shared = an.anonymize_playbook(
        _client_playbook(),
        client_id="northwind-pay",
        denylist=terms,
        bodies={"bodies/step1-A.md": "Saw Northwind Pay is mid-audit. Worth comparing notes?"},
        salt="salt",
    )
    assert shared["scope"] == "shared" and shared["status"] == "candidate"
    assert "campaign_ref" not in shared["source"] and "performance_refs" not in shared
    assert shared["source"]["client_refs"] == [an.client_ref("northwind-pay", "salt")]
    v = shared["sequence"][0]["variants"][0]
    assert "body_template_ref" not in v
    assert v["body_template"] == "Saw {{company}} is mid-audit. Worth comparing notes?"
    assert v["subject"] == "Audit season at {{company}}?"
    assert shared["title"] == "{{company}} audit sequence"
    assert shared["compliance"]["tracking"] == shared["deliverability"]["tracking"] == {"opens": False, "links": False}
    from gtm.safety import compliance

    assert compliance.check_playbook_compliance(shared) == []


def test_anonymize_playbook_refuses_leaks() -> None:
    terms = an.denylist_from_clients([client_fixture("northwind-pay")])
    with pytest.raises(an.AnonymizeError, match="was not provided"):
        an.anonymize_playbook(_client_playbook(), client_id="northwind-pay", denylist=terms, salt="s")
    with pytest.raises(an.AnonymizeError, match="email"):
        an.anonymize_playbook(
            _client_playbook(), client_id="northwind-pay", denylist=terms, salt="s",
            bodies={"bodies/step1-A.md": "Reply to dana@bigbank.com"},
        )  # fmt: skip
    pb = _client_playbook()
    pb["applies_to"] = {"verticals": ["northwindpay.test"]}  # not a redacted field
    with pytest.raises(an.AnonymizeError, match="identifier"):
        an.anonymize_playbook(
            pb, client_id="northwind-pay", denylist=terms, salt="s", bodies={"bodies/step1-A.md": "x"}
        )
    with pytest.raises(an.AnonymizeError):
        an.assert_clean("ok text", ["text"])
    an.assert_clean("ok", ["acme"])


def test_denylist_includes_short_names() -> None:
    terms = an.denylist_from_clients([{"id": "zeta-labs", "display_name": "Zeta Labs", "domains": ["zeta.io"]}])
    assert "Zeta" in terms and "zeta" in terms
    hits = an.find_identifiers("Seen when Zeta's VP replied fast", terms)
    assert [h.match for h in hits] == ["Zeta"]
    # Generic first words and stems are not denied on their own.
    blue = an.denylist_from_clients([{"id": "blue-harbor", "display_name": "Blue Harbor", "domains": ["get.io"]}])
    assert "Blue" not in blue and "get" not in blue and "Blue Harbor" in blue


def test_redact_swallows_legal_suffixes() -> None:
    terms = an.denylist_from_clients([{"id": "acme-health", "display_name": "Acme Health, Inc.", "domains": []}])
    assert an.redact("Acme Health, Inc. ships weekly", terms) == "{{company}} ships weekly"
    assert an.redact("Acme Health Inc ships", terms) == "{{company}} ships"
    assert an.redact("Acme Corporate deal", terms) == "{{company}} Corporate deal"


@pytest.mark.parametrize("text", ["N0rthwind Pay", "Nοrthwind Pay", "NОRTHWIND PAY", "Ｎｏｒｔｈｗｉｎｄ Pay", "n0rthw1nd-pay"])
def test_look_alike_spellings_are_found_and_redacted(text: str) -> None:
    # Audit 2026-12-17: a zero for an o, or a Greek or Cyrillic letter, used to slip past the name check.
    found = an.find_identifiers(f"we saw {text} lift", ["Northwind Pay"])
    assert [f.match for f in found] == [text]
    assert an.redact(f"we saw {text} lift", ["Northwind Pay"]) == "we saw {{company}} lift"


def _old_spans(text: str, term: str) -> set[tuple[int, int]]:
    """The name matcher before the 2026-12-17 audit, copied as it was, to prove the new one finds no less."""
    parts = [re.escape(p) for p in re.split(r"[\s_-]+", term) if p]
    body = r"[\s_-]*".join(parts)
    old = re.compile(rf"(?<![a-z0-9]){body}(?![a-z0-9])", re.IGNORECASE)
    return {(m.start(), m.end()) for m in old.finditer(text)}


_NAME_CHARS = st.sampled_from([*"NorthwindSlAE ", "-", "_"])
_TEXT_CHARS = st.sampled_from([*"NorthwindSolAE01543$|!@ ,.-_\nIіοＮ", "\u200b", "\u0307"])


@settings(max_examples=examples(300))
@given(term=st.text(_NAME_CHARS, min_size=3, max_size=10), text=st.text(_TEXT_CHARS, max_size=40))
def test_the_look_alike_matcher_finds_everything_the_old_one_found(term: str, text: str) -> None:
    new = {(s, e) for s, e, _ in an._identifier_spans(text, [term])}
    assert _old_spans(text, term) <= new


@pytest.mark.parametrize("text", ["|Northwind|Acme|", "$Northwind", "@Northwind", "| N0rthwind |", "(Northwind)"])
def test_separators_next_to_a_name_still_count_as_boundaries(text: str) -> None:
    # Council 2026-12-17: folding "|" and "$" into letters had let markdown tables past the name check.
    assert len(an.find_identifiers(text, ["Northwind"])) == 1
    assert "Northwind" not in an.redact(text, ["Northwind"]).replace("N0rthwind", "")


@pytest.mark.parametrize("text", ["North\u200bwind", "North\u00adwind", "No\u0307rthwind", "N\ufefforthwind"])
def test_invisible_and_combining_characters_inside_a_name_are_found(text: str) -> None:
    assert [f.match for f in an.find_identifiers(f"see {text} now", ["Northwind"])] == [text]


def test_numbers_and_plain_words_are_not_read_as_short_names() -> None:
    text = "we sent 501 emails, 305 replied, 4170 total; all of us hail the wall"
    assert an.find_identifiers(text, ["Sol", "Eos", "Alto", "Ali", "Hall"]) == []
    assert an.redact("Version 501 of Sol, Inc.", ["Sol"]) == "Version 501 of {{company}}"
    # A name made only of digits is still matched by its digits.
    assert [f.match for f in an.find_identifiers("call 1800 today", ["1800"])] == ["1800"]


def test_a_capital_i_may_stand_for_l_but_a_small_i_may_not() -> None:
    assert [f.match for f in an.find_identifiers("PayPaI and Hail", ["PayPal", "Hall"])] == ["PayPaI"]
    assert an.find_identifiers("Northwinds and North wind", ["Northwind"]) == []
