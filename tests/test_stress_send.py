"""Stress tests for the email-send reading path, shaped like the first real pilot.

The engine never sends: the sending tool does, and the engine reads its per-variant report. These tests feed that
reading path (capture hook -> import -> snapshot -> attach -> conclude) the faults a real campaign produces:
malformed or partial reports, error bodies, late bounces, out-of-order pulls, mixed-up snapshots, and guardrail
counts around the pilot's limits.

The payloads mimic the first pilot's per-variant report (`data.sequences[0].variants[].stats`, as read live with zero
sends) and use that pilot's adapter, written out below. All numbers are made up: nothing here is a real send.
"""

from __future__ import annotations

import json
import math
from collections.abc import Iterator
from datetime import datetime
from pathlib import Path
from typing import Any

import pull_capture  # type: ignore[import-not-found]
import pytest
from conftest import T0, examples, ts
from hypothesis import given, settings
from hypothesis import strategies as st

from gtm.core.config import DEFAULT_CONFIG
from gtm.core.util import read_json, write_json
from gtm.experiments import entries, prereg, provenance, stats
from gtm.sending import connector as sending
from gtm.sending import snapshots
from gtm.sending.snapshots import MAX_COUNT, SnapshotError

TOOL = "mcp__sending__sequence_analytics"
CAMPAIGN = 4715750
A, B = 8655275, 8655276  # variant ids: A is the control
# The pilot's adapter: sends, bounces, replies and unsubscribes. The tool's report has no complaint count.
PILOT_ADAPTER: dict[str, Any] = {
    "schema_version": 1,
    "contract": "sending/1",
    "version": "1.0.0",
    "metrics": {
        "counts": "cumulative",
        "campaign_ref": "data.campaign_id",
        "arms": "data.sequences.0.variants",
        "arm_ref": "id",
        "counters": {
            "contacted": "stats.sent_count",
            "bounces": "stats.bounce_count",
            "delivered": {"difference": ["contacted", "bounces"]},
            "replies": "stats.reply_count",
            "unsubscribes": "stats.unsubscribed_count",
        },
    },
}
ARMS = [
    {"id": "A", "role": "control", "description": "Meeting ask"},
    {"id": "B", "role": "treatment", "description": "Worth a look"},
]


def stats_row(sent: Any = 0, bounces: Any = 0, replies: Any = 0, unsubs: Any = 0, **extra: Any) -> dict[str, Any]:
    return {
        "sent_count": sent,
        "bounce_count": bounces,
        "sender_bounce_count": 0,
        "reply_count": replies,
        "unsubscribed_count": unsubs,
        "positive_reply_count": 0,
        **extra,
    }


def report(*variants: tuple[Any, dict[str, Any]], campaign: Any = CAMPAIGN) -> dict[str, Any]:
    """A per-variant report as the tool answers it."""
    rows = [{"id": vid, "is_baseline": i == 0, "stats": row} for i, (vid, row) in enumerate(variants)]
    return {
        "ok": True,
        "data": {"campaign_id": campaign, "sequences": [{"seq_number": 1, "type": "EMAIL", "variants": rows}]},
    }


def ab(a: dict[str, Any], b: dict[str, Any]) -> dict[str, Any]:
    return report((A, a), (B, b))


@pytest.fixture
def pilot(client_repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    """A company workspace set up like the pilot: the per-variant read is its one metrics tool."""
    monkeypatch.setenv("CLAUDE_PLUGIN_DATA", str(tmp_path / "plugin-data"))
    monkeypatch.setenv("CLAUDE_PROJECT_DIR", str(client_repo))
    client = read_json(client_repo / "client.json")
    client["connectors"]["sending"]["read_tools"] = ["list_campaigns", "sequence_analytics"]
    client["connectors"]["sending"]["metrics_tools"] = ["sequence_analytics"]
    write_json(client_repo / "client.json", client)
    (client_repo / "connectors").mkdir(exist_ok=True)
    (client_repo / "connectors" / "sending.json").write_text(json.dumps(PILOT_ADAPTER))
    yield client_repo


def hook(root: Path, response: Any, tool: str = TOOL) -> str | None:
    note = pull_capture.process({"tool_name": tool, "tool_input": {}, "tool_response": response}, str(root))
    return None if note is None else str(note)


def pull(root: Path, response: Any) -> str:
    note = hook(root, response)
    assert note is not None and "as pull " in note, note
    return note.split("as pull ")[1].split(".")[0]


def read_in(root: Path, response: Any, at: datetime) -> tuple[dict[str, Any], list[str]]:
    """Capture one report and import it as a snapshot pulled at `at`."""
    snap, _, warnings = sending.import_metrics(
        root, [pull(root, response)], pulled_by="@alex-operator", now=at.strftime("%Y-%m-%dT%H:%M:%SZ")
    )
    return snap, warnings


def captures_left(root: Path) -> list[Path]:
    folder = sending.capture_root("northwind-pay")
    return sorted(folder.glob("*.json")) if folder.is_dir() else []


def snapshot_files(root: Path) -> list[str]:
    return sorted(p.name for p in (root / "snapshots").glob("*.json"))


def launch(repo: entries.ClientRepo, *, daily: int = 40, min_delivered: int = 300, min_days: int = 7) -> str:
    path = entries.plan(
        repo,
        slug="pilot-ab",
        hypothesis="A soft 'worth a look' ask gets more replies than a meeting ask from gov-IT buyers.",
        arms=ARMS,
        daily_sends=daily,
        min_delivered_per_arm=min_delivered,
        min_days=min_days,
        pattern_keys=["cta.soft_interest"],
        now=T0,
    )
    dec_id = "dec-" + path.stem[:10].replace("-", "") + path.stem[10:]
    entries.lock(repo, dec_id, T0)
    return dec_id


def attach(repo: entries.ClientRepo, dec_id: str, snap: dict[str, Any]) -> None:
    entries.attach_snapshot(repo, dec_id, {"A": (snap["id"], str(A)), "B": (snap["id"], str(B))})


# --------------------------------------------------------------------------- #
# 1. Malformed counts in an otherwise good report
# --------------------------------------------------------------------------- #

BAD_COUNTS = [
    pytest.param(None, id="null"),
    pytest.param(-1, id="negative"),
    pytest.param(12.5, id="fraction"),
    pytest.param("12.0", id="decimal-text"),
    pytest.param("1e3", id="exponent-text"),
    pytest.param("", id="empty-text"),
    pytest.param("twelve", id="word"),
    pytest.param(True, id="boolean"),
    pytest.param(float("nan"), id="nan"),
    pytest.param(float("inf"), id="infinity"),
    pytest.param("١٢", id="non-ascii-digits"),
    pytest.param([12], id="list"),
    pytest.param({"value": 12}, id="object"),
]


@pytest.mark.parametrize("bad", BAD_COUNTS)
@pytest.mark.parametrize("field", ["sent_count", "bounce_count", "reply_count", "unsubscribed_count"])
def test_a_malformed_count_stores_nothing_and_leaves_no_capture(pilot: Path, field: str, bad: Any) -> None:
    good = stats_row(120, 3, 4, 1)
    with pytest.raises(sending.ConnectorError):
        read_in(pilot, ab({**good, field: bad}, good), ts(1))
    assert snapshot_files(pilot) == [] and captures_left(pilot) == []


@pytest.mark.parametrize(("sent", "stored"), [("120", 120), (" 120 ", 120), (120.0, 120), (0, 0)])
def test_whole_counts_sent_as_text_or_float_are_read(pilot: Path, sent: Any, stored: int) -> None:
    snap, _ = read_in(pilot, ab(stats_row(sent), stats_row(sent)), ts(1))
    assert [arm["contacted"] for arm in snap["arms"]] == [stored, stored]


def test_a_count_too_big_to_be_real_is_refused(pilot: Path) -> None:
    with pytest.raises(SnapshotError, match="can't be a real count"):
        read_in(pilot, ab(stats_row(MAX_COUNT + 1), stats_row(10)), ts(1))
    with pytest.raises(SnapshotError, match="can't be a real count"):
        read_in(pilot, ab(stats_row(10**30), stats_row(10)), ts(1))
    assert snapshot_files(pilot) == [] and captures_left(pilot) == []


@pytest.mark.parametrize(
    ("row", "match"),
    [
        (stats_row(10, 11), "contacted minus bounces is negative"),  # more bounces than sends
        (stats_row(10, 0, 11), "replies exceeds delivered"),  # more replies than delivered
        (stats_row(10, 2, 0, 9), "unsubscribes exceeds delivered"),
    ],
)
def test_impossible_combinations_are_refused(pilot: Path, row: dict[str, Any], match: str) -> None:
    with pytest.raises((sending.ConnectorError, SnapshotError), match=match):
        read_in(pilot, ab(row, stats_row(10)), ts(1))
    assert snapshot_files(pilot) == []


@pytest.mark.parametrize("missing", ["sent_count", "bounce_count", "reply_count", "unsubscribed_count"])
def test_a_renamed_or_dropped_field_names_the_path(pilot: Path, missing: str) -> None:
    row = stats_row(50, 1, 2, 0)
    del row[missing]
    with pytest.raises(sending.ConnectorError, match=f"stats.{missing}"):
        read_in(pilot, ab(row, stats_row(50)), ts(1))


def test_contact_details_in_the_report_never_reach_the_snapshot(pilot: Path) -> None:
    leaky = stats_row(80, 1, 3, 0, last_lead="cio@county.gov", reply_body="Call me at 555-0100")
    response = ab(leaky, stats_row(80))
    response["data"]["sequences"][0]["variants"][0]["subject"] = "Hi Pat"
    snap, _ = read_in(pilot, response, ts(1))
    text = json.dumps(snap)
    assert "county.gov" not in text and "555-0100" not in text and "Pat" not in text


# --------------------------------------------------------------------------- #
# 2. Reports that aren't reports: errors, rate limits, outages, empty campaigns
# --------------------------------------------------------------------------- #

NOT_REPORTS = [
    pytest.param({"ok": False, "message": "Rate limit exceeded"}, "returned an error", id="rate-limit-body"),
    pytest.param({"message": "Invalid API Key"}, "only the user can fix", id="wrong-key"),
    pytest.param({"message": "Plan expired!"}, "only the user can fix", id="trial-ended"),
    pytest.param({"statusCode": 503, "message": "Service Unavailable"}, "returned an error", id="outage-503"),
    pytest.param(
        {"isError": True, "content": [{"type": "text", "text": "upstream timed out after 30s"}]},
        "returned an error",
        id="tool-error",
    ),
    pytest.param("<html><body>502 Bad Gateway</body></html>", "text instead of a report", id="html-gateway-page"),
    pytest.param("Too many requests, retry after 60 seconds", "text instead of a report", id="plain-text-429"),
    pytest.param("", "empty answer", id="empty"),
    pytest.param({}, "empty answer", id="empty-object"),
    pytest.param('{"ok": true, "data": {"campaign_id": 47', "text instead of a report", id="cut-off-json"),
]


@pytest.mark.parametrize(("response", "said"), NOT_REPORTS)
def test_error_and_outage_answers_capture_nothing(pilot: Path, response: Any, said: str) -> None:
    note = hook(pilot, response)
    assert note is not None and said in note and "as pull" not in note
    assert captures_left(pilot) == []


@pytest.mark.parametrize(
    "response",
    [
        pytest.param(report(), id="no-variants-yet"),
        pytest.param({"ok": True, "data": {"campaign_id": CAMPAIGN, "sequences": []}}, id="no-steps"),
        pytest.param({"ok": True, "data": {"campaign_id": CAMPAIGN}}, id="no-sequences-key"),
        pytest.param({"ok": True, "data": None}, id="null-data"),
        pytest.param({"ok": True, "data": {"campaign_id": CAMPAIGN, "sequences": [{"variants": {}}]}}, id="dict"),
    ],
)
def test_a_report_without_variant_rows_stores_nothing(pilot: Path, response: Any) -> None:
    with pytest.raises(sending.ConnectorError):
        read_in(pilot, response, ts(1))
    assert snapshot_files(pilot) == [] and captures_left(pilot) == []


def test_an_oversized_answer_is_not_captured(pilot: Path) -> None:
    rows = [(9_000_000 + i, stats_row(1, 0, 0, 0, pad="x" * 600)) for i in range(9_000)]
    note = hook(pilot, report(*rows))
    assert note is not None and "larger than" in note and captures_left(pilot) == []


# --------------------------------------------------------------------------- #
# 3. Wrong campaign, duplicate rows, changed variants
# --------------------------------------------------------------------------- #


def test_a_report_for_another_campaign_is_refused_when_the_ref_is_given(pilot: Path) -> None:
    ref = pull(pilot, report((A, stats_row(10)), (B, stats_row(10)), campaign=4715769))  # the seed campaign
    with pytest.raises(sending.ConnectorError, match="doesn't match"):
        sending.import_metrics(pilot, [ref], pulled_by="@alex-operator", campaign_ref=str(CAMPAIGN))
    assert captures_left(pilot) == []


def test_pages_from_two_campaigns_are_refused_together(pilot: Path) -> None:
    one = pull(pilot, report((A, stats_row(10)), campaign=CAMPAIGN))
    two = pull(pilot, report((B, stats_row(10)), campaign=4715769))
    with pytest.raises(sending.ConnectorError, match="different campaigns"):
        sending.import_metrics(pilot, [one, two], pulled_by="@alex-operator")
    assert snapshot_files(pilot) == [] and captures_left(pilot) == []


def test_a_variant_listed_twice_is_refused(pilot: Path) -> None:
    with pytest.raises(SnapshotError, match="unique"):
        read_in(pilot, report((A, stats_row(10)), (A, stats_row(12))), ts(1))
    two_pages = [pull(pilot, report((A, stats_row(10)))), pull(pilot, report((A, stats_row(11))))]
    with pytest.raises(SnapshotError, match="unique"):
        sending.import_metrics(pilot, two_pages, pulled_by="@alex-operator")


def test_the_same_page_given_twice_counts_once(pilot: Path) -> None:
    ref = pull(pilot, ab(stats_row(30), stats_row(31)))
    snap, _, _ = sending.import_metrics(pilot, [ref, ref], pulled_by="@alex-operator")
    assert [a["contacted"] for a in snap["arms"]] == [30, 31]


def test_a_variant_that_vanishes_from_a_later_report_is_refused(pilot: Path) -> None:
    read_in(pilot, ab(stats_row(40), stats_row(40)), ts(1))
    with pytest.raises(sending.ConnectorError, match="not in this pull"):
        read_in(pilot, report((A, stats_row(60))), ts(2))
    assert len(snapshot_files(pilot)) == 1 and captures_left(pilot) == []


def test_a_variant_added_mid_test_is_stored_but_cant_join_the_test(pilot: Path, repo: entries.ClientRepo) -> None:
    dec = launch(repo)
    read_in(pilot, ab(stats_row(40), stats_row(40)), ts(1))
    snap, _ = read_in(pilot, report((A, stats_row(60)), (B, stats_row(60)), (8655999, stats_row(5))), ts(2))
    with pytest.raises(entries.EntryError, match="unknown arm"):
        entries.attach_snapshot(repo, dec, {"C": (snap["id"], "8655999")})


# --------------------------------------------------------------------------- #
# 4. Pull order: cumulative reads, partial windows, late bounces, replays
# --------------------------------------------------------------------------- #


def test_an_older_report_imported_after_a_newer_one_is_refused(pilot: Path) -> None:
    old = pull(pilot, ab(stats_row(40), stats_row(41)))
    new = pull(pilot, ab(stats_row(90), stats_row(92)))
    sending.import_metrics(pilot, [new], pulled_by="@alex-operator", now="2026-11-06T17:00:00Z")
    with pytest.raises(sending.ConnectorError, match="contacted is lower"):
        sending.import_metrics(pilot, [old], pulled_by="@alex-operator", now="2026-11-07T17:00:00Z")
    assert len(snapshot_files(pilot)) == 1 and captures_left(pilot) == []


def test_a_one_day_window_after_a_full_read_is_refused(pilot: Path) -> None:
    read_in(pilot, ab(stats_row(200, 4), stats_row(198, 5)), ts(5))
    with pytest.raises(sending.ConnectorError, match="partial"):
        read_in(pilot, ab(stats_row(40, 1), stats_row(39, 0)), ts(6))  # today's sends only


def test_late_bounces_lower_delivered_with_a_warning_not_a_refusal(pilot: Path) -> None:
    read_in(pilot, ab(stats_row(100, 1, 3), stats_row(100, 2, 5)), ts(3))
    snap, warnings = read_in(pilot, ab(stats_row(100, 4, 3), stats_row(100, 2, 5)), ts(4))
    assert snap["arms"][0]["delivered"] == 96
    assert warnings[0] == f"arm {A}: delivered lower than in " + snapshot_files(pilot)[0]


def test_relabelled_replies_falling_are_warned(pilot: Path) -> None:
    read_in(pilot, ab(stats_row(100, 0, 6), stats_row(100)), ts(3))
    _, warnings = read_in(pilot, ab(stats_row(100, 0, 5), stats_row(100)), ts(4))
    assert warnings and "replies" in warnings[0]


def test_a_capture_is_used_once(pilot: Path) -> None:
    ref = pull(pilot, ab(stats_row(10), stats_row(10)))
    sending.import_metrics(pilot, [ref], pulled_by="@alex-operator", now="2026-11-05T17:00:00Z")
    with pytest.raises(sending.ConnectorError, match="no captured pull"):
        sending.import_metrics(pilot, [ref], pulled_by="@alex-operator", now="2026-11-05T18:00:00Z")


def test_two_reads_in_one_minute_keep_the_first(pilot: Path) -> None:
    read_in(pilot, ab(stats_row(10), stats_row(10)), ts(1))
    with pytest.raises(sending.ConnectorError, match="this minute"):
        read_in(pilot, ab(stats_row(11), stats_row(11)), ts(1))
    assert len(snapshot_files(pilot)) == 1 and captures_left(pilot) == []


def test_a_capture_edited_on_disk_is_refused(pilot: Path) -> None:
    ref = pull(pilot, ab(stats_row(10), stats_row(10)))
    path = captures_left(pilot)[0]
    path.write_bytes(path.read_bytes().replace(b'"sent_count":10', b'"sent_count":99'))
    with pytest.raises(sending.ConnectorError, match="changed after it was captured"):
        sending.import_metrics(pilot, [ref], pulled_by="@alex-operator")
    assert captures_left(pilot) == []


def test_a_report_from_the_campaign_list_tool_cant_be_imported(pilot: Path) -> None:
    assert hook(pilot, ab(stats_row(10), stats_row(10)), tool="mcp__sending__list_campaigns") is None
    assert captures_left(pilot) == []


# --------------------------------------------------------------------------- #
# 5. Snapshots attached to the test: stale, mixed or from another campaign
# --------------------------------------------------------------------------- #


def test_arms_read_from_two_different_pulls_are_refused(pilot: Path, repo: entries.ClientRepo) -> None:
    dec = launch(repo)
    early, _ = read_in(pilot, ab(stats_row(120, 0, 2), stats_row(120, 0, 9)), ts(3))
    late, _ = read_in(pilot, ab(stats_row(300, 0, 20), stats_row(300, 0, 10)), ts(8))
    # B's lucky early pull next to A's late one would compare different days
    with pytest.raises(entries.EntryError, match="different pulls of campaign 4715750"):
        entries.attach_snapshot(repo, dec, {"A": (late["id"], str(A)), "B": (early["id"], str(B))})


def test_concluding_on_a_stale_pull_when_a_newer_one_exists_is_refused(pilot: Path, repo: entries.ClientRepo) -> None:
    dec = launch(repo)
    lucky, _ = read_in(pilot, ab(stats_row(300, 0, 3), stats_row(300, 0, 15)), ts(8))
    attach(repo, dec, lucky)
    read_in(pilot, ab(stats_row(400, 0, 12), stats_row(400, 0, 16)), ts(9))
    with pytest.raises(entries.EntryError, match="newer pull"):
        entries.conclude(repo, dec, ts(9))


def test_a_pull_from_before_launch_cant_be_attached(pilot: Path, repo: entries.ClientRepo) -> None:
    before, _ = read_in(pilot, ab(stats_row(10), stats_row(10)), ts(-1))
    dec = launch(repo)
    with pytest.raises(entries.EntryError, match="before"):
        attach(repo, dec, before)


def test_a_hand_typed_snapshot_cant_be_mixed_with_a_tool_pull(pilot: Path, repo: entries.ClientRepo) -> None:
    dec = launch(repo)
    pulled, _ = read_in(pilot, ab(stats_row(300, 0, 20), stats_row(300, 0, 10)), ts(8))
    typed = snapshots.normalize(
        {"campaign_ref": str(CAMPAIGN), "arms": [{"arm_ref": str(B), "contacted": 120, "delivered": 120, "replies": 9}]},
        source="manual",
        pulled_by="@alex-operator",
        connector_version="1.0.0",
        pulled_at=ts(3),
    )
    snapshots.store(pilot, typed)
    with pytest.raises(entries.EntryError, match="different pulls of campaign 4715750"):
        entries.attach_snapshot(repo, dec, {"A": (pulled["id"], str(A)), "B": (typed["id"], str(B))})
    attach(repo, dec, pulled)
    later = {**typed, "pulled_at": "2026-11-12T18:00:00Z", "id": "snap-20261112T1800Z-manual-4715750"}
    snapshots.store(pilot, provenance.seal({k: v for k, v in later.items() if k != "sha256"}))
    with pytest.raises(entries.EntryError, match="newer pull"):  # a newer typed pull also counts as newer
        entries.conclude(repo, dec, ts(9))


# The workflows the new checks must leave working.


def test_daily_reattach_then_conclude_works(pilot: Path, repo: entries.ClientRepo) -> None:
    dec = launch(repo)
    for day, sent in ((2, 100), (5, 250), (8, 320)):
        snap, _ = read_in(pilot, ab(stats_row(sent, 1, day), stats_row(sent, 2, day)), ts(day))
        attach(repo, dec, snap)
    d = entries.conclude(repo, dec, ts(8.5))
    assert d["status"] == "concluded" and d["arm_map"]["A"]["snapshot"] == snap["id"]


def test_one_campaign_per_arm_can_still_conclude(pilot: Path, repo: entries.ClientRepo) -> None:
    dec = launch(repo)
    one, _ = read_in(pilot, report((A, stats_row(320)), campaign=111), ts(8))
    two, _ = read_in(pilot, report((B, stats_row(320)), campaign=222), ts(8))
    entries.attach_snapshot(repo, dec, {"A": (one["id"], str(A)), "B": (two["id"], str(B))})
    assert entries.conclude(repo, dec, ts(8.5))["status"] == "concluded"


def test_a_pull_dated_after_the_conclusion_doesnt_block_it(pilot: Path, repo: entries.ClientRepo) -> None:
    dec = launch(repo)
    snap, _ = read_in(pilot, ab(stats_row(320), stats_row(320)), ts(8))
    attach(repo, dec, snap)
    read_in(pilot, ab(stats_row(400), stats_row(400)), ts(10))  # a clock ahead of the conclusion's
    assert entries.conclude(repo, dec, ts(9))["status"] == "concluded"


def test_a_bad_newer_pull_is_retired_then_the_test_concludes(pilot: Path, repo: entries.ClientRepo) -> None:
    dec = launch(repo)
    good, _ = read_in(pilot, ab(stats_row(320, 2), stats_row(320, 3)), ts(8))
    attach(repo, dec, good)
    _, warnings = read_in(pilot, ab(stats_row(330, 300), stats_row(330, 3)), ts(8.2))  # a glitch: 300 bounces
    assert "delivered lower" in warnings[0]
    with pytest.raises(entries.EntryError, match=r"snapshot\.py retire"):
        entries.conclude(repo, dec, ts(9))
    snapshots.retire(pilot, snapshot_files(pilot)[-1], reason="the tool reported 300 bounces in one hour", by="@alex")
    assert entries.conclude(repo, dec, ts(9))["status"] == "concluded"


def test_a_deleted_pull_is_named_at_conclude(pilot: Path, repo: entries.ClientRepo) -> None:
    dec = launch(repo)
    snap, _ = read_in(pilot, ab(stats_row(300), stats_row(300)), ts(8))
    attach(repo, dec, snap)
    for f in (pilot / "snapshots").glob("*.json"):
        f.unlink()
    with pytest.raises(entries.EntryError, match="not found"):
        entries.conclude(repo, dec, ts(9))


# --------------------------------------------------------------------------- #
# 6. Guardrails at the pilot's size (~115 contacts a variant)
# --------------------------------------------------------------------------- #

TH = DEFAULT_CONFIG["thresholds"]


def counts(sent: int, bounces: int = 0, spam: int = 0, unsubs: int = 0, replies: int = 0) -> dict[str, int]:
    return {
        "contacted": sent,
        "bounces": bounces,
        "delivered": sent - bounces,
        "spam_complaints": spam,
        "unsubscribes": unsubs,
        "replies": replies,
        "positive_replies": 0,
    }


def first_breach(sent: int, field: str) -> int:
    """The fewest events of one kind on `sent` contacts that is a clear breach."""
    for n in range(sent + 1):
        c = counts(sent, **{field: n})
        if field == "bounces":
            c["delivered"] = sent - n
        if stats.guardrail_breaches(c):
            return n
    return -1  # pragma: no cover - every guardrail trips by the time every send has the event


def test_bounce_breach_points_at_pilot_size() -> None:
    # 3% limit. 115 sends: 3.45 expected at the limit, so 4 is over the rate but well within chance.
    assert stats.guardrail_over_limit(counts(115, bounces=4)) == ["bounce_rate"]
    assert stats.guardrail_breaches(counts(115, bounces=4)) == []
    assert stats.guardrail_watch(counts(115, bounces=4)) == ["bounce_rate"]
    assert first_breach(115, "bounces") == 8
    assert first_breach(230, "bounces") == 12
    assert first_breach(1000, "bounces") == 40


def test_a_single_spam_complaint_is_watch_not_breach_at_pilot_size() -> None:
    one = counts(115, spam=1)
    assert stats.guardrail_watch(one) == ["spam_complaint_rate"] and stats.guardrail_breaches(one) == []
    assert first_breach(115, "spam") == 2  # two complaints on ~115 is already clear at a 0.1% limit


def test_unsubscribes_at_pilot_size() -> None:
    assert stats.guardrail_breaches(counts(115, unsubs=2)) == []
    assert first_breach(115, "unsubs") == 4


def test_rates_exactly_at_the_limit_never_count() -> None:
    assert stats.guardrail_over_limit(counts(100, bounces=3)) == []
    assert stats.guardrail_over_limit(counts(1000, unsubs=10)) == []


@pytest.mark.parametrize("sent", [0, 1])
def test_tiny_and_zero_sends_never_divide_by_zero(sent: int) -> None:
    assert stats.guardrail_rates(counts(sent)) == {
        "bounce_rate": 0.0,
        "spam_complaint_rate": 0.0,
        "unsubscribe_rate": 0.0,
    }


def test_all_bounced_still_reads_the_bounce_rate() -> None:
    every = {"contacted": 0, "delivered": 0, "bounces": 50}  # a tool that reports no sends, only bounces
    assert stats.guardrail_rates(every)["bounce_rate"] == 1.0
    assert stats.guardrail_breaches(every) == ["bounce_rate"]


def test_the_engine_uses_the_same_3_percent_bounce_limit_as_the_pilots_auto_pause() -> None:
    assert TH["max_bounce_rate"] == 0.03  # the tool's own auto-pause setting is 3%, set by hand in the tool
    assert stats.guardrail_breaches(counts(230, bounces=23)) == ["bounce_rate"]


def test_at_pilot_size_the_tools_pause_comes_before_the_engines_early_stop(
    pilot: Path, repo: entries.ClientRepo
) -> None:
    # The tool pauses the whole campaign near 7 bounces of 230 (3%). Split 3 and 4 over the arms, that is only a
    # watch for the engine, and the pilot is under the 300-per-arm floor, so it can't be concluded: it can only be
    # abandoned. Mid-send (under 100 delivered an arm) a stop needs the extreme rule: 10+ bounces at 9%+.
    dec = launch(repo)
    snap, _ = read_in(pilot, ab(stats_row(115, 3, 2), stats_row(115, 4, 1)), ts(3))
    attach(repo, dec, snap)
    assert stats.guardrail_watch(counts(115, bounces=4)) == ["bounce_rate"]
    with pytest.raises(entries.EntryError, match="peeking"):
        entries.conclude(repo, dec, ts(8))
    mid_send = {"contacted": 60, "bounces": 9, "delivered": 51}
    assert not prereg._breach_counts(mid_send, TH, 100)  # 15%, but only 9 bounces and 51 delivered
    assert prereg._breach_counts({**mid_send, "contacted": 61, "bounces": 10}, TH, 100)


def test_a_guardrail_the_adapter_doesnt_map_is_named_at_import(pilot: Path) -> None:
    # The pilot's report has no complaint count, so the spam guardrail can never fire from it.
    _, warnings = read_in(pilot, ab(stats_row(10), stats_row(10)), ts(1))
    assert warnings == [
        "connectors/sending.json maps no spam_complaints count, so the spam complaint rate guardrail can't fire; "
        "map it if the tool reports it, or watch that rate in the sending tool"
    ]
    _, warnings = read_in(pilot, ab(stats_row(10), stats_row(10)), ts(2))  # said on every read, not just the first
    assert len(warnings) == 1


# --------------------------------------------------------------------------- #
# 7. Whole pilot, pull by pull: peeking, a bounce breach, and a clean finish
# --------------------------------------------------------------------------- #


def test_pilot_pulls_day_by_day_cant_be_called_early(pilot: Path, repo: entries.ClientRepo) -> None:
    dec = launch(repo, daily=40)
    sent = 0
    for day in range(1, 7):
        sent += 20
        snap, _ = read_in(pilot, ab(stats_row(sent, 0, day), stats_row(sent, 0, 2 * day)), ts(day))
        attach(repo, dec, snap)
        with pytest.raises(entries.EntryError, match="peeking"):
            entries.conclude(repo, dec, ts(day))
    assert repo.decision(dec)[1]["status"] == "running"


def test_a_clear_bounce_breach_may_stop_the_pilot_early_only_as_a_loss(pilot: Path, repo: entries.ClientRepo) -> None:
    dec = launch(repo, daily=40)
    snap, _ = read_in(pilot, ab(stats_row(120, 1, 2), stats_row(120, 15, 1)), ts(3))  # B bounces 12.5%
    attach(repo, dec, snap)
    blockers, breach = prereg.conclude_blockers(
        repo.decision(dec)[1], {"A": counts(120, 1, replies=2), "B": counts(120, 15, replies=1)}, ts(3)
    )
    assert breach and blockers
    d = entries.conclude(repo, dec, ts(3))
    assert d["status"] == "concluded" and d["results"]["outcome"] == "loss"
    assert d["results"]["guardrails_ok"] is False


def test_a_breach_in_the_control_alone_never_ends_the_pilot(pilot: Path, repo: entries.ClientRepo) -> None:
    dec = launch(repo)
    snap, _ = read_in(pilot, ab(stats_row(120, 15), stats_row(120, 1)), ts(3))
    attach(repo, dec, snap)
    with pytest.raises(entries.EntryError, match="peeking"):
        entries.conclude(repo, dec, ts(3))


# --------------------------------------------------------------------------- #
# 8. Fuzz: any report either imports cleanly or is refused with a plain error
# --------------------------------------------------------------------------- #

COUNT = st.one_of(
    st.integers(min_value=-5, max_value=2_000),
    st.integers(min_value=MAX_COUNT - 2, max_value=MAX_COUNT + 2),
    st.floats(allow_nan=True, allow_infinity=True),
    st.text(max_size=6),
    st.none(),
    st.booleans(),
)
ROW = st.fixed_dictionaries(
    {},
    optional={
        "sent_count": COUNT,
        "bounce_count": COUNT,
        "reply_count": COUNT,
        "unsubscribed_count": COUNT,
        "lead_email": st.just("someone@agency.gov"),
    },
)
VARIANT_ID = st.one_of(st.sampled_from([A, B, 8655277]), st.text(min_size=0, max_size=80), st.none())


@settings(max_examples=examples(300), deadline=None)
@given(
    rows=st.lists(st.tuples(VARIANT_ID, ROW), min_size=0, max_size=4),
    campaign=st.one_of(st.just(CAMPAIGN), st.text(max_size=70), st.none()),
)
def test_fuzzed_reports_import_cleanly_or_refuse_plainly(
    pilot: Path, rows: list[tuple[Any, dict[str, Any]]], campaign: Any
) -> None:
    for leftover in captures_left(pilot):  # Hypothesis reuses the workspace between examples
        leftover.unlink()
    for snap_file in (pilot / "snapshots").glob("*.json"):
        snap_file.unlink()
    note = hook(pilot, report(*rows, campaign=campaign))
    assert note is not None
    if "as pull " not in note:
        assert captures_left(pilot) == []
        return
    ref = note.split("as pull ")[1].split(".")[0]
    try:
        snap, _, _ = sending.import_metrics(pilot, [ref], pulled_by="@alex-operator", reindex=False)
    except (sending.ConnectorError, SnapshotError) as exc:
        assert str(exc) and "Traceback" not in str(exc)
        assert snapshot_files(pilot) == []
    else:
        assert provenance.verify_snapshot(snap) == []
        assert "agency.gov" not in json.dumps(snap)
        for arm in snap["arms"]:
            assert 0 <= arm["delivered"] <= arm["contacted"] <= MAX_COUNT
            assert arm["replies"] <= arm["delivered"] and arm["unsubscribes"] <= arm["delivered"]
            assert all(isinstance(v, int) and not math.isnan(v) for k, v in arm.items() if k != "arm_ref")
    assert captures_left(pilot) == []


@settings(max_examples=examples(200), deadline=None)
@given(
    sent=st.integers(min_value=1, max_value=5_000),
    events=st.integers(min_value=0, max_value=5_000),
    field=st.sampled_from(["bounces", "spam", "unsubs"]),
)
def test_more_events_never_turns_a_breach_back_into_a_pass(sent: int, events: int, field: str) -> None:
    events = min(events, sent - 1)
    if stats.guardrail_breaches(counts(sent, **{field: events})):
        assert stats.guardrail_breaches(counts(sent, **{field: events + 1}))


@pytest.mark.parametrize("complaints,expected", [(None, None), (0, True), (20, False)])
def test_measurement_coverage(pilot: Path, repo: entries.ClientRepo, capsys: pytest.CaptureFixture[str], complaints: int | None, expected: bool | None) -> None:
    from gtm.digest import friday_prep
    from gtm.experiments import promotion

    cfg = pilot / "connectors" / "sending.json"
    adapter = read_json(cfg)
    counters = adapter["metrics"]["counters"]
    counters["positive_replies"] = "stats.reply_count"
    if complaints is not None:
        counters["spam_complaints"] = "stats.complaints"
    write_json(cfg, adapter)
    dec = launch(repo, daily=300)
    row = ab(stats_row(1000, 0, 10, complaints=0), stats_row(1000, 0, 55, complaints=complaints or 0))
    snap, _ = read_in(pilot, row, ts(10))
    attach(repo, dec, snap)
    capsys.readouterr()
    assert entries.main(["--root", str(pilot), "--now", ts(11).isoformat(), "conclude", dec]) == 0
    assert json.loads(capsys.readouterr().out)["guardrails_ok"] is expected
    d = repo.decision(dec)[1]
    r = d["results"]
    assert r["guardrails_ok"] is expected
    assert r["per_arm"]["B"]["spam_complaint_rate"] == (None if complaints is None else complaints / 1000)
    if complaints is None:
        assert provenance.verify_snapshot(provenance.seal({**snap, "unmeasured": []}))
        why = dict(mechanism="m" * 90, falsifier="f" * 60, boundary="b" * 60)
        with pytest.raises(entries.EntryError, match="unmeasured"):
            entries.promote_winner(repo, dec, **why)
        company = friday_prep.Company("example", "c-1", pilot, {})
        assert not promotion.reviewed(friday_prep.evidence_for(company, d))
        path = entries.promote_winner(repo, dec, unmeasured_reviewed_by="@reviewer", **why)
        company.winners[dec] = entries.read_frontmatter(path)[0]
        ev = friday_prep.evidence_for(company, d)
        assert promotion.reviewed(ev)
        assert friday_prep.lesson_evidence(ev)["unmeasured_reviewed"]
