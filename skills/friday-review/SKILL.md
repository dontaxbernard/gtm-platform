---
name: friday-review
description: Weekly cross-company GTM review — promotes statistically credible, anonymized lessons and anti-patterns to the shared brain, measures lesson efficacy, deprecates lessons that stopped working, and writes the review log and ops metrics.
disable-model-invocation: true
allowed-tools: Read Grep Glob Write Edit Bash(python3 ${CLAUDE_PLUGIN_ROOT}/scripts/*)
---

# /gtm:friday-review

The operator starts it with `gtm review` in a terminal. That builds a temporary review workspace holding the registry, a branch of the shared brain, and read-only copies of only the companies whose registry entry has `"share_lessons": true`, then opens this session there. Opted-out companies aren't in the workspace at all. The automated learning loop has already applied efficacy figures, deprecations and review dates; this review adds what needs judgement. Deterministic code has already done the statistics: `report.json` holds every verdict and number. Your job is synthesis: mechanisms, boundaries, how-to-apply text, and the review log. Report format: [report-format.md](report-format.md). Log template: [review-log-template.md](review-log-template.md).

Write each command in full, starting with `python3 ${CLAUDE_PLUGIN_ROOT}/scripts/`. Shell variables don't carry over between commands, and in review mode the guard refuses a command that starts with one.

## 1. Confirm review mode and read the report

- SessionStart must say "review mode". If it doesn't (no `GTM_MODE=review`, or no `clients/` and `shared/`), stop: this skill never runs in a company workspace.
- Read `report.json`. If it is missing, run `python3 ${CLAUDE_PLUGIN_ROOT}/scripts/friday_prep.py --workspace . --out report.json`. If `report.noop` is true, write the no-op log (step 8) and stop.
- Copy every verdict and number from the report **exactly**. Never recompute, round differently, or "correct" a number. If something looks wrong, say so in the log under "Issues"; don't change it.

## 2. Apply the deterministic changes

```bash
python3 ${CLAUDE_PLUGIN_ROOT}/scripts/friday_prep.py --workspace . --apply report.json
```
This writes, from the report only (the printed summary lists what it wrote, and any playbook it couldn't anonymize under `playbooks_skipped`): new or updated lesson and anti-pattern files for every `promote_segment`, `promote_universal` and `candidate` group (status, scope, polarity, applies_to, pattern keys, evidence, effect range, confidence, validation level, dates), the efficacy block of every active lesson, and `contradicted_by` links. Every text field you must write is set to `TODO(review): …` and validation fails until you replace it.

## 3. Write the lessons and anti-patterns (promote and candidate groups)

For each group in `report.groups` with a `promote_*` or `candidate` verdict, open the file named in `group.entry_path` and replace each `TODO(review)`:
- **title**: short, specific, no company identity ("Question subjects for technical buyers with an active trigger").
- **mechanism**: synthesize from the evidence's `why_it_won.mechanism` (or `failure_mode` / `suspected_cause` for negative polarity). Generalize: name the buyer-side cause, use `{{placeholders}}` (`{{company}}`, `{{trigger_event}}`, `{{persona}}`), and include no client names, domains, products, numbers that identify a client, or verbatim client copy.
- **how_to_apply**: concrete steps an operator in the segment can follow, citing pattern keys.
- **boundary**: where it probably does not apply, merged from the evidence boundaries and the segment the evidence actually covers.
- `candidate` lessons: say plainly in `how_to_apply` that the lesson is unproven and should be tested, not adopted. For reason `contested`, name both sides in the body (the group's evidence and its `contradictions`) and say what test would settle it.

Never edit `evidence`, `effect_range_relative`, `confidence`, `validation_level`, `scope`, `efficacy` or ids: they come from the report. The guard blocks company identifiers (G7) and PII (G6) in shared files.

## 4. Efficacy and deprecation

For each lesson in `report.efficacy` with `proposal: deprecate` (status `hurting`), the apply step has set `status: deprecated`. Add a one-sentence `deprecation_reason` in the lesson body citing the efficacy numbers from the report. For each group with a `high`-confidence contradiction, the lesson it contradicts is deprecated with `contradicted_by` set; explain the contradiction in one sentence.

## 5. Lessons past `review_by`

For each entry in `report.due_for_review`: if `supported` is true, the apply step refreshed `last_validated` and `review_by`; note it in the log. If false, list the lesson as **stale** in the log with the reason code. Never delete a lesson.

## 6. Playbooks behind winning decisions

For each item in `report.playbooks`, the apply step wrote an anonymized draft to `shared/playbooks/<channel>/` with the compliance block filled from the company's playbook. Review it: subjects and body templates must use only `{{placeholders}}`; tracking must be off; the compliance block must be complete. Replace any `TODO(review)` and remove the draft if it can't be anonymized cleanly (say so in the log).

## 7. Taxonomy changes (rare)

Only if the evidence clearly needs a new pattern key, propose it as a separate commit touching only `taxonomy/patterns.json`, with the rationale in the commit message and the log. Renaming or removing a key is a MAJOR change that needs a migration; propose it, don't do it.

## 8. Validate and write the review log

```bash
python3 ${CLAUDE_PLUGIN_ROOT}/scripts/validate.py shared --registry registry/clients.json
python3 ${CLAUDE_PLUGIN_ROOT}/scripts/scan_leaks.py --root shared --registry registry/clients.json
python3 ${CLAUDE_PLUGIN_ROOT}/scripts/build_index.py --root shared
```
Fix every failure in the files you wrote. Then write `shared/review-log/YYYY-MM-DD.md` from the template: promoted entries (with evidence counts and effect ranges), deprecated, candidates, rejected groups with reason codes, the efficacy table, stale lessons, ops metrics, issues, and the proposed version bump with its reason (`report.version_bump`; you may raise it, never lower it). The log refers to clients only by `client_ref`.

## 9. Print the summary

Print the same summary as the log's top section. When the session ends, `gtm review` validates the branch and brings it back to the operator's shared brain; the operator reads the diff, then runs `gtm review --accept` and `gtm release` (which picks a minor release when new entries are published). Nothing is released before that: the automated learning loop refuses to run while accepted entries wait for a release.

## Rules

- Never contact the sending tool or the web (the guard denies both in review mode). Use committed data only.
- Never write under `clients/` (read-only, G3) or edit computed files (`index.json`, G4).
- Never push, tag or open PRs; the operator does that after validation.
