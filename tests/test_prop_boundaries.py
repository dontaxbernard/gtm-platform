"""Property tests for the engine's boundaries: privacy scrubbing, the sending-tool import, and the safety hooks.

These are the places where outside data comes in, or company data could get out.
"""

from __future__ import annotations

import string
from pathlib import Path
from typing import Any

import common  # type: ignore[import-not-found]
import guard  # type: ignore[import-not-found]
import pytest
from conftest import examples
from hook_helpers import payload
from hypothesis import given, settings
from hypothesis import strategies as st
from test_hooks import client_ws, plugin_data  # noqa: F401  (fixtures)

from gtm.safety import anonymize
from gtm.sending import connector as sending

lower_word = st.text(string.ascii_lowercase, min_size=3, max_size=10)
prose = st.text(st.characters(codec="utf-8", exclude_categories=["Cs"]), max_size=60)
json_values = st.recursive(
    st.none() | st.booleans() | st.integers() | st.floats() | st.text(max_size=8),
    lambda inner: st.lists(inner, max_size=4) | st.dictionaries(st.text(max_size=8), inner, max_size=4),
    max_leaves=15,
)


# --------------------------------------------------------------------------- #
# Privacy scrubbing (gtm/safety/anonymize.py)
# --------------------------------------------------------------------------- #


@given(st.lists(st.tuples(lower_word, st.sampled_from(["", " ", "-", "_"]), lower_word), min_size=1, max_size=3), prose)
def test_redacted_text_never_still_names_the_company(names: list[tuple[str, str, str]], filler: str) -> None:
    terms = [a + sep + b if sep else a for a, sep, b in names]
    # A name that is part of the placeholder itself ("company") would match the placeholder; leave those out.
    terms = [t for t in terms if t not in "{{company}}"]
    text = f"{filler} {terms[0].title()} Inc. and {terms[-1].upper()}, {filler}"
    clean = anonymize.redact(text, terms)
    assert anonymize.find_identifiers(clean, terms) == []


@given(st.text(min_size=1, max_size=20), st.text(min_size=1, max_size=20), st.text(min_size=1, max_size=20))
def test_client_ref_is_stable_short_and_salted(cid: str, salt: str, other_salt: str) -> None:
    ref = anonymize.client_ref(cid, salt)
    assert ref == anonymize.client_ref(cid, salt)
    assert ref.startswith("c-") and len(ref) == 10 and all(c in string.hexdigits for c in ref[2:])
    if salt != other_salt:
        # Different salts give unrelated refs. Two could match only by a one-in-four-billion coincidence,
        # and these fixed examples contain none.
        assert anonymize.client_ref(cid, other_salt) != ref


@given(
    st.from_regex(r"[a-z][a-z0-9._]{1,10}", fullmatch=True),
    st.from_regex(r"[a-z][a-z0-9]{2,10}\.(com|io|co|net)", fullmatch=True),
    st.text(string.ascii_letters + " ,;:()", max_size=20),
)
def test_a_real_email_is_always_found_and_a_placeholder_never_is(local: str, domain: str, around: str) -> None:
    found = anonymize.find_pii(f"{around} {local}@{domain} {around}")
    assert any(f.kind == "email" and f.match == f"{local}@{domain}" for f in found)
    assert anonymize.find_pii(f"{around} {local}@example.com {around}") == []


@given(
    st.sampled_from(["sk-", "ghp_", "github_pat_", "xoxb-", "AKIA"]),
    st.text(string.ascii_uppercase + string.digits, min_size=24, max_size=40),
    prose,
)
def test_known_key_shapes_are_always_caught(prefix: str, body: str, around: str) -> None:
    assert anonymize.find_secrets(f"{around} {prefix}{body} {around}")


@given(st.sampled_from(["snap", "dec", "win", "les", "pat"]), st.integers(20200101, 20991231), lower_word)
def test_engine_ids_are_never_mistaken_for_secrets(kind: str, day: int, slug: str) -> None:
    assert not anonymize.looks_like_secret(f"{kind}-{day}-{slug}-{slug[::-1]}-a1b2")


@given(st.sampled_from(["op://vault/item", "env:GTM_SENDING_KEY", "keychain:gtm"]), st.sampled_from(["\n", " x"]))
def test_secret_refs_with_trailing_junk_are_refused(ref: str, junk: str) -> None:
    assert anonymize.is_valid_secret_ref(ref)
    assert not anonymize.is_valid_secret_ref(ref + junk)


# --------------------------------------------------------------------------- #
# Sending-tool import (gtm/sending/connector.py)
# --------------------------------------------------------------------------- #


@given(json_values)
def test_any_tool_output_is_mapped_or_refused_cleanly(raw: Any) -> None:
    try:
        out = sending.map_metrics(sending.IDENTITY_ADAPTER, raw)
    except sending.ConnectorError:
        return
    assert out["campaign_ref"] and out["arms"]
    assert all(isinstance(v, int) and v >= 0 for arm in out["arms"] for k, v in arm.items() if k != "arm_ref")


@given(
    st.lists(
        st.fixed_dictionaries(
            {"arm_ref": st.from_regex(r"arm-[a-z0-9]{1,6}", fullmatch=True)},
            optional={name: st.integers(0, 10**6) | st.integers(0, 10**6).map(str) for name in sending.CONTRACT_COUNTERS},
        ),
        min_size=1,
        max_size=4,
    )
)
def test_identity_mapping_keeps_every_count(arms: list[dict[str, Any]]) -> None:
    adapter = {**sending.IDENTITY_ADAPTER}
    adapter["metrics"] = {**adapter["metrics"], "counters": {}}
    present = sorted({k for a in arms for k in a if k != "arm_ref"})
    adapter["metrics"]["counters"] = {k: k for k in present if all(k in a for a in arms)}
    out = sending.map_metrics(adapter, {"campaign_ref": "camp-1", "arms": arms})
    for got, given_arm in zip(out["arms"], arms, strict=True):
        assert got == {"arm_ref": given_arm["arm_ref"], **{k: int(given_arm[k]) for k in adapter["metrics"]["counters"]}}


@given(st.dictionaries(st.sampled_from(["Interested", "interested ", "OOO", "Meeting", "no"]), st.integers(0, 500)))
def test_label_totals_count_only_the_counted_labels(table: dict[str, int]) -> None:
    spec = {"labels": "x", "count": ["interested", "meeting"], "ignore": ["ooo", "no", "interested "]}
    try:
        total = sending._labels(table, spec, "positive_replies")
    except sending.ConnectorError as exc:
        # Labels match without regard to case, so the same label twice is refused.
        assert "twice" in str(exc)
        return
    assert total == sum(v for k, v in table.items() if k.lower() in {"interested", "meeting"})


@given(st.text(st.characters(categories=["Nd", "No"]), min_size=1, max_size=3))
def test_odd_digits_in_a_path_or_count_never_crash(digits: str) -> None:
    assert sending._get(["a", "b"], digits) in ("a", "b", sending._MISSING)
    with pytest.raises(sending.ConnectorError):
        sending._num(digits if not (digits.isascii() and digits.isdigit()) else "x", "delivered")


# --------------------------------------------------------------------------- #
# Safety hooks (hooks/guard.py, hooks/common.py)
# --------------------------------------------------------------------------- #

VERDICTS = {guard.DENY, guard.ASK, guard.ALLOW, guard.PASS}
TOOLS = st.sampled_from(["Bash", "Write", "Edit", "Read", "WebFetch", "mcp__sending__get_report", "Glob", "Task"])


@given(TOOLS, st.dictionaries(st.sampled_from(["command", "file_path", "content", "url", "old_string"]), json_values))
@settings(max_examples=examples(150))
def test_the_guard_never_crashes_on_any_tool_input(client_ws: Path, tool: str, tool_input: dict[str, Any]) -> None:  # noqa: F811
    decision, _ = guard.evaluate(payload(tool, tool_input, client_ws))
    assert decision.kind in VERDICTS


@given(st.text(string.printable, max_size=80))
@settings(max_examples=examples(150))
def test_the_guard_never_crashes_on_any_shell_command(client_ws: Path, command: str) -> None:  # noqa: F811
    decision, _ = guard.evaluate(payload("Bash", {"command": command}, client_ws))
    assert decision.kind in VERDICTS


@given(
    st.from_regex(r"[a-z]{2,8}\.[a-z]{2,8}", fullmatch=True),
    st.from_regex(r"[a-z]{2,8}(\.[a-z]{2,8})?\.(io|co|net)", fullmatch=True),
    st.sampled_from(["context/voice.md", "playbooks/email/x.yaml"]),
)
def test_writing_a_real_email_is_always_blocked(client_ws: Path, local: str, domain: str, target: str) -> None:  # noqa: F811
    decision, _ = guard.evaluate(payload("Write", {"file_path": target, "content": f"Reach {local}@{domain}"}, client_ws))
    assert (decision.kind, decision.rule) == (guard.DENY, "G6")
    assert f"{local}@{domain}" not in decision.reason


@given(lower_word, lower_word, lower_word)
def test_allowed_hosts_cover_subdomains_but_not_look_alikes(sub: str, name: str, other: str) -> None:
    domain = f"{name}.test"
    assert guard.host_allowed(f"{sub}.{domain}", [domain])
    # A wildcard entry also allows the bare domain, and case and a trailing dot don't matter.
    assert guard.host_allowed(domain.upper() + ".", [f"*.{domain}"])
    assert not guard.host_allowed(f"{other}{domain}", [domain])
    assert not guard.host_allowed(f"{domain}.{other}", [domain])


@given(st.lists(st.sampled_from(["a", "b", "..", ".", "c d"]), max_size=6))
def test_is_within_matches_where_a_path_really_lands(tmp_path_factory: pytest.TempPathFactory, parts: list[str]) -> None:
    root = common.canon(str(tmp_path_factory.getbasetemp()))
    path = common.canon("/".join(parts) or ".", root)
    assert common.is_within(path, root) == (path == root or path.startswith(root + "/"))
