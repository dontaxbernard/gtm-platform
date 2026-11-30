"""util, config and schema helpers."""

from __future__ import annotations

from datetime import date, datetime
from pathlib import Path

import pytest

from gtm.core import schema, util
from gtm.core.config import DEFAULT_CONFIG, load_config
from gtm.core.util import write_json


def test_frontmatter_roundtrip_keeps_dates_as_strings(tmp_path: Path) -> None:
    data = {"id": "x", "started": "2026-11-04", "locked_at": "2026-11-04T17:00:00Z", "notes": "line1\nline2", "n": 0.25}
    path = tmp_path / "a.md"
    util.write_frontmatter(path, data, "Body text\n")
    loaded, body = util.read_frontmatter(path)
    assert loaded == data
    assert body.strip() == "Body text"
    assert util.render_frontmatter({"a": 1}) == "---\na: 1\n---\n"
    raw, _ = util.parse_frontmatter("---\nd: 2026-11-04\n---\n")
    assert raw["d"] == "2026-11-04"


@pytest.mark.parametrize(
    ("text", "msg"),
    [("no fm", "missing"), ("---\n: [\n---\n", "invalid YAML"), ("---\n- 1\n---\n", "mapping")],
)
def test_frontmatter_errors(text: str, msg: str) -> None:
    with pytest.raises(util.FrontmatterError, match=msg):
        util.parse_frontmatter(text)


def test_time_helpers() -> None:
    dt = util.parse_ts("2026-11-04T17:00:00Z")
    assert util.fmt_ts(dt) == "2026-11-04T17:00:00Z"
    assert util.parse_ts("2026-11-04T17:00:00") == dt
    assert util.parse_ts(dt) is not None
    assert util.parse_date("2026-11-04T10:00:00Z") == date(2026, 11, 4)
    assert util.parse_date(datetime(2026, 11, 4, 3)) == date(2026, 11, 4)
    assert util.parse_date(date(2026, 1, 1)) == date(2026, 1, 1)
    assert util.utcnow().microsecond == 0


def test_ids_and_slugs() -> None:
    assert len(util.rand4()) == 4 and util.rand4().isalnum()
    assert util.slugify("Question Subjects & More!") == "question-subjects-more"
    with pytest.raises(ValueError):
        util.slugify("!!!")
    assert util.is_slug("a-b") and not util.is_slug("A b")


def test_hashing() -> None:
    assert util.canonical_json({"b": 1, "a": "é"}) == '{"a":"é","b":1}'
    assert util.sha256_obj({"a": 1}) == util.sha256_text('{"a":1}')
    assert util.sha256_bytes(b"") == util.sha256_text("")


@pytest.mark.parametrize(
    ("a", "b", "overlap"),
    [
        ({"vertical": "fintech"}, {"verticals": ["fintech", "healthtech"]}, True),
        ({"vertical": "fintech"}, {"verticals": ["healthtech"]}, False),
        ({"vertical": "FinTech", "geo": "US"}, {"verticals": ["fintech"], "geos": []}, True),
        ({"persona": ["CISO", "VP Engineering"]}, {"personas": ["vp engineering"]}, True),
        ({}, {"verticals": ["x"]}, True),
        (None, None, True),
        ({"unknown": "x", "vertical": ""}, {"verticals": ["y"]}, True),
    ],
)
def test_segments_overlap(a: dict | None, b: dict | None, overlap: bool) -> None:
    assert util.segments_overlap(a, b) is overlap


def test_load_config_merges_defaults(tmp_path: Path) -> None:
    assert load_config() == DEFAULT_CONFIG
    assert load_config(tmp_path) == DEFAULT_CONFIG
    write_json(tmp_path / "shared" / "config" / "gtm.json", {"thresholds": {"min_days": 14}})
    cfg = load_config(tmp_path)
    assert cfg["thresholds"]["min_days"] == 14
    assert cfg["thresholds"]["medium"]["p_beat"] == 0.90


def test_schema_helpers() -> None:
    assert schema.validate("index", {"schema_version": 1}) != []
    with pytest.raises(KeyError):
        schema.validate("nope", {})
    for name in schema.SCHEMA_NAMES:
        schema.validate(name, {})  # every schema loads
