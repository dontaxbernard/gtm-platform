"""Pre-registration: lock the design of an experiment and verify it by hash (spec §3.3, §3.8.1, §3.8.3)."""

from __future__ import annotations

import copy
from collections.abc import Mapping
from datetime import datetime, timedelta
from typing import Any

from gtm.core.config import DEFAULT_CONFIG, EXTREME_BREACHES
from gtm.core.util import fmt_ts, parse_ts, segments_overlap, sha256_obj
from gtm.experiments import stats

HASH_EXCLUDED = ("locked_at", "prereg_hash")
REQUIRED_FIELDS = ("hypothesis", "primary_metric", "arms", "min_delivered_per_arm", "min_days")
EXPERIMENT_TYPES = {"ab_test", "multivariate"}
LOCKED_STATUSES = {"running", "concluded", "abandoned"}


class PreregError(ValueError):
    pass


HASHED_DECISION_FIELDS = ("type", "channel")
# Fields only an experiment's design may carry; on any other type they mean the type was changed.
EXPERIMENT_ONLY_FIELDS = (
    "arms",
    "primary_metric",
    "secondary_metrics",
    "min_delivered_per_arm",
    "min_days",
    "audience",
    "holdout_pct",
    "randomization",
    "guardrail_min_delivered",
    "planned_per_arm",
    "small_sample_accepted",
)


HASH_V2_PREFIX = "v2:"


def prereg_hash(decision: Mapping[str, Any]) -> str:
    """Seal of the locked design: `v2:` + sha256 of the prereg block (minus `locked_at` and
    `prereg_hash`) together with the decision's `type` and `channel`, so neither can change after launch."""
    prereg = decision.get("prereg") or {}
    body = {
        "prereg": {k: v for k, v in prereg.items() if k not in HASH_EXCLUDED},
        **{k: decision.get(k) for k in HASHED_DECISION_FIELDS},
    }
    return HASH_V2_PREFIX + sha256_obj(body)


def legacy_prereg_hash(decision: Mapping[str, Any]) -> str:
    """The seal used before v2 (prereg block only). Still verified, so decisions locked earlier keep working;
    `new_entry.py reseal <id>` upgrades one to v2. Changing the type of a legacy decision is still caught,
    because a non-experiment may not carry experiment fields and removing them breaks this seal."""
    prereg = decision.get("prereg") or {}
    return sha256_obj({k: v for k, v in prereg.items() if k not in HASH_EXCLUDED})


def seal_matches(decision: Mapping[str, Any]) -> bool:
    stored = str((decision.get("prereg") or {}).get("prereg_hash") or "")
    if stored.startswith(HASH_V2_PREFIX):
        return stored == prereg_hash(decision)
    return stored == legacy_prereg_hash(decision)


def reseal(decision: Mapping[str, Any], now: datetime | None = None) -> dict[str, Any]:
    """Upgrade a decision sealed with the legacy hash to v2, only if the legacy seal is intact.

    A running or concluded non-experiment from before every such decision had to be locked has no seal;
    it is sealed as it stands, at `now`. An experiment without a seal is never sealed after the fact."""
    prereg = dict(decision.get("prereg") or {})
    stored = str(prereg.get("prereg_hash") or "")
    if not stored:
        if is_experiment(decision) or decision.get("status") not in {"running", "concluded"} or now is None:
            raise PreregError("the decision is not locked, so there is nothing to reseal")
        out = copy.deepcopy(dict(decision))
        prereg["locked_at"] = fmt_ts(now)
        out["prereg"] = prereg
        prereg["prereg_hash"] = prereg_hash(out)
        return out
    if stored.startswith(HASH_V2_PREFIX):
        raise PreregError("the decision already has a v2 seal")
    if stored != legacy_prereg_hash(decision):
        raise PreregError("the existing seal does not match: the design was edited after launch; abandon it instead")
    out = copy.deepcopy(dict(decision))
    out["prereg"] = prereg
    prereg["prereg_hash"] = prereg_hash(out)
    return out


def is_experiment(decision: Mapping[str, Any]) -> bool:
    return decision.get("type") in EXPERIMENT_TYPES


def check_metric_fits(decision: Mapping[str, Any]) -> list[str]:
    """The primary metric must count what the channel counts, or the test would be judged on another channel's sample
    and guardrails. Checked when a test is planned and locked, never later, so a test already running can finish."""
    metric = stats.METRICS.get(str((decision.get("prereg") or {}).get("primary_metric")))
    own = stats.CHANNEL_PRIMARY_METRIC.get(str(decision.get("channel")))
    if not is_experiment(decision) or metric is None or own is None:
        return []
    unit = stats.METRICS[own].denominator
    if metric.denominator == unit:
        return []
    return [
        f"prereg.primary_metric '{metric.name}' is counted out of {metric.denominator}, but a {decision['channel']}"
        f" test counts {unit}: use {own}"
    ]


def check_design(decision: Mapping[str, Any]) -> list[str]:
    """Static checks on a prereg block (before or after locking)."""
    errors: list[str] = []
    prereg = decision.get("prereg") or {}
    if not isinstance(prereg, Mapping):
        return ["prereg must be a mapping"]
    if not is_experiment(decision):
        carried = [f for f in EXPERIMENT_ONLY_FIELDS if prereg.get(f) not in (None, "", [])]
        if carried:
            errors.append(
                f"a {decision.get('type')!r} decision must not carry experiment fields "
                f"({', '.join('prereg.' + f for f in carried)}); was the type changed after planning?"
            )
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
    rnd = prereg.get("randomization") or {}
    if rnd.get("method") == "hash" and not rnd.get("seed"):
        errors.append("prereg.randomization.seed is required when the method is 'hash', so the split is on record")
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
    *,
    to_abandon: bool = False,
) -> dict[str, Any]:
    """Return a copy of `decision` with prereg locked and status `running`. `to_abandon` seals a plan that will never
    run, so one planned on another channel's measure (before that was refused) can still be closed."""
    if decision.get("status") != "planned":
        raise PreregError(f"only planned decisions can be locked (status is {decision.get('status')!r})")
    errors = check_design(decision) + ([] if to_abandon else check_metric_fits(decision))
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
    out["prereg"] = prereg
    prereg["prereg_hash"] = prereg_hash(out)
    out["status"] = "running"
    out["started"] = now.date().isoformat()
    return out


def result_bars(prereg: Mapping[str, Any], th: Mapping[str, Any]) -> tuple[int, int]:
    """(delivered per arm before the test may be called, delivered per arm for a normal, medium-confidence
    result). The first is the plan's own minimum, which `conclude_blockers` enforces; the second is at least
    the medium tier's bar. Lock and conclude both report these, so they never disagree."""
    need = int(prereg.get("min_delivered_per_arm", th["min_delivered_per_arm"]))
    return need, max(need, int(th["medium"]["min_delivered_per_arm"]))


def milestones(decision: Mapping[str, Any], config: Mapping[str, Any] | None = None) -> dict[str, Any] | None:
    """Earliest dates for a locked experiment, from its daily sends and arm count (display only).

    "alarms armed": every arm has the plan's `guardrail_min_delivered`, so a bounce, spam or unsubscribe
    breach may stop the test. "normal result": every arm has the medium-confidence bar (see `result_bars`)
    and `min_days` have passed; `waits_on` says which of the two sets the date. With more challengers the
    win-probability bar is stricter (Bonferroni), but the delivered bar is not. These are lower bounds:
    they count every send as delivered. Only a test counted in delivered emails gets dates; another gets
    {"none": reason}, as does a plan without daily sends. Returns None for a non-experiment or unlocked plan."""
    prereg: Mapping[str, Any] = decision.get("prereg") or {}
    daily = int(prereg.get("daily_sends") or 0)
    locked = prereg.get("locked_at")
    arms = prereg.get("arms") or []
    if not (is_experiment(decision) and locked and arms):
        return None
    unit = stats.metric_for(str(prereg.get("primary_metric"))).denominator
    if unit != "delivered":
        return {"none": f"no estimate: this test counts {unit}, which daily sends can't date"}
    if not daily:
        return {"none": "no estimate: the plan states no daily_sends"}
    th: dict[str, Any] = dict(DEFAULT_CONFIG["thresholds"])
    th.update((config or {}).get("thresholds", {}))
    start = parse_ts(locked)
    n = len(arms)

    def at(per_arm: int, days: int) -> dict[str, Any]:
        return {"delivered_per_arm": per_arm, "days": days, "date": (start + timedelta(days=days)).date().isoformat()}

    def send_days(per_arm: int) -> int:
        return -(-per_arm * n // daily)

    _, normal_need = result_bars(prereg, th)
    min_days = int(prereg["min_days"])
    normal = at(normal_need, max(send_days(normal_need), min_days))
    normal.update(
        send_days=send_days(normal_need),
        waits_on="min_days" if min_days >= send_days(normal_need) else "sends",
        min_positive_per_arm=int(th["min_positive_events_per_arm"]),
        required_p_beat=round(stats.adjusted_bar(float(th["medium"]["p_beat"]), n - 1), 4),
    )
    alarms = int(prereg.get("guardrail_min_delivered") or 0)
    return {
        "daily_sends": daily,
        "arms": n,
        "alarms_armed": at(alarms, send_days(alarms)),
        "normal_result": normal,
        "note": (
            "earliest dates, not forecasts: they count every send as delivered and assume sending every day, "
            "so bounces or days off push them later, and replies to the last sends may still be on the way. On the "
            "result date the test can be called; it needs min_positive_per_arm replies on every arm, and may still "
            "come back inconclusive"
        ),
    }


def _thresholds(config: Mapping[str, Any] | None) -> dict[str, Any]:
    th: dict[str, Any] = dict(DEFAULT_CONFIG["thresholds"])
    th.update((config or {}).get("thresholds", {}))
    return th


def size_problems(
    decision: Mapping[str, Any], baseline: float | None, source: str, config: Mapping[str, Any] | None = None
) -> list[str]:
    """Why the planned audience is too small to answer the test; `entries.lock` refuses while any remain unless
    the operator accepts them by name. Empty for a non-experiment. `baseline` is the expected rate of the
    primary metric per delivered email (None when there is no estimate) and `source` says where it came from."""
    prereg: Mapping[str, Any] = decision.get("prereg") or {}
    if not is_experiment(decision):
        return []
    planned = int(prereg.get("planned_per_arm") or 0)
    if not planned:
        return ["the plan states no planned_per_arm (how many contacts each arm will be sent to)"]
    problems = []
    metric = stats.metric_for(str(prereg.get("primary_metric")))
    # shortcut: on LinkedIn and phone only some contacts accept or pick up, and no rate is assumed, so a plan that
    # needs nearly all of them to still passes; assume a rate once real tests show what is normal.
    need = int(prereg.get("min_delivered_per_arm") or 0)
    if planned < need:
        problems.append(
            f"{planned} contacts per arm is under the plan's own minimum of {need} {metric.denominator} per arm, "
            "so the test could never be called"
        )
    events = int(_thresholds(config)["min_positive_events_per_arm"])
    if metric.denominator == "delivered" and baseline is not None and planned * baseline < events:
        problems.append(
            f"at a {baseline:.1%} rate ({source}), each arm can expect about {planned * baseline:.1f}"
            f" {metric.numerator}, under the {events} per arm any confidence needs, so the result would be"
            " 'insufficient'"
        )
    return problems


def detectable(
    decision: Mapping[str, Any], baseline: float | None, source: str, config: Mapping[str, Any] | None = None
) -> dict[str, Any] | None:
    """What the planned audience can find (display only; `size_problems` is what lock enforces). None for a
    non-experiment. The minimum detectable lift is the smallest real lift the test would call a win 8 times
    in 10 (80% power, normal approximation) at the highest confidence tier the planned size can reach."""
    prereg: Mapping[str, Any] = decision.get("prereg") or {}
    arms = prereg.get("arms") or []
    if not (is_experiment(decision) and arms):
        return None
    metric = stats.metric_for(str(prereg.get("primary_metric")))
    planned = int(prereg.get("planned_per_arm") or 0)
    if not planned:
        return {"none": "no estimate: the plan states no planned_per_arm; lock needs it"}
    if metric.denominator != "delivered":
        need = prereg.get("min_delivered_per_arm")
        what = f"no estimate: this test counts {metric.denominator}, not contacts"
        return {"none": f"{what}; plan enough contacts to reach {need} per arm"}
    if baseline is None:
        return {"none": f"no estimate: no concluded test and no assumed rate for {metric.name}"}
    th = _thresholds(config)
    callable_ = planned >= int(prereg.get("min_delivered_per_arm") or 0)
    tiers = [t for t in ("high", "medium", "low") if callable_ and planned >= int(th[t]["min_delivered_per_arm"])]
    out: dict[str, Any] = {
        "planned_per_arm": planned,
        "baseline_rate": round(baseline, 4),
        "baseline_from": source,
        f"expected_{metric.numerator}_per_arm": round(planned * baseline, 1),
        "best_confidence": tiers[0] if tiers else "insufficient",
    }
    bar = stats.adjusted_bar(float(th[tiers[0]]["p_beat"]), len(arms) - 1) if tiers else 1.0
    lift = stats.detectable_lift(planned, baseline, bar) if tiers else None
    if not tiers:
        out["min_detectable_lift"] = f"none: {planned} per arm is too few for the test to be called at all"
    elif lift is None:
        out["min_detectable_lift"] = f"none: no lift from a {baseline:.1%} rate can reach the bar"
    else:
        out["min_detectable_lift"] = f"+{round(lift * 100)}% ({baseline:.1%} to {baseline * (1 + lift):.1%})"
        out["meaning"] = (
            f"a real lift this big is called a win at {tiers[0]} confidence (chance to beat the control at least"
            f" {round(bar, 4)}) 8 times in 10; smaller real lifts usually end inconclusive. It counts every planned"
            " contact as delivered, so bounces make it larger"
        )
    if problems := size_problems(decision, baseline, source, config):
        out["lock_refuses"] = problems
    return out


def overlaps(a: Mapping[str, Any], b: Mapping[str, Any]) -> bool:
    """True if two experiments could reach the same contacts: their segments overlap and they do not
    name two different audiences (the operator vouches that differently named lists share no contacts).
    Any channel counts, since the same contact can get both."""
    pa, pb = a.get("prereg") or {}, b.get("prereg") or {}
    aa, ab = (str(p.get("audience") or "").strip().casefold() for p in (pa, pb))
    if aa and ab and aa != ab:
        return False
    return segments_overlap(pa.get("segment"), pb.get("segment"))


def verify(decision: Mapping[str, Any]) -> list[str]:
    """Pre-registration integrity. Any mismatch is a hard failure."""
    errors = check_design(decision)
    status = decision.get("status")
    prereg = decision.get("prereg") or {}
    stored = prereg.get("prereg_hash")
    # Every running or concluded decision was locked; an abandoned one was locked if it was an experiment.
    must_lock = status in {"running", "concluded"} or (status in LOCKED_STATUSES and is_experiment(decision))
    if status in LOCKED_STATUSES and (must_lock or stored):
        if not stored or not prereg.get("locked_at"):
            errors.append("prereg is not locked (missing locked_at/prereg_hash) but status left 'planned'")
        elif not seal_matches(decision):
            errors.append(
                "prereg_hash mismatch: the design, type or channel was edited after launch. "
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
    pulled_at: datetime | None = None,
) -> tuple[list[str], bool]:
    """Peeking rules. Returns (blockers, guardrail_breach).

    `blockers` lists why concluding now would be peeking: fewer than `min_days`
    since lock (judged both at `at` and at `pulled_at`, the earliest pull behind
    the numbers), or an arm below `min_delivered_per_arm`.

    `guardrail_breach` is True only when every treatment arm breaches a
    guardrail and has the pre-registered `guardrail_min_delivered` delivered, or the breach is
    extreme (`config.EXTREME_BREACHES`). Plans from before that field use 0.
    That is the one case that may conclude early, and only as a loss (see
    `early_conclusion_error`). A breach in the control alone never ends a test.
    """
    prereg: Mapping[str, Any] = decision.get("prereg") or {}
    th: dict[str, Any] = dict(DEFAULT_CONFIG["thresholds"])
    th.update((config or {}).get("thresholds", {}))
    treatments = [str(a.get("id")) for a in prereg.get("arms") or [] if a.get("role") == "treatment"]
    floor = int(prereg.get("guardrail_min_delivered", 0))
    metric = stats.metric_for(str(prereg.get("primary_metric", "positive_reply_rate")))
    rules = stats.guardrails_for(metric.name, recorded_engine(decision))
    small = [
        a
        for a in treatments
        if a in counts and stats.guardrail_over_limit(counts[a], th, rules)
        and not _breach_counts(counts[a], th, floor, metric, rules)
    ]
    breach = bool(treatments) and all(
        arm in counts and _breach_counts(counts[arm], th, floor, metric, rules) for arm in treatments
    )
    blockers: list[str] = []
    min_days = float(prereg.get("min_days", th["min_days"]))
    ran = days_running(decision, at)
    if ran < min_days:
        blockers.append(f"only {ran:.1f} of {min_days:g} pre-registered days have passed")
    elif pulled_at is not None and days_running(decision, pulled_at) < min_days:
        blockers.append(
            f"the numbers were pulled {days_running(decision, pulled_at):.1f} days after launch, before the "
            f"{min_days:g} pre-registered days had passed; pull them again"
        )
    need = int(prereg.get("min_delivered_per_arm", th["min_delivered_per_arm"]))
    for arm_id, c in counts.items():
        got = stats.exposure(c, metric)
        if got < need:
            blockers.append(f"arm {arm_id} has {got} {metric.denominator}, needs {need}")
    if blockers and small:
        blockers.extend(
            f"warning: arm {a} is over a guardrail limit on {stats.exposure(counts[a], metric)} {metric.denominator},"
            " but that is not yet a clear breach ("
            + (
                f"an early stop needs {floor} {metric.denominator}, the plan's guardrail_min_delivered"
                if stats.exposure(counts[a], metric) < floor
                else "too few events: chance at the limit gives this many more than 5% of the time"
            )
            + "). If the rate is real, pause or slow the campaign in the sending tool and abandon the test"
            for a in small
        )
    return blockers, breach


def recorded_engine(decision: Mapping[str, Any]) -> str:
    """The stats engine a decision's stored results were computed with (the current one if none is named)."""
    return str(((decision.get("results") or {}).get("method") or {}).get("engine") or stats.ENGINE)


def _breach_counts(
    arm: Mapping[str, Any],
    th: Mapping[str, Any],
    floor: int,
    metric: stats.Metric = stats.METRICS["positive_reply_rate"],
    rules: stats.Rules = stats.GUARDRAILS,
) -> bool:
    """A guardrail breach may stop a test once the arm has `floor` delivered (accepted requests on LinkedIn, connects on
    phone), or at once when extreme."""
    if not stats.guardrail_breaches(arm, th, rules):
        return False
    if stats.exposure(arm, metric) >= floor:
        return True
    rates = stats.guardrail_rates(arm, rules)
    limits = {name: float(th[key]) for name, _, _, key in rules}
    return any(
        name in limits
        and int(arm.get(counter) or 0) >= least
        and rates.get(name, 0.0) >= times * limits[name]
        for name, (counter, least, times) in EXTREME_BREACHES.items()
    )


def early_conclusion_error(blockers: list[str], breach: bool, outcome: str | None) -> str | None:
    """None if concluding is allowed; otherwise the reason it is not."""
    if not blockers:
        return None
    if not breach:
        return "peeking: " + "; ".join(blockers)
    if outcome != "loss":
        return "early conclusion on a guardrail breach is only allowed as a loss (outcome is " + repr(outcome) + ")"
    return None


# Complaints and unsubscribes arrive days after a send, so a re-check waits this long after its target is reached.
# shortcut: one fixed wait for every sending tool; make it a config key if a tool reports complaints later.
RECHECK_SETTLE_DAYS = 7
# The first pull past a re-check's target may be at most this far past it; later, the re-check is spent.
# shortcut: one fixed margin; widen it only if honest pulls keep landing just past it.
RECHECK_OVERSHOOT = 0.1


def recheck_target(results: Mapping[str, Any]) -> dict[str, Any] | None:
    """A win with a guardrail on watch gets one re-check, when the winning arm reaches twice its delivered
    (accepted requests on LinkedIn, connects on phone) at conclusion. Fixed here, before any new numbers are seen, so
    the re-check can't wait for a lucky dip."""
    arm = str((results.get("lift") or {}).get("arm"))
    row = (results.get("per_arm") or {}).get(arm) or {}
    if results.get("outcome") != "win" or not row.get("guardrail_watch"):
        return None
    # shortcut: twice the sample, then "under the limit", is the bar the owner chose on 2026-11-28 (a truly 2x-spammy
    # arm clears about 1 time in 4); revisit it with the recorded re-check results after about 20 of them.
    unit = stats.metric_for(str(results["lift"].get("metric") or "positive_reply_rate")).denominator
    return {"arm": arm, "at_delivered": 2 * int(row.get(unit) or 0)}
