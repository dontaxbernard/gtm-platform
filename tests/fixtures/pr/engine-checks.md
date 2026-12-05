<!-- claude-projects-attribution: {"github_login":"dontabernard-crypto"} -->
_Requested by **Donta** · [project thread](https://claude.ai/code/project/chan_01N6BoFLnJEezNCxrM5PTKwF?thread=cmsg_01N6BoFLnJEezNCxrM5PTKwFBpV2uyUY4EnvWnXgNavgHn)_

## Root cause

The engine read a guardrail count the sending tool doesn't report (the pilot's report has no spam complaints) as 0, so a blind guardrail looked like a clean 0% and a win could become a lesson with its complaint rate unknown. Separately, several safety facts were only checked by hand: whether `main` really requires the safety checks, how old a lead list is, how many contacts one company gets, whether doc links still point somewhere, and whether the Friday digest's promote or reject decisions drift.

This pull request makes the engine say "not measured" instead of 0 and puts those facts behind checks that fail closed. It does not fill the blind guardrail itself: the sending tool still has to report complaints for that.

## What changed
- Areas/files touched:
  - Not measured: `gtm/sending/snapshots.py` and `gtm/core/schemas/snapshot.schema.json` (snapshot lists `not_measured`, sealed), `gtm/experiments/stats.py` (one place skips unmeasured counts; rate shown empty; `guardrails_not_measured` per arm and overall; a win with a guardrail not measured on the winning arm is capped at low), `gtm/experiments/provenance.py` (a re-check whose later pull lacks a count the first had is refused), `gtm/experiments/prereg.py`, `gtm/digest/friday_prep.py` (the digest report carries it), `gtm/sending/connector.py` (comment only).
  - New checks: `gtm/safety/ruleset.py`, `scripts/check_ruleset.py`, `.github/workflows/branch-rules.yml` (**branch rules**); `gtm/sending/leads.py` (list age, per-company hard limit); `gtm/sending/complaints.py`, `scripts/complaints.py` (complaint report counter); `gtm/quality/gate.py` and `quality/cases/` (Friday digest verdicts, doc link lint).
  - Real read: `tests/fixtures/raw/real-read-zero.json` and `real-read-adapter.json`, imported in `tests/test_not_measured.py`.
  - Docs: README, CHANGELOG, `docs/CI_CD.md`, `docs/ENTERPRISE_RULES.md` (C12, Q9, H2), `docs/OPERATOR_GUIDE.md`, `skills/experiment/SKILL.md`, `skills/sending-tool/SKILL.md`, `cli/gtm` usage, the council transcript in `docs/reviews/`.
- New flags / config / API surface (commands, options, config keys): `gtm leads check --verified-on YYYY-MM-DD`; `python3 scripts/complaints.py FILE.eml ... [--json]`; `python3 scripts/check_ruleset.py RULES.json`; snapshot key `not_measured`; result keys `guardrails_not_measured`. No config keys.
- New dependency / tool / service (name + approving owner + link) (CI: required when `requirements.in` or a workflow's actions change): none new. The new workflow uses only actions/checkout v7.0.1 and actions/setup-python v7.1.0, pinned to the same commits as `ci.yml`, where they have been in use since 2026-11-25: https://github.com/dontaxbernard/gtm-platform/blob/main/.github/workflows/ci.yml
- Linked issue (CI: a link to the issue or project thread, or "direct owner request"): direct owner request, in the project thread linked above (build checklist items 10 and 12).

## Blast radius
- Components / services / jobs touched (guard, CLI, stats, sending bridge, digest, learning loop, offboarding, docs): stats, sending import (snapshots), leads check, digest, quality gate, CI, docs. The guard, sending bridge, learning loop and offboarding code is unchanged.
- Downstream consumers affected (operators, company workspaces, the shared brain): operators see "not measured" warnings on import and in results, and `gtm leads check` can now exit 1 for a list over 180 days old or a 6th contact at one company. A win with spam not measured is capped at low, so it can't reach the shared brain as a lesson (the owner chose this on 2026-12-05, decision card in the project thread).
- Stored state / config / schema changed? (migration + backfill plan if yes) (CI: "no" alone fails when schemas, migrations or templates changed): yes. The snapshot schema gains an optional `not_measured` list. Old snapshots stay valid and need no migration. A result concluded earlier from a pull missing a guardrail count would no longer match its recomputation, so `validate` reports it as concluded under an older rule and `new_entry.py rejudge` lists it; no real result exists yet, so none is affected.
- Backwards compatible? (breaks callers/configs/data?): yes for stored data. Behavior changes on purpose: the leads check's new exit code 1 cases and the low cap above.

## How it was checked (human-verified)
- [x] New logic has at least one negative test — link (CI: a `tests/` file that exists and, when code changed, is in this diff): `tests/test_not_measured.py`, `tests/test_complaints.py`, `tests/test_ruleset.py`, `tests/test_leads.py`, `tests/test_quality_gate.py`, `tests/test_recheck.py`
  - A snapshot with a bad `not_measured` fails the schema; changing it breaks the seal.
  - A missing count never trips or clears a guardrail; an extreme bounce breach still stops a test with spam not measured.
  - A re-check pull that lost a count is refused with a plain message.
  - A cut-off or renamed real read is refused.
  - Complaint counter: non-report, wrong version, unknown type, no User-Agent, bad date and oversize files each stop the count with the file named.
  - Branch rules: a malformed answer, missing checks, a required check no pull-request workflow reports, and a failed read each fail.
  - Leads: list age at 90/91/180/181 days, future and impossible dates, and the hard limit outranking role inbox, no MX and unknown.
  - Gate: a changed digest answer, a malformed case, broken links, `#section` links and quoted paths each fail.
- [x] AI review (llm-council) run — transcript (CI: a link, or the path of a transcript committed in this repository): docs/reviews/2026-12-05-engine-checks-council.md
      - Dissent / concerns raised (CI):
        - Contrarian: the re-check could drop a count and clear a watched guardrail; an unmeasured guardrail should cap a win like one on watch; the real read is all zeros; branch rules counted scheduled jobs.
        - First Principles: the same cap; a check expected to be red needs its reason stated.
        - Outsider: the hard limit came after the DNS checks; the complaint counter sounded like it filled the blind guardrail; "guardrails ok" could be true with spam unmeasured.
        - Executor: three standards and stats tests would fail in CI.
        - Reviewers: role inboxes also came before the hard limit; one place should decide "not measured", including the pre-registration stops.
      - Concerns overruled and why (CI):
        - Feeding the complaint count into snapshots and splitting it by arm (Expansionist): new features, not fixes; listed as limits.
        - Splitting this pull request (First Principles): not needed once the fixes were in.
        - Hashing the complaint key with a salt (a reviewer): the key is held in memory for one run and never printed or saved, so there is nothing to match against.
- [x] Shortcuts marked as `shortcut: <limit>, <when to upgrade>` — list (CI: the full text of every `shortcut:` this diff adds, or "none"):
  - gtm/quality/gate.py: the digest is gated on its verdicts (promote, hold, reject and why), not on a whole report.json built from a fixture workspace; revisit when a digest change slips past the verdict cases (rule Q5).
  - gtm/safety/ruleset.py: runs on pull requests and pushes to main, not on a schedule (an unattended run may not use the GitHub token, rule 2 of gtm/safety/workflows.py), so drift between pull requests shows at the next one; revisit if a setting change ever needs catching the same day.
  - gtm/sending/complaints.py: counts are not split by arm, since a report carries no arm the engine knows; revisit if the sending tool stamps a campaign or variant header on every email.
  - gtm/sending/complaints.py: Gmail sends no per-message reports (only Postmaster Tools totals), so complaints from Gmail users are not in this count; revisit if Gmail starts sending them.
  - gtm/sending/leads.py: fixed numbers for every company size; revisit when a company's own limits (client.json) hold them.
  - gtm/sending/leads.py: one date for the whole list, not per row; revisit if lists start carrying a per-row verified date.
  - tests/test_not_measured.py: the one real read is typed in from the owner's screenshot of the 29 Nov 2026 pilot report and every count is 0, so it proves the shape maps, not that real non-zero numbers do; revisit when the first real pull after a send is captured.
  - From the Enterprise Rules pull request this branch is built on (in this diff only until that one merges):
    - .githooks/pre-commit: standards tests only, no coverage or changed-module tests; revisit when CI fails a change this hook passed.
    - gtm/quality/gate.py: exact match only, add a tolerance per case if an output may vary.
    - gtm/quality/gate.py: only "Real or simulated" tables are read, revisit if results appear in prose.
    - gtm/quality/pr_description.py: a path containing " b/" splits wrongly in the git header; revisit if such a path is ever added.
  - Already on `main` (listed in case this diff shows it): gtm/safety/workflows.py: it reads workflow text, so a run step can still reach the network in ways it can't see (a scheme-less `curl host`, a `docker run`, a program the step starts); rule 1 keeps those harmless because no key is there to use. Revisit if a sending-tool key ever has to live in GitHub.
- [x] Approved quality-gate answers changed with `--bless` and why (CI: required when `quality/cases/` changes): no approved answer changed. The three stats cases (`stats-clear-winner`, `stats-no-difference`, `stats-guardrail-breach`) gained measured zero bounces, complaints and unsubscribes in their inputs, so their answers stay the same. New cases: `stats-spam-not-measured` (win capped at low, spam not measured), `digest-two-companies-promote-segment`, `digest-one-company-is-a-candidate`, `digest-guardrail-failure-rejects`, `digest-spam-not-measured-is-not-promoted`, each approved from the current engine.

## CI (machine-verified)
Full suite with 100% coverage, lint, type checks, the quality gate, the vendor-name check and the security scan (Bandit, Semgrep secrets, pip-audit) run on this PR. Link the run here once it finishes (optional; the Checks tab shows it too).

## Safety
- [x] Outbound actions this PR enables (or "none") (CI: "none" alone fails when the sending or guard code changed; write "none, because ..."): none, because the sending changes only read: the snapshot import marks missing counts, the leads check reads a CSV and DNS, and the complaint counter reads saved files. Nothing here writes to a sending tool or sends email.
- [x] Every listed action requires operator approval at runtime (CI: required unless the line above is "none"): n/a
- [x] No new scheduled job, or the new job only reads/reports/runs tests (branch rules runs on pull requests and pushes to `main` and only reads the rules)
- [x] No company data, contact data, keys or vendor names in the diff or this description (CI scans both)
- [x] Any result number in docs is marked real or simulated

## Observability
- How an operator would notice misbehavior (an error message, `gtm status`, `gtm validate`, the Friday digest, or "reuses existing X"): import and results warn "not measured" by name; the Friday digest report lists `guardrails_not_measured`; `gtm leads check` prints the list age, where the date came from, and the hard-limit rows; a red **branch rules** check names each missing required check.

## Rollback
- Kill switch: the engine runs no live service and has no feature flags. Its stops are the operator's yes on every sending-tool write (guard G10), the launch lock against the daily send cap, and `gtm undo` for an automated run. Name which applies, or "n/a": n/a, since nothing here writes to a sending tool.
- If data/state changed: the old schema refuses unknown keys, so after a revert a snapshot that carries `not_measured` fails validation. Before reverting, retire each such snapshot (`scripts/snapshot.py retire <file> --reason "..." --by @operator`) and, after the revert, pull the campaign again (counts are campaign-to-date, so nothing is lost). No such snapshot exists yet.
- Revert plan: revert the merge commit on `main`. Then remove `branch rules` from the required checks under Settings → Rules → Rulesets → `main` if it was added. No other manual steps.

## Follow-up prediction
- What the next review would flag, and what was done now:
  - **branch rules will be red** until the owner requires all eight checks on `main`, and it may stay red on a private repository on GitHub Free, where rulesets aren't enforced. That is the point of the check, and it is in Known limitations; it is not a defect to fix later.
  - The blind spam guardrail is still blind: the engine now says so and caps the win, but only the sending tool reporting complaints can fill it. Listed in Known limitations.
  - Workflow lint (an actionlint-style tool) was skipped: it is a new tool and needs the owner's yes. The existing no-send workflow check covers the safety part.
  - Every finding of the AI review is fixed here or listed above as overruled.
- Named anti-pattern check (spam re-check, pasted key, first trial run): this is closest to the first trial run (real integration input). It is broken here by importing the one real read in a test and refusing a cut-off or renamed one, and by testing a pull that loses a count between reads. The fixture is all zeros, which is marked `shortcut:`.

## Hook-readiness
- Run locally before pushing (`ruff`, `mypy`, full suite, `python3 scripts/quality_gate.py`), with results:
  - The full suite (1,784 tests; one skips outside CI, as on `main`) passes on Python 3.13, 3.11 and 3.12 with 100% line and branch coverage.
  - The quality gate passes 19 of 19 (8 cases, 5 section checks, 5 link checks, 1 honesty check).
  - ruff, `mypy gtm` and `mypy --strict hooks/*.py` are clean.
  - Bandit, Semgrep and pip-audit, run as `security.yml` runs them, are clean.
  - `plugin validate . --strict` passes (the same pinned Claude Code version as CI).
  - This description passes `scripts/check_pr_description.py` against the real diff.
  - The vendor-name scans run only in CI, where their secret is.

## Council transcript and skipped items
Skipped/not-checked items and residual risk: workflow lint (new tool), gitleaks and the DNS audit (waiting on the owner's yes), feeding the complaint count into snapshots, per-arm complaint counts. Residual risk: branch rules may stay red on the current plan; the real read is all zeros.

## Review
Code owner who reviews and merges: @dontaxbernard (CODEOWNERS). The AI review is a second look, not an approval.

🤖 Generated with [Claude Code](https://claude.com/claude-code)

https://claude.ai/code/session_01TxzcWHTfFHrxQ462zbwH8P
