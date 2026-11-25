"""Promotion bars for shared entries (spec §4 "Promotion rules").

Used by `scripts/offboard_evidence.py` to re-check entries after evidence is removed and by
`scripts/friday_prep.py` to assign verdicts. Pure functions over evidence lists.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from gtm import stats

Evidence = Mapping[str, Any]


def distinct_clients(evidence: Sequence[Evidence]) -> set[str]:
    return {str(ev["client_ref"]) for ev in evidence if ev.get("client_ref")}


def distinct_verticals(evidence: Sequence[Evidence]) -> set[str]:
    return {str(ev["vertical"]).lower() for ev in evidence if ev.get("vertical")}


def qualifying(evidence: Sequence[Evidence], promo: Mapping[str, Any]) -> list[Evidence]:
    """Evidence at or above min_confidence, counting only verified or API provenance."""
    floor = str(promo.get("min_confidence", "medium"))
    return [ev for ev in evidence if stats.confidence_at_least(str(ev.get("confidence", "insufficient")), floor)]


def effect_range(evidence: Sequence[Evidence]) -> list[float] | None:
    lifts = [float(ev["relative_lift"]) for ev in evidence if isinstance(ev.get("relative_lift"), (int, float))]
    if not lifts:
        return None
    return [round(min(lifts), 4), round(max(lifts), 4)]


def effect_ratio(evidence: Sequence[Evidence]) -> float | None:
    """max/min of absolute relative lifts; None when undefined (no lifts or a zero lift)."""
    lifts = [abs(float(ev["relative_lift"])) for ev in evidence if isinstance(ev.get("relative_lift"), (int, float))]
    if not lifts or min(lifts) == 0:
        return None
    return round(max(lifts) / min(lifts), 4)


def weakest_confidence(evidence: Sequence[Evidence]) -> str:
    order = stats.CONFIDENCE_ORDER
    levels = [str(ev.get("confidence", "insufficient")) for ev in evidence]
    return min(levels, key=order.index) if levels else "insufficient"


def scope_problems(evidence: Sequence[Evidence], scope: str, promo: Mapping[str, Any]) -> list[str]:
    """Reasons the evidence does not meet the bar for ``scope`` ('segment' or 'universal')."""
    good = qualifying(evidence, promo)
    problems: list[str] = []
    if len(good) < len(evidence):
        problems.append(f"evidence below {promo.get('min_confidence', 'medium')} confidence")
    clients = distinct_clients(good)
    if scope == "universal":
        need = int(promo.get("min_clients_universal", 3))
        if len(clients) < need:
            problems.append(f"needs {need} clients, has {len(clients)}")
        verticals = distinct_verticals(good)
        need_v = int(promo.get("min_verticals_universal", 2))
        if verticals and len(verticals) < need_v:
            problems.append(f"needs {need_v} verticals, has {len(verticals)}")
    else:
        need = int(promo.get("min_clients_segment", 2))
        if len(clients) < need:
            problems.append(f"needs {need} clients, has {len(clients)}")
    return problems
