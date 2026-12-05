<!-- claude-projects-attribution: {"github_login":"dontabernard-crypto"} -->
_Requested by **Donta** · [project thread](https://claude.ai/code/project/chan_01N6BoFLnJEezNCxrM5PTKwF?thread=cmsg_01N6BoFLnJEezNCxrM5PTKwFTeEJHYVBw7cy9BXJXovWJR)_

## Root cause

The repo's standards lived in review checklists and a template of self-ticked boxes, so each change was checked after it was written, on trust. That is why fixes kept needing second and third rounds (spam re-check, pasted key, the first sending-tool trial run).

This pull request moves those standards to checks that run before merge. It doesn't claim to stop the cause of those three failures, which was untested input: a checked description can't do that. Hard gates 1 and 2 in `.claude/CLAUDE.md` target that cause. The commit hook and reviewer agent added here are early warnings on the owner's computer, not a fix for it: CI stays the gate.

## What changed
- Areas/files touched:
  - New: `docs/ENTERPRISE_RULES.md` (57 rules, each saying what checks it), `.claude/CLAUDE.md` (the owner's standing criteria; in `.claude/` because the strict plugin validator in CI's "build plugin" job refuses a `CLAUDE.md` at the repository root, which is also the plugin root), the quality gate (`gtm/quality/gate.py`, `scripts/quality_gate.py`, `quality/`), the pull request description check (`gtm/quality/pr_description.py`, `scripts/check_pr_description.py`, `.github/workflows/pr-description.yml`), the council transcript (`docs/reviews/`), and, approved by the owner on 2026-12-05 (decision card "Add both (built, then you enable)"), a commit hook (`.githooks/pre-commit`) and a reviewer agent (`docs/agents/reviewer.md`). Both ship off. The hook runs lint, type checks, the quality gate and the standards tests on a copy of exactly what is staged; the agent lives outside `.claude/agents/`, so Claude Code doesn't load it until the owner copies it there (git-ignored), and then runs only when asked by name.
  - Rewritten: `.github/pull_request_template.md`, the owner's template with the changes listed under Follow-up prediction.
  - Updated: `ci.yml` (quality gate job), `docs/CI_CD.md` (how to turn the hook and agent on and off, and what to do when they fail), `.gitignore`, CODEOWNERS, CHANGELOG, README (Known limitations).
- New flags / config / API surface (commands, options, config keys): `python3 scripts/quality_gate.py [--bless CASE]` and `python3 scripts/check_pr_description.py --body FILE --diff FILE [--template FILE] [--repo DIR]`. The hook reads an optional `GTM_PYTHON`. There are no new `gtm` commands and no config keys.
- New dependency / tool / service (name + approving owner + link) (CI: required when `requirements.in` or a workflow's actions change): autoevals 0.6.0 (MIT, pinned with hashes; also installs chevron and polyleven). Approved by the owner (@dontaxbernard) on 2026-12-04 in the project thread: https://claude.ai/code/project/chan_01N6BoFLnJEezNCxrM5PTKwF?thread=cmsg_01N6BoFLnJEezNCxrM5PTKwFTeEJHYVBw7cy9BXJXovWJR. The new workflow uses only the checkout and setup-python actions already pinned in `ci.yml`.
- Linked issue (CI: a link to the issue or project thread, or "direct owner request"): direct owner request, in the project thread linked above.

## Blast radius
- Components / services / jobs touched (guard, CLI, stats, sending bridge, digest, learning loop, offboarding, docs): CI, docs, and the new `gtm/quality/` package. The guard, CLI, stats, sending bridge, digest, loop and offboarding code is unchanged.
- Downstream consumers affected (operators, company workspaces, the shared brain): none at runtime. Contributors now fill in the new template, and two new CI checks run on every pull request.
- Stored state / config / schema changed? (migration + backfill plan if yes) (CI: "no" alone fails when schemas, migrations or templates changed): no
- Backwards compatible? (breaks callers/configs/data?): yes. Nothing that operators run or store changed.

## How it was checked (human-verified)
- [x] New logic has at least one negative test — link (CI: a `tests/` file that exists and, when code changed, is in this diff): `tests/test_quality_gate.py`, `tests/test_pr_description.py`, `tests/test_review_standards.py`, `tests/test_dev_hooks.py`.
  - The council's exploit description fails.
  - A header-like added line can't hide a shortcut.
  - Fake test files and fake transcripts fail.
  - A renamed approved answer or a binary code change still needs a reason or a test.
  - Risky paths with "none" fail.
  - Contacts and banned names in the description fail.
  - Gate answer drift, a missing section and an unlabelled result row fail.
  - Hook: each failing check stops the commit with "the commit was NOT made" and no traceback; a Python missing a pinned package, or one that can't run, is refused plainly; a broken staged file is refused even when the file on disk is fixed. These use stubbed checks (Simulated); one real run with the real tools passed in 16 seconds (Real, build machine).
  - Agent: no `.claude` file is tracked, the description says ask-by-name only, it has no edit tools, and no doc calls it read-only.
- [x] AI review (llm-council) run — transcript (CI: a link, or the path of a transcript committed in this repository): docs/reviews/2026-12-04-enterprise-rules-council.md (three full rounds; round 3 covers the hook and agent)
      - Dissent / concerns raised (CI):
        - Round 1: the Contrarian said Q1 over-promised "every output"; the Expansionist wanted a rules scoreboard and AI scorers; all reviewers said autoevals at an exact-match bar is mostly symbolic.
        - Round 2: the Contrarian passed a fake description through the first checker; the First Principles advisor said links alone are still self-attestation; the Executor found a broken Dependabot condition and missed renames and binary files; the Outsider found the template hard to fill in cold.
        - Round 3: four of five said not ready. The agent loaded from `.claude/agents/` on checkout (so it was on without the owner) and its Bash made "read-only" false; the hook checked unstaged files, crashed with a traceback when Python lacked a package, and ignored `.venv`; there was no "if it fails" guidance. All fixed here. The Expansionist wanted more (changed-file tests, leak scans in the hook, the reviewer as a required check).
      - Concerns overruled and why (CI):
        - No AI scorers and no key: they need the owner's approval.
        - autoevals kept: the owner chose it.
        - Friday-digest case deferred: new coverage that needs a fixture workspace, not a fix to this change.
        - No separate short template for docs-only changes: "none" already passes when only docs change, and a second template would need to be kept in sync.
        - Round 3 Expansionist ideas deferred: making the reviewer a required check would turn an agent on without the owner's yes; the pre-commit framework is a new tool. The hook's limits are in Known limitations.
- [x] Shortcuts marked as `shortcut: <limit>, <when to upgrade>` — list (CI: the full text of every `shortcut:` this diff adds, or "none"):
  - gtm/quality/gate.py: only stats.analyze is gated; the Friday digest needs a whole fixture workspace, add it next (rule Q5).
  - gtm/quality/gate.py: exact match only, add a tolerance per case if an output may vary.
  - gtm/quality/gate.py: only "Real or simulated" tables are read, revisit if results appear in prose.
  - gtm/quality/pr_description.py: a path containing " b/" splits wrongly in the git header; revisit if such a path is ever added.
  - .githooks/pre-commit: standards tests only, no coverage or changed-module tests; revisit when CI fails a change this hook passed.
- [x] Approved quality-gate answers changed with `--bless` and why (CI: required when `quality/cases/` changes): three new cases (`stats-clear-winner`, `stats-no-difference`, `stats-guardrail-breach`), approved from the current engine. Their outcomes (win, inconclusive, loss) are also pinned in a test, so a wrong answer can't be blessed unnoticed.

## CI (machine-verified)
Full suite with 100% coverage, lint, type checks, the quality gate, the vendor-name check and the security scan (Bandit, Semgrep secrets, pip-audit) run on this PR. Link the run here once it finishes (optional; the Checks tab shows it too).

## Safety
- [x] Outbound actions this PR enables (or "none") (CI: "none" alone fails when the sending or guard code changed; write "none, because ..."): none
- [x] Every listed action requires operator approval at runtime (CI: required unless the line above is "none"): n/a
- [x] No new scheduled job, or the new job only reads/reports/runs tests (the hook runs only on the owner's own commits, once they turn it on)
- [x] No company data, contact data, keys or vendor names in the diff or this description (CI scans both)
- [x] Any result number in docs is marked real or simulated

## Observability
- How an operator would notice misbehavior (an error message, `gtm status`, `gtm validate`, the Friday digest, or "reuses existing X"): nothing changes for operators. For contributors, a red **quality gate** or **pull request description** check lists each FAIL line, and `docs/ENTERPRISE_RULES.md` explains what to do. The hook prints which step failed and that the commit was not made.

## Rollback
- Kill switch: the engine runs no live service and has no feature flags. Its stops are the operator's yes on every sending-tool write (guard G10), the launch lock against the daily send cap, and `gtm undo` for an automated run. Name which applies, or "n/a": n/a, since this change touches CI and docs only.
- If data/state changed: no stored data changed, so there is nothing to restore.
- Revert plan: revert the merge commit on `main`. Then, under Settings → Rules → Rulesets → `main`, remove `quality gate` and `pull request description` from the required checks if they were added. If the hook or agent was turned on: `git config --unset core.hooksPath`, and delete `.claude/agents/reviewer.md` from the clone. No other manual steps.

## Follow-up prediction
- What the next review would flag, and what was done now:
  - The Friday digest isn't gated yet. This is said up front: it is new coverage, not a fix to this change, and it is next.
  - Everything the three council rounds found is fixed here or listed as a known limit.
  - "build plugin" failed on the first CI run of this PR: the root `CLAUDE.md` tripped `plugin validate --strict`. The cause of the miss was that the local checks didn't include the plugin build. Fixed here: the file moved to `.claude/CLAUDE.md` (Claude Code reads it there the same way), the validator is now in the local checks, and tests fail if a root `CLAUDE.md` comes back or the local validator drifts from CI's version.
  - The hook can't catch untested edge cases (it runs no coverage or changed-module tests). That is marked `shortcut:` and in Known limitations, not fixed: running the right tests per change is new work, and CI already does it.
  - Changes to the owner's template:
    - Root cause is a heading.
    - Follow-up prediction, Hook-readiness and Review sections were added.
    - The transcript moved into "How it was checked".
    - The kill switch names the engine's real stops instead of a feature flag.
    - The CI run link is optional, because it can't exist before CI runs.
- Named anti-pattern check (spam re-check, pasted key, first trial run): none of them. The change touches no secrets or integration input. The description reaches the shell only through an environment variable, and a test checks that.

## Hook-readiness
- Run locally before pushing (`ruff`, `mypy`, full suite, `python3 scripts/quality_gate.py`), with results:
  - The full suite passes on Python 3.11, 3.12 and 3.13, with 100% line and branch coverage.
  - The quality gate passes 9/9. Bandit and pip-audit are clean.
  - `plugin validate . --strict` and `plugin validate .claude-plugin/plugin.json --strict` both pass (the same pinned Claude Code version as CI).
  - This description passes `scripts/check_pr_description.py` against the real diff.
  - The hook itself ran for real on this branch with the real ruff and mypy and passed in 16 seconds. It is off; it has not run on the owner's computer.
  - The vendor-name scans run only in CI, where their secret is.

## Council transcript and skipped items
Skipped/not-checked items and residual risk:
- The Friday digest, lessons, lead reports and email copy aren't gated yet.
- Semgrep ran locally with the rules pinned in CI; CI runs it again.
- The hook is bash, so the coverage gate doesn't measure it; its tests stub the checks. The reviewer agent uses the same AI model as the author and wasn't tested on a known-bad change.
- The description check proves the evidence exists, not that it is good. The same author writes it, and edits after merge aren't re-checked.
- Required checks are advisory until the owner adds them. On a private repository on GitHub's Free plan they aren't enforced at all.
- The action pins weren't re-verified on GitHub from here; they match `ci.yml`.

## Review
Code owner who reviews and merges: @dontaxbernard (CODEOWNERS). The AI review is a second look, not an approval.

🤖 Generated with [Claude Code](https://claude.com/claude-code)

https://claude.ai/code/session_01TxzcWJSyrEtb95BX6C34RU
