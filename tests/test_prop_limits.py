"""Property tests for per-company limits: the daily send cap and the minimum sample before an alarm can stop a
test early. SciPy checks that the "extreme breach" rule only fires on real evidence.
"""

from __future__ import annotations

import tempfile
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from conftest import ARMS_AB, build_client, build_shared, examples
from hypothesis import event, given, settings
from hypothesis import strategies as st
from scipy import stats as scipy_stats

from gtm.core.config import DEFAULT_CONFIG, DEFAULT_LIMITS, EXTREME_BREACHES
from gtm.core.util import read_json, write_json
from gtm.experiments import entries, prereg, stats

TH = DEFAULT_CONFIG["thresholds"]
NOW = datetime(2026, 11, 26, tzinfo=UTC)


@st.composite
def arm_with_alarms(draw: st.DrawFn) -> dict[str, int]:
    delivered = draw(st.integers(0, 2000) | st.integers(0, 120))  # small samples reach the extreme rule
    return {
        "delivered": delivered,
        "contacted": delivered + (bounces := draw(st.integers(0, 200))),
        "bounces": bounces,
        "spam_complaints": draw(st.integers(0, min(delivered, 30))),
        "unsubscribes": draw(st.integers(0, min(delivered, 60))),
    }


@given(arm_with_alarms(), st.integers(0, 2000), st.integers(0, 2000))
def test_a_higher_minimum_never_makes_an_early_stop_easier(arm: dict[str, int], f1: int, f2: int) -> None:
    low, high = sorted((f1, f2))
    if prereg._breach_counts(arm, TH, high):
        assert prereg._breach_counts(arm, TH, low)
    # No alarm, no early stop, whatever the minimum.
    if not stats.guardrail_breaches(arm, TH):
        assert not prereg._breach_counts(arm, TH, low)
    # At or above the minimum, any alarm counts.
    if arm["delivered"] >= high and stats.guardrail_breaches(arm, TH):
        assert prereg._breach_counts(arm, TH, high)


# Cases right at the edge of the extreme rule, so the SciPy check always runs on them.
EDGE = [
    {"delivered": 300, "contacted": 300, "bounces": 0, "spam_complaints": 3, "unsubscribes": 0},
    {"delivered": 101, "contacted": 111, "bounces": 10, "spam_complaints": 0, "unsubscribes": 0},
    {"delivered": 5, "contacted": 15, "bounces": 10, "spam_complaints": 3, "unsubscribes": 0},
]


@pytest.mark.parametrize("arm", EDGE)
def test_the_edge_cases_do_fire_the_extreme_rule(arm: dict[str, int]) -> None:
    assert prereg._breach_counts(arm, TH, arm["delivered"] + 1)


@given(st.sampled_from(EDGE) | arm_with_alarms())
def test_an_extreme_breach_below_the_minimum_is_statistically_real(arm: dict[str, int]) -> None:
    floor = arm["delivered"] + 1  # below the minimum, so only the extreme rule can fire
    if not prereg._breach_counts(arm, TH, floor):
        return
    rates = stats.guardrail_rates(arm)
    denominators = {name: den for name, _, den, _ in stats.GUARDRAILS}
    limits = {name: float(TH[key]) for name, _, _, key in stats.GUARDRAILS}
    fired = [
        (name, counter)
        for name, (counter, least, times) in EXTREME_BREACHES.items()
        if arm[counter] >= least and rates[name] >= times * limits[name]
    ]
    assert fired
    event("extreme rule fired")
    for name, counter in fired:
        n = arm[denominators[name]] or arm["delivered"] + arm["bounces"]
        # One-sided binomial test: could a sender really at the limit have shown this many by chance?
        p = scipy_stats.binomtest(arm[counter], n, limits[name], alternative="greater").pvalue
        assert p < 0.01, (name, arm, p)


@given(st.lists(st.integers(1, 400), min_size=1, max_size=6), st.integers(1, 1000))
@settings(max_examples=examples(25))
def test_the_daily_cap_admits_launches_only_while_the_total_fits(plans: list[int], cap: int) -> None:
    with tempfile.TemporaryDirectory() as tmp:
        shared = build_shared(Path(tmp) / "shared")
        root = build_client(Path(tmp) / "client", "northwind-pay", shared)
        client: dict[str, Any] = read_json(root / "client.json")
        client["limits"] = {"daily_send_cap": cap}
        write_json(root / "client.json", client)
        repo = entries.ClientRepo(root)
        running = 0
        for i, sends in enumerate(plans):
            args: dict[str, Any] = {
                "slug": f"cap-check-{i}",
                "hypothesis": "Shorter first lines lift positive replies.",
                "arms": ARMS_AB,
                "pattern_keys": ["subject_line.question"],
                "audience": f"list-{i}",  # separate lists, so only the cap can refuse a launch
                "daily_sends": sends,
                "planned_per_arm": 1000,
                "now": NOW,
            }
            if sends > cap:
                with pytest.raises(entries.EntryError, match="daily cap"):
                    entries.plan(repo, **args)
                continue
            path = entries.plan(repo, **args)
            dec_id = "dec-" + path.stem[:10].replace("-", "") + path.stem[10:]
            if running + sends > cap:
                with pytest.raises(entries.EntryError, match="over the daily send cap"):
                    entries.lock(repo, dec_id, NOW)
            else:
                entries.lock(repo, dec_id, NOW)
                running += sends
            assert running <= cap


def test_default_limits_are_sane() -> None:
    assert 0 < DEFAULT_LIMITS["guardrail_min_delivered"] <= TH["low"]["min_delivered_per_arm"]
    assert DEFAULT_LIMITS["daily_send_cap"] > 0
