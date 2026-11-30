"""Lesson efficacy: does applying a lesson actually help? (spec §4, last bullet)

For each active lesson, compare the win rate of concluded tests that listed it
in `lessons_applied` against the baseline win rate of comparable tests (same
channel, overlapping segment) that did not. With enough applications, a Beta
posterior on the difference decides `helping` / `neutral` / `hurting`.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from gtm.core.config import DEFAULT_CONFIG
from gtm.core.util import segments_overlap
from gtm.experiments import stats

BAR = 0.8
SEED = stats.SEED + 1
DRAWS = stats.DRAWS
MEASURED_STATUSES = {"active", "seed"}


@dataclass(frozen=True)
class TestRecord:
    """A concluded experiment reduced to what efficacy needs."""

    __test__ = False  # not a pytest test class

    decision_id: str
    channel: str
    segment: Mapping[str, Any]
    lessons_applied: tuple[str, ...]
    outcome: str
    client_ref: str | None = None


@dataclass
class EfficacyResult:
    lesson_id: str
    efficacy: dict[str, Any]
    proposal: dict[str, Any] | None = field(default=None)


def record_from_decision(
    decision: Mapping[str, Any], client_ref: str | None = None, min_confidence: str | None = None
) -> TestRecord | None:
    """One concluded test. A win below `min_confidence` counts as inconclusive, so thin wins
    can't inflate a lesson's efficacy."""
    if decision.get("status") != "concluded" or decision.get("type") not in {"ab_test", "multivariate"}:
        return None
    prereg = decision.get("prereg") or {}
    results = decision.get("results") or {}
    outcome = results.get("outcome")
    if outcome not in stats.OUTCOMES:
        return None
    floor = min_confidence or str(DEFAULT_CONFIG["promotion"]["min_confidence"])
    if outcome == "win" and not stats.confidence_at_least(str(results.get("confidence", "insufficient")), floor):
        outcome = "inconclusive"
    return TestRecord(
        decision_id=str(decision.get("id")),
        channel=str(decision.get("channel")),
        segment=prereg.get("segment") or {},
        lessons_applied=tuple(str(x) for x in prereg.get("lessons_applied") or []),
        outcome=str(outcome),
        client_ref=client_ref,
    )


def p_better(wins_a: int, n_a: int, wins_b: int, n_b: int) -> float:
    """P(rate_a > rate_b) under Beta(1,1) priors, by seeded Monte Carlo."""
    draws = stats.posterior_draws([wins_a, wins_b], [n_a, n_b], seed=SEED, draws=DRAWS)
    return sum(1 for x, y in zip(draws[0], draws[1], strict=True) if x > y) / DRAWS


def evaluate_lesson(
    lesson: Mapping[str, Any],
    tests: Sequence[TestRecord],
    config: Mapping[str, Any] | None = None,
) -> EfficacyResult:
    cfg = dict(DEFAULT_CONFIG)
    cfg.update(config or {})
    min_apps = int(cfg["efficacy_min_applications"])
    lesson_id = str(lesson.get("id"))
    channel = lesson.get("channel")
    applies_to = lesson.get("applies_to") or {}

    applied = [t for t in tests if lesson_id in t.lessons_applied]
    comparable = [
        t
        for t in tests
        if lesson_id not in t.lessons_applied and t.channel == channel and segments_overlap(t.segment, applies_to)
    ]
    wins = sum(1 for t in applied if t.outcome == "win")
    base_wins = sum(1 for t in comparable if t.outcome == "win")
    baseline = round(base_wins / len(comparable), stats.ROUND) if comparable else None

    status = "unmeasured"
    prob: float | None = None
    if len(applied) >= min_apps and comparable:
        prob = round(p_better(wins, len(applied), base_wins, len(comparable)), stats.ROUND)
        if prob >= BAR:
            status = "helping"
        elif prob <= 1.0 - BAR:
            status = "hurting"
        else:
            status = "neutral"

    efficacy = {
        "applications": len(applied),
        "wins_when_applied": wins,
        "baseline_win_rate": baseline,
        "baseline_tests": len(comparable),
        "p_better": prob,
        "status": status,
    }
    proposal = None
    if status == "hurting":
        proposal = {
            "action": "deprecate",
            "lesson_id": lesson_id,
            "reason": (
                f"efficacy hurting: {wins}/{len(applied)} wins when applied vs baseline "
                f"{baseline} over {len(comparable)} comparable tests (P(better)={prob})"
            ),
        }
    return EfficacyResult(lesson_id, efficacy, proposal)


def evaluate_all(
    lessons: Iterable[Mapping[str, Any]],
    tests: Sequence[TestRecord],
    config: Mapping[str, Any] | None = None,
) -> list[EfficacyResult]:
    return [evaluate_lesson(lesson, tests, config) for lesson in lessons if lesson.get("status") in MEASURED_STATUSES]
