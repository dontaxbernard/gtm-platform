"""Pre-registration: lock the design of an experiment and verify it by hash (spec §3.3, §3.8.1, §3.8.3)."""

from __future__ import annotations

import copy
from collections.abc import Mapping
from datetime import datetime
from typing import Any

from gtm import stats
from gtm.config import DEFAULT_CONFIG
from gtm.util import fmt_ts, parse_ts, sha256_obj

HASH_EXCLUDED = ("locked_at", "prereg_hash")
REQUIRED_FIELDS = ("hypothesis", "primary_metric", "arms", "min_delivered_per_arm", "min_days")
EXPERIMENT_TYPES = {"ab_test", "multivariate"}
LOCKED_STATUSES = {"running", "concluded", "abandoned"}


class PreregError(ValueError):
    pass


def prereg_hash(prereg: Mapping[str, Any]) -> str:
    """sha256 of the canonical prereg block minus `locked_at` and `prereg_hash`."""
    body = {k: v for k, v in prereg.items() if k not in HASH_EXCLUDED}
    return sha256_obj(body)


def is_experiment(decision: Mapping[str, Any]) -> bool:
    return decision.get("type") in EXPERIMENT_TYPES


def check_design(decision: Mapping[str, Any]) -> list[str]:
    """Static checks on a prereg block (before or after locking)."""
    errors: list[str] = []
    prereg = decision.get("prereg") or {}
    if not isinstance(prereg, Mapping):
        return ["prereg must be a mapping"]
    if not is_experiment(decision):
        return errors
    for field in REQUIRED_FIELDS:
        if prereg.get(field) in (None, "", []):
            errors.append(f"prereg.{field} is required")
    if not prereg.get("pattern_keys"):
        errors.append("prereg.pattern_keys needs at least one taxonomy key so the result can be learned from")
    metric = prereg.get("primary_metric")
    if metric and metric not in stats.METRICS:
        errors.append(f"prereg.primary_metric '{metric}' is not in the measurement standard")
    for sec in prereg.get("secondary_metrics") or []:
        if sec not in stats.METRICS:
            errors.append(f"prereg.secondary_metrics '{sec}' is not in the measurement standard")
    arms = prereg.get("arms") or []
    if arms:
        ids = [a.get("id") for a in arms if isinstance(a, Mapping)]
        if len(ids) != len(arms) or len(set(ids)) != len(ids):
            errors.append("prereg.arms must have unique ids")
        roles = [a.get("role") for a in arms if isinstance(a, Mapping)]
        if roles.count("control") != 1:
            errors.append("prereg.arms must have exactly one control")
        n_treat = sum(1 for r in roles if r == "treatment")
        if decision.get("type") == "ab_test" and len(arms) != 2:
            errors.append("ab_test must have exactly two arms (use multivariate for more)")
        if decision.get("type") == "multivariate" and n_treat < 2:
            errors.append("multivariate must have at least two treatment arms")
    return errors


def lock(
    decision: Mapping[str, Any],
    now: datetime,
    config: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Return a copy of `decision` with prereg locked and status `running`."""
    if decision.get("status") != "planned":
        raise PreregError(f"only planned decisions can be locked (status is {decision.get('status')!r})")
    errors = check_design(decision)
    if errors:
        raise PreregError("; ".join(errors))
    out = copy.deepcopy(dict(decision))
    prereg = dict(out.get("prereg") or {})
    th = dict(DEFAULT_CONFIG["thresholds"])
    th.update((config or {}).get("thresholds", {}))
    if is_experiment(out):
        # Never allow a design below the platform floor.
        if int(prereg["min_delivered_per_arm"]) < int(th["min_delivered_per_arm"]):
            raise PreregError(
                f"min_delivered_per_arm {prereg['min_delivered_per_arm']} is below the floor "
                f"{th['min_delivered_per_arm']}"
            )
        if int(prereg["min_days"]) < int(th["min_days"]):
            raise PreregError(f"min_days {prereg['min_days']} is below the floor {th['min_days']}")
    prereg.pop("locked_at", None)
    prereg.pop("prereg_hash", None)
    prereg["locked_at"] = fmt_ts(now)
    prereg["prereg_hash"] = prereg_hash(prereg)
    out["prereg"] = prereg
    out["status"] = "running"
    out["started"] = now.date().isoformat()
    return out


def verify(decision: Mapping[str, Any]) -> list[str]:
    """Pre-registration integrity. Any mismatch is a hard failure."""
    errors = check_design(decision)
    status = decision.get("status")
    prereg = decision.get("prereg") or {}
    if status in LOCKED_STATUSES and is_experiment(decision):
        stored = prereg.get("prereg_hash")
        if not stored or not prereg.get("locked_at"):
            errors.append("prereg is not locked (missing locked_at/prereg_hash) but status left 'planned'")
        elif stored != prereg_hash(prereg):
            errors.append(
                "prereg_hash mismatch: the design was edited after launch. "
                "Abandon this decision and open a new one to change the design."
            )
    if status == "planned" and prereg.get("prereg_hash"):
        errors.append("planned decision must not carry a prereg_hash")
    return errors


def days_running(decision: Mapping[str, Any], at: datetime) -> float:
    locked = (decision.get("prereg") or {}).get("locked_at")
    if not locked:
        return 0.0
    return (at - parse_ts(locked)).total_seconds() / 86400.0


def conclude_blockers(
    decision: Mapping[str, Any],
    counts: Mapping[str, Mapping[str, Any]],
    at: datetime,
    config: Mapping[str, Any] | None = None,
) -> tuple[list[str], bool]:
    """Peeking rules. Returns (blockers, guardrail_breach).

    `blockers` lists why concluding now would be peeking: fewer than `min_days`
    since lock, or an arm below `min_delivered_per_arm`. The only exception is a
    guardrail breach, which may conclude early, and then only as a loss (see
    `early_conclusion_error`).
    """
    prereg: Mapping[str, Any] = decision.get("prereg") or {}
    th: dict[str, Any] = dict(DEFAULT_CONFIG["thresholds"])
    th.update((config or {}).get("thresholds", {}))
    breach = stats.any_guardrail_breach(counts, th)
    blockers: list[str] = []
    min_days = float(prereg.get("min_days", th["min_days"]))
    ran = days_running(decision, at)
    if ran < min_days:
        blockers.append(f"only {ran:.1f} of {min_days:g} pre-registered days have passed")
    metric = stats.metric_for(str(prereg.get("primary_metric", "positive_reply_rate")))
    need = int(prereg.get("min_delivered_per_arm", th["min_delivered_per_arm"]))
    for arm_id, c in counts.items():
        got = stats.exposure(c, metric)
        if got < need:
            blockers.append(f"arm {arm_id} has {got} {metric.denominator}, needs {need}")
    return blockers, breach


def early_conclusion_error(blockers: list[str], breach: bool, outcome: str | None) -> str | None:
    """None if concluding is allowed; otherwise the reason it is not."""
    if not blockers:
        return None
    if not breach:
        return "peeking: " + "; ".join(blockers)
    if outcome != "loss":
        return "early conclusion on a guardrail breach is only allowed as a loss (outcome is " + repr(outcome) + ")"
    return None
