"""Measurement standard (spec §4).

Bayesian Beta-Binomial inference with a Beta(1,1) prior. The chance each treatment beats the control
(`p_beat`, the number every win, loss and confidence tier is judged on) is computed exactly. The chance
each arm is best and the lift interval come from Monte Carlo with a fixed seed and 40,000 draws per arm,
so the same snapshot always yields the same numbers.

The sampler is implemented here on top of `random.Random.random()` (whose
output for a given seed is stable across Python versions) instead of
`random.betavariate`, so stored results stay reproducible across interpreters.
"""

from __future__ import annotations

import math
import random
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from statistics import NormalDist
from typing import Any

from gtm.core.config import DEFAULT_CONFIG

SEED = 20261121
DRAWS = 40_000
# Stored in every result; a fixed label, not the module path. /2: exact p_beat; /3: each channel's own guardrails.
ENGINE = "gtm.stats/3"
# Every engine a stored result may name. A result is re-checked with the engine it names, so one concluded
# before an upgrade still verifies; `new_entry.py rejudge` shows what the current engine would say.
ENGINES = ("gtm.stats/1", "gtm.stats/2", ENGINE)
SHARED_GUARDRAIL_ENGINES = ("gtm.stats/1", "gtm.stats/2")  # these judged every channel on email's guardrails
ROUND = 4

CONFIDENCE_ORDER = ("insufficient", "low", "medium", "high")
OUTCOMES = ("win", "loss", "inconclusive")


@dataclass(frozen=True)
class Metric:
    name: str
    numerator: str
    denominator: str
    scale: float
    validation_level: str


METRICS: dict[str, Metric] = {
    m.name: m
    for m in (
        Metric("positive_reply_rate", "positive_replies", "delivered", 1, "leading"),
        Metric("reply_rate", "replies", "delivered", 1, "leading"),
        Metric("meetings_per_1k", "meetings", "delivered", 1000, "meetings"),
        Metric("opportunities_per_1k", "opportunities", "delivered", 1000, "pipeline"),
        Metric("closed_won_per_1k", "closed_won", "delivered", 1000, "revenue"),
        Metric(
            "linkedin_positive_reply_rate",
            "positive_replies",
            "connection_requests_accepted",
            1,
            "leading",
        ),
        Metric("phone_meeting_rate", "meetings", "connects", 1, "meetings"),
    )
}

# Adding a channel = adding its primary metric here plus a connector.
CHANNEL_PRIMARY_METRIC: dict[str, str] = {
    "email": "positive_reply_rate",
    "linkedin": "linkedin_positive_reply_rate",
    "phone": "phone_meeting_rate",
}

# Guardrail: (rate name, numerator, denominator, threshold key)
Rules = tuple[tuple[str, str, str, str], ...]
GUARDRAILS: Rules = (
    ("bounce_rate", "bounces", "contacted", "max_bounce_rate"),
    ("spam_complaint_rate", "spam_complaints", "delivered", "max_spam_complaint_rate"),
    ("unsubscribe_rate", "unsubscribes", "delivered", "max_unsubscribe_rate"),
)
# LinkedIn and phone have no bounces or spam complaints. Their one guardrail is people who asked not to be contacted
# again, out of the people the test reached.
# shortcut: they share email's limit (max_unsubscribe_rate); give each channel its own once real counts show what is
# normal there.
CHANNEL_GUARDRAILS: dict[str, Rules] = {
    "email": GUARDRAILS,
    "linkedin": (("unsubscribe_rate", "unsubscribes", "connection_requests_accepted", "max_unsubscribe_rate"),),
    "phone": (("unsubscribe_rate", "unsubscribes", "connects", "max_unsubscribe_rate"),),
}


# A rate over a guardrail limit is a breach only if chance at the limit gives that many events at most this often.
GUARDRAIL_ALPHA = 0.05


class StatsError(ValueError):
    pass


# --------------------------------------------------------------------------- #
# Sampling
# --------------------------------------------------------------------------- #


class _Sampler:
    """Deterministic Beta sampler (Marsaglia-Tsang gamma, Box-Muller normal)."""

    def __init__(self, seed: int = SEED) -> None:
        self._rng = random.Random(seed)
        self._spare: float | None = None

    def _normal(self) -> float:
        if self._spare is not None:
            z, self._spare = self._spare, None
            return z
        u1 = 1.0 - self._rng.random()  # (0, 1]
        u2 = self._rng.random()
        r = math.sqrt(-2.0 * math.log(u1))
        self._spare = r * math.sin(2.0 * math.pi * u2)
        return r * math.cos(2.0 * math.pi * u2)

    def _gamma(self, shape: float) -> float:
        # Shapes here are always >= 1 because of the Beta(1,1) prior.
        d = shape - 1.0 / 3.0
        c = 1.0 / math.sqrt(9.0 * d)
        rnd = self._rng.random
        while True:
            x = self._normal()
            v = 1.0 + c * x
            if v <= 0.0:
                continue
            v = v * v * v
            u = 1.0 - rnd()
            if u < 1.0 - 0.0331 * x**4:
                return d * v
            if math.log(u) < 0.5 * x * x + d * (1.0 - v + math.log(v)):
                return d * v

    def beta(self, a: float, b: float, n: int) -> list[float]:
        out = []
        for _ in range(n):
            x = self._gamma(a)
            y = self._gamma(b)
            out.append(x / (x + y))
        return out


def posterior_draws(
    successes: Sequence[int], trials: Sequence[int], *, seed: int = SEED, draws: int = DRAWS
) -> list[list[float]]:
    """Posterior draws for each arm, in the order given, from one seeded stream."""
    sampler = _Sampler(seed)
    return [sampler.beta(1 + s, 1 + (t - s), draws) for s, t in zip(successes, trials, strict=True)]


def p_beat_exact(control_successes: int, control_trials: int, successes: int, trials: int) -> float:
    """P(treatment rate > control rate) under Beta(1,1) priors, exactly (Evan Miller's closed form).

    Monte Carlo with 40,000 draws is off by up to ~0.004, enough to call a 0.8993 a win at a 0.90 bar
    (audit 2026-12-17). The sum has `successes + 1` terms, each in log space so large counts don't overflow.
    """
    if successes > control_successes:  # sum over the arm with fewer successes: P(T > C) = 1 - P(C > T)
        return 1.0 - p_beat_exact(successes, trials, control_successes, control_trials)
    a_c, b_c = 1 + control_successes, 1 + control_trials - control_successes
    a_t, b_t = 1 + successes, 1 + trials - successes

    def lbeta(x: float, y: float) -> float:
        return math.lgamma(x) + math.lgamma(y) - math.lgamma(x + y)

    # shortcut: one term per success on the arm with fewer, about 1 s per million (1.9 s measured for 2 million)
    # per treatment each time results are computed. Cold-email arms have hundreds of successes, not millions;
    # switch to a normal approximation if a real snapshot ever passes 100,000 on both arms.
    base = -lbeta(a_c, b_c)
    total = math.fsum(
        math.exp(base + lbeta(a_c + i, b_c + b_t) - math.log(b_t + i) - lbeta(1 + i, b_t)) for i in range(a_t)
    )
    return min(1.0, max(0.0, total))


def _quantile(sorted_vals: Sequence[float], q: float) -> float:
    if not sorted_vals:
        raise StatsError("no values")
    pos = q * (len(sorted_vals) - 1)
    lo = math.floor(pos)
    hi = math.ceil(pos)
    frac = pos - lo
    return sorted_vals[lo] * (1 - frac) + sorted_vals[hi] * frac


def _r(x: float | None) -> float | None:
    return None if x is None else round(x, ROUND)


# --------------------------------------------------------------------------- #
# Helpers
# --------------------------------------------------------------------------- #


def metric_for(name: str) -> Metric:
    try:
        return METRICS[name]
    except KeyError as exc:
        raise StatsError(f"unknown metric '{name}'") from exc


def primary_metric_for_channel(channel: str) -> str:
    try:
        return CHANNEL_PRIMARY_METRIC[channel]
    except KeyError as exc:
        raise StatsError(f"no primary metric defined for channel '{channel}'") from exc


def channel_guardrails(channel: str) -> Rules:
    """A channel's guardrails. One this file doesn't know gets email's, so nothing is quietly left unguarded."""
    return CHANNEL_GUARDRAILS.get(channel, GUARDRAILS)


def guardrails_for(primary_metric: str, engine: str = ENGINE) -> Rules:
    """The guardrails a test is judged on, from its primary metric. Results from before gtm.stats/3 used email's."""
    if engine in SHARED_GUARDRAIL_ENGINES:
        return GUARDRAILS
    return next((CHANNEL_GUARDRAILS[c] for c, m in CHANNEL_PRIMARY_METRIC.items() if m == primary_metric), GUARDRAILS)


def _int(counts: Mapping[str, Any], key: str) -> int:
    value = counts.get(key, 0)
    if value is None:
        return 0
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise StatsError(f"'{key}' must be a non-negative integer, got {value!r}")
    return value


def exposure(counts: Mapping[str, Any], metric: Metric) -> int:
    """The denominator of the primary metric (e.g. delivered for email)."""
    return _int(counts, metric.denominator)


def not_measured(counts: Mapping[str, Any], rules: Rules = GUARDRAILS) -> list[str]:
    """Guardrails whose event count the arm doesn't carry: not measured, never read as 0 events (rule H2)."""
    return [name for name, num_key, _, _ in rules if num_key not in counts]


def _guardrail_counts(counts: Mapping[str, Any], rules: Rules) -> dict[str, tuple[int, int]]:
    """Rate name -> (events, out of), for the measured guardrails only. Every guardrail rate, watch and breach
    goes through here, so an unmeasured one can never pass as a measured 0."""
    out: dict[str, tuple[int, int]] = {}
    skip = not_measured(counts, rules)
    for name, num_key, den_key, _ in rules:
        if name in skip:
            continue
        den = _int(counts, den_key)
        if den_key == "contacted" and den == 0:
            den = _int(counts, "delivered") + _int(counts, "bounces")
        num = _int(counts, num_key)
        # On LinkedIn and phone someone can ask to stop without accepting or picking up: they were reached all the same.
        out[name] = (num, den if rules is GUARDRAILS else max(den, num))
    return out


def guardrail_rates(counts: Mapping[str, Any], rules: Rules = GUARDRAILS) -> dict[str, float]:
    return {name: num / den if den else 0.0 for name, (num, den) in _guardrail_counts(counts, rules).items()}


def guardrail_tail(events: int, trials: int, limit: float) -> float:
    """P(at least `events` of `trials` if the true rate were exactly `limit`), the exact binomial upper tail.

    Small means the rate is clearly over the limit; large means chance alone easily gives this many.
    """
    if events <= 0 or limit >= 1.0:
        return 1.0
    if limit <= 0.0 or events > trials:  # any event over a zero limit, or more events than sends (bad data)
        return 0.0
    log_p, log_q, base = math.log(limit), math.log1p(-limit), math.lgamma(trials + 1)
    total = 0.0
    for i in range(events, trials + 1):  # events > trials * limit here, so the terms only shrink
        term = math.exp(base - math.lgamma(i + 1) - math.lgamma(trials - i + 1) + i * log_p + (trials - i) * log_q)
        total += term
        if term <= total * 1e-12:
            break
    return min(1.0, total)


def _guardrail_checks(
    counts: Mapping[str, Any], thresholds: Mapping[str, Any] | None, rules: Rules
) -> list[tuple[str, float]]:
    """(rate name, chance tail) for every guardrail whose raw rate is over its limit."""
    th = dict(DEFAULT_CONFIG["thresholds"])
    th.update(thresholds or {})
    limits = {name: float(th[key]) for name, _, _, key in rules}
    return [
        (name, guardrail_tail(num, den, limits[name]))
        for name, (num, den) in _guardrail_counts(counts, rules).items()
        if den and num / den > limits[name]
    ]


def guardrail_over_limit(
    counts: Mapping[str, Any], thresholds: Mapping[str, Any] | None = None, rules: Rules = GUARDRAILS
) -> list[str]:
    """Guardrails whose raw rate is over the limit, clear or not."""
    return [name for name, _ in _guardrail_checks(counts, thresholds, rules)]


def guardrail_breaches(
    counts: Mapping[str, Any], thresholds: Mapping[str, Any] | None = None, rules: Rules = GUARDRAILS
) -> list[str]:
    """Guardrails clearly over their limit: over it, and chance at the limit gives this many events at most
    GUARDRAIL_ALPHA of the time. One complaint in a few hundred sends is over 0.1% but is not a breach."""
    return [name for name, tail in _guardrail_checks(counts, thresholds, rules) if tail <= GUARDRAIL_ALPHA]


def guardrail_watch(
    counts: Mapping[str, Any], thresholds: Mapping[str, Any] | None = None, rules: Rules = GUARDRAILS
) -> list[str]:
    """Guardrails over their limit but not clearly (too few events to tell from chance): reported, not a loss."""
    return [name for name, tail in _guardrail_checks(counts, thresholds, rules) if tail > GUARDRAIL_ALPHA]


def cap_confidence(confidence: str, cap: str) -> str:
    if CONFIDENCE_ORDER.index(confidence) > CONFIDENCE_ORDER.index(cap):
        return cap
    return confidence


def confidence_at_least(confidence: str, minimum: str) -> bool:
    return CONFIDENCE_ORDER.index(confidence) >= CONFIDENCE_ORDER.index(minimum)


def adjusted_bar(bar: float, k: int) -> float:
    """Bonferroni-adjusted p_beat bar for k treatments: 1 - (1 - bar)/k."""
    return 1.0 - (1.0 - bar) / max(k, 1)


# Rates assumed when a company has no concluded test to learn its own from (shown as "assumed").
# shortcut: two typical cold-email rates, not a benchmark; the company's own past controls replace them.
ASSUMED_BASELINES = {"positive_reply_rate": 0.02, "reply_rate": 0.05}


def detectable_lift(per_arm: int, baseline: float, bar: float, power: float = 0.8) -> float | None:
    """Smallest relative lift that a test with `per_arm` in each arm calls a win (p_beat >= `bar`) with chance
    `power`, by the normal approximation. None when no lift could reach it (the rate would pass 100%)."""
    if per_arm <= 0 or not 0.0 < baseline < 1.0:
        return None
    z = NormalDist().inv_cdf(bar) + NormalDist().inv_cdf(power)
    q = baseline
    for _ in range(60):  # fixed point of q = p + z * se(p, q); it rises monotonically and settles fast
        q = baseline + z * math.sqrt((baseline * (1 - baseline) + q * (1 - q)) / per_arm)
        if q >= 1.0:
            return None
    return q / baseline - 1.0


# --------------------------------------------------------------------------- #
# Analysis
# --------------------------------------------------------------------------- #


def analyze(
    counts: Mapping[str, Mapping[str, Any]],
    arms: Sequence[Mapping[str, Any]],
    primary_metric: str,
    config: Mapping[str, Any] | None = None,
    *,
    provenance: str = "api",
    verified_by: str | None = None,
    guardrail_counts: Mapping[str, Mapping[str, Any]] | None = None,
    engine: str = ENGINE,
) -> dict[str, Any]:
    """Compute the full `results` block for a decision.

    `counts` maps arm id -> snapshot arm counts. `arms` is the pre-registered
    list of `{id, role}` with exactly one control. `guardrail_counts` replaces an
    arm's counts for its guardrails only (a re-check fixes their sample). `engine` is one of `ENGINES`:
    gtm.stats/1 took `p_beat` from the Monte Carlo draws; gtm.stats/2 computes it exactly and, with two
    arms, gives each arm's chance of being best from that same number; gtm.stats/3 judges a LinkedIn or
    phone test on that channel's guardrails, not email's.
    """
    if engine not in ENGINES:
        raise StatsError(f"unknown stats engine {engine!r} (known: {', '.join(ENGINES)})")
    cfg = dict(DEFAULT_CONFIG)
    if config:
        cfg.update(config)
    th: dict[str, Any] = dict(DEFAULT_CONFIG["thresholds"])
    th.update(cfg.get("thresholds", {}))
    promo: dict[str, Any] = dict(DEFAULT_CONFIG["promotion"])
    promo.update(cfg.get("promotion", {}))
    metric = metric_for(primary_metric)
    rules = guardrails_for(primary_metric, engine)

    arm_ids = [str(a["id"]) for a in arms]
    if len(arm_ids) < 2:
        raise StatsError("at least two arms are required")
    if len(set(arm_ids)) != len(arm_ids):
        raise StatsError("arm ids must be unique")
    controls = [str(a["id"]) for a in arms if a.get("role") == "control"]
    if len(controls) != 1:
        raise StatsError("exactly one arm must have role 'control'")
    control = controls[0]
    treatments = [a for a in arm_ids if a != control]
    missing = [a for a in arm_ids if a not in counts]
    if missing:
        raise StatsError(f"no counts for arm(s): {', '.join(missing)}")

    succ: list[int] = []
    trials: list[int] = []
    for arm in arm_ids:
        s = _int(counts[arm], metric.numerator)
        t = exposure(counts[arm], metric)
        if s > t:
            raise StatsError(f"arm {arm}: {metric.numerator} ({s}) exceeds {metric.denominator} ({t})")
        succ.append(s)
        trials.append(t)

    draws = posterior_draws(succ, trials)
    by_arm = dict(zip(arm_ids, draws, strict=True))
    idx = {a: i for i, a in enumerate(arm_ids)}

    # P(each arm is best)
    best_counts = dict.fromkeys(arm_ids, 0)
    for j in range(DRAWS):
        best = max(arm_ids, key=lambda a: by_arm[a][j])
        best_counts[best] += 1

    k = len(treatments)
    bars = {tier: adjusted_bar(float(th[tier]["p_beat"]), k) for tier in ("low", "medium", "high")}

    def rate(arm: str) -> float:
        t = trials[idx[arm]]
        return succ[idx[arm]] / t if t else 0.0

    per_arm: dict[str, Any] = {}
    for arm in arm_ids:
        c = (guardrail_counts or {}).get(arm, counts[arm])
        breaches = guardrail_breaches(c, th, rules)
        entry: dict[str, Any] = {
            "role": "control" if arm == control else "treatment",
            metric.denominator: trials[idx[arm]],
            metric.numerator: succ[idx[arm]],
            primary_metric: _r(rate(arm) * metric.scale),
        }
        # A count the arm doesn't carry was not measured: its rate is None, never a measured 0 (rule H2).
        unmeasured = not_measured(c, rules)
        rates = guardrail_rates(c, rules)
        entry.update({name: _r(rates[name]) if name in rates else None for name, _, _, _ in rules})
        if unmeasured:
            entry["guardrails_not_measured"] = unmeasured
        entry["guardrails_ok"] = not breaches
        entry["guardrail_breaches"] = breaches
        watch = guardrail_watch(c, th, rules)
        if watch:
            entry["guardrail_watch"] = watch
        entry["p_best"] = _r(best_counts[arm] / DRAWS)
        per_arm[arm] = entry

    ctrl = by_arm[control]
    t_results: dict[str, Any] = {}
    for arm in treatments:
        tr = by_arm[arm]
        if engine == "gtm.stats/1":
            p_beat = sum(1 for x, y in zip(tr, ctrl, strict=True) if x > y) / DRAWS
        else:
            p_beat = p_beat_exact(succ[idx[control]], trials[idx[control]], succ[idx[arm]], trials[idx[arm]])
            if len(arm_ids) == 2:  # with two arms "best" is "beats the other": one number, not two estimates
                per_arm[arm]["p_best"], per_arm[control]["p_best"] = _r(p_beat), _r(1.0 - p_beat)
        rel = sorted(x / y - 1.0 for x, y in zip(tr, ctrl, strict=True) if y > 0)
        rc, rt = rate(control), rate(arm)
        t_results[arm] = {
            "p_beat": _r(p_beat),
            "relative": _r(rt / rc - 1.0) if rc > 0 else None,
            "absolute": _r((rt - rc) * metric.scale),
            "ci95_relative": [_r(_quantile(rel, 0.025)), _r(_quantile(rel, 0.975))],
            "guardrails_ok": per_arm[arm]["guardrails_ok"],
        }

    # Judge the strongest treatment that passes guardrails.
    passing = [a for a in treatments if per_arm[a]["guardrails_ok"]]
    pool = passing or treatments
    chosen = max(pool, key=lambda a: (t_results[a]["p_beat"], -treatments.index(a)))
    p = float(t_results[chosen]["p_beat"])
    guardrails_ok = bool(passing)

    # Confidence tier, from the two arms being compared: the control and the judged treatment. Another
    # treatment's sample says nothing about this comparison, so it must not lower (or raise) its confidence.
    compared = (idx[control], idx[chosen])
    min_exposure = min(trials[i] for i in compared)
    min_events = min(succ[i] for i in compared)
    certainty = max(p, 1.0 - p)
    confidence = "insufficient"
    if min_events >= int(th["min_positive_events_per_arm"]):
        for tier in ("high", "medium", "low"):
            if certainty >= bars[tier] and min_exposure >= int(th[tier]["min_delivered_per_arm"]):
                confidence = tier
                break
    if provenance == "manual" and not verified_by:
        confidence = cap_confidence(confidence, str(promo["manual_provenance_cap"]))

    medium_bar = bars["medium"]
    if not guardrails_ok:
        outcome = "loss"
    elif p >= medium_bar:
        outcome = "win"
    elif p <= 1.0 - medium_bar:
        outcome = "loss"
    else:
        outcome = "inconclusive"
    # A win whose safety is unproven (a guardrail on watch, or one not measured at all) is reported, but stays below
    # the promotion floor: not measured is less known than on watch.
    watched = outcome == "win" and bool(per_arm[chosen].get("guardrail_watch"))
    blind = outcome == "win" and bool(per_arm[chosen].get("guardrails_not_measured"))
    if watched or blind:
        confidence = cap_confidence(confidence, "low")

    chosen_res = t_results[chosen]
    warnings: list[str] = []
    if succ[idx[control]] == 0:
        warnings.append(
            f"the control has no {metric.numerator}, so relative lift is undefined and the interval is very wide"
        )
    for arm in arm_ids:
        for name in per_arm[arm].get("guardrail_watch", []):
            warnings.append(
                f"arm {arm}: {name} is over its limit, but on too few events to tell from chance, so it does not"
                " count as a breach yet; watch it in the sending tool"
            )
    unmeasured_any = [name for name, _, _, _ in rules if any(name in a.get("guardrails_not_measured", ())
                                                                  for a in per_arm.values())]
    if unmeasured_any:
        warnings.append(
            f"not measured: {', '.join(n.replace('_', ' ') for n in unmeasured_any)}. The pull has no count for"
            f" {'it' if len(unmeasured_any) == 1 else 'them'}, so guardrails_ok covers only the measured guardrails;"
            " watch that rate in the sending tool"
        )
    if watched:
        warnings.append(f"arm {chosen} won, but a guardrail is on watch, so confidence is capped at low and the"
                        " result can't be promoted to a lesson")
    if blind:
        warnings.append(f"arm {chosen} won, but a guardrail was not measured, so confidence is capped at low and the"
                        " result can't be promoted to a lesson")
    extra: dict[str, Any] = {"warnings": warnings} if warnings else {}
    return {
        "per_arm": per_arm,
        "treatments": t_results,
        "lift": {
            "metric": primary_metric,
            "arm": chosen,
            "relative": chosen_res["relative"],
            "absolute": chosen_res["absolute"],
            "ci95_relative": chosen_res["ci95_relative"],
        },
        "p_beat_control": chosen_res["p_beat"],
        "required_p_beat": _r(medium_bar),
        "guardrails_ok": guardrails_ok,
        **({"guardrails_not_measured": unmeasured_any} if unmeasured_any else {}),
        "confidence": confidence,
        "outcome": outcome,
        "validation_level": metric.validation_level,
        "method": {"engine": engine, "prior": "beta(1,1)", "draws": DRAWS, "seed": SEED},
        **extra,
    }


def any_guardrail_breach(counts: Mapping[str, Mapping[str, Any]], thresholds: Mapping[str, Any] | None = None) -> bool:
    return any(guardrail_breaches(c, thresholds) for c in counts.values())
