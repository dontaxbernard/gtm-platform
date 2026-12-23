---
schema_version: 1
id: fw-measurement-standard
title: Measurement standard
status: seed
---

# Measurement standard

Implemented in `gtm/experiments/stats.py`. Thresholds live in `config/gtm.json`; this page explains them.

## Metric hierarchy
Positive reply rate (leading) → meetings per 1,000 delivered → qualified pipeline per 1,000 delivered → closed-won per 1,000 delivered (North Star). Every lesson states the deepest level its evidence reaches (`validation_level`). **Open rates are never a success metric**: privacy proxies make them noise, and tracking pixels hurt deliverability.

## Primary metric by channel
- Email: positive replies / delivered.
- LinkedIn: positive replies / connection requests accepted.
- Phone: meetings / connects.

A positive reply expresses interest, asks a qualifying question or refers you to the right person. Out-of-office, unsubscribe and "not interested" replies are not positive.

## Guardrails
Any breach makes the arm a loss, whatever its reply rate. A breach is a rate clearly over its limit (defined below): bounce rate above `max_bounce_rate` (3%), spam complaint rate above `max_spam_complaint_rate` (0.1%), unsubscribe rate above `max_unsubscribe_rate` (1%). LinkedIn and phone have no bounces or spam complaints: their one guardrail is people who asked not to be contacted again, out of accepted connection requests (LinkedIn) or connects (phone), at the same 1%. Where this page says delivered, those channels use the same number.

A rate over its limit is a breach only when it is clearly over: if the true rate were exactly at the limit, chance would give that many events (or more) at most 5% of the time (exact binomial tail). One spam complaint in 690 delivered is 0.14%, but chance at 0.1% gives that about half the time, so it is not a breach; two in 690 (tail 15%) are not either, three in 690 (3%) are. A rate over its limit that is not yet clear is listed under the arm's `guardrail_watch` with a warning. It does not make the arm a loss, but a win on that arm is capped at `low` confidence, so it never reaches the shared brain: its safety is unproven. It gets one re-check, set at conclusion: when the winning arm has twice the delivered it had then, the test is judged again from the first pull past that number (no more than 10% past it). The arm's guardrail rates are worked out against exactly that number, with bounces, complaints and unsubscribes read from the first pull at least 7 days later, since they arrive late, so extra sends can only raise them. Those results stand, whatever they say, except that confidence can't rise above what the numbers at conclusion supported.

## Inference
- Beta(1,1) prior on each arm's rate. Probability that a treatment beats control computed exactly (closed form). The 95% interval on relative lift, and with three or more arms each arm's chance of being best, come from Monte Carlo (fixed seed, 40,000 draws).
- More than one treatment: the bar is Bonferroni-adjusted, p_beat ≥ 1 − (1 − bar)/k for k treatments. The probability that each arm is best is reported too.
- Confidence tiers: `high` (p_beat ≥ 0.95, ≥ 1,000 delivered per arm), `medium` (0.90, 500), `low` (0.80, 300), otherwise `insufficient`. Fewer than `min_positive_events_per_arm` (5) positive events in any arm is always `insufficient`.
- Outcome: `win` if p_beat ≥ the medium bar and guardrails pass; `loss` if p_beat ≤ 1 − the medium bar or a guardrail fails; otherwise `inconclusive`.

## Pre-registration and peeking
Hypothesis, primary metric, arms and minimum sample are fixed when a test launches (`prereg_hash`). A test can't be concluded before `min_days` (7) and before every arm reaches `min_delivered_per_arm` (300), except as a loss on a guardrail breach. Changing the design means abandoning the test and opening a new one.

## Provenance
Every number comes from a stored, hashed metric snapshot. Manually entered metrics cap confidence at `low`.

## Promotion to the shared brain
A lesson becomes active when the same direction appears in at least `min_clients_segment` (2) companies at `medium` confidence or better, with no `high`-confidence contradiction in an overlapping segment. Universal scope needs `min_clients_universal` (3) companies across `min_verticals_universal` (2) verticals, and an effect range no wider than `max_effect_ratio` (5×). Low volume means fewer promotions; don't lower the bars.

## Efficacy
Lessons are checked against results: once a lesson has been applied in `efficacy_min_applications` (8) concluded tests, its win rate is compared with comparable tests that didn't apply it and marked `helping`, `neutral` or `hurting`. Hurting lessons are deprecated.
