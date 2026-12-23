<!-- claude-projects-attribution: {"github_login":"dontabernard-crypto"} -->
_Requested by **Donta** · [project thread](https://claude.ai/code/project/chan_01N6BoFLnJEezNCxrM5PTKwF?thread=cmsg_01N6BoFLnJEezNCxrM5PTKwFSwGt4zj7bBtVGssoT7EpLb)_

## Root cause

PR 3 of 4 from the 17 Dec engine audit, finding M3: the company had no audit trail of its own. The guard wrote its decisions to a file on the operator's laptop, offboarding deleted that company's lines, nothing chained them, and they recorded the guard's decision rather than what happened at the prompt or whether the tool ran. A RevOps or security team asking "what did the AI change in our account?" got nothing it owned. The root fix is a log that lives in the company's own repository, is chained so a later edit shows, and is committed by the engine as part of normal work.

## What changed
- Areas/files touched:
  - Writer: `hooks/common.py` (`company_audit`, `company_record`, `call_ref`, `writer_id`): in a company workspace each hook appends one line to `audit/<computer>/YYYY-MM.jsonl` with a running number and the SHA-256 of the line before; one chain per computer; a lock per computer that gives up after 3 seconds; a line cut off by a crash gets a `break` line and the chain goes on; the month never goes backwards.
  - Hooks: `hooks/guard.py` records its decision before answering, and a line it can't write turns pass or allow into an ask; denies any write under `audit/` and any `gtm audit --accept` in a company workspace (G4, G8); asks before git commands that can drop uncommitted lines (`reset --hard`, `stash`, `clean`, forced `checkout`/`switch`/`restore`). `hooks/key_watch.py` records `ran`. New `hooks/company_log.py` records `prompted` (PermissionRequest) and `failed` (PostToolUseFailure); `hooks/hooks.json` registers it.
  - Checker: new `gtm/safety/audit_log.py` and `scripts/audit_log.py` (`verify`, `accept`, counts); `cli/gtm` (`gtm audit [id] [--accept REASON]`; `gtm validate` and `gtm start` use it); `gtm/setup/bootstrap.py` (`commit-audit`: the log on a commit of its own, recording each chain's length and last hash); `gtm/offboarding/offboard.py` (commits the log before checking for unpushed work).
  - Docs: CHANGELOG, README (command and Known limitations), `docs/SECURITY.md`, `docs/YOUR_DATA.md`, `docs/OPERATOR_GUIDE.md`, `docs/IMPLEMENTATION_NOTES.md`, new `docs/runbooks/audit-log.md`, the client-offboarding runbook, the template's `audit/README.md`, the council transcript in `docs/reviews/`.
- New flags / config / API surface (commands, options, config keys): `gtm audit [company-id] [--accept REASON]`; `bootstrap.py commit-audit`; two hook events registered (PermissionRequest, PostToolUseFailure); a company workspace gains `audit/` (and `audit/accepted.json` once a problem is accepted). No config keys.
- New dependency / tool / service (name + approving owner + link) (CI: required when `requirements.in` or a workflow's actions change): none; Claude Code's own PermissionRequest and PostToolUseFailure hook events (documented at code.claude.com/docs/en/hooks, read 18 Dec 2026). Built with llm-council (approved by the owner 2026-11-25).
- Linked issue (CI: a link to the issue or project thread, or "direct owner request"): https://claude.ai/code/project/chan_01N6BoFLnJEezNCxrM5PTKwF?thread=cmsg_01N6BoFLnJEezNCxrM5PTKwFSwGt4zj7bBtVGssoT7EpLb (the owner picked all 8 audit fixes, as 4 pull requests).

## Blast radius
- Components / services / jobs touched (guard, CLI, stats, sending bridge, digest, learning loop, offboarding, docs): guard (G4, G8, a new AUDIT ask), output hook, a new hook, CLI (`start`, `audit`, `validate`), bootstrap, offboarding, docs.
- Downstream consumers affected (operators, company workspaces, the shared brain): each company workspace gets `audit/` in its repository and a `chore: company audit log` commit on each `gtm start`; the operator pushes it with the rest. Git commands that can drop uncommitted work now ask in a company workspace. If a line can't be written, calls ask instead of passing. The shared brain is untouched.
- Stored state / config / schema changed? (migration + backfill plan if yes) (CI: "no" alone fails when schemas, migrations or templates changed): yes, a new `audit/` folder in each company workspace and in the workspace template. It starts empty and fills from the next session; no backfill (the old local guard log stays as it was).
- Backwards compatible? (breaks callers/configs/data?): yes. Nothing existing changes shape; the new asks are listed above.

## How it was checked (human-verified)
- [x] New logic has at least one negative test — link (CI: a `tests/` file that exists and, when code changed, is in this diff): `tests/test_company_audit.py` (changed, added, removed and reordered lines found; a damaged or cut line never stops the log; empty months; tail reads that hold only damaged lines; a break with no damage is an error; an unwritable line makes the guard ask; the lock times out; a bad writer id; the assistant refused writing `audit/` and running `--accept` in eight forms; git commands that drop lines ask; accepted problems and a bad `accepted.json`; a failing log still committed with a warning), `tests/test_cli.py` (`gtm audit` and `--accept` usage refused plainly, `gtm validate` fails on a broken log, `gtm start` commits the log and survives a git failure), `tests/test_bootstrap.py` (offboarding commits the log, and a failed commit is reported), `tests/test_hooks.py` (hook registration).
- [x] AI review (llm-council) run — transcript (CI: a link, or the path of a transcript committed in this repository): docs/reviews/2026-12-18-audit-pr3-council.md
      - Dissent / concerns raised (CI): one damaged line stopped all logging; "approved" claimed more than the log shows; two computers forked one chain; a failed write let the call run; no lock timeout; `gtm validate` blocked workspace commits; empty months restarted the chain; prompts carry no call id; git commands could drop uncommitted lines; no way to record a looked-into problem; the assistant could accept problems itself; a break numbered from the read window. All fixed in this pull request.
      - Concerns overruled and why (CI): stopping the call outright when a line can't be written (it asks instead, so a full disk doesn't stop the work); signing lines (the operator's computer writes them, so a signature would prove nothing more than the pushed commits do; documented); a `--json` export (not needed for the audit finding).
- [x] Shortcuts marked as `shortcut: <limit>, <when to upgrade>` — list (CI: the full text of every `shortcut:` this diff adds, or "none"):
  - a POSIX file lock (macOS and Linux, the platforms the engine supports); revisit for Windows.
- [x] Approved quality-gate answers changed with `--bless` and why (CI: required when `quality/cases/` changes): none changed.

## CI (machine-verified)
Full suite with 100% coverage, lint, type checks, the quality gate, the vendor-name check and the security scan (Bandit, Semgrep secrets, pip-audit) run on this PR. Link the run here once it finishes (optional; the Checks tab shows it too).

## Safety
- [x] Outbound actions this PR enables (or "none") (CI: "none" alone fails when the sending or guard code changed; write "none, because ..."): none, because the guard change only adds asks and denies and records lines in the company's own repository; nothing is pushed or sent by the engine.
- [x] Every listed action requires operator approval at runtime (CI: required unless the line above is "none"): n/a, no new outbound action.
- [x] No new scheduled job, or the new job only reads/reports/runs tests
- [x] No company data, contact data, keys or vendor names in the diff or this description (CI scans both)
- [x] Any result number in docs is marked real or simulated

## Observability
- How an operator would notice misbehavior (an error message, `gtm status`, `gtm validate`, the Friday digest, or "reuses existing X"): `gtm audit` and `gtm validate` report a changed, added or removed line with the file and line number; a line that can't be written prints a message and the guard asks with rule AUDIT; `gtm start` and `gtm offboard` warn when the log fails its check or can't be committed, and say how to commit it by hand. Runbook: `docs/runbooks/audit-log.md`.

## Rollback
- Kill switch: the engine runs no live service and has no feature flags. Its stops are the operator's yes on every sending-tool write (guard G10), the launch lock against the daily send cap, and `gtm undo` for an automated run. Name which applies, or "n/a": n/a, this pull request adds no sending path.
- If data/state changed: after a revert the hooks stop writing `audit/`; the lines already committed stay in each company's repository as a record.
- Revert plan: revert this pull request's merge commit; no workspace needs changing.

## Follow-up prediction
- What the next review would flag, and what was done now: a damaged log that blocks work (every damage case tested: the log goes on and the check reports it, never blocks a commit); counts that overclaim (wording says what the lines show, not who clicked); a side door into the log (writes, shell edits and `--accept` are refused to the assistant, tested); hook events not seen live (said in the runbook, Known limitations and `hooks/company_log.py`).
- Named anti-pattern check (spam re-check, pasted key, first trial run): first trial run: real integration input (crashes mid-write, two sessions at once, a clock set back, empty and missing files, deeply nested junk) is tested here, not met in production; the PermissionRequest and PostToolUseFailure events follow Claude Code's documentation and are tested with recorded inputs, not yet in a live session.

## Hook-readiness
- Run locally before pushing (`ruff`, `mypy`, full suite, `python3 scripts/quality_gate.py`), with results: ruff clean; `mypy gtm` clean (44 files); `mypy --strict hooks/*.py` clean (8 files); full suite 2,175 collected: one docs test failed on the first full run (a quoted `gtm audit --accept` the docs test couldn't find in the CLI's options), fixed and re-run with the docs and CLI tests; everything else passed except the vendor-name check, which needs the CI secret; 100.00% line and branch coverage; quality gate 19 of 19; plugin validate (both lines) passed; Bandit on the changed source: 0 medium or high.

## Council transcript and skipped items
Skipped/not-checked items and residual risk: Semgrep and gitleaks not run locally (CI runs the security scan). The coverage gate covers `gtm/` and `pull_capture/` only; `hooks/*.py` and `cli/gtm` are tested (`tests/test_company_audit.py`, `tests/test_hooks.py`, `tests/test_cli.py`) but not measured. Not yet checked against a live Claude Code session: the PermissionRequest and PostToolUseFailure events. Residual risk: the log is written on the operator's computer, so a whole chain rewritten before it is pushed isn't caught, and a line shows what was written, not who wrote it; the company's pushed commits are what pin it (README Known limitations).

## Review
Code owner who reviews and merges: @dontaxbernard (CODEOWNERS). The AI review is a second look, not an approval.

🤖 Generated with [Claude Code](https://claude.com/claude-code)

https://claude.ai/code/session_01TxzcWKfBbKhB8kv6CjTaLh
