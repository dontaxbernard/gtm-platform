<!-- claude-projects-attribution: {"github_login":"dontabernard-crypto"} -->
_Requested by **Donta** · [project thread](https://claude.ai/code/project/chan_01N6BoFLnJEezNCxrM5PTKwF?thread=cmsg_01N6BoFLnJEezNCxrM5PTKwFSwGt4zj7bBtVGssoT7EpLb)_

## Root cause

PR 1 of 4 from the 17 Dec engine audit. Four gaps in how the engine judges tests and checks names. (1) The chance a treatment beats the control (`p_beat`) came from 40,000 random draws whose noise (up to 0.004) is as large as the gap to the bar: control 52 of 1,000 against treatment 34 of 500 was called a win at 0.9024, while the exact value is 0.8993. (2) Nothing stopped a plan too small to answer its test from being launched: the planned 230-contact pilot (115 per arm, about 2.3 positive replies each) could never be called. (3) A snapshot with more bounces than emails sent was stored. (4) The company-name check compared plain letters only, so "N0rthwind" or a Greek "Nοrthwind" passed guard G7 and redaction.

## What changed
- Areas/files touched:
  - Stats: `gtm/experiments/stats.py` (`p_beat_exact`; `ENGINES` and `analyze(engine=)`; with two arms `p_best` is the same exact number; `detectable_lift`; `ASSUMED_BASELINES`), `gtm/experiments/provenance.py` and `gtm/safety/validation.py` (a stored result is re-checked with the engine it names, `recorded_engine`).
  - Plan size: `gtm/experiments/prereg.py` (`size_problems`, `detectable`), `gtm/experiments/entries.py` (`--planned-per-arm`, `lock --accept-small-sample`, `baseline_rate`), `gtm/core/schemas/decision.schema.json`.
  - Counts: `gtm/sending/snapshots.py`.
  - Names: `gtm/safety/anonymize.py`, `hooks/common.py` (same look-alike code, a test keeps them equal), `hooks/guard.py` (G7 matcher).
  - Quality gate: the 4 stats cases re-approved (see below). Docs: CHANGELOG, README known limitations, `skills/experiment/SKILL.md` and `reference.md`, `templates/shared-brain/frameworks/measurement-standard.md`, `gtm/README.md`, `docs/IMPLEMENTATION_NOTES.md`, the council transcript in `docs/reviews/`.
- New flags / config / API surface (commands, options, config keys): `new_entry.py plan --planned-per-arm N` (required for an experiment); `new_entry.py lock ID --accept-small-sample REASON`; plan keys `planned_per_arm` and `small_sample_accepted`; plan and lock output `detectable`; results engine label `gtm.stats/2`. No config keys.
- New dependency / tool / service (name + approving owner + link) (CI: required when `requirements.in` or a workflow's actions change): none; the standard library's `statistics.NormalDist` only. Built with llm-council (approved by the owner 2026-11-25).
- Linked issue (CI: a link to the issue or project thread, or "direct owner request"): https://claude.ai/code/project/chan_01N6BoFLnJEezNCxrM5PTKwF?thread=cmsg_01N6BoFLnJEezNCxrM5PTKwFSwGt4zj7bBtVGssoT7EpLb (the owner picked all 8 audit fixes, as 4 pull requests).

## Blast radius
- Components / services / jobs touched (guard, CLI, stats, sending bridge, digest, learning loop, offboarding, docs): stats, CLI (`plan`, `lock`), guard G7, redaction and leak scan, snapshot import, validation, docs.
- Downstream consumers affected (operators, company workspaces, the shared brain): operators must state `--planned-per-arm` when planning an experiment, and a too-small plan can't be locked without a stated reason. New results carry `gtm.stats/2`. The shared brain's measurement standard text changes.
- Stored state / config / schema changed? (migration + backfill plan if yes) (CI: "no" alone fails when schemas, migrations or templates changed): yes. The decision schema adds two optional plan fields (`planned_per_arm`, `small_sample_accepted`); no migration, because existing plans and results stay valid. A planned experiment without `planned_per_arm` must be planned again before it can be locked; no real experiment is planned today. Results stored under `gtm.stats/1` are re-checked with that engine, so they keep verifying (tested). The measurement-standard template text changes; no backfill.
- Backwards compatible? (breaks callers/configs/data?): stored data, yes. Callers: `plan` for an experiment now needs `--planned-per-arm`, and `lock` refuses a plan too small to answer its test.

## How it was checked (human-verified)
- [x] New logic has at least one negative test — link (CI: a `tests/` file that exists and, when code changed, is in this diff): `tests/test_new_entry.py` (the 230-contact pilot refused; acceptance needs a reason; acceptance refused when not needed; `--planned-per-arm` on a strategy or 0; a 0% company rate), `tests/test_prereg.py`, `tests/test_stats.py` (unknown engine refused), `tests/test_recheck.py` (a hand-edited `gtm.stats/1` result still caught), `tests/test_snapshot.py` (three impossible count shapes), `tests/test_anonymize.py` and `tests/test_hooks.py` (separators next to names, digits and plain words not read as short names, a small i not read as l, and a property test that the new matcher finds every span the old one found).
- [x] AI review (llm-council) run — transcript (CI: a link, or the path of a transcript committed in this repository): docs/reviews/2026-12-17-audit-pr1-council.md
      - Dissent / concerns raised (CI): the first draft's name fold let `|Northwind|` and `$Northwind` through and read "501" as "Sol"; the size check used the medium bar's 500 per arm, not the planned audience, so it never warned about the pilot; results under `gtm.stats/1` would fail validation; with two arms the chance of being best (draws) contradicted the exact `p_beat`; four docs still described 40,000 draws; the baseline label was wrong after zero control events. All fixed in this pull request.
      - Concerns overruled and why (CI): splitting the name fix into its own pull request (a fifth pull request would itself be a follow-up); a contacts-for-lift calculator and lift ladder, output at two baselines, and a full Unicode normalisation rewrite (scope, not defects).
- [x] Shortcuts marked as `shortcut: <limit>, <when to upgrade>` — list (CI: the full text of every `shortcut:` this diff adds, or "none"):
  - one term per success on the arm with fewer, about 1 s per million (1.9 s measured for 2 million)
  - two typical cold-email rates, not a benchmark; the company's own past controls replace them.
  - a hand-picked list, not Unicode's full confusables table; accented letters written as one
- [x] Approved quality-gate answers changed with `--bless` and why (CI: required when `quality/cases/` changes): stats-clear-winner, stats-guardrail-breach, stats-no-difference and stats-spam-not-measured, because `p_beat` is now exact (audit M4) and with two arms the chance of being best is that same number. Only `p_beat`, `p_best`, `p_beat_control` and the engine label changed, by at most 0.0014 (no difference now reads exactly 0.5); no outcome or confidence changed. stats-guardrail-breach also had impossible counts (bounces plus delivered above contacted, which this pull request's snapshot check refuses): its contacted counts are now 1,010 and 1,090, so its bounce rates read 0.99% and 8.26% instead of 1% and 9%; the verdict (loss on the bounce guardrail, high confidence) is unchanged. A new test, `tests/test_quality_gate.py::test_stats_cases_only_use_counts_a_snapshot_would_store`, keeps every stats case to counts a snapshot would store.

## CI (machine-verified)
Full suite with 100% coverage, lint, type checks, the quality gate, the vendor-name check and the security scan (Bandit, Semgrep secrets, pip-audit) run on this PR. Link the run here once it finishes (optional; the Checks tab shows it too).

## Safety
- [x] Outbound actions this PR enables (or "none") (CI: "none" alone fails when the sending or guard code changed; write "none, because ..."): none, because the sending change only refuses an impossible snapshot on import, and the guard change only widens what G7 denies (company names); nothing new can send or write.
- [x] Every listed action requires operator approval at runtime (CI: required unless the line above is "none"): n/a, no outbound action.
- [x] No new scheduled job, or the new job only reads/reports/runs tests
- [x] No company data, contact data, keys or vendor names in the diff or this description (CI scans both)
- [x] Any result number in docs is marked real or simulated

## Observability
- How an operator would notice misbehavior (an error message, `gtm status`, `gtm validate`, the Friday digest, or "reuses existing X"): `lock` prints why a plan is too small and how to proceed; `plan` and `lock` print `detectable`; a refused snapshot names the arm and the counts; G7 reuses its existing deny message; `gtm validate` still checks every stored result.

## Rollback
- Kill switch: the engine runs no live service and has no feature flags. Its stops are the operator's yes on every sending-tool write (guard G10), the launch lock against the daily send cap, and `gtm undo` for an automated run. Name which applies, or "n/a": n/a (this changes no sending path).
- If data/state changed: results concluded under `gtm.stats/2` would fail validation after a revert; none exist outside tests today, so nothing to undo.
- Revert plan: revert this pull request's merge commit; plans that state `planned_per_arm` stay readable only if the schema change is kept, so revert the whole commit.

## Follow-up prediction
- What the next review would flag, and what was done now: a check that is weaker than before (property test against the old matcher, separators and digits tested); old results going red (re-checked with their own engine, tested); a size check that misses the pilot (the pilot is the negative test); the stats answers in the quality gate (re-approved here, with the reason).
- Named anti-pattern check (spam re-check, pasted key, first trial run): spam re-check: edge cases (zero events, 0% rate, missing planned size, unknown engine, separators, digits, invisible characters) are tested now, not found in review rounds. Pasted key and first trial run: not applicable (no secret or live sending-tool input).

## Hook-readiness
- Run locally before pushing (`ruff`, `mypy`, full suite, `python3 scripts/quality_gate.py`), with results: ruff clean; `mypy gtm` clean (43 files); `mypy --strict hooks/*.py` clean; full suite 1,836 passed, 1 skipped (the vendor-name check, which needs the CI secret), 100.00% line and branch coverage; quality gate 19 of 19; plugin validate (both lines) passed; Bandit on the changed source clean.

## Council transcript and skipped items
Skipped/not-checked items and residual risk: Semgrep and gitleaks not run locally (CI runs the security scan). Residual risk: names written with a space or dots inside, accented letters written as one character, or "vv" for "w" still pass the name check (README known limitations). The size check is a normal approximation that counts every planned contact as delivered.

## Review
Code owner who reviews and merges: @dontaxbernard (CODEOWNERS). The AI review is a second look, not an approval.

🤖 Generated with [Claude Code](https://claude.com/claude-code)

https://claude.ai/code/session_01TxzcWKfBbKhB8kv6CjTaLh
