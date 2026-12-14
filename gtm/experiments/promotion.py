"""Promotion bars for shared entries (spec §4 "Promotion rules").

Used by `scripts/offboard_evidence.py` to re-check entries after evidence is removed and by
`scripts/friday_prep.py` to assign verdicts. Pure functions over evidence lists.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from gtm.experiments import stats

Evidence = Mapping[str, Any]


def reviewed(ev: Evidence) -> bool:
    status = ev.get("guardrails_ok", True)
    return status is True or (status is None and ev.get("unmeasured_reviewed") is True)


def distinct_clients(evidence: Sequence[Evidence]) -> set[str]:
    return {str(ev["client_ref"]) for ev in evidence if ev.get("client_ref")}


def distinct_verticals(evidence: Sequence[Evidence]) -> set[str]:
    return {str(ev["vertical"]).lower() for ev in evidence if ev.get("vertical")}


def qualifying(evidence: Sequence[Evidence], promo: Mapping[str, Any]) -> list[Evidence]:
    """Evidence at or above `min_confidence`.

    Provenance needs no separate filter: hand-entered numbers without a second
    person's check are capped at `low` when the decision concludes, so they
    never reach the default `medium` floor.
    """
    floor = str(promo.get("min_confidence", "medium"))
    return [ev for ev in evidence if stats.confidence_at_least(str(ev.get("confidence", "insufficient")), floor)]


def direction(ev: Evidence) -> int:
    """+1 if the evidence shows a lift, -1 a drop, 0 if it can't tell (no lift and no win or loss)."""
    lift = ev.get("relative_lift")
    if isinstance(lift, (int, float)) and lift != 0:
        return 1 if lift > 0 else -1
    return {"win": 1, "loss": -1}.get(str(ev.get("outcome")), 0)


def effect_range(evidence: Sequence[Evidence]) -> list[float] | None:
    lifts = [float(ev["relative_lift"]) for ev in evidence if isinstance(ev.get("relative_lift"), (int, float))]
    if not lifts:
        return None
    return [round(min(lifts), 4), round(max(lifts), 4)]


def effect_ratio(evidence: Sequence[Evidence]) -> float | None:
    """Largest over smallest lift, when every lift points the same way.

    None when it is undefined: no lifts, a zero lift, or lifts of opposite sign
    (mixed directions are a direction problem, not a small ratio).
    """
    lifts = [float(ev["relative_lift"]) for ev in evidence if isinstance(ev.get("relative_lift"), (int, float))]
    if not lifts or min(abs(x) for x in lifts) == 0:
        return None
    if min(lifts) < 0 < max(lifts):
        return None
    mags = [abs(x) for x in lifts]
    return round(max(mags) / min(mags), 4)


def weakest_confidence(evidence: Sequence[Evidence]) -> str:
    order = stats.CONFIDENCE_ORDER
    levels = [str(ev.get("confidence", "insufficient")) for ev in evidence]
    return min(levels, key=order.index) if levels else "insufficient"


def scope_problems(
    evidence: Sequence[Evidence], scope: str, promo: Mapping[str, Any], polarity: str | None = None
) -> list[str]:
    """Reasons the evidence does not meet the bar for ``scope`` ('segment' or 'universal').

    Checks (spec §4 "Promotion rules"): every item at `min_confidence`; every item
    pointing the same way, and the way `polarity` says when given; enough distinct
    companies; and for universal scope, enough verticals (every item must name its
    vertical) and an effect range within `max_effect_ratio`.
    """
    good = qualifying(evidence, promo)
    problems: list[str] = []
    if len(good) < len(evidence):
        problems.append(f"evidence below {promo.get('min_confidence', 'medium')} confidence")
    signs = {direction(ev) for ev in evidence}
    if 0 in signs:
        problems.append("evidence with no direction (no lift and no win or loss)")
    if {1, -1} <= signs:
        problems.append("evidence points in both directions")
    elif polarity in {"positive", "negative"} and signs - {0}:
        want = 1 if polarity == "positive" else -1
        if signs - {0} != {want}:
            problems.append(f"evidence points the opposite way to polarity '{polarity}'")
    clients = distinct_clients(good)
    if scope == "universal":
        need = int(promo.get("min_clients_universal", 3))
        if len(clients) < need:
            problems.append(f"needs {need} clients, has {len(clients)}")
        if any(not ev.get("vertical") for ev in good):
            problems.append("universal scope needs a vertical on every evidence item")
        verticals = distinct_verticals(good)
        need_v = int(promo.get("min_verticals_universal", 2))
        if len(verticals) < need_v:
            problems.append(f"needs {need_v} verticals, has {len(verticals)}")
        ratio = effect_ratio(good)
        max_ratio = float(promo.get("max_effect_ratio", 5))
        if ratio is not None and ratio > max_ratio:
            problems.append(f"effect sizes differ {ratio:g}x (more than {max_ratio:g}x); scope it to a segment")
    else:
        need = int(promo.get("min_clients_segment", 2))
        if len(clients) < need:
            problems.append(f"needs {need} clients, has {len(clients)}")
    return problems


def summary_problems(entry: Mapping[str, Any]) -> list[str]:
    """`confidence` and `effect_range_relative` must be what the evidence says."""
    evidence = list(entry.get("evidence") or [])
    if not evidence:
        return []
    problems: list[str] = []
    weakest = weakest_confidence(evidence)
    if entry.get("confidence") != weakest:
        problems.append(f"confidence is {entry.get('confidence')!r} but the weakest evidence is {weakest!r}")
    rng = effect_range(evidence)
    stated = entry.get("effect_range_relative")
    if rng is not None and [round(float(x), 4) for x in stated or []] != rng:
        problems.append(f"effect_range_relative is {stated} but the evidence spans {rng}")
    return problems


# Why a lesson that a planned or live test relies on can't be counted on any more (stress trial 2, problem 11).
# A seed or active lesson has no concern; a missing one was withdrawn (its companies left) or never existed.
LESSON_CONCERNS = {
    None: "is not in the shared brain (withdrawn, or never there)",
    "candidate": "is only a candidate now (too few companies' results back it to rely on)",
    "deprecated": "is deprecated",
    "superseded": "is superseded by a newer lesson",
}


def lesson_concern(status: str | None) -> str | None:
    """What to tell a test that relies on a lesson with this status, or None if the lesson is sound."""
    return LESSON_CONCERNS.get(status)
