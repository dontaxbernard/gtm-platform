"""Property tests for tamper evidence: pre-registration seals, overlap checks, snapshots and provenance."""

from __future__ import annotations

import copy
from datetime import UTC, datetime
from typing import Any

import pytest
from conftest import examples
from hypothesis import assume, given, settings
from hypothesis import strategies as st

from gtm.core.util import SEGMENT_DIMENSIONS, canonical_json, dump_json, segments_overlap
from gtm.experiments import prereg, provenance
from gtm.sending import snapshots

NOW = datetime(2026, 11, 26, 17, 0, tzinfo=UTC)
words = st.text(st.characters(codec="utf-8", exclude_categories=["Cs"]), min_size=1, max_size=12)
json_values = st.recursive(
    st.none() | st.booleans() | st.integers(-(2**53), 2**53) | st.floats(allow_nan=False) | words,
    lambda inner: st.lists(inner, max_size=4) | st.dictionaries(words, inner, max_size=4),
    max_leaves=12,
)
values = st.lists(st.sampled_from(["fintech", "saas", "VP Eng", " cto ", "emea", "smb", "Health"]), max_size=3)
segments = st.dictionaries(st.sampled_from([*SEGMENT_DIMENSIONS, "vertical", "persona", "geo"]), values, max_size=4)
refs = st.from_regex(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,20}", fullmatch=True)


# --------------------------------------------------------------------------- #
# Canonical JSON: the base of every hash
# --------------------------------------------------------------------------- #


@given(st.dictionaries(words, json_values, max_size=6))
def test_canonical_json_ignores_key_order_and_survives_a_file_round_trip(obj: dict[str, Any]) -> None:
    import json

    reordered = dict(reversed(list(obj.items())))
    assert canonical_json(obj) == canonical_json(reordered)
    assert canonical_json(json.loads(dump_json(obj))) == canonical_json(obj)


# --------------------------------------------------------------------------- #
# Pre-registration seal
# --------------------------------------------------------------------------- #


@st.composite
def designs(draw: st.DrawFn) -> dict[str, Any]:
    n_treat = draw(st.integers(1, 3))
    arms = [{"id": "A", "role": "control"}] + [{"id": f"T{i}", "role": "treatment"} for i in range(n_treat)]
    metrics = {
        "email": ["positive_reply_rate", "reply_rate", "meetings_per_1k"],
        "linkedin": ["linkedin_positive_reply_rate"],
        "phone": ["phone_meeting_rate"],
    }
    channel = draw(st.sampled_from(sorted(metrics)))
    return {
        "id": "dec-20261126-x-abcd",
        "type": "ab_test" if n_treat == 1 else "multivariate",
        "channel": channel,
        "status": "planned",
        "prereg": {
            "hypothesis": draw(words),
            "primary_metric": draw(st.sampled_from(metrics[channel])),
            "arms": arms,
            "min_delivered_per_arm": draw(st.integers(300, 5000)),
            "min_days": draw(st.integers(7, 60)),
            "pattern_keys": ["subject_line.question"],
            "segment": draw(segments),
        },
    }


@given(designs())
def test_a_locked_design_verifies_and_any_edit_breaks_the_seal(d: dict[str, Any]) -> None:
    locked = prereg.lock(d, NOW)
    assert prereg.verify(locked) == []
    # Re-stamping the lock time is not a design change; editing the design or the channel is.
    assert prereg.prereg_hash({**locked, "prereg": {**locked["prereg"], "locked_at": "x"}}) == (
        locked["prereg"]["prereg_hash"]
    )
    edited = copy.deepcopy(locked)
    edited["prereg"]["min_days"] += 1
    assert any("prereg_hash mismatch" in e for e in prereg.verify(edited))
    moved = {**copy.deepcopy(locked), "channel": "sms"}
    assert any("prereg_hash mismatch" in e for e in prereg.verify(moved))


@given(designs(), st.integers(0, 299))
def test_lock_refuses_a_design_below_the_platform_floor(d: dict[str, Any], low: int) -> None:
    d["prereg"]["min_delivered_per_arm"] = low
    with pytest.raises(prereg.PreregError):
        prereg.lock(d, NOW)


# --------------------------------------------------------------------------- #
# Overlap check between running experiments
# --------------------------------------------------------------------------- #


def _exp(segment: dict[str, Any], audience: str = "") -> dict[str, Any]:
    p: dict[str, Any] = {"segment": segment}
    if audience:
        p["audience"] = audience
    return {"prereg": p}


@given(segments, segments, st.sampled_from(["", "list-a", "LIST-A ", "list-b"]), st.sampled_from(["", "list-a"]))
def test_overlap_is_symmetric_and_reflexive(a: dict[str, Any], b: dict[str, Any], aud_a: str, aud_b: str) -> None:
    ea, eb = _exp(a, aud_a), _exp(b, aud_b)
    assert prereg.overlaps(ea, eb) == prereg.overlaps(eb, ea)
    assert prereg.overlaps(ea, ea)


@given(segments, segments, values)
def test_widening_a_segment_never_removes_an_overlap(a: dict[str, Any], b: dict[str, Any], more: list[str]) -> None:
    assume(segments_overlap(a, b))
    for dim in SEGMENT_DIMENSIONS:
        wider = {**a, dim: [*(a.get(dim) or []), *more]} if a.get(dim) else dict(a)
        assert segments_overlap(wider, b)


@given(segments)
def test_overlap_ignores_case_spacing_and_singular_keys(seg: dict[str, Any]) -> None:
    loud = {k: [v.upper() + "  " for v in vals] for k, vals in seg.items()}
    assert segments_overlap(seg, loud)
    singular = {k.removesuffix("s"): v for k, v in seg.items()}
    assert segments_overlap(seg, singular) and segments_overlap(singular, seg)


@given(segments, segments)
def test_two_differently_named_audiences_never_overlap(a: dict[str, Any], b: dict[str, Any]) -> None:
    assert not prereg.overlaps(_exp(a, "list-a"), _exp(b, "list-b"))


# --------------------------------------------------------------------------- #
# Snapshots and provenance
# --------------------------------------------------------------------------- #


@st.composite
def raw_arms(draw: st.DrawFn) -> list[dict[str, Any]]:
    ids = draw(st.lists(refs, min_size=1, max_size=4, unique=True))
    out = []
    for ref in ids:
        delivered = draw(st.integers(0, 10_000))
        replies = draw(st.integers(0, delivered))
        out.append(
            {
                "arm_ref": ref,
                "contacted": delivered + draw(st.integers(0, 100)),
                "delivered": delivered,
                "replies": replies,
                "positive_replies": draw(st.integers(0, replies)),
                "reply_body": "free text the source sent, which must be dropped",
            }
        )
    return out


def _normalize(arms: list[dict[str, Any]], campaign_ref: str = "camp-1") -> dict[str, Any]:
    return snapshots.normalize(
        {"arms": arms, "campaign_ref": campaign_ref},
        source="sending",
        pulled_by="@op",
        connector_version="1.0.0",
        pulled_at=NOW,
    )


@given(raw_arms())
@settings(max_examples=examples(40))
def test_a_sealed_snapshot_verifies_keeps_only_counts_and_detects_any_edit(arms: list[dict[str, Any]]) -> None:
    snap = _normalize(arms)
    assert provenance.verify_snapshot(snap) == []
    assert all(set(a) <= {"arm_ref", *snapshots.NUMERIC_FIELDS} for a in snap["arms"])
    edited = copy.deepcopy(snap)
    edited["arms"][0]["delivered"] += 1
    assert provenance.verify_snapshot(edited) != []
    assert provenance.verify_snapshot({k: v for k, v in snap.items() if k != "sha256"}) != []


@given(raw_arms())
def test_counts_arrive_as_ints_floats_or_digit_strings(arms: list[dict[str, Any]]) -> None:
    as_text = [{**a, "delivered": str(a["delivered"]), "replies": float(a["replies"])} for a in arms]
    assert _normalize(as_text)["arms"] == _normalize(arms)["arms"]


@given(st.text(st.characters(categories=["Nd", "No", "Zs"]) | st.sampled_from("0123456789x-"), max_size=6))
def test_a_bad_count_is_always_a_snapshot_error_never_a_crash(text: str) -> None:
    try:
        value = snapshots._count(text, "delivered")
    except snapshots.SnapshotError:
        return
    assert value == int(text.strip()) and text.strip().isascii()


@given(refs.map(lambda r: r + "\n") | st.sampled_from(["camp\n", "a b", "", "x" * 65]))
def test_refs_with_newlines_or_spaces_are_refused(bad: str) -> None:
    with pytest.raises(snapshots.SnapshotError):
        snapshots._ref(bad, "campaign_ref")


@given(st.lists(refs, min_size=2, max_size=6, unique=True))
def test_snapshot_ids_differ_per_campaign_and_map_to_valid_file_names(campaigns: list[str]) -> None:
    from gtm.safety.validation import SNAPSHOT_FILE_RE

    ids = [snapshots.snapshot_id(NOW, "sending", c) for c in campaigns]
    assert len(set(ids)) == len(ids)
    assert all(SNAPSHOT_FILE_RE.match(snapshots.snapshot_filename(i)) for i in ids)
