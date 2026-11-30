"""Property tests for the measurement standard (gtm/experiments/stats.py).

Each test states a rule that must hold for every input, and Hypothesis searches for a counterexample.
"""

from __future__ import annotations

from typing import Any

import pytest
from conftest import examples
from hypothesis import given, settings
from hypothesis import strategies as st

# SciPy is a test-only answer key (requirements.in); it never ships and gtm/ never imports it.
from scipy import integrate as scipy_integrate
from scipy import stats as scipy_stats

from gtm.experiments import stats

ARMS = [{"id": "A", "role": "control"}, {"id": "B", "role": "treatment"}]


@st.composite
def arm(draw: st.DrawFn, max_delivered: int = 5000) -> dict[str, int]:
    """Counts one arm could really report: every numerator fits inside its denominator."""
    delivered = draw(st.integers(0, max_delivered))
    replies = draw(st.integers(0, delivered))
    return {
        "delivered": delivered,
        "contacted": delivered + draw(st.integers(0, 200)),
        "replies": replies,
        "positive_replies": draw(st.integers(0, replies)),
        "spam_complaints": draw(st.integers(0, min(delivered, 20))),
        "unsubscribes": draw(st.integers(0, min(delivered, 50))),
    }


def _with_bounces(c: dict[str, int]) -> dict[str, int]:
    return {**c, "bounces": c["contacted"] - c["delivered"]}


@given(st.lists(st.tuples(st.integers(0, 300), st.integers(0, 300)), min_size=1, max_size=3), st.integers(0, 2**32))
def test_posterior_draws_are_repeatable_and_inside_0_1(pairs: list[tuple[int, int]], seed: int) -> None:
    succ = [min(a, b) for a, b in pairs]
    trials = [max(a, b) for a, b in pairs]
    first = stats.posterior_draws(succ, trials, seed=seed, draws=50)
    assert first == stats.posterior_draws(succ, trials, seed=seed, draws=50)
    assert all(0.0 < x < 1.0 for arm_draws in first for x in arm_draws)


@given(st.integers(0, 2000), st.integers(0, 2000))
@settings(max_examples=examples(25))
def test_posterior_mean_matches_beta_mean(a: int, b: int) -> None:
    s, t = min(a, b), max(a, b)
    draws = stats.posterior_draws([s], [t], draws=4000)[0]
    expected = (1 + s) / (2 + t)
    sd = (expected * (1 - expected) / (3 + t)) ** 0.5
    # 4000 draws: the sample mean sits within 5 standard errors of the true mean.
    assert abs(sum(draws) / len(draws) - expected) <= 5 * sd / 4000**0.5 + 1e-9


@given(st.lists(st.floats(-1e6, 1e6), min_size=1, max_size=50), st.floats(0, 1), st.floats(0, 1))
def test_quantile_is_inside_the_data_and_monotone(values: list[float], q1: float, q2: float) -> None:
    vals = sorted(values)
    lo, hi = sorted((q1, q2))
    a, b = stats._quantile(vals, lo), stats._quantile(vals, hi)
    assert vals[0] - 1e-6 <= a <= b + 1e-6 <= vals[-1] + 2e-6


@given(st.floats(0.5, 0.999), st.integers(1, 20))
def test_bonferroni_bar_tightens_with_more_treatments(bar: float, k: int) -> None:
    assert stats.adjusted_bar(bar, 1) == pytest.approx(bar)
    assert bar - 1e-12 <= stats.adjusted_bar(bar, k) <= stats.adjusted_bar(bar, k + 1) < 1.0


@given(st.one_of(st.booleans(), st.integers(max_value=-1), st.floats(), st.text(max_size=3)))
def test_counts_must_be_non_negative_integers(bad: Any) -> None:
    with pytest.raises(stats.StatsError):
        stats._int({"delivered": bad}, "delivered")


@given(arm())
def test_guardrail_rates_are_proportions(c: dict[str, int]) -> None:
    for rate in stats.guardrail_rates(_with_bounces(c)).values():
        assert 0.0 <= rate <= 1.0
    # Without `contacted`, the bounce rate falls back to delivered + bounces as the denominator.
    no_contacted = {k: v for k, v in _with_bounces(c).items() if k != "contacted"}
    assert 0.0 <= stats.guardrail_rates(no_contacted)["bounce_rate"] <= 1.0


@given(arm(), st.floats(0, 1))
def test_a_looser_threshold_never_adds_a_breach(c: dict[str, int], extra: float) -> None:
    c = _with_bounces(c)
    tight = {"max_bounce_rate": 0.02, "max_spam_complaint_rate": 0.001, "max_unsubscribe_rate": 0.01}
    loose = {k: v + extra for k, v in tight.items()}
    assert set(stats.guardrail_breaches(c, loose)) <= set(stats.guardrail_breaches(c, tight))


@given(arm(), arm())
@settings(max_examples=examples(30))
def test_analysis_is_repeatable_and_well_formed(a: dict[str, int], b: dict[str, int]) -> None:
    counts = {"A": _with_bounces(a), "B": _with_bounces(b)}
    res = stats.analyze(counts, ARMS, "positive_reply_rate")
    assert res == stats.analyze(counts, ARMS, "positive_reply_rate")
    assert 0.0 <= res["p_beat_control"] <= 1.0
    assert sum(res["per_arm"][x]["p_best"] for x in "AB") == pytest.approx(1.0, abs=2e-4)
    lo, hi = res["lift"]["ci95_relative"]
    assert lo is None or hi is None or lo <= hi
    assert res["outcome"] in stats.OUTCOMES and res["confidence"] in stats.CONFIDENCE_ORDER
    if res["outcome"] == "win":
        assert res["guardrails_ok"] and res["p_beat_control"] >= res["required_p_beat"] - 1e-4
    if not res["guardrails_ok"]:
        assert res["outcome"] == "loss"


@given(arm())
@settings(max_examples=examples(20))
def test_identical_arms_never_call_a_winner(a: dict[str, int]) -> None:
    c = _with_bounces(a)
    res = stats.analyze({"A": c, "B": dict(c)}, ARMS, "positive_reply_rate")
    assert res["outcome"] != "win"
    if res["guardrails_ok"]:
        assert res["outcome"] == "inconclusive"
        assert abs(res["p_beat_control"] - 0.5) < 0.05


@given(arm(), arm())
@settings(max_examples=examples(20))
def test_unverified_manual_numbers_stay_capped(a: dict[str, int], b: dict[str, int]) -> None:
    counts = {"A": _with_bounces(a), "B": _with_bounces(b)}
    res = stats.analyze(counts, ARMS, "positive_reply_rate", provenance="manual")
    assert stats.CONFIDENCE_ORDER.index(res["confidence"]) <= stats.CONFIDENCE_ORDER.index("low")


@given(st.integers(1, 3000), st.integers(0, 3000), st.integers(0, 3000))
@settings(max_examples=examples(20))
def test_more_successes_for_the_treatment_never_lowers_p_beat(n: int, s1: int, s2: int) -> None:
    lo, hi = sorted((min(s1, n), min(s2, n)))
    ctrl = {"delivered": n, "positive_replies": n // 3}

    def p(s: int) -> float:
        res = stats.analyze({"A": ctrl, "B": {"delivered": n, "positive_replies": s}}, ARMS, "positive_reply_rate")
        return float(res["p_beat_control"])

    # Same seed, so the comparison is exact up to Monte Carlo ties.
    assert p(lo) <= p(hi) + 1e-4


@given(arm())
def test_numerator_above_denominator_is_rejected(a: dict[str, int]) -> None:
    bad = {**a, "positive_replies": a["delivered"] + 1}
    with pytest.raises(stats.StatsError):
        stats.analyze({"A": a, "B": bad}, ARMS, "positive_reply_rate")


@given(st.sampled_from(stats.CONFIDENCE_ORDER), st.sampled_from(stats.CONFIDENCE_ORDER))
def test_cap_confidence_never_raises_a_level(conf: str, cap: str) -> None:
    capped = stats.cap_confidence(conf, cap)
    assert stats.confidence_at_least(conf, capped)
    assert stats.confidence_at_least(cap, capped)


# --------------------------------------------------------------------------- #
# SciPy as the answer key (test-only dependency, never shipped)
# --------------------------------------------------------------------------- #



def _grid(dists: list[Any]) -> Any:
    """Integration points packed around where the posteriors have their mass."""
    import numpy as np

    lo = max(0.0, min(float(d.ppf(1e-9)) for d in dists))
    hi = min(1.0, max(float(d.isf(1e-9)) for d in dists))
    return np.linspace(lo, hi, 20_001)


def exact_p_beat(s_t: int, n_t: int, s_c: int, n_c: int) -> float:
    """P(treatment rate > control rate) for two Beta(1,1)-prior posteriors, by numerical integration."""
    t = scipy_stats.beta(1 + s_t, 1 + n_t - s_t)
    c = scipy_stats.beta(1 + s_c, 1 + n_c - s_c)
    x = _grid([t, c])
    return float(scipy_integrate.simpson(t.sf(x) * c.pdf(x), x=x))


@given(st.integers(0, 3000), st.integers(0, 3000))
@settings(max_examples=examples(25))
def test_posterior_draws_follow_the_beta_distribution(a: int, b: int) -> None:
    s, n = min(a, b), max(a, b)
    draws = stats.posterior_draws([s], [n], draws=4000)[0]
    result = scipy_stats.kstest(draws, scipy_stats.beta(1 + s, 1 + n - s).cdf)
    assert result.pvalue > 1e-4, result


@given(st.integers(1, 4000), st.integers(1, 4000), st.floats(0, 0.2), st.floats(0, 0.2))
@settings(max_examples=examples(25))
def test_p_beat_matches_the_exact_answer(n_c: int, n_t: int, r_c: float, r_t: float) -> None:
    s_c, s_t = int(n_c * r_c), int(n_t * r_t)
    res = stats.analyze(
        {"A": {"delivered": n_c, "positive_replies": s_c}, "B": {"delivered": n_t, "positive_replies": s_t}},
        ARMS,
        "positive_reply_rate",
    )
    # 40,000 draws: Monte Carlo error is at most 0.0025 (one standard error), so 0.01 is four.
    assert res["p_beat_control"] == pytest.approx(exact_p_beat(s_t, n_t, s_c, n_c), abs=0.01)


@given(st.integers(1, 500), st.integers(1, 500), st.floats(0, 1), st.floats(0, 1))
@settings(max_examples=examples(25))
def test_efficacy_p_better_matches_the_exact_answer(n_a: int, n_b: int, r_a: float, r_b: float) -> None:
    from gtm.experiments import efficacy

    w_a, w_b = int(n_a * r_a), int(n_b * r_b)
    tol = 4 * 0.5 / efficacy.DRAWS**0.5
    assert efficacy.p_better(w_a, n_a, w_b, n_b) == pytest.approx(exact_p_beat(w_a, n_a, w_b, n_b), abs=tol)


@given(st.integers(0, 3000), st.integers(0, 3000))
@settings(max_examples=examples(20))
def test_credible_interval_matches_beta_quantiles(a: int, b: int) -> None:
    s, n = min(a, b), max(a, b)
    draws = sorted(stats.posterior_draws([s], [n], draws=40_000)[0])
    dist = scipy_stats.beta(1 + s, 1 + n - s)
    for q in (0.025, 0.5, 0.975):
        # The share of draws below the engine's quantile is the true probability of that point.
        covered = float(dist.cdf(stats._quantile(draws, q)))
        assert covered == pytest.approx(q, abs=4 * (q * (1 - q) / 40_000) ** 0.5 + 1e-4)


def exact_p_best(succ: list[int], trials: list[int]) -> list[float]:
    """P(each arm has the highest rate): integral of f_i(x) times the product of F_j(x) over the other arms."""
    import numpy as np

    dists = [scipy_stats.beta(1 + s, 1 + n - s) for s, n in zip(succ, trials, strict=True)]
    x = _grid(dists)
    cdfs = [d.cdf(x) for d in dists]
    out = []
    for i, d in enumerate(dists):
        others = np.prod([c for j, c in enumerate(cdfs) if j != i], axis=0)
        out.append(float(scipy_integrate.simpson(d.pdf(x) * others, x=x)))
    return out


@given(st.lists(st.tuples(st.integers(50, 3000), st.floats(0, 0.15)), min_size=3, max_size=4))
@settings(max_examples=examples(15))
def test_multivariate_p_best_matches_the_exact_answer(spec: list[tuple[int, float]]) -> None:
    trials = [n for n, _ in spec]
    succ = [int(n * r) for n, r in spec]
    ids = [f"arm{i}" for i in range(len(spec))]
    arms = [{"id": ids[0], "role": "control"}] + [{"id": a, "role": "treatment"} for a in ids[1:]]
    counts = {a: {"delivered": n, "positive_replies": s} for a, n, s in zip(ids, trials, succ, strict=True)}
    res = stats.analyze(counts, arms, "positive_reply_rate")
    for arm_id, exact in zip(ids, exact_p_best(succ, trials), strict=True):
        assert res["per_arm"][arm_id]["p_best"] == pytest.approx(exact, abs=0.01)


@given(st.integers(200, 4000), st.integers(200, 4000), st.floats(0.01, 0.15), st.floats(0.01, 0.15))
@settings(max_examples=examples(15))
def test_lift_interval_matches_an_independent_simulation(n_c: int, n_t: int, r_c: float, r_t: float) -> None:
    import numpy as np

    s_c, s_t = max(1, int(n_c * r_c)), int(n_t * r_t)
    res = stats.analyze(
        {"A": {"delivered": n_c, "positive_replies": s_c}, "B": {"delivered": n_t, "positive_replies": s_t}},
        ARMS,
        "positive_reply_rate",
    )
    # NumPy's own Beta sampler, a different generator and seed, is the reference for the relative lift.
    rng = np.random.default_rng(12345)
    ratio = rng.beta(1 + s_t, 1 + n_t - s_t, 400_000) / rng.beta(1 + s_c, 1 + n_c - s_c, 400_000) - 1
    lo, hi = np.quantile(ratio, [0.025, 0.975])
    width = hi - lo
    got_lo, got_hi = res["lift"]["ci95_relative"]
    assert got_lo == pytest.approx(lo, abs=0.03 * width + 1e-3)
    assert got_hi == pytest.approx(hi, abs=0.03 * width + 1e-3)


@given(
    st.lists(st.sampled_from(["win", "loss", "inconclusive"]), min_size=8, max_size=30),
    st.lists(st.sampled_from(["win", "loss", "inconclusive"]), min_size=1, max_size=30),
)
@settings(max_examples=examples(20))
def test_learning_loop_efficacy_matches_the_exact_answer(applied: list[str], baseline: list[str]) -> None:
    from gtm.experiments import efficacy

    lesson = {"id": "les-1", "channel": "email", "applies_to": {}}
    tests = [efficacy.TestRecord(f"d{i}", "email", {}, ("les-1",), o) for i, o in enumerate(applied)]
    tests += [efficacy.TestRecord(f"b{i}", "email", {}, (), o) for i, o in enumerate(baseline)]
    eff = efficacy.evaluate_lesson(lesson, tests).efficacy
    wins, base = applied.count("win"), baseline.count("win")
    assert eff["applications"] == len(applied) and eff["wins_when_applied"] == wins
    assert eff["baseline_win_rate"] == pytest.approx(base / len(baseline), abs=1e-4)
    exact = exact_p_beat(wins, len(applied), base, len(baseline))
    assert eff["p_better"] == pytest.approx(exact, abs=0.01)
    if eff["status"] == "helping":
        assert exact > efficacy.BAR - 0.02
    if eff["status"] == "hurting":
        assert exact < 1 - efficacy.BAR + 0.02


def test_a_a_tests_call_false_winners_at_the_stated_rate() -> None:
    """Both arms share one true reply rate, so every "win" is a false winner. Their share must match the bar
    the engine states (`required_p_beat`): about 1 in 10 at the medium bar, no more and no less."""
    import numpy as np

    rng = np.random.default_rng(20261126)  # data from NumPy, a different generator than the engine's sampler
    runs, n = 200, 1000
    wins = 0
    bar = None
    for _ in range(runs):
        a, b = (int(x) for x in rng.binomial(n, 0.03, size=2))
        res = stats.analyze(
            {"A": {"delivered": n, "positive_replies": a}, "B": {"delivered": n, "positive_replies": b}},
            ARMS,
            "positive_reply_rate",
        )
        wins += res["outcome"] == "win"
        bar = res["required_p_beat"]
    expected = 1 - float(bar)
    # Count data make the p_beat steps coarse, so allow 4 standard errors either way.
    assert abs(wins / runs - expected) <= 4 * (expected * (1 - expected) / runs) ** 0.5, (wins, runs, expected)
