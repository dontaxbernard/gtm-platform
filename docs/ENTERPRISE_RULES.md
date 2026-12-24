# Enterprise Rules

These are the standards every change to the GTM engine, and everything it produces, must meet before it ships. They exist so the engine can be used at a real company: its data stays safe, its numbers can be trusted, nothing goes out without a person's yes, and it leaves nothing behind.

They build on rules already in this repository. Where a rule has its own page, the page is linked and has the detail; this page is the one list to check against.

## How to read these rules

- **Must** means no exceptions without the owner's written approval (rule X1).
- Each rule says what **checks** it. "CI" means GitHub runs the check on every pull request and the merge is blocked if it fails. "Reviewer" means a person (or the AI review, as a second look) checks it while reading the pull request. A rule checked only by a reviewer is a known gap, not a promise.
- "Output" means anything the engine or Claude produces for someone else to use: an experiment result, a Friday digest, a document, a lead-list report, a pull request.
- "The owner" is the person who owns this repository and merges changes. "The operator" is the person running the engine at a company. Today both are the same GTM engineer.
- **On a one-person repository, "Reviewer" and "Owner" checks are self-checks:** the person who made the change also checks it. The AI review is a second look, not a second person. Treat these rows as a checklist you hold yourself to, and turn the ones you miss into automated checks (rule X3).

Words used on this page:

| Word | Meaning |
|---|---|
| CI | "Continuous integration": checks GitHub runs by itself on every pull request (tests, scans, the quality gate). |
| Pull request | A proposed change, shown as a diff, that is checked and then merged into `main`. |
| Required check | A CI check GitHub won't let you merge without. You choose which ones in the repository's settings. |
| Coverage | How much of the code the tests run. "Line and branch" means every line and every if/else path. |
| Guard rules (G0 to G14) | The engine's safety checks that run inside Claude Code and refuse or ask before risky actions. Listed in [SECURITY.md](SECURITY.md#guard-rules). |
| Shared brain | The operator's own collection of anonymized lessons learned across companies. |
| Arm | One version in an A/B test (for example, email A or email B). |
| Approved answer | The output the gate expects from an engine case. Changing it on purpose is called "blessing" it. |
| autoevals | An open-source scoring library (MIT licence, version 0.6.2) the gate uses. Only its offline scorers are used. |

## Q. The quality gate

**What the gate guarantees, plainly:** it catches an unplanned change to the outputs it lists. It does not prove those outputs are right, it does not grade writing, and it does not use AI. Every check must score exactly 1.0, so today the autoevals scorers work as exact-match checks.

**What it checks today:** made-up A/B tests run through the stats engine (a clear winner, no difference, a guardrail loss and an unmeasured guardrail), the Friday digest's verdicts, one row of the test ledger (`gtm report`), what the sales playbook says about three tests (`gtm sales-playbook`), the required sections of six documents, and the Real/Simulated labels in the README's results table.

**What it does not check yet:** the Friday digest, learning-loop updates, lead-list reports, experiment write-ups and email copy. Those are covered by tests and the reviewer, not by the gate. Adding the Friday digest is the next step.

The gate is `scripts/quality_gate.py` (its code is in `gtm/quality/gate.py`). It runs in CI as the **quality gate** check, and you can run it on your own computer with `python3 scripts/quality_gate.py`.

| # | Rule | Checked by |
|---|---|---|
| Q1 | Every pull request passes the quality gate. It blocks the merge once `quality gate` is a required check on `main` (see [CI_CD.md](CI_CD.md)); until then, don't merge on red. | CI (quality gate) |
| Q2 | The gate scores engine answers against approved answers. Each case in `quality/cases/` runs one engine function on fixed, made-up input and must match the approved answer exactly (score 1.0 on autoevals' JSONDiff). | CI |
| Q3 | Shipped documents keep their required sections. Each document in `quality/gate.json` must contain every heading listed for it (scored with autoevals' ListContains). | CI |
| Q4 | Every results table marks each row **Real** or **Simulated** (see H1). | CI, for tables with a "Real or simulated" column |
| Q5 | A new kind of output adds itself to the gate in the same pull request: a case in `quality/cases/` for an engine answer, or an entry in `quality/gate.json` for a document. | Reviewer |
| Q6 | Changing an approved answer is a decision, not a fix-up. Run `python3 scripts/quality_gate.py --bless <case>` only when the change is intended, and say which answers changed and why in the pull request (the pull request description check fails without it). Loosening the gate itself (dropping a document, a section, a case or the honesty check) also has to change `tests/test_quality_gate.py`, so it shows in the diff. | Reviewer; tests |
| Q7 | The gate uses only scorers that run offline with no account and no API key. Scorers that ask an AI model to grade text are not used without the owner's approval (rule N1), because they need a key and send text to an outside service. | CI (a test fails if the gate imports one) |
| Q8 | The gate's own code is held to the same bar as the engine: 100% line and branch coverage, and tests that show it fails when it should. | CI |
| Q9 | Shipped documents point at real things: every relative link, `#section` link and repository path quoted in backticks in a document in `quality/gate.json` must exist. | CI (quality gate) |

**If the gate fails:** open the pull request's **Checks** tab, click **quality gate**, and read the lines marked FAIL. Each one says what broke:

1. "answer changed from the approved one": the engine now gives a different result for a made-up test. If you didn't mean to change the engine's math, the change has a bug: fix it. If you did, run `python3 scripts/quality_gate.py --bless <case>` and explain why in the pull request.
2. "missing: <section>": a document lost a required heading. Put it back, or, if the section really moved, update `quality/gate.json` and say why.
3. "not marked Real or Simulated" or "no results table": label every result row Real or Simulated, and keep the "Real or simulated" column.

Then push again; the gate re-runs by itself.

## C. Changes and review

| # | Rule | Checked by |
|---|---|---|
| C1 | Every change is made on a branch and reaches `main` only through a pull request. No direct pushes, no force pushes. | GitHub ruleset on `main` |
| C2 | One pull request is merged at a time, and only by the owner. | Owner |
| C3 | All checks are green before merging: test (Python 3.11, 3.12, 3.13), build plugin, security scan, quality gate, pull request description, branch rules. | CI (once each is a required check; see [CI_CD.md](CI_CD.md)) |
| C4 | 100% line and branch coverage of the `gtm/` package. Adding `pragma: no cover` or an exclusion needs the owner's approval. | CI |
| C5 | New logic comes with at least one negative test: bad input is refused, not only good input accepted. | Reviewer, via the pull request template |
| C6 | The AI review (llm-council: five reviewers, an anonymous peer review and a chairman's verdict) runs on every change, and its transcript is linked in the pull request. It is a second look, not a human approval. | Reviewer |
| C7 | Make the smallest change that fully solves the problem. A known limit is marked in the code as `shortcut: <the limit>, <when to upgrade>` and listed in the pull request. | Reviewer |
| C8 | Every pull request says how to undo it (usually: revert the merge, or install the previous version). | Pull request template |
| C9 | A follow-up pull request that fixes what the last one missed counts as a defect. Every pull request is presented in six parts (root cause, what changed, test coverage, shortcuts, follow-up prediction, hook-readiness) and checked against the named anti-patterns in `.claude/CLAUDE.md` before it is proposed. | Pull request template; tests (`tests/test_review_standards.py`); reviewer |
| C10 | The pull request description gives evidence, not ticks. Every field and section of the template is filled in and every box ticked. The linked issue is a link (or "direct owner request"); the AI review transcript is a link or a file committed in the repository; the negative test names a test file that exists and, when code changed, is in the diff; every `shortcut:` the diff adds is listed word for word; a changed approved answer, a new dependency or action (with its approval date and link), an outbound action (with how the operator approves it), and a change to the sending or guard code or to stored formats are stated. The description is scanned for contact details and vendor names. The check runs from `main`'s copy, so a pull request can't loosen its own check, and re-runs when the description is edited. **What it can't prove:** that the evidence is good, or that a test proves what the description says; the same author writes both, and an edit after merge isn't re-checked. | CI (pull request description), once it is a required check |
| C11 | Standards get an early check before review. Once the owner turns it on in their clone, the pre-commit hook (`.githooks/pre-commit`) runs lint, type checks, the quality gate and the standards tests on exactly what is staged, and refuses the commit with a plain message when one fails. The reviewer agent (`docs/agents/reviewer.md`, off until the owner copies it into their clone's git-ignored Claude Code agents folder) lists BLOCKERs when asked by name. Both are early warnings: the hook can be skipped and runs neither the full suite nor the security scan, so CI is the gate. Only the owner turns either on. | Tests (`tests/test_dev_hooks.py`); CI for everything the hook skips |
| C12 | `main`'s live branch rules should require every check in C3; today they require only security scan. The **branch rules** check (`gtm/safety/ruleset.py`, `.github/workflows/branch-rules.yml`) reads them on every pull request and push to `main` and fails when one listed in `SAVED_CHECKS` (security scan today) is gone, when a required check is one no workflow reports, or when the rules can't be read. One not required yet is a warning that names it, not a failure. It runs the pull request's own copy of that list, so a change to the list needs the owner's eye. It reports what GitHub says is enforced, so on a plan that doesn't enforce rules on a private repository it is red. | CI (branch rules); tests (`tests/test_ruleset.py`) |
| C13 | A stress test that reads a lead list uses 40,000 made-up leads, like the list of a company 7 to 15 years old: every job level, many duplicates, junk rows, dead companies and people who asked for no email. The right answer for every row comes from what was planted, not from the code under test (the owner's rule, 24 December 2026). | Tests (`tests/test_stress_big_lead_list.py`) for the lead check; reviewer for anything new |

## D. Company data and privacy

Detail: [SECURITY.md](SECURITY.md) and, for companies, [YOUR_DATA.md](YOUR_DATA.md) and [CUSTOMER_GUIDE.md](CUSTOMER_GUIDE.md).

| # | Rule | Checked by |
|---|---|---|
| D1 | No prospect-level data in any repository: no names, email addresses, phone numbers or reply text. | Guard rule G6 and the validator for emails and phone numbers; reviewer for names and reply text |
| D2 | Each company's data lives in that company's own workspace, and in its own GitHub repository if it has one. The engine and the shared brain hold no company data. | Repository layout; `gtm validate` |
| D3 | The shared brain holds only anonymized lessons, identified by a salted code, never a company's name. | Guard rule G7; the leak scan in `gtm validate` |
| D4 | Results are stored as counts per version, taken from the sending tool's own report. Raw downloads stay outside every repository and are deleted once imported. | Engine (`gtm/sending/`) |
| D5 | Sharing a company's anonymized lessons needs that company's yes. | RACI ([RACI.md](RACI.md)): the company is accountable |
| D6 | No email-vendor names anywhere in the code, docs or history. Use the words campaign, arm, sequence and company. | CI (`GTM_BANNED_DIGESTS` name check) |

## S. Sending and sign-off

| # | Rule | Checked by |
|---|---|---|
| S1 | Nothing sends, launches, uploads or changes a campaign without the operator's yes, every time. | Guard rules G9 and G10 |
| S2 | Only two jobs run on their own: the weekly learning loop and the Friday digest. Both only change files, run on the operator's computer, and `gtm undo` takes a run back. | Engine (`gtm schedule`); reviewer for any new scheduled job |
| S3 | Nothing in GitHub Actions sends email, touches a sending tool or holds a company's key. Scheduled CI runs only test, scan and build. | Reviewer, via the pull request template |
| S4 | The first real send is a launch, not a test: a go or no-go decision, the owner's sign-off, a rollback plan, monitoring and warmed-up inboxes. | Owner |
| S5 | A winner is called only by the stats engine, never by hand, and only after the minimum days and sends set in the locked plan. Peeking early is refused. | Engine (`gtm/experiments/`) |
| S6 | Guardrails (bounces, spam complaints, unsubscribes) can stop a test early, only ever as a loss. | Engine; quality gate case `stats-guardrail-breach` |
| S7 | Every cold email follows the email law where the recipient is (in the US, CAN-SPAM: a truthful sender and subject, the sender's postal address, and a working unsubscribe honored within 10 business days; stricter rules such as GDPR in the EU and UK). Unsubscribes and bounces go on the do-not-contact list (`gtm leads check --suppress`). | Owner; the sending tool's own unsubscribe and footer |
| S8 | The engine is used at a company only after that company agrees in writing: who owns the sending account and key, what data the engine keeps ([YOUR_DATA.md](YOUR_DATA.md)), and whether lessons may be shared. | Owner; RACI |

## H. Honest numbers

| # | Rule | Checked by |
|---|---|---|
| H1 | Every result shown to anyone says whether it is **Real** (from actual sends) or **Simulated** (from the simulator or test files). | CI for results tables (Q4); reviewer for anything else |
| H2 | Never round up, borrow or imply results. If a number isn't known, write "not measured". Zero is a real number and is shown as zero. | Engine for guardrail counts a pull doesn't carry (snapshot `not_measured`, results `guardrails_not_measured`, tests/test_not_measured.py); reviewer for anything else |
| H3 | A simulated result is described as showing that the statistics behave as designed, not that the engine works on real email. | Reviewer |
| H4 | Hand-entered numbers stay low-confidence until a second person checks them. | Engine |

## T. Security and supply chain

Detail: [SECURITY.md](SECURITY.md) and [CI_CD.md](CI_CD.md).

| # | Rule | Checked by |
|---|---|---|
| T1 | The security scan (Bandit, Semgrep, pip-audit) passes on every pull request. A line that tells a scanner to skip it carries a reason. | CI (security scan) |
| T2 | Every Python package is pinned with hashes and installed with `--require-hashes`. `requirements.txt` is generated, never edited by hand. | CI install step |
| T3 | Every GitHub Action is pinned to a full commit, with its version in a comment. Workflows get read-only access unless a job needs more. | Reviewer |
| T4 | Keys live in the operator's keychain, never in a repository, a file, an environment printout or a chat. The only CI secret holds hashes, not names. | Guard rule G14; Semgrep secrets rules |
| T5 | The guard's 15 rules (G0 to G14) stay on. Changing one needs the owner's approval and a test that shows the new behavior. | Tests (`tests/test_hooks.py`); reviewer |

## N. New tools, services and dependencies

| # | Rule | Checked by |
|---|---|---|
| N1 | No new tool, service, package, GitHub Action, plugin, skill or connector is used, installed or added without the owner's explicit approval. The pull request names it and when it was approved. | Reviewer, via the pull request template |
| N2 | Build tools (used only to make the engine) are never shipped to a company. | Reviewer; [BUILD_TOOLS.md](BUILD_TOOLS.md) |
| N3 | A new package is pinned to an exact version. | Reviewer; T2 |

## W. Writing for people

| # | Rule | Checked by |
|---|---|---|
| W1 | Write plainly. Short sentences, everyday words, and explain any term a newcomer wouldn't know the first time it appears. | Reviewer |
| W2 | Lead with the answer or the decision, then the detail. | Reviewer |
| W3 | Every command a document tells someone to run must exist, with the options shown. | Tests (`tests/test_docs.py`) |
| W4 | Say what is not done, not checked or not known. A limitation goes in the README's "Known limitations". | Reviewer |

## O. Leaving a company

Detail: [runbooks/client-offboarding.md](runbooks/client-offboarding.md).

| # | Rule | Checked by |
|---|---|---|
| O1 | Leaving a company leaves zero company data behind. `gtm offboard <company-id>` withdraws its lessons from the shared brain and deletes its key, workspace, downloads and Claude Code history. | Tests (`tests/test_offboard.py`) |
| O2 | The offboarding receipt is truthful: anything it couldn't remove is listed. | Tests |
| O3 | Offboarding is run once for real on a test company before the engine is used at a new company. | Owner |
| O4 | A company never loses its records when we leave: a copy of its workspace is written and read back before anything is deleted, and any lead list, spreadsheet, key file, export or settings file left out of it is named first. | Tests (`tests/test_handover.py`) |

## R. When something goes wrong

| # | Rule | Checked by |
|---|---|---|
| R1 | Use the matching runbook in [runbooks/](runbooks/): a leaked key, a cross-company leak, a bad lesson, a sending-tool outage, or offboarding. | Owner |
| R2 | A real failure is reported to the owner the same day, with what happened, what was affected and what was done. | Owner |
| R3 | Any change can be undone: a merge can be reverted, an automated run can be taken back with `gtm undo`, a release can be replaced by the previous version. | Reviewer, via C8 |

## X. Exceptions and changing these rules

| # | Rule | Checked by |
|---|---|---|
| X1 | An exception to a "must" needs the owner's written approval in the pull request, with the reason and when it ends. | Owner |
| X2 | Changing these rules is itself a pull request that passes the quality gate, and the owner approves it. | CI; owner |
| X3 | When a reviewer-checked rule keeps getting missed, turn it into an automated check. The ones missed most often are written as pre-push checks in `.claude/CLAUDE.md`, which Claude Code reads at the start of every session. | Owner; tests (`tests/test_review_standards.py`) |
