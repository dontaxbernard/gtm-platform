# Experiment reference

Supporting detail for `/gtm:experiment`. The authoritative implementation is `gtm/experiments/entries.py`, `gtm/experiments/stats.py` and `gtm/experiments/prereg.py`; the measurement standard is `shared/frameworks/measurement-standard.md`.

## Decision types

`ab_test`, `multivariate`, `strategy`, `targeting`, `offer`, `sequence`, `deliverability`, `copy`, `channel`.

## Metrics

| Metric | Numerator / denominator | Level |
|---|---|---|
| `positive_reply_rate` (email default) | positive replies / delivered | leading |
| `reply_rate` | replies / delivered | leading |
| `meetings_per_1k` | meetings / delivered × 1,000 | meetings |
| `opportunities_per_1k` | opportunities / delivered × 1,000 | pipeline |
| `closed_won_per_1k` | closed-won / delivered × 1,000 | revenue |
| `linkedin_positive_reply_rate` (LinkedIn default) | positive replies / accepted connection requests | leading |
| `phone_meeting_rate` (phone default) | meetings / connects | meetings |

Open rates are never a success metric.

## Guardrails (any breach makes the arm a loss)

A breach is a rate clearly over its limit: if the true rate were exactly the limit, a count this high would happen 5% of the time or less. Over the limit but not clearly is `guardrail_watch`: not a loss, and a win on it is capped at `low` confidence until its one re-check (`new_entry.py recheck`: rates worked out against twice the winning arm's delivered at conclusion, with bounces, complaints and unsubscribes read 7 days after it gets there). See the measurement standard.

| Rate | Definition | Default limit |
|---|---|---|
| Bounce | bounces / contacted | 3% |
| Spam complaint | complaints / delivered | 0.1% |
| Unsubscribe | unsubscribes / delivered | 1% |

Those are email's. A LinkedIn or phone test has one: people who asked not to be contacted again, out of accepted connection requests (LinkedIn) or connects (phone), limit 1%. Their sample is that same number: where the tiers, minimums, peeking rule and re-check say "delivered", read accepted requests or connects. They must use their own default metric; `plan` refuses one counted per delivered email.

## Inference and confidence

- Beta(1,1) prior; probability that a treatment beats control computed exactly (closed form); with two arms each arm's chance of being best is that same number. With three or more arms the chance of being best, and the 95% interval on relative lift, come from 40,000 fixed-seed draws.
- Multivariate: each treatment needs p_beat ≥ 1 − (1 − bar)/k for k treatments (Bonferroni); the report also gives each arm's probability of being best.
- Tiers (defaults): `high` p ≥ 0.95 and ≥ 1,000 delivered per arm; `medium` p ≥ 0.90 and ≥ 500; `low` p ≥ 0.80 and ≥ 300; otherwise `insufficient`. Also `insufficient` if any arm has fewer than 5 positive events.
- Outcome: `win` if p_beat ≥ the medium bar and guardrails pass; `loss` if p_beat ≤ 1 − the medium bar or a guardrail fails; otherwise `inconclusive`.
- Manual provenance without `verified_by` caps confidence at `low`, so it can't become a winner or count toward promotion.

## Peeking

`conclude` is refused until `min_days` have passed since `locked_at` and every arm has reached `min_delivered_per_arm`. A guardrail breach may conclude early, and only as a loss.

## Writing a good hypothesis

- Names the buyer, the change and the mechanism: "Question subjects lift positive replies for VP Engineering buyers with an active audit trigger, because they invite a yes/no self-diagnosis."
- Predicts a direction on the primary metric.
- Is falsifiable with the planned sample.

Avoid: multiple changes per arm (confounded), "see what happens", metrics that aren't on the list.

## `why_it_won` interview guide

Ask one question at a time and write the answers in the operator's words, generalized (no prospect names):

1. **Mechanism** (≥ 80 characters): "What did the buyer experience differently that made them reply?" Push past the tactic ("question subject") to the cause ("it let a time-poor technical buyer self-qualify against a problem they already knew they had").
2. **Pattern keys**: confirm the taxonomy keys the win rests on.
3. **Falsifier**: "What result would prove this mechanism wrong?" For example, "No lift when the trigger event is absent."
4. **Boundary**: "Where would you not expect this to work?" For example, "Non-technical buyers; accounts without a recent trigger."
5. Evidence refs are filled from the decision automatically.

The validator rejects a winner if the decision isn't a concluded medium-or-better win with guardrails ok, any field is missing, or a pattern key is banned.

## Anti-pattern guide

- **Failure mode**: what happened, observably ("positive replies fell 40% and unsubscribes doubled").
- **Suspected cause**: the buyer-side reason you believe.
- **Do instead**: the concrete alternative to test next.
