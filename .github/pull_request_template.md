<!--
How to fill this in: keep every line as it is and write your answer after its colon (or under the heading).
Write "none" or "n/a" where nothing applies, and tick every box ([x]) once it is true. The "pull request
description" check fails on a blank answer, a <placeholder>, an unticked box, or evidence that doesn't match
the diff or the repository (for example a test file that doesn't exist). Lines marked (CI) say what it checks.
Words such as guard G10, launch lock, shared brain and --bless are explained in docs/ENTERPRISE_RULES.md.
-->

## Root cause

<!-- One or two plain sentences. Which part of the engine, and what problem it fixes. -->

## What changed
- Areas/files touched:
- New flags / config / API surface (commands, options, config keys):
- New dependency / tool / service (name + approving owner + link) (CI: required when `requirements.in` or a workflow's actions change):
- Linked issue (CI: a link to the issue or project thread, or "direct owner request"):

## Blast radius
- Components / services / jobs touched (guard, CLI, stats, sending bridge, digest, learning loop, offboarding, docs):
- Downstream consumers affected (operators, company workspaces, the shared brain):
- Stored state / config / schema changed? (migration + backfill plan if yes) (CI: "no" alone fails when schemas, migrations or templates changed):
- Backwards compatible? (breaks callers/configs/data?):

## How it was checked (human-verified)
- [ ] New logic has at least one negative test — link (CI: a `tests/` file that exists and, when code changed, is in this diff):
- [ ] AI review (llm-council) run — transcript (CI: a link, or the path of a transcript committed in this repository):
      - Dissent / concerns raised (CI):
      - Concerns overruled and why (CI):
- [ ] Shortcuts marked as `shortcut: <limit>, <when to upgrade>` — list (CI: the full text of every `shortcut:` this diff adds, or "none"):
- [ ] Approved quality-gate answers changed with `--bless` and why (CI: required when `quality/cases/` changes):

## CI (machine-verified)
Full suite with 100% coverage, lint, type checks, the quality gate, the vendor-name check and the security scan (Bandit, Semgrep secrets, pip-audit) run on this PR. Link the run here once it finishes (optional; the Checks tab shows it too).

## Safety
- [ ] Outbound actions this PR enables (or "none") (CI: "none" alone fails when the sending or guard code changed; write "none, because ..."):
- [ ] Every listed action requires operator approval at runtime (CI: required unless the line above is "none"):
- [ ] No new scheduled job, or the new job only reads/reports/runs tests
- [ ] No company data, contact data, keys or vendor names in the diff or this description (CI scans both)
- [ ] Any result number in docs is marked real or simulated

## Observability
- How an operator would notice misbehavior (an error message, `gtm status`, `gtm validate`, the Friday digest, or "reuses existing X"):

## Rollback
- Kill switch: the engine runs no live service and has no feature flags. Its stops are the operator's yes on every sending-tool write (guard G10), the launch lock against the daily send cap, and `gtm undo` for an automated run. Name which applies, or "n/a":
- If data/state changed: <undo steps>
- Revert plan: <commit/tag + manual steps>

## Follow-up prediction
- What the next review would flag, and what was done now:
- Named anti-pattern check (spam re-check, pasted key, first trial run):

## Hook-readiness
- Run locally before pushing (`ruff`, `mypy`, full suite, `python3 scripts/quality_gate.py`), with results:

## Council transcript and skipped items
Skipped/not-checked items and residual risk:

## Review
Code owner who reviews and merges: @dontaxbernard (CODEOWNERS). The AI review is a second look, not an approval.
