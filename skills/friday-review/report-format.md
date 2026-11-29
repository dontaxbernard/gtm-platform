# `report.json` format

Written by `scripts/friday_prep.py --workspace <review workspace> --out report.json`. Deterministic: the same workspace and the same `--now` produce byte-identical output. Clients appear only as `client_ref` (HMAC with `GTM_REF_SALT`). Only active registry entries with `"share_lessons": true` contribute evidence; `skipped_clients` counts the active ones that opted out, without naming them.

```json
{
  "schema_version": 1,
  "generated_for": "2026-11-27",
  "since": "2026-11-20",
  "shared_version": "1.3.0",
  "noop": false,
  "noop_reason": null,
  "contributing_clients": ["c-3f9a1b2e", "c-8d01c47a"],
  "skipped_clients": 1,
  "groups": [
    {
      "key": "email|angle.trigger_event+subject_line.question|positive",
      "channel": "email",
      "pattern_keys": ["angle.trigger_event", "subject_line.question"],
      "polarity": "positive",
      "verdict": "promote_segment",
      "reason": null,
      "client_count": 2,
      "vertical_count": 1,
      "verticals": ["fintech"],
      "applies_to": { "verticals": ["fintech"], "personas": ["VP Engineering"], "company_sizes": ["51-200"], "offer_types": [], "geos": ["US"] },
      "direction_agreement": 1.0,
      "confidence_distribution": { "high": 0, "medium": 2, "low": 0, "insufficient": 0 },
      "effect_range_relative": [0.41, 0.66],
      "effect_ratio": 1.61,
      "guardrail_failures": 0,
      "provenance_mix": { "api": 2, "manual": 0 },
      "contradictions": [],
      "existing_entry": null,
      "entry_path": "shared/lessons/les-20261127-trigger-event-question-subjects-a1b2.md",
      "evidence": [
        {
          "client_ref": "c-3f9a1b2e", "decision_id": "dec-20261104-question-subjects-k2p9",
          "outcome": "win", "relative_lift": 0.66, "ci95_relative": [0.05, 1.6], "delivered_per_arm": 1150,
          "confidence": "medium", "provenance": "api", "validation_level": "leading",
          "segment": { "verticals": ["fintech"], "personas": ["VP Engineering"], "company_sizes": ["51-200"], "geos": ["US"] },
          "why_it_won": { "mechanism": "...", "falsifier": "...", "boundary": "..." },
          "failure_mode": null, "suspected_cause": null, "do_instead": null
        }
      ]
    }
  ],
  "efficacy": [
    { "lesson_id": "les-...", "applications": 9, "wins_when_applied": 2, "baseline_win_rate": 0.45,
      "previous_status": "unmeasured", "status": "hurting", "p_better": 0.08, "proposal": "deprecate" }
  ],
  "due_for_review": [
    { "lesson_id": "les-...", "review_by": "2026-11-20", "supported": false, "reason": "no_new_evidence" }
  ],
  "playbooks": [
    { "decision_id": "dec-...", "client_ref": "c-...", "source_path": "clients/<id>/playbooks/email/pb-....yaml", "draft_path": "shared/playbooks/email/pb-....yaml" }
  ],
  "ops_metrics": {
    "experiments": { "planned": 4, "running": 6, "concluded": 3, "abandoned": 1 },
    "win_rate": 0.33, "median_delivered_per_arm": 1150, "manual_provenance_pct": 0.0,
    "prereg_violations": 0, "guard": { "deny": { "G4": 2 }, "ask": { "G10": 5 } },
    "crystallize_suggestions": 1
  },
  "version_bump": { "level": "MINOR", "reason": "new active lesson(s)" }
}
```

## Verdicts and reason codes

| Verdict | Meaning |
|---|---|
| `promote_universal` | ≥ `min_clients_universal` clients across ≥ `min_verticals_universal` verticals, same direction, each ≥ `min_confidence`, no contradiction at or above `min_confidence`, effect ratio ≤ `max_effect_ratio`. The log flags it for a second look before merge. |
| `promote_segment` | ≥ `min_clients_segment` clients, same direction, each ≥ `min_confidence`, no contradiction at or above `min_confidence` (includes universal-eligible groups downgraded for heterogeneity). |
| `candidate` | Promising but short of the bar (for example, one qualifying company plus weaker support), or `contested`: results at or above `min_confidence` point the other way. Written as `status: candidate`. |
| `reject` | Listed in the log only. |

Reason codes: `single_client`, `below_min_confidence`, `mixed_direction`, `high_contradiction`, `guardrail_failures`, `manual_unverified`, `heterogeneous_effect` (on a downgrade from universal to segment), `banned_pattern`, `contested` (a contradiction at or above `min_confidence` but below `high`; the group is held as a candidate), `self_conflicted` (every company in the group also has results pointing the other way).

## Other fields

- Each group also carries `new_evidence` (items not yet in its entry, or listed there at a lower confidence than they have now, as after a re-check or a second-person verification; a drop doesn't count), `existing_status`, `validation_level` (the weakest across the evidence the entry is built from) and `used_decisions` (the evidence the entry is built from: for `promote_*`, only items at `min_confidence` or above). Groups are keyed by channel, the set of pattern keys and polarity (wins are `positive`, losses `negative`); inconclusive results don't form groups. Evidence already in an entry counts, even from a company no longer read.
- Groups also carry `self_conflicted_clients` (companies whose own results point both ways on this idea: they count as support for neither side, but their results still count as contradictions) and `opposite_entry` (the live entry on the same pattern keys pointing the other way, whose evidence counts as contradictions even from companies no longer read).
- `held`: active lessons on either side of a `contested` group, each with `lesson_id`, `reason` and `contradicted_by`. Applying the report (also in loop mode) moves them back to `status: candidate` and records `contradicted_by`, so neither side is served as settled until you decide. The hold rule, in plain words:
  - One company with a medium-confidence (or stronger) result pointing the other way puts the lesson on hold. A held lesson is a candidate, so it isn't served as settled. Holding never deletes anything.
  - A hold lasts at least 14 days. It is checked at each weekly run, so it can run a few days longer.
  - A new result pointing the other way during the hold extends it once, to 14 days from that week. It can never run past 28 days from its start, so one company can't keep it going. If a second company points the other way too, the hold is "sustained": it stays until a person decides.
  - When a hold runs out with fewer than two companies against, it ends on its own. An active lesson goes back to active, but only if its remaining evidence still clears the promotion bar. The results behind the hold never hold it or block it again, even though no person looked at them. Only new results can.
  - You can end a hold yourself by setting the entry back to `status: active`. The engine then removes the hold block.
  - New lessons that are contested before they were ever active get the same hold. When the hold ends, the next review can promote them.
  - `seed` entries are never held; review them by hand.
  - The numbers are settings: "medium" is `promotion.min_confidence`, "two companies" is `promotion.min_clients_segment`, and "14 days" is `hold_days` (the cap is twice that). Changing a setting changes the rule. The default of 14 days is two weekly learning-loop runs, so a hold always gets at least two looks before it ends on its own.

  In the files:
  - The entry gets a `hold` block: `since`, `until`, `by` (the tests behind it), `sustained` (true while two companies are against it), `extended` (true once it has used its one extension) and `return_to` (`active` or `candidate`).
  - `contradicted_by` lists every test that has pointed the other way.
  - Each week `hold_reviews` lists what happens to each hold:
    - `extend`: a new result came in during the hold, so it runs to the new `until` (once only).
    - `sustain`: two companies are against it, so it is kept past `until`.
    - `unsustain`: it fell back to one company, so it runs out on its original `until`.
    - `release`: it ran out.
- `deprecations`: lessons to deprecate, each with `lesson_id`, `reason` and `contradicted_by` (high-confidence decisions pointing the other way). They come from efficacy (`hurting`) and from high-confidence contradictions.
- `efficacy` rows also carry `baseline_tests` and `reason`.
- `due_for_review` reasons: `new_evidence`, `efficacy_helping` (supported), `no_new_evidence`, `contradicted`.
- The automated learning loop applies only `efficacy`, `deprecations`, `held`, `hold_reviews` and supported `due_for_review` items (`friday_prep.py --apply report.json --mode loop`). New and updated lessons, candidates and playbook drafts wait for your review.
