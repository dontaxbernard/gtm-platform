<!-- claude-projects-attribution: {"github_login":"dontabernard-crypto"} -->
_Requested by **Donta** · [project thread](https://claude.ai/code/project/chan_01N6BoFLnJEezNCxrM5PTKwF?thread=cmsg_01N6BoFLnJEezNCxrM5PTKwFSwGt4zj7bBtVGssoT7EpLb)_

## Root cause

PR 4 of 4 from the 17 Dec engine audit, gap "Lack 6": each test's result lived in its own markdown file in the company's repository, so there was no single page of every test (what it tried, when, the result, the lift, how sure, what was done) that a manager could open. The engine had the data (`scripts/export_jsonl.py` already exports it) but nothing that turned it into something a person reads. The root fix is one read-only command that formats only what the engine recorded, labels every result Real or Simulated, and refuses to guess.

## What changed
- Areas/files touched:
  - New `gtm/digest/report.py` and `scripts/report.py`: one row per decision, oldest first, with each version's counts and rate, the result (and why for a guardrail loss), which version was compared with the control, the lift and its 95% range, the chance it beats the control against the bar it needed, how sure the engine is of the direction, guardrails, the engine's own warnings, what was done (winner or anti-pattern), pipeline (labelled recorded, not caused) and Real or Simulated with the source. A result shows only once a test has concluded. HTML (self-contained, escaped) or CSV (formula-safe). It stops with the file named on an unreadable decision, a value of the wrong kind, or an unknown status, outcome, metric or source. It refuses to write inside the engine or gtm's own folders.
  - `cli/gtm`: `gtm report [company-id] [--csv] [--out FILE] [--simulated]`, help and dispatch.
  - Quality gate: new runner `report.row` in `gtm/quality/gate.py` and case `quality/cases/report-ledger-row.json`.
  - Docs: CHANGELOG, README (command and Known limitations), `docs/OPERATOR_GUIDE.md`, `docs/YOUR_DATA.md`, `docs/ENTERPRISE_RULES.md` (what the gate checks), the council transcript in `docs/reviews/`.
- New flags / config / API surface (commands, options, config keys): `gtm report` with `--csv`, `--out FILE`, `--simulated`. No config keys.
- New dependency / tool / service (name + approving owner + link) (CI: required when `requirements.in` or a workflow's actions change): none (standard library `csv` and `html` only). Built with llm-council (approved by the owner 2026-11-25).
- Linked issue (CI: a link to the issue or project thread, or "direct owner request"): https://claude.ai/code/project/chan_01N6BoFLnJEezNCxrM5PTKwF?thread=cmsg_01N6BoFLnJEezNCxrM5PTKwFSwGt4zj7bBtVGssoT7EpLb (the owner picked all 8 audit fixes, as 4 pull requests).

## Blast radius
- Components / services / jobs touched (guard, CLI, stats, sending bridge, digest, learning loop, offboarding, docs): CLI (a new read-only command), digest (a new module), quality gate (one runner, one case), docs. Nothing existing changes behavior.
- Downstream consumers affected (operators, company workspaces, the shared brain): operators get a new command. Workspaces and the shared brain are only read.
- Stored state / config / schema changed? (migration + backfill plan if yes) (CI: "no" alone fails when schemas, migrations or templates changed): no. The command writes only the file the operator names, outside gtm's folders.
- Backwards compatible? (breaks callers/configs/data?): yes.

## How it was checked (human-verified)
- [x] New logic has at least one negative test — link (CI: a `tests/` file that exists and, when code changed, is in this diff): `tests/test_report.py` (14 kinds of bad recorded value refused with the file named and no traceback; a damaged decision and a missing workspace; output refused inside the engine, gtm's folders and a folder, or a missing folder; a full disk; interim results on a running test not shown; a guardrail breach never hidden; formula and HTML injection; no abbreviated options), `tests/test_cli.py` (`gtm report` by id and inside a workspace, refused inside the engine and any company's workspace, `--simulated`, usage), `tests/test_quality_gate.py` (the new runner and case count).
- [x] AI review (llm-council) run — transcript (CI: a link, or the path of a transcript committed in this repository): docs/reviews/2026-12-18-audit-pr4-council.md
      - Dissent / concerns raised (CI): invented outcome names; a guardrail breach hidden behind "not measured"; interim results shown on running tests; lift shown with no version named; no Real or Simulated; no base rates or counts; "confidence" misread as chance of winning; "100.0%" rounding; the output guard empty when run directly and open to another company's workspace; a failed write gave a traceback; a decided-but-unmeasured decision labelled as hand-entered numbers; an unknown metric blanked silently; unenforced docs claims. All fixed in this pull request.
      - Concerns overruled and why (CI): recomputing every result in the report (`gtm validate` already does, and the page and README say it shows results as recorded); a narrower 8-column on-screen layout, a cross-company rollup, win rate over time and scheduled regeneration (features for later, not defects; a rollup would also cross the no-company-data rule).
- [x] Shortcuts marked as `shortcut: <limit>, <when to upgrade>` — list (CI: the full text of every `shortcut:` this diff adds, or "none"): none
- [x] Approved quality-gate answers changed with `--bless` and why (CI: required when `quality/cases/` changes): new case `report-ledger-row` approved with `--bless`: it fixes the wording and rounding of one ledger row (a made-up concluded win, entered by hand and verified, with pipeline), so a change to what a manager reads has to be approved on purpose.

## CI (machine-verified)
Full suite with 100% coverage, lint, type checks, the quality gate, the vendor-name check and the security scan (Bandit, Semgrep secrets, pip-audit) run on this PR. Link the run here once it finishes (optional; the Checks tab shows it too).

## Safety
- [x] Outbound actions this PR enables (or "none") (CI: "none" alone fails when the sending or guard code changed; write "none, because ..."): none, because the command only reads the company's workspace and writes one file the operator names.
- [x] Every listed action requires operator approval at runtime (CI: required unless the line above is "none"): n/a, no outbound action.
- [x] No new scheduled job, or the new job only reads/reports/runs tests
- [x] No company data, contact data, keys or vendor names in the diff or this description (CI scans both)
- [x] Any result number in docs is marked real or simulated

## Observability
- How an operator would notice misbehavior (an error message, `gtm status`, `gtm validate`, the Friday digest, or "reuses existing X"): `gtm report` names the file and the value it couldn't read and exits 1; a refused output path says which gtm folder it is in; the page states its date, a summary of the tests, and Real or Simulated on every result.

## Rollback
- Kill switch: the engine runs no live service and has no feature flags. Its stops are the operator's yes on every sending-tool write (guard G10), the launch lock against the daily send cap, and `gtm undo` for an automated run. Name which applies, or "n/a": n/a, this pull request adds no sending path.
- If data/state changed: no state changes; reports already written stay where the operator saved them.
- Revert plan: revert this pull request's merge commit.

## Follow-up prediction
- What the next review would flag, and what was done now: a row a manager could misread (each case the review raised is pinned by a test and the gate case); a test silently left out (any unreadable or unknown value stops the report); company results left behind after offboarding (refused inside gtm's folders; Known limitations says a saved file is the operator's to send and delete, and that synced folders copy it); demo numbers shown as real (`--simulated`, and Known limitations says the engine can't tell them apart).
- Named anti-pattern check (spam re-check, pasted key, first trial run): spam re-check: edge cases were tested on the engine's own outputs (win, loss, inconclusive; guardrail breach with a guardrail not measured; running, planned, abandoned, decided-not-measured), not invented ones. First trial run: there are 0 real concluded tests, so the first real ledger will show "No tests yet" or running tests until one concludes.

## Hook-readiness
- Run locally before pushing (`ruff`, `mypy`, full suite, `python3 scripts/quality_gate.py`), with results: ruff clean; `mypy gtm` clean (45 files); `mypy --strict hooks/*.py` clean (8 files); full suite 2,219 collected: the full run passed except two quality-gate tests that still expected 19 checks and 8 cases (updated for the new case, then `tests/test_quality_gate.py` re-run green) and the vendor-name check, which needs the CI secret; 100.00% line and branch coverage; quality gate 20 of 20; plugin validate (both lines) passed; Bandit on the changed source: 0 medium or high.

## Council transcript and skipped items
Skipped/not-checked items and residual risk: Semgrep and gitleaks not run locally (CI runs the security scan). `cli/gtm` is tested (`tests/test_cli.py`) but not measured by the coverage gate. Not checked: how the page prints or projects on a real screen. Residual risk: with 20 columns the page is wide on a projector; the CSV gives the same rows for a spreadsheet.

## Review
Code owner who reviews and merges: @dontaxbernard (CODEOWNERS). The AI review is a second look, not an approval.

🤖 Generated with [Claude Code](https://claude.com/claude-code)

https://claude.ai/code/session_01TxzcWKfBbKhB8kv6CjTaLh
