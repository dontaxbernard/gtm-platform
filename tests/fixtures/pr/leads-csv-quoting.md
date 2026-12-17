<!-- claude-projects-attribution: {"github_login":"dontabernard-crypto"} -->
_Requested by **Donta** · [project thread](https://claude.ai/code/project/chan_01N6BoFLnJEezNCxrM5PTKwF?thread=cmsg_01N6BoFLnJEezNCxrM5PTKwFST3bU2mH13JCj4rV7Gd6oi)_

## Root cause

`gtm leads check` read CSV loosely, so a stray quote mark in a do-not-contact list or a lead list could fold the rows after it into one cell. The addresses in those rows were never compared, so a person who unsubscribed could pass the check (reproduced: exit 0 with the suppressed address hidden in a note).

## What changed
- Areas/files touched: gtm/sending/leads.py, tests/test_leads.py, docs/OPERATOR_GUIDE.md, README.md, CHANGELOG.md, docs/reviews/2026-12-17-leads-csv-council.md
- New flags / config / API surface (commands, options, config keys): `gtm leads check --suppress-count N` (optional, once per `--suppress`, in order)
- New dependency / tool / service (name + approving owner + link) (CI: required when `requirements.in` or a workflow's actions change): none
- Linked issue (CI: a link to the issue or project thread, or "direct owner request"): https://claude.ai/code/project/chan_01N6BoFLnJEezNCxrM5PTKwF?thread=cmsg_01N6BoFLnJEezNCxrM5PTKwFST3bU2mH13JCj4rV7Gd6oi

## Blast radius
- Components / services / jobs touched (guard, CLI, stats, sending bridge, digest, learning loop, offboarding, docs): CLI (`gtm leads check`) and docs
- Downstream consumers affected (operators, company workspaces, the shared brain): operators: a list with broken quoting now stops the check with exit 2 and the row to fix
- Stored state / config / schema changed? (migration + backfill plan if yes) (CI: "no" alone fails when schemas, migrations or templates changed): no
- Backwards compatible? (breaks callers/configs/data?): yes for spreadsheet and CRM exports; a hand-edited file with an open quote, text after a closing quote, or an address folded across lines now stops the check instead of being read loosely

## How it was checked (human-verified)
- [x] New logic has at least one negative test — link (CI: a `tests/` file that exists and, when code changed, is in this diff): tests/test_leads.py
- [x] AI review (llm-council) run — transcript (CI: a link, or the path of a transcript committed in this repository): docs/reviews/2026-12-17-leads-csv-council.md
      - Dissent / concerns raised (CI): all five advisors said fix first: strict reading alone missed a stray quote closed further down, the lead list had no check, a test asserted the folded list passed, and the docs overstated the fix
      - Concerns overruled and why (CI): none overruled; writing out the vetted rows as the upload file was ruled out of scope (a new workflow) and is covered by a README limitation line
- [x] Shortcuts marked as `shortcut: <limit>, <when to upgrade>` — list (CI: the full text of every `shortcut:` this diff adds, or "none"): none
- [x] Approved quality-gate answers changed with `--bless` and why (CI: required when `quality/cases/` changes): n/a

## CI (machine-verified)
Full suite with 100% coverage, lint, type checks, the quality gate, the vendor-name check and the security scan (Bandit, Semgrep secrets, pip-audit) run on this PR. Link the run here once it finishes (optional; the Checks tab shows it too).

## Safety
- [x] Outbound actions this PR enables (or "none") (CI: "none" alone fails when the sending or guard code changed; write "none, because ..."): none, because `gtm leads check` only reads local files and prints advice; it sends nothing and writes nothing
- [x] Every listed action requires operator approval at runtime (CI: required unless the line above is "none"): n/a
- [x] No new scheduled job, or the new job only reads/reports/runs tests
- [x] No company data, contact data, keys or vendor names in the diff or this description (CI scans both)
- [x] Any result number in docs is marked real or simulated

## Observability
- How an operator would notice misbehavior (an error message, `gtm status`, `gtm validate`, the Friday digest, or "reuses existing X"): an error message naming the file and row and saying to look for a lone or misplaced quote; each do-not-contact list's error-stream line gives entries, rows and cells spanning lines

## Rollback
- Kill switch: the engine runs no live service and has no feature flags. Its stops are the operator's yes on every sending-tool write (guard G10), the launch lock against the daily send cap, and `gtm undo` for an automated run. Name which applies, or "n/a": n/a
- If data/state changed: n/a, nothing is stored
- Revert plan: revert this one commit; no manual steps

## Follow-up prediction
- What the next review would flag, and what was done now: an export with a legitimate address inside a notes cell spanning lines is refused; it fails closed, the message says what to fix, and no export format seen so far writes one
- Named anti-pattern check (spam re-check, pasted key, first trial run): none of the three applies; the council's nine fixes were all applied before this pull request, so no second round is expected

## Hook-readiness
- Run locally before pushing (`ruff`, `mypy`, full suite, `python3 scripts/quality_gate.py`), with results: ruff clean, mypy clean, full suite passed with 100% line and branch coverage, quality gate 19 of 19, Bandit and Semgrep clean on the changed file, pip-audit no known vulnerabilities

## Council transcript and skipped items
Skipped/not-checked items and residual risk: the sending tool reads the uploaded file with its own CSV reader, so the operator must upload the same file the check passed (stated in the README). Ported from Ralu Onyiuke's ralu/reliability-and-recovery branch with the owner's approval; the rest of that branch is not included.

## Review
Code owner who reviews and merges: @dontaxbernard (CODEOWNERS). The AI review is a second look, not an approval.

🤖 Generated with [Claude Code](https://claude.com/claude-code)

https://claude.ai/code/session_01TxzcWKRbmzo6kArWT9WtdG
