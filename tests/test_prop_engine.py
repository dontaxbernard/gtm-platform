"""Property tests for the rest of the engine: shared helpers, planning and holdouts, promotion rules, releases,
onboarding inputs, the Friday review and the learning loop's ids.
"""

from __future__ import annotations

import json
import re
import string
import tempfile
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from conftest import ARMS_AB, build_client, build_shared, examples
from hypothesis import assume, given, settings
from hypothesis import strategies as st

from gtm.brain import loop, release
from gtm.core.schema import SCHEMA_DIR
from gtm.core.util import (
    fmt_ts,
    is_slug,
    load_yaml,
    parse_frontmatter,
    parse_ts,
    render_frontmatter,
    slugify,
)
from gtm.digest import friday_prep, review
from gtm.experiments import entries, prereg, promotion
from gtm.setup import bootstrap

aware = st.datetimes(datetime(2000, 1, 1), datetime(2099, 12, 31), timezones=st.just(UTC))
keys = st.text(string.ascii_lowercase + "_", min_size=1, max_size=10)
scalars = st.none() | st.booleans() | st.integers(-(10**9), 10**9) | st.text(max_size=20)
yaml_safe = st.recursive(
    scalars, lambda inner: st.lists(inner, max_size=3) | st.dictionaries(keys, inner, max_size=3), max_leaves=10
)


# --------------------------------------------------------------------------- #
# Shared helpers (gtm/core/util.py)
# --------------------------------------------------------------------------- #


@given(aware)
def test_timestamps_round_trip_to_the_second(dt: datetime) -> None:
    assert parse_ts(fmt_ts(dt)) == dt.replace(microsecond=0)
    assert fmt_ts(parse_ts(fmt_ts(dt))) == fmt_ts(dt)


@given(st.text(max_size=80), st.integers(1, 60))
def test_slugify_always_gives_a_valid_bounded_slug(text: str, max_len: int) -> None:
    try:
        slug = slugify(text, max_len)
    except ValueError:
        assert not any(c in string.ascii_lowercase + string.digits for c in text.lower())
        return
    assert is_slug(slug) and len(slug) <= max_len
    assert slugify(slug, max_len) == slug


@given(st.from_regex(r"[a-z0-9]+(-[a-z0-9]+)*", fullmatch=True), st.sampled_from("\n\r\t "), st.booleans())
def test_is_slug_refuses_anything_with_a_line_break_or_space(slug: str, bad: str, at_end: bool) -> None:
    assert is_slug(slug)
    assert not is_slug(slug + bad if at_end else bad + slug)


@given(st.dictionaries(keys, yaml_safe, min_size=1, max_size=5), st.text(max_size=40))
def test_frontmatter_round_trips(data: dict[str, Any], body: str) -> None:
    body = "\n" + body.replace("\r", "")
    got, got_body = parse_frontmatter(render_frontmatter(data, body))
    assert got == load_yaml(render_frontmatter(data, "").split("---\n")[1])
    assert got == data
    # The body comes back as written, apart from the blank line that separates it from the frontmatter.
    assert got_body.strip("\n") == body.strip("\n")


@given(st.text(max_size=10), st.text(max_size=10))
def test_next_line_characters_survive_a_frontmatter_round_trip(a: str, b: str) -> None:
    # PyYAML used to read an unescaped U+0085 back as a line break, turning it into a space.
    data = {"hypothesis": f"{a}\x85{b}"}
    assert parse_frontmatter(render_frontmatter(data))[0] == data


# --------------------------------------------------------------------------- #
# Planning and holdouts (gtm/experiments/entries.py)
# --------------------------------------------------------------------------- #


@given(st.one_of(st.floats(allow_nan=True, allow_infinity=True), st.integers(-10, 100)))
@settings(max_examples=examples(30))
def test_holdout_is_accepted_only_between_0_and_50_percent(pct: float) -> None:
    with tempfile.TemporaryDirectory() as tmp:
        shared = build_shared(Path(tmp) / "shared")
        repo = entries.ClientRepo(build_client(Path(tmp) / "client", "northwind-pay", shared))
        args: dict[str, Any] = {
            "slug": "holdout-check",
            "hypothesis": "A holdout measures the campaign against sending nothing.",
            "arms": ARMS_AB,
            "pattern_keys": ["subject_line.question"],
            "holdout_pct": pct,
            "daily_sends": 100,
            "planned_per_arm": 1000,
            "now": datetime(2026, 11, 26, tzinfo=UTC),
        }
        if not 0 < pct <= 50:
            with pytest.raises(entries.EntryError):
                entries.plan(repo, **args)
            return
        path = entries.plan(repo, **args)
        dec_id = "dec-" + path.stem[:10].replace("-", "") + path.stem[10:]
        _, d, _ = repo.decision(dec_id)
        assert d["prereg"]["holdout_pct"] == pct
        assert prereg.check_design(d) == []
        # The holdout is part of the sealed design: it cannot change after launch.
        locked = entries.lock(repo, dec_id, datetime(2026, 11, 26, tzinfo=UTC))
        locked["prereg"]["holdout_pct"] = pct / 2
        assert prereg.verify(locked)


# --------------------------------------------------------------------------- #
# Promotion rules (gtm/experiments/promotion.py)
# --------------------------------------------------------------------------- #

PROMO = {"min_confidence": "medium", "min_clients_segment": 2, "min_clients_universal": 3, "min_verticals_universal": 2}
evidence = st.lists(
    st.fixed_dictionaries(
        {
            "client_ref": st.sampled_from(["c-00000001", "c-00000002", "c-00000003", "c-00000004"]),
            "relative_lift": st.floats(-0.9, 3).filter(lambda x: abs(x) > 1e-3),
            "confidence": st.sampled_from(["low", "medium", "high"]),
            "vertical": st.sampled_from(["fintech", "saas", "health"]),
            "outcome": st.sampled_from(["win", "loss", "inconclusive"]),
        }
    ),
    min_size=1,
    max_size=6,
)


@given(evidence)
def test_universal_scope_is_never_easier_than_segment_scope(ev: list[dict[str, Any]]) -> None:
    if not promotion.scope_problems(ev, "universal", PROMO):
        assert not promotion.scope_problems(ev, "segment", PROMO)


@given(evidence)
def test_effect_summaries_match_the_evidence(ev: list[dict[str, Any]]) -> None:
    lo, hi = promotion.effect_range(ev) or (0, 0)
    assert lo <= hi
    assert all(round(lo, 4) <= round(e["relative_lift"], 4) <= hi for e in ev)
    ratio = promotion.effect_ratio(ev)
    if ratio is not None:
        assert ratio >= 1.0
    weakest = promotion.weakest_confidence(ev)
    assert all(promotion.stats.confidence_at_least(e["confidence"], weakest) for e in ev)


@given(evidence, evidence)
def test_mixed_directions_are_always_flagged(ups: list[dict[str, Any]], downs: list[dict[str, Any]]) -> None:
    ev = [{**e, "relative_lift": abs(e["relative_lift"])} for e in ups]
    ev += [{**e, "relative_lift": -abs(e["relative_lift"])} for e in downs]
    assert "evidence points in both directions" in promotion.scope_problems(ev, "segment", PROMO)


# --------------------------------------------------------------------------- #
# Releases and onboarding inputs (gtm/brain/release.py, gtm/setup/bootstrap.py)
# --------------------------------------------------------------------------- #

versions = st.tuples(st.integers(0, 999), st.integers(0, 999), st.integers(0, 999))


@given(versions, st.sampled_from(release.PARTS))
def test_a_release_always_moves_the_version_forward(v: tuple[int, int, int], part: str) -> None:
    text = ".".join(map(str, v))
    nxt = bootstrap.semver(release.next_version(text, part))
    assert nxt is not None and nxt > v
    assert bootstrap.semver("v" + text) == v


@given(st.text(max_size=12))
def test_only_real_semantic_versions_parse(text: str) -> None:
    parsed = bootstrap.semver(text)
    if parsed is not None:
        # Whatever parses is exactly three dot-separated numbers, optionally after a "v" and inside spaces.
        assert tuple(int(p) for p in text.strip().removeprefix("v").split(".")) == parsed
    assert bootstrap.semver(text + "\n.1") is None


@given(
    st.from_regex(r"https://[a-z0-9.-]{1,20}(/[a-z0-9._~-]{0,10}){0,3}", fullmatch=True),
    st.sampled_from(["\n", "?key=1", "#x", " ", "\r\nX-Evil: 1"]),
)
def test_sending_tool_url_refuses_credentials_queries_and_line_breaks(url: str, junk: str) -> None:
    cfg = bootstrap.mcp_config(url)
    assert cfg["mcpServers"]["sending"]["url"] == url
    assert "GTM_SENDING_KEY" not in url
    with pytest.raises(bootstrap.BootstrapError):
        bootstrap.mcp_config(url + junk)
    with pytest.raises(bootstrap.BootstrapError):
        bootstrap.mcp_config(url, header="Authorization" + junk)


# --------------------------------------------------------------------------- #
# Friday review, learning loop and review session ids
# --------------------------------------------------------------------------- #

LESSON_ID = json.loads((SCHEMA_DIR / "lesson.schema.json").read_text())[
    "properties"
]["id"]["pattern"].rstrip("$")
pattern_keys = st.lists(st.from_regex(r"[a-z]{2,10}(_[a-z]{2,8})?\.[a-z]{2,10}(_[a-z]{2,8})?", fullmatch=True), min_size=1, max_size=4)


@given(st.sampled_from(["email", "linkedin"]), pattern_keys, st.sampled_from(["positive", "negative"]))
def test_review_grouping_ignores_key_order_and_repeats(channel: str, keys_: list[str], polarity: str) -> None:
    key = friday_prep.group_key(channel, keys_, polarity)
    assert key == friday_prep.group_key(channel, list(reversed(keys_)) + keys_[:1], polarity)
    entry = friday_prep.entry_id(key, polarity, sorted(set(keys_)), date(2026, 11, 27))
    assert re.fullmatch(LESSON_ID, entry), entry
    assert entry == friday_prep.entry_id(key, polarity, list(reversed(sorted(set(keys_)))), date(2026, 11, 27))
    assert "\n" not in entry and " " not in entry


@given(aware, st.integers(1, 10**6))
def test_run_ids_sort_in_time_order(dt: datetime, seconds: int) -> None:
    later = dt + timedelta(seconds=seconds)
    assert loop.run_id_for(dt) < loop.run_id_for(later)


@given(st.dates(date(2000, 1, 1), date(2099, 12, 31)), st.integers(1, 3650))
def test_review_branches_sort_in_date_order(day: date, gap: int) -> None:
    assume(day + timedelta(days=gap) <= date(2099, 12, 31))
    assert review.branch_for(day) < review.branch_for(day + timedelta(days=gap))
