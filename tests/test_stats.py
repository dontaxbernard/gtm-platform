"""Measurement standard tests (acceptance #5).

Expected p_beat values are computed independently of the Monte Carlo engine:
the closed-form P(B > A) for Beta posteriors (Evan Miller's formula) and, for
multi-arm "probability best", numerical integration on a grid.
"""

from __future__ import annotations

import math

import pytest

from gtm import stats

AB = [{"id": "A", "role": "control"}, {"id": "B", "role": "treatment"}]


def _lbeta(a: float, b: float) -> float:
    return math.lgamma(a) + math.lgamma(b) - math.lgamma(a + b)


def exact_p_beat(sa: int, na: int, sb: int, nb: int) -> float:
    """Closed-form P(p_B > p_A), p_X ~ Beta(1 + s, 1 + n - s)."""
    a_a, b_a = 1 + sa, 1 + na - sa
    a_b, b_b = 1 + sb, 1 + nb - sb
    total = 0.0
    for i in range(a_b):
        total += math.exp(_lbeta(a_a + i, b_a + b_b) - math.log(b_b + i) - _lbeta(1 + i, b_b) - _lbeta(a_a, b_a))
    return total


def grid_p_best(arms: list[tuple[int, int]], n: int = 4000) -> list[float]:
    """P(arm i has the highest rate), by integrating pdf_i * prod_j cdf_j on a grid."""
    xs = [(k + 0.5) / n for k in range(n)]

    def pdf(x: float, s: int, t: int) -> float:
        a, b = 1 + s, 1 + t - s
        return math.exp((a - 1) * math.log(x) + (b - 1) * math.log(1 - x) - _lbeta(a, b))

    pdfs = [[pdf(x, s, t) / n for x in xs] for s, t in arms]
    cdfs = []
    for col in pdfs:
        acc, out = 0.0, []
        for v in col:
            acc += v
            out.append(acc - v / 2)
        cdfs.append(out)
    res = []
    for i in range(len(arms)):
        tot = 0.0
        for k in range(n):
            prod = pdfs[i][k]
            for j in range(len(arms)):
                if j != i:
                    prod *= cdfs[j][k]
            tot += prod
        res.append(tot)
    return res


def counts(delivered: int, positive: int, **extra: int) -> dict[str, int]:
    return {"contacted": delivered, "delivered": delivered, "positive_replies": positive, **extra}


# (control delivered, control positives, treatment delivered, treatment positives)
CASES = [
    (1170, 14, 1150, 23),  # spec example
    (500, 10, 500, 10),  # identical
    (1000, 20, 1000, 35),
    (1000, 35, 1000, 20),  # treatment worse
    (300, 5, 300, 12),
    (2000, 40, 2000, 52),
    (800, 0, 800, 6),  # zero-event control
    (800, 6, 800, 0),  # zero-event treatment
    (5000, 100, 5000, 130),
    (650, 13, 640, 19),
    (1200, 30, 1100, 31),
    (400, 2, 400, 3),
]


@pytest.mark.parametrize(("na", "sa", "nb", "sb"), CASES)
def test_p_beat_matches_closed_form(na: int, sa: int, nb: int, sb: int) -> None:
    r = stats.analyze({"A": counts(na, sa), "B": counts(nb, sb)}, AB, "positive_reply_rate")
    assert r["p_beat_control"] == pytest.approx(exact_p_beat(sa, na, sb, nb), abs=0.01)


def test_spec_example_numbers() -> None:
    r = stats.analyze(
        {
            "A": {"contacted": 1200, "delivered": 1170, "positive_replies": 14, "bounces": 30, "unsubscribes": 6},
            "B": {"contacted": 1180, "delivered": 1150, "positive_replies": 23, "bounces": 30, "unsubscribes": 5},
        },
        AB,
        "positive_reply_rate",
    )
    assert r["lift"]["relative"] == pytest.approx(0.6714, abs=1e-4)
    assert r["lift"]["absolute"] == pytest.approx(0.0080, abs=1e-4)
    lo, hi = r["lift"]["ci95_relative"]
    assert lo < r["lift"]["relative"] < hi
    assert r["outcome"] == "win"
    assert r["confidence"] == "medium"
    assert r["guardrails_ok"] is True
    assert r["validation_level"] == "leading"
    assert r["per_arm"]["A"]["p_best"] + r["per_arm"]["B"]["p_best"] == pytest.approx(1.0, abs=1e-3)


def test_deterministic() -> None:
    c = {"A": counts(1000, 20), "B": counts(1000, 30)}
    assert stats.analyze(c, AB, "positive_reply_rate") == stats.analyze(c, AB, "positive_reply_rate")


def test_multivariate_bonferroni_and_p_best() -> None:
    arms = [
        {"id": "A", "role": "control"},
        {"id": "B", "role": "treatment"},
        {"id": "C", "role": "treatment"},
    ]
    c = {"A": counts(1500, 30), "B": counts(1500, 45), "C": counts(1500, 33)}
    r = stats.analyze(c, arms, "positive_reply_rate")
    # Bonferroni: medium bar 0.90 with k=2 -> 0.95
    assert r["required_p_beat"] == pytest.approx(0.95)
    assert r["treatments"]["B"]["p_beat"] == pytest.approx(exact_p_beat(30, 1500, 45, 1500), abs=0.01)
    assert r["treatments"]["C"]["p_beat"] == pytest.approx(exact_p_beat(30, 1500, 33, 1500), abs=0.01)
    assert r["lift"]["arm"] == "B"
    expected_best = grid_p_best([(30, 1500), (45, 1500), (33, 1500)])
    for arm, exp in zip("ABC", expected_best, strict=True):
        assert r["per_arm"][arm]["p_best"] == pytest.approx(exp, abs=0.01)


def test_multivariate_bar_blocks_a_win_that_ab_would_allow() -> None:
    # p_beat ~0.93: a win for a single treatment (bar 0.90), not with k=2 (bar 0.95).
    c = {"A": counts(1170, 14), "B": counts(1150, 23)}
    assert stats.analyze(c, AB, "positive_reply_rate")["outcome"] == "win"
    arms = [*AB, {"id": "C", "role": "treatment"}]
    c3 = {**c, "C": counts(1150, 14)}
    r = stats.analyze(c3, arms, "positive_reply_rate")
    assert r["outcome"] == "inconclusive"
    assert stats.adjusted_bar(0.9, 3) == pytest.approx(1 - 0.1 / 3)


def test_zero_event_arm_is_insufficient() -> None:
    r = stats.analyze({"A": counts(800, 0), "B": counts(800, 9)}, AB, "positive_reply_rate")
    assert r["confidence"] == "insufficient"
    assert r["lift"]["relative"] is None  # undefined against a zero control rate
    assert r["p_beat_control"] > 0.99


@pytest.mark.parametrize(
    ("delivered", "pos_a", "pos_b", "expected"),
    [
        (1200, 20, 45, "high"),  # p~0.999, >=1000 per arm
        (600, 10, 25, "medium"),  # p high but <1000 per arm
        (350, 10, 20, "low"),  # <500 per arm
        (1200, 20, 22, "insufficient"),  # p~0.62
    ],
)
def test_confidence_tiers(delivered: int, pos_a: int, pos_b: int, expected: str) -> None:
    r = stats.analyze({"A": counts(delivered, pos_a), "B": counts(delivered, pos_b)}, AB, "positive_reply_rate")
    assert r["confidence"] == expected


def test_clear_loss_has_directional_confidence() -> None:
    r = stats.analyze({"A": counts(1200, 45), "B": counts(1200, 20)}, AB, "positive_reply_rate")
    assert r["outcome"] == "loss"
    assert r["confidence"] == "high"


def test_manual_provenance_caps_confidence_unless_verified() -> None:
    c = {"A": counts(1200, 20), "B": counts(1200, 45)}
    assert stats.analyze(c, AB, "positive_reply_rate", provenance="manual")["confidence"] == "low"
    verified = stats.analyze(c, AB, "positive_reply_rate", provenance="manual", verified_by="@second")
    assert verified["confidence"] == "high"


@pytest.mark.parametrize(
    ("extra", "breach"),
    [
        ({"contacted": 1100, "bounces": 100}, "bounce_rate"),
        ({"spam_complaints": 3}, "spam_complaint_rate"),
        ({"unsubscribes": 20}, "unsubscribe_rate"),
    ],
)
def test_guardrail_breach_makes_treatment_a_loss(extra: dict[str, int], breach: str) -> None:
    c = {"A": counts(1000, 10), "B": counts(1000, 40, **extra)}
    r = stats.analyze(c, AB, "positive_reply_rate")
    assert r["per_arm"]["B"]["guardrail_breaches"] == [breach]
    assert r["guardrails_ok"] is False
    assert r["outcome"] == "loss"


def test_guardrail_failing_treatment_is_skipped_in_multivariate() -> None:
    arms = [*AB, {"id": "C", "role": "treatment"}]
    c = {"A": counts(1500, 20), "B": counts(1500, 60, unsubscribes=40), "C": counts(1500, 50)}
    r = stats.analyze(c, arms, "positive_reply_rate")
    assert r["lift"]["arm"] == "C"
    assert r["guardrails_ok"] is True
    assert r["treatments"]["B"]["guardrails_ok"] is False


def test_bounce_rate_falls_back_when_contacted_missing() -> None:
    rates = stats.guardrail_rates({"delivered": 970, "bounces": 30})
    assert rates["bounce_rate"] == pytest.approx(0.03)
    assert stats.guardrail_rates({})["bounce_rate"] == 0.0


def test_custom_thresholds_from_config() -> None:
    c = {"A": counts(1000, 10), "B": counts(1000, 40, unsubscribes=15)}
    strict = stats.analyze(c, AB, "positive_reply_rate")
    lenient = stats.analyze(c, AB, "positive_reply_rate", {"thresholds": {"max_unsubscribe_rate": 0.02}})
    assert strict["outcome"] == "loss"
    assert lenient["outcome"] == "win"


def test_other_channels_and_metrics() -> None:
    li = stats.analyze(
        {
            "A": {"connection_requests_accepted": 400, "positive_replies": 12},
            "B": {"connection_requests_accepted": 410, "positive_replies": 30},
        },
        AB,
        stats.primary_metric_for_channel("linkedin"),
    )
    assert li["p_beat_control"] == pytest.approx(exact_p_beat(12, 400, 30, 410), abs=0.01)
    mtg = stats.analyze({"A": counts(1000, 0, meetings=4), "B": counts(1000, 0, meetings=12)}, AB, "meetings_per_1k")
    assert mtg["validation_level"] == "meetings"
    assert mtg["per_arm"]["B"]["meetings_per_1k"] == pytest.approx(12.0)
    assert mtg["lift"]["absolute"] == pytest.approx(8.0)
    assert stats.primary_metric_for_channel("phone") == "phone_meeting_rate"


@pytest.mark.parametrize(
    ("c", "arms", "metric", "msg"),
    [
        ({"A": counts(10, 1)}, [{"id": "A", "role": "control"}], "positive_reply_rate", "two arms"),
        (
            {"A": counts(10, 1), "B": counts(10, 1)},
            [{"id": "A", "role": "control"}, {"id": "A", "role": "treatment"}],
            "positive_reply_rate",
            "unique",
        ),
        (
            {"A": counts(10, 1), "B": counts(10, 1)},
            [{"id": "A", "role": "treatment"}, {"id": "B", "role": "treatment"}],
            "positive_reply_rate",
            "control",
        ),
        ({"A": counts(10, 1)}, AB, "positive_reply_rate", "no counts"),
        ({"A": counts(10, 11), "B": counts(10, 1)}, AB, "positive_reply_rate", "exceeds"),
        ({"A": counts(10, 1), "B": {"delivered": -1}}, AB, "positive_reply_rate", "non-negative"),
        ({"A": counts(10, 1), "B": counts(10, 1)}, AB, "open_rate", "unknown metric"),
    ],
)
def test_invalid_inputs(c: dict, arms: list, metric: str, msg: str) -> None:
    with pytest.raises(stats.StatsError, match=msg):
        stats.analyze(c, arms, metric)


def test_helpers() -> None:
    assert stats.cap_confidence("high", "low") == "low"
    assert stats.cap_confidence("insufficient", "low") == "insufficient"
    assert stats.confidence_at_least("medium", "medium")
    assert not stats.confidence_at_least("low", "medium")
    assert stats.any_guardrail_breach({"A": counts(100, 1, spam_complaints=1)})
    assert stats.guardrail_breaches({"delivered": 100, "unsubscribes": None}) == []  # type: ignore[dict-item]
    with pytest.raises(stats.StatsError):
        stats.primary_metric_for_channel("fax")
    with pytest.raises(stats.StatsError):
        stats._quantile([], 0.5)


def test_sampler_moments() -> None:
    draws = stats.posterior_draws([30], [1000], draws=20_000)[0]
    mean = sum(draws) / len(draws)
    assert mean == pytest.approx(31 / 1002, rel=0.02)
    small = stats.posterior_draws([0], [0], draws=20_000)[0]  # Beta(1,1) = uniform
    assert sum(small) / len(small) == pytest.approx(0.5, abs=0.01)


def test_zero_event_control_is_flagged() -> None:
    r = stats.analyze(
        {"A": counts(800, 0), "B": counts(800, 6)},
        [{"id": "A", "role": "control"}, {"id": "B", "role": "treatment"}],
        "positive_reply_rate",
    )
    assert r["lift"]["relative"] is None and r["confidence"] == "insufficient"
    assert "no positive_replies" in r["warnings"][0]
    plain = stats.analyze(
        {"A": counts(800, 6), "B": counts(800, 9)},
        [{"id": "A", "role": "control"}, {"id": "B", "role": "treatment"}],
        "positive_reply_rate",
    )
    assert "warnings" not in plain
