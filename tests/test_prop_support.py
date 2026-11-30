"""Property tests for the supporting modules: config merging, compliance, the company registry, the leak scan,
and the hook copies of the privacy checks (which must agree with gtm/safety/anonymize.py).
"""

from __future__ import annotations

import copy
import string
import tempfile
from pathlib import Path
from typing import Any

import common  # type: ignore[import-not-found]
import hook_helpers  # noqa: F401  (puts hooks/ on sys.path)
import pytest
from conftest import build_shared, examples
from hypothesis import given, settings
from hypothesis import strategies as st

from gtm.core import config
from gtm.safety import anonymize, compliance, leaks
from gtm.setup import registry

ids = st.from_regex(r"[a-z][a-z0-9]{2,8}(-[a-z0-9]{2,6})?", fullmatch=True)
fragment = st.one_of(
    st.from_regex(r"[a-z]{1,8}@[a-z]{2,8}\.(io|com|test|example)", fullmatch=True),
    st.sampled_from(["noreply@github.com", "dev@users.noreply.github.com", "+1 415 867 5309", "555-0142"]),
    st.from_regex(r"\(\d{3}\) \d{3}-\d{4}", fullmatch=True),
    st.text(string.ascii_letters + " .,:;", max_size=12),
)


@given(st.lists(fragment, max_size=6))
def test_hook_and_engine_privacy_checks_agree(parts: list[str]) -> None:
    text = " ".join(parts)
    engine = {f.match for f in anonymize.find_pii(text)}
    hook = set(common.find_pii(text))
    # The hook also lets no-reply commit addresses through; otherwise the two must find the same things.
    assert hook <= engine
    assert {m for m in engine - hook if not common.is_placeholder_email(m)} == set()


@given(st.from_regex(r"[a-z]{2,10}@[a-z]{2,10}\.io", fullmatch=True) | st.from_regex(r"\+1 \d{3} \d{3} \d{4}", fullmatch=True))
def test_hook_reasons_never_echo_the_personal_detail(value: str) -> None:
    masked = common.redact(value)
    assert value not in masked
    assert not any(ch.isdigit() for ch in masked)


nested = st.recursive(
    st.integers() | st.text(max_size=5),
    lambda inner: st.dictionaries(st.sampled_from(["thresholds", "promotion", "low", "p_beat", "x"]), inner, max_size=3),
    max_leaves=8,
)


@given(st.dictionaries(st.sampled_from(sorted(config.DEFAULT_CONFIG)), nested, max_size=4))
def test_config_overrides_win_and_defaults_survive(override: dict[str, Any]) -> None:
    before = copy.deepcopy(config.DEFAULT_CONFIG)
    merged = config._merge(config.DEFAULT_CONFIG, override)
    assert before == config.DEFAULT_CONFIG, "merging must never change the defaults"
    for key, value in override.items():
        if not isinstance(value, dict):
            assert merged[key] == value
    for key in config.DEFAULT_CONFIG:
        assert key in merged


@given(st.lists(st.text(string.ascii_lowercase + "._", min_size=1, max_size=12), max_size=6), st.data())
def test_banned_and_unknown_pattern_keys_are_always_flagged(keys: list[str], data: st.DataObject) -> None:
    banned = {k: "reason" for k in data.draw(st.lists(st.sampled_from(keys), max_size=3)) if keys} if keys else {}
    taxonomy = set(data.draw(st.lists(st.sampled_from(keys), max_size=3))) if keys else set()
    errors = compliance.check_pattern_keys(keys, banned, taxonomy)
    for key in keys:
        if key in banned or key not in taxonomy:
            assert any(f"'{key}'" in e for e in errors)
    assert len(errors) == sum(1 for k in keys if k in banned or k not in taxonomy)


def _entry(cid: str, status: str = "active", aliases: list[str] | None = None) -> dict[str, Any]:
    return {
        "id": cid,
        "display_name": cid.title(),
        "aliases": aliases or [],
        "domains": [f"{cid}.test"],
        "repo": f"acme-ops/gtm-client-{cid}",
        "owners": ["@alex-operator"],
        "status": status,
    }


@given(st.lists(ids, min_size=1, max_size=5, unique=True), st.lists(st.text(string.ascii_lowercase, min_size=3, max_size=6), max_size=3))
@settings(max_examples=examples(30))
def test_registry_round_trips_and_reactivation_keeps_old_names(cids: list[str], new_aliases: list[str]) -> None:
    with tempfile.TemporaryDirectory() as tmp:
        review = Path(tmp)
        for cid in cids:
            registry.add(review, _entry(cid, aliases=["old-name"]))
        assert registry.ids(review) == cids
        with pytest.raises(registry.RegistryError):
            registry.add(review, _entry(cids[0]))
        registry.update(review, cids[0], status="inactive")
        back = registry.add(review, _entry(cids[0], aliases=sorted(set(new_aliases))))
        # Old names stay on the denylist after a rehire.
        assert "old-name" in back["aliases"] and set(new_aliases) <= set(back["aliases"])
        assert registry.get(review, cids[0]) == back


@given(st.text(string.ascii_lowercase, min_size=4, max_size=10), st.text(string.ascii_letters + " \n", max_size=40))
@settings(max_examples=examples(20))
def test_the_leak_scan_always_finds_a_planted_company_name(name: str, filler: str) -> None:
    with tempfile.TemporaryDirectory() as tmp:
        root = build_shared(Path(tmp) / "shared")
        (root / "lessons" / "note.md").write_text(f"{filler}\nWorked well at {name.title()} last quarter.\n{filler}")
        hits = [i for i in leaks.scan(root, [name]) if i.rule == "identity"]
        assert any(i.path == "lessons/note.md" for i in hits)


GTM = Path(__file__).resolve().parent.parent / "gtm"
HOOKS = GTM.parent / "hooks"


def test_no_validation_pattern_ends_in_a_bare_dollar() -> None:
    """In Python, `$` also matches just before a trailing newline, so `^ref$` accepts "ref\\n". Validation
    patterns end in `\\Z` instead. Multi-line searches (re.M), where `$` means end of line, are allowed."""
    import re

    bad = [
        f"{p.name}:{i}"
        for p in sorted(GTM.rglob("*.py"))
        for i, line in enumerate(p.read_text().splitlines(), 1)
        if re.search(r'r"\^[^"]*\$"', line) and "re.M" not in line
    ]
    assert bad == []


def test_test_only_libraries_never_reach_the_engine() -> None:
    """Hypothesis, SciPy and NumPy are for tests only: nothing that ships may import them."""
    import re

    pattern = re.compile(r"^\s*(?:import|from)\s+(hypothesis|scipy|numpy)\b", re.M)
    hits = [p.name for p in [*GTM.rglob("*.py"), *HOOKS.glob("*.py")] if pattern.search(p.read_text())]
    assert hits == []
