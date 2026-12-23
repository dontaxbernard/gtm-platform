<!-- claude-projects-attribution: {"github_login":"dontabernard-crypto"} -->
_Requested by **Donta** · [project thread](https://claude.ai/code/project/chan_01N6BoFLnJEezNCxrM5PTKwF?thread=cmsg_01N6BoFLnJEezNCxrM5PTKwFYBLP8wxi3eX1YZEUtmLxqm)_

## Root cause

The engine was built for one person using it at the companies they work for, with a GitHub repository for each. Selling it to small businesses breaks both assumptions: the customer runs it on their own computer and often has no GitHub. A trial run with a made-up customer showed the result: `gtm offboard` deleted the only copy of the customer's tests, and the page it wrote for them said their own repository "was not touched", although they had none. There was also no way to install or update the engine without access to this repository, no license, and no guide for a customer. This change fixes the lost records at the source (a copy is written and read back before anything is deleted) and adds the installer, the package, the license and the guide.

## What changed
- Areas/files touched:
  - Offboarding: new `gtm/offboarding/handover.py` writes the workspace and its history to a zip next to the breakdown, whole or not at all, and reads it back; lead lists, spreadsheets, key files, exports and local settings are left out and named. `gtm/offboarding/offboard.py` moves the workspace aside in one step before deleting it, so a stopped run can always be finished, and tells a business that ran the engine itself to keep the files. `gtm/offboarding/breakdown.py` says whether the company's repository has the work, speaks of "this computer" instead of "I", and no longer promises that no contact data is there.
  - Install: new `cli/install-customer.sh` (install and update from a package folder, no GitHub); `cli/gtm` and new `hooks/run.sh` use the engine's own Python when it has one, so an old system `python3` can't make the guard block every tool; `.gitattributes` leaves tests, review records and build notes out of the package.
  - `gtm schedule` on a Linux computer without cron says so instead of a traceback.
  - Docs: new `docs/CUSTOMER_GUIDE.md` and `LICENSE` (all rights reserved); README, CHANGELOG, Enterprise Rules (O4 and the document list), YOUR_DATA, SECURITY, RACI, GETTING_STARTED, OPERATOR_GUIDE, ADMIN_GUIDE, three offboarding and leak runbooks, key-leak, the offboard skill, and the council transcript.
  - Quality gate: the customer guide is checked too (22 checks, was 20). Version 0.2.0.
  - Tests: new `tests/test_handover.py` and `tests/test_customer_package.py`; changes in ten others.
- New flags / config / API surface (commands, options, config keys): `cli/install-customer.sh` (no options but `--help`); registry field `offboarding_started_on`; `gtm offboard` also writes `<breakdown name>-workspace.zip`.
- New dependency / tool / service (name + approving owner + link) (CI: required when `requirements.in` or a workflow's actions change): none. Built with llm-council (approved by the owner 2026-11-25).
- Linked issue (CI: a link to the issue or project thread, or "direct owner request"): https://claude.ai/code/project/chan_01N6BoFLnJEezNCxrM5PTKwF?thread=cmsg_01N6BoFLnJEezNCxrM5PTKwFYBLP8wxi3eX1YZEUtmLxqm (the owner on 22 Dec: "We need to be able to sell both tools tomorrow to SMB businesses"; license choice: private, all rights reserved).

## Blast radius
- Components / services / jobs touched (guard, CLI, stats, sending bridge, digest, learning loop, offboarding, docs): offboarding, CLI, how every hook is started (not what any hook decides), the weekly schedule's error message, docs, the release package.
- Downstream consumers affected (operators, company workspaces, the shared brain): operators get one more file when they offboard a company, and the release package is smaller. Existing installs from a clone work as before.
- Stored state / config / schema changed? (migration + backfill plan if yes) (CI: "no" alone fails when schemas, migrations or templates changed): yes, two additions and no migration. The registry schema accepts an optional `offboarding_started_on` date, set only by `gtm offboard`; the workspace template's `.gitignore` also covers spreadsheets and key files. Existing workspaces keep their old `.gitignore`; the zip leaves those files out either way.
- Backwards compatible? (breaks callers/configs/data?): yes. Offboarding now stops, with nothing deleted, if the workspace holds a link or the copy can't be written.

## How it was checked (human-verified)
- [x] New logic has at least one negative test — link (CI: a `tests/` file that exists and, when code changed, is in this diff): `tests/test_handover.py` (a link or special file, a full disk, a damaged read-back and a broken history each stop offboarding with nothing deleted; private files are left out in any letter case; a run stopped at the release or half-way through deleting is finished by the next one and never reports removed lessons as never there), `tests/test_customer_package.py` (a missing program, an old Python, no git name, a failed download or plugin step, an old `python3` beside a new one; a failed update leaves the working version, and a retry keeps the version to go back to), `tests/test_hooks.py` (the guard runs with an old system `python3`), `tests/test_maintenance.py` (no cron).
- [x] AI review (llm-council) run — transcript (CI: a link, or the path of a transcript committed in this repository): docs/reviews/2026-12-22-customer-ready-council.md
      - Dissent / concerns raised (CI): the text told a business to delete its only record; the installer accepted one Python and then failed on another; a retry of an update lost the version to go back to; a half-deleted workspace could never be offboarded; hooks used an old system Python and would block every tool; a retry's page said nothing had been held; key files and `Leads.CSV` went into the zip; a false "no contact-level data" promise; missing prerequisites in the guide. All fixed in this pull request.
      - Concerns overruled and why (CI): a backup and restore command and a support bundle (new features; the guide says there is no backup command); a separate customer mode (neutral wording covers both); contact details in the guide (they belong in the customer's agreement).
- [x] Shortcuts marked as `shortcut: <limit>, <when to upgrade>` — list (CI: the full text of every `shortcut:` this diff adds, or "none"): shortcut: judged from this computer's last contact with the repository, not by asking GitHub, revisit if a company's repository is ever deleted before offboarding. shortcut: names up to python3.15, add the next one when it is released.
- [x] Approved quality-gate answers changed with `--bless` and why (CI: required when `quality/cases/` changes): n/a, no case changed.

## CI (machine-verified)
Full suite with 100% coverage, lint, type checks, the quality gate, the vendor-name check and the security scan (Bandit, Semgrep secrets, pip-audit) run on this PR. Link the run here once it finishes (optional; the Checks tab shows it too).

## Safety
- [x] Outbound actions this PR enables (or "none") (CI: "none" alone fails when the sending or guard code changed; write "none, because ..."): none, because this change adds no sending path; the hooks decide exactly as before and only the Python that runs them is chosen differently.
- [x] Every listed action requires operator approval at runtime (CI: required unless the line above is "none"): n/a, no outbound action.
- [x] No new scheduled job, or the new job only reads/reports/runs tests
- [x] No company data, contact data, keys or vendor names in the diff or this description (CI scans both)
- [x] Any result number in docs is marked real or simulated

## Observability
- How an operator would notice misbehavior (an error message, `gtm status`, `gtm validate`, the Friday digest, or "reuses existing X"): the installer and `gtm offboard` stop with a plain message that says what was and wasn't changed; the offboarding receipt names the zip; `gtm version` says which package is installed.

## Rollback
- Kill switch: the engine runs no live service and has no feature flags. Its stops are the operator's yes on every sending-tool write (guard G10), the launch lock against the daily send cap, and `gtm undo` for an automated run. Name which applies, or "n/a": n/a, this pull request adds no sending path.
- If data/state changed: the added registry date can stay; an older version of the engine rejects it, so remove `offboarding_started_on` from `registry/clients.json` when going back.
- Revert plan: revert this pull request's merge commit.

## Follow-up prediction
- What the next review would flag, and what was done now: a customer on a real Mac (not tested here: the bash and tools used were read for Mac differences only, so one full install on a Mac comes before the first Mac customer); a real campaign report (the guide says the engine hasn't measured one yet); a new file type that should stay out of the zip (one list, and a test keeps it equal to the workspace's `.gitignore`); a new document in the package that links to a left-out one (a test checks every link).
- Named anti-pattern check (spam re-check, pasted key, first trial run): first trial run: the whole customer cycle was run from the built package before this was proposed, with stops and retries, which is how most of these problems were found. Pasted key: key files are now kept out of the zip and out of git.

## Hook-readiness
- Run locally before pushing (`ruff`, `mypy`, full suite, `python3 scripts/quality_gate.py`), with results: ruff clean; `mypy gtm` clean (46 files); `mypy --strict hooks/*.py` clean (8 files); full suite with the CI coverage settings on Python 3.13, one process per test file and coverage combined: 2,397 passed, 1 skipped, 100% line and branch; quality gate 22 of 22; plugin validate (both lines) passed; Bandit: 0 findings at medium or high.

## Council transcript and skipped items
Skipped/not-checked items and residual risk: not run on a real Mac, in a signed-in Claude Code session, or with a real campaign's report. gitleaks, Semgrep and pip-audit were not run locally (CI runs the security scan; no package changed). Left out on purpose: backup and restore commands, a support bundle. Residual risk: this branch is stacked on #55, the four audit pull requests and the guard-coverage one, so it merges after them.

## Review
Code owner who reviews and merges: @dontaxbernard (CODEOWNERS). The AI review is a second look, not an approval.

🤖 Generated with [Claude Code](https://claude.com/claude-code)

https://claude.ai/code/session_01TxzcWHFW1fN8bpNZSJx6Te
