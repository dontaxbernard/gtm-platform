## Root cause

Standards were checked on trust after the code was written, so fixes took extra rounds. This adds checks that run before merge.

## What changed
- Areas/files touched: Enterprise Rules, .claude/CLAUDE.md, quality gate, description check, PR template, off-by-default hook and reviewer agent, CI, docs
- New flags / config / API surface (commands, options, config keys): two scripts in scripts/; no gtm commands
- New dependency / tool / service (name + approving owner + link) (CI: required when `requirements.in` or a workflow's actions change): autoevals 0.6.0, approved by @dontaxbernard 2026-12-04 in the project thread https://claude.ai/code
- Linked issue (CI: a link to the issue or project thread, or "direct owner request"): direct owner request

## Blast radius
- Components / services / jobs touched (guard, CLI, stats, sending bridge, digest, learning loop, offboarding, docs): CI, docs, gtm/quality
- Downstream consumers affected (operators, company workspaces, the shared brain): none
- Stored state / config / schema changed? (migration + backfill plan if yes) (CI: "no" alone fails when schemas, migrations or templates changed): no
- Backwards compatible? (breaks callers/configs/data?): yes

## How it was checked (human-verified)
- [x] New logic has at least one negative test — link (CI: a `tests/` file that exists and, when code changed, is in this diff): tests/test_pr_description.py tests/test_dev_hooks.py tests/test_quality_gate.py
- [x] AI review (llm-council) run — transcript (CI: a link, or the path of a transcript committed in this repository): docs/reviews/2026-12-04-enterprise-rules-council.md
      - Dissent / concerns raised (CI): fake evidence passed; agent loaded itself; hook checked unstaged files. All fixed.
      - Concerns overruled and why (CI): no AI scorers (need a key)
- [x] Shortcuts marked as `shortcut: <limit>, <when to upgrade>` — list (CI: the full text of every `shortcut:` this diff adds, or "none"):
  - only stats.analyze is gated; the Friday digest needs a whole fixture workspace, add it next (rule Q5).
  - exact match only, add a tolerance per case if an output may vary.
  - only "Real or simulated" tables are read, revisit if results appear in prose.
  - a path containing " b/" splits wrongly in the git header; revisit if such a path is ever added.
  - standards tests only, no coverage or changed-module tests; revisit when CI fails a change this hook passed.
- [x] Approved quality-gate answers changed with `--bless` and why (CI: required when `quality/cases/` changes): three new cases, also pinned in a test

## CI (machine-verified)
See the Checks tab.

## Safety
- [x] Outbound actions this PR enables (or "none") (CI: "none" alone fails when the sending or guard code changed; write "none, because ..."): none
- [x] Every listed action requires operator approval at runtime (CI: required unless the line above is "none"): n/a
- [x] No new scheduled job, or the new job only reads/reports/runs tests
- [x] No company data, contact data, keys or vendor names in the diff or this description (CI scans both)
- [x] Any result number in docs is marked real or simulated

## Observability
- How an operator would notice misbehavior (an error message, `gtm status`, `gtm validate`, the Friday digest, or "reuses existing X"): a red check lists each FAIL line

## Rollback
- Kill switch: the engine runs no live service and has no feature flags. Its stops are the operator's yes on every sending-tool write (guard G10), the launch lock against the daily send cap, and `gtm undo` for an automated run. Name which applies, or "n/a": n/a
- If data/state changed: none changed
- Revert plan: revert the merge commit

## Follow-up prediction
- What the next review would flag, and what was done now: Friday digest not gated yet (next)
- Named anti-pattern check (spam re-check, pasted key, first trial run): none

## Hook-readiness
- Run locally before pushing (`ruff`, `mypy`, full suite, `python3 scripts/quality_gate.py`), with results: all pass, 100% coverage on 3.11-3.13

## Council transcript and skipped items
Skipped/not-checked items and residual risk: digest, lessons, leads and copy not gated

## Review
Code owner who reviews and merges: @dontaxbernard (CODEOWNERS). The AI review is a second look, not an approval.
