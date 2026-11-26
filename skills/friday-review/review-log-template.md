# Review log template

Save as `shared/review-log/YYYY-MM-DD.md`. Clients appear only as `client_ref`. Numbers are copied from `report.json`.

```markdown
---
schema_version: 1
date: YYYY-MM-DD
shared_version_before: X.Y.Z
proposed_bump: MINOR          # MAJOR | MINOR | PATCH | none
noop: false
---
# Weekly review YYYY-MM-DD

## Summary
- Promoted: N (universal: N, segment: N). Candidates: N. Deprecated: N. Rejected groups: N. Stale lessons: N.
- Proposed version bump: MINOR, because <reason>.

## Promoted
| Entry | Scope | Polarity | Companies | Verticals | Effect range (relative) | Confidence | Level |
|---|---|---|---|---|---|---|---|
| les-… | segment | positive | 2 | 1 | 0.41 to 0.66 | medium | leading |

## Deprecated
| Entry | Why | Evidence |
|---|---|---|
| les-… | efficacy hurting | 2 wins in 9 applications vs 45% baseline (p_better 0.08) |

## Candidates (unproven)
| Entry | Why not promoted |
|---|---|

## Rejected groups
| Channel | Pattern keys | Reason code | Companies |
|---|---|---|---|

## Efficacy
| Lesson | Applications | Wins when applied | Baseline win rate | Status (was → now) |
|---|---|---|---|---|

## Due for review
| Lesson | review_by | Result |
|---|---|---|

## Playbooks
- pb-… from dec-… (client_ref c-…): promoted / skipped (reason)

## Ops metrics
- Experiments planned / running / concluded / abandoned: …
- Win rate: …; median delivered per arm: …; manual provenance: …%
- Pre-registration violations caught: …
- Guard denies by rule: …; asks by rule: …
- Workflow-crystallization suggestions: …

## Issues
- Anything in the report that looked wrong, unchanged.
```

No-op weeks use only the front matter (`noop: true`, `proposed_bump: none`) and one line: "No new concluded evidence and no lessons due for review."
