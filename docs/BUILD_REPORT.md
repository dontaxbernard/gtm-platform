# Build report

This is the report the spec asks for at the end of the build. It covers what was built, how to set it up, a walkthrough of your first company, and, for reviewers, the acceptance tests, deviations from the spec and test coverage. The detail behind every point is in [IMPLEMENTATION_NOTES.md](IMPLEMENTATION_NOTES.md).

> **Before you rely on it.** Everything below is tested on sample data. Two things have never run for real:
> - **A live sending tool.** Campaign numbers have only come from test files. The first time you import numbers at a real company, check them against the tool's own report. A failed import there means that company's adapter needs a change, not the code ([SENDING_ADAPTER.md](SENDING_ADAPTER.md)).
> - **A live Claude Code session with the plugin.** The plugin installs and lists all 8 skills and 4 hooks, but nobody has yet watched them load in a running session. The check is under acceptance test 15 below.

## Words used here

- **GTM**: go-to-market, meaning outbound sales and marketing.
- **Shared brain**: your private library of anonymized lessons. Every company workspace reads a copy of it.
- **Company workspace**: one employer's folder and repository, holding its experiments and numbers. It lives on that company's GitHub.
- **Sending tool**: the product a company sends its outbound email with. **MCP** is how Claude Code connects to it.
- **Pattern key**: a label for what an experiment changed, such as `subject_line.question`.
- **Salt**: a random secret that turns each company's id into an anonymous code (`client_ref`), so the shared brain never names a company.

## What was built

A personal GTM engine that you take from employer to employer. Each company's data stays in that company's own repository. Anonymized lessons reach your shared brain only from companies that agreed to share them.

| Part | What it does | Where |
|---|---|---|
| Deterministic core | Schemas, statistics (Bayesian A/B and multivariate tests with guardrails), pre-registration seals, provenance, compliance lint, anonymization, index, efficacy | `gtm/`, `scripts/` |
| Hooks | A fail-closed guard on every tool call (rules G0 to G14), the session's starting context, a workflow counter, and a weekly review nudge | `hooks/` |
| Skills | Eight `/gtm:*` skills: `client-brain`, `shared-brain`, `experiment`, `sending-tool`, `friday-review`, `crystallize`, `new-client`, `offboard-client` | `skills/` |
| Operator CLI | `gtm setup`, `onboard`, `start`, `connect`, `key`, `sync`, `status`, `validate`, `review`, `release`, `loop`, `schedule`, `undo`, `offboard` | `cli/gtm` |
| Templates | Your shared brain (ten-family taxonomy, banned tactics, ICP rubric, measurement standard, compliance guide), your private home, and a company workspace | `templates/` |
| Sending-tool connector | Vendor-neutral contract `sending/1`. It reads only the campaign-report tools you declare, maps them through a per-company adapter, and stores sealed snapshots | `gtm/sending/`, `hooks/pull_capture.py` |
| Weekly loop | `gtm review` turns shared evidence into lessons on a branch for you to accept and release. Two jobs are automated: the learning loop (efficacy, retirements, review dates) and the Friday digest. Each run is one commit per repository, and `gtm undo` reverts it | `gtm/digest/friday_prep.py`, `gtm/brain/loop.py`, `gtm/digest/review.py` |
| Guides and runbooks | Security, architecture, operator, admin, RACI, a data page for employers, and runbooks for key leaks, cross-company leaks, bad lessons, connector outages and offboarding | `docs/` |

What runs without you: nothing sends, launches, uploads leads or handles replies, and every change to a campaign asks you first. The weekly learning loop does change your shared brain on its own. It retires a lesson that is hurting results, or one that a single strong result contradicts, and releases that as a patch. `gtm undo` takes any run back.

## One-time setup checklist

1. **Install the tools**: Python 3.11 or later, git, and Claude Code 2.1.332 or later. Optional: `gh` (the GitHub CLI, which creates company repositories for you) and `op` (1Password).
2. **Tell git who you are**, once per computer. Onboarding stops at its first commit without this:
   ```
   git config --global user.name "Your Name"
   git config --global user.email "you@example.com"
   ```
3. **Get the platform and the CLI**:
   ```
   git clone https://github.com/dontaxbernard/gtm-platform.git ~/gtm/gtm-platform
   ~/gtm/gtm-platform/cli/install.sh
   ```
   Make sure `~/.local/bin` is on your `PATH`: `gtm version` should print a version.
4. **Install the plugin** in Claude Code, from that same folder: `/plugin marketplace add ~/gtm/gtm-platform`, then `/plugin install gtm@gtm-platform`.
5. **Create your home and shared brain**: `gtm setup`. It stores the salt in your keychain. Copy it into your password manager now, because without it you can't anonymize new companies on a new computer:
   - macOS: `security find-generic-password -a gtm -s gtm-ref-salt -w`
   - Linux: `secret-tool lookup service gtm account gtm-ref-salt`
6. **Back up your home and brain** (recommended). On github.com, create two empty **private** repositories, for example `gtm-review` and `gtm-shared-brain`. Then:
   ```
   git -C ~/gtm/gtm-review remote add origin https://github.com/<you>/gtm-review.git
   git -C ~/gtm/gtm-review push -u origin main
   git -C ~/gtm/gtm-review/shared remote add origin https://github.com/<you>/gtm-shared-brain.git
   git -C ~/gtm/gtm-review/shared push -u origin main --tags
   ```
   The home never uploads the brain or any company's data.
7. **Protect them** (optional). On each repository: Settings > Rules > Rulesets > New branch ruleset. Target the default branch, and turn on "Restrict deletions" and "Block force pushes". On `gtm-platform`, also turn on "Require a pull request before merging" and "Require status checks to pass". On a free GitHub plan, rules on private repositories aren't enforced; that needs GitHub Pro.
8. **Secrets.** `GTM_BANNED_DIGESTS` on `gtm-platform` was added during the build, and Settings > Secrets and variables > Actions lists it. Add `ANTHROPIC_API_KEY` to the brain repository only if you want the optional weekly summary on GitHub: copy [templates/github/shared-brain-digest.yml](../templates/github/shared-brain-digest.yml) to `.github/workflows/` in the brain repository, and follow the steps at the top of that file.
9. **Turn on the weekly jobs**: `gtm schedule`. They run every Friday, an hour before the review time in your brain's `config/gtm.json` (13:00 America/Los_Angeles unless you change it).

Not needed for one person: a GitHub App, CODEOWNERS teams, or a 1Password vault (the keychain is the default). Managed settings are optional, for a laptop a company manages. Details: [ADMIN_GUIDE.md](ADMIN_GUIDE.md).

## Your first company

Say you join Acme, whose GitHub organization is `acme-inc`.

1. **Check your own employment contract** for what you may take with you when you leave. Then hand Acme [YOUR_DATA.md](YOUR_DATA.md), and ask whether anonymized lessons may feed your shared brain. If in doubt, leave sharing off.
2. **Find three things in their sending tool's API docs**: an API key (read access to campaigns and metrics is enough), its MCP address (`https://…`), and how it expects the key (usually `Authorization: Bearer`). If the tool has no MCP address, you can still run experiments: press Enter when onboarding asks for it, and type each campaign's numbers in by hand. Hand-typed numbers count as low confidence until a second person checks them.
3. **Onboard**: `gtm onboard acme --github acme-inc`. It asks for the company's name and domains, whether sharing is allowed, the key (typed hidden) and the MCP address. It creates and pushes `acme-inc/gtm-client-acme` after you confirm, then offers a 10-minute setup interview that fills in the segment, ICP (ideal customer profile), offer and voice. If you skip it, run `/gtm:new-client` in your first session.
4. **Start working**: `gtm start acme`. Claude Code opens in the workspace; the sending tool's connection fetches the key, so the session never holds it. The first time, it asks whether to trust the workspace's `sending` server.
5. **Name the tools that only read.** In the session, type `/mcp` and choose `sending` to see its tools. Then, in a terminal, declare the ones that only list or report, and the one that returns a campaign's per-variant numbers:
   ```
   gtm connect acme --read-tool list_campaigns --metrics-tool <the campaign-report tool>
   git -C ~/gtm/gtm-review/clients/gtm-client-acme push
   ```
   Until you do, every call to the sending tool asks you first.
6. **Run an experiment**: `/gtm:experiment`. It pre-registers the test (the hypothesis, arms and metric are sealed at launch), imports the numbers once the test has run long enough, and concludes it. A winner needs a mechanism, a falsifier and a boundary.
7. **Every Friday**: the automated jobs run first. Then `gtm review`, read the branch it prints, `gtm review --accept` and `gtm release`. Move each workspace to the new release, then commit and push it:
   ```
   gtm sync acme
   git -C ~/gtm/gtm-review/clients/gtm-client-acme commit -am "Shared brain update"
   git -C ~/gtm/gtm-review/clients/gtm-client-acme push
   ```
8. **When you leave**: `gtm offboard acme`. It withdraws Acme's evidence from your brain, deletes the key and your local copy, and prints a removal receipt. Ask Acme to revoke the key on their side.

The day-to-day detail is in [GETTING_STARTED.md](GETTING_STARTED.md) and [OPERATOR_GUIDE.md](OPERATOR_GUIDE.md).

## Left for you to decide

- Whether the automated loop should push releases to your GitHub. Today nothing is pushed automatically.
- Whether one company's high-confidence contradicting result should retire a lesson automatically (it does today, as the spec says), or only propose it for your review.
- Refinements to how evidence is grouped: counting inconclusive results against a group, treating medium-confidence contradictions like high ones, and matching overlapping pattern-key sets.
- A retention prune command for snapshots.
- The leak checks catch company names, aliases, domains, emails and phone numbers. They can't recognize indirect clues, such as a company's exact volumes or a tool only one employer uses; reading each lesson before `gtm release` is the control for those.
- From the Phase 8 security review: an OS sandbox and read limits for company sessions, WebFetch domain rules, a detector for names and reply text, and an evidence pack for employers.

---

## For reviewers

### Acceptance tests

`tests/test_e2e.py` starts from the shipped templates and runs the real scripts and hooks as subprocesses. Two steps are stubbed: sending-tool numbers are stored through the snapshot module instead of a live tool, and the review's AI step is a fixed function that writes the reviewer's text.

| # | Test | Result | Where |
|---|---|---|---|
| 1 | Bootstrap: shared brain, 3 companies (2 fintech, 1 healthtech) and a review workspace, all valid | pass | `tests/test_e2e.py::test_01` |
| 2 | Editing a running hypothesis fails validation (prereg hash) | pass | `test_02` |
| 3 | A changed result fails; manual numbers without a verifier are capped at low and can't become a winner | pass | `test_03` |
| 4 | No conclusion before `min_days`; a day-2 guardrail breach concludes as a loss | pass | `test_04` |
| 5 | 10 stats cases within ±0.01 of the closed form, plus the multivariate Bonferroni bar and zero-event arms | pass | `test_05`, `tests/test_stats.py` |
| 6 | Every guard rule in each mode where it applies; bad input and internal errors deny | pass | `tests/test_hooks.py` (the full matrix); `test_06` runs a sample through the real hook |
| 7 | A company alias in shared content: G7 deny and a leak-scan failure; `client_ref` needs the salt | pass | `test_07` |
| 8 | A winner with a banned pattern key and a shared playbook without a compliance block are rejected | pass | `test_08` |
| 9 | SessionStart in company, review, platform, missing-company, key-mismatch and stale-index cases, under 2,500 characters, from the index only | pass | `test_09` |
| 10 | Workflow counter: 5 runs give one suggestion, a 6th none | pass | `test_10` |
| 11 | Review nudge: once a week, never when `stop_hook_active`, headless or in review | pass | `test_11` |
| 12 | Weekly verdicts: segment, universal, effect range over 5x (narrowed to the vertical that clears the bar), single company | pass, with one deviation (below) | `test_12` |
| 13 | A lesson applied in 8 tests that loses is `hurting` and proposed for deprecation; the loop retires it and `undo` restores it | pass | `test_13` |
| 14 | Release: version bump, CHANGELOG, tag, `released_in`; the workspace shows the new version | pass | `test_14` |
| 15 | Plugin installs from the marketplace with 8 skills and 4 hooks | partial: installed and listed, not yet watched in a live session | [IMPLEMENTATION_NOTES.md](IMPLEMENTATION_NOTES.md#acceptance-test-15-evidence) gives the one command that finishes it |

### Deviations, and why

The spec was written for an agency with admins, a central runner and a GitHub App. On 2026-11-25 you decided this is a personal tool you take between employers (D16). Most deviations follow from that, or from what Claude Code actually supports.

| Spec | Built | Why |
|---|---|---|
| `bin/gtm` in the plugin | `cli/gtm`, installed with `cli/install.sh` (D1) | A plugin's `bin/` lands on Claude's own PATH, and claude.ai refuses plugins that have one |
| Agency topology with a GitHub App and a central review runner | A private home and brain on your GitHub; company workspaces on each company's GitHub; the review runs on your computer (D16) | Personal use across employers |
| `shared/` as a git submodule bumped by Dependabot | A git-ignored local copy pinned by `SHARED_VERSION`, moved by `gtm sync` (D17) | A submodule would link the company's repo to your private brain |
| CI and pre-commit in generated repos | A `.githooks/pre-commit` that runs `gtm validate` (D18) | Company CI can't install the private platform |
| `op://`, `vault:` or `env:` key references | Also `keychain:`, the default (D19) | One command to add or remove a key |
| The salt computes `client_ref` at offboarding | `client_ref` is stored in the registry at onboarding (D20) | A lost salt would block a withdrawal |
| One named email vendor's MCP and skill | One server named `sending`, any tool, declared reads only (D24) | Your decision: the platform names no vendor |
| The vendor tool discovery result | Not applicable | There's no vendor to discover (D24). Each company's tools are declared with `gtm connect --read-tool` and `--metrics-tool` |
| Guard trusts reads by tool name | Only tools you declare run without asking (D15) | A tool's name says nothing reliable about what it does |
| Single-company pattern is `reject: single_client` | `candidate` with reason `single_client` | It's never promoted, but it's kept so a second company's result can promote it |
| Snapshot pruning by retention days | Not built | It would be a third automated job, and deleting snapshots breaks result verification. A prune command that keeps hashes is an open item |

The full table (D1 to D25 and spec gaps G-1 to G-5) is in [IMPLEMENTATION_NOTES.md](IMPLEMENTATION_NOTES.md).

### Coverage

All tests pass on Python 3.11, 3.12 and 3.13. CI runs `pytest --cov=gtm --cov=hooks --cov-fail-under=100`: every line and branch of `gtm/` and `hooks/` (the safety guard and the other Claude Code hooks) is covered, and CI fails if that ever drops. Many hook tests run a hook as a real subprocess; `pyproject.toml` sets coverage's `patch = ["subprocess"]`, so those runs are measured too. Lint (ruff), formatting, type checks (mypy, with `--strict` on the hooks), the vendor-neutrality test and `claude plugin validate --strict` also pass.

Known limits of the tests: the end-to-end tests rely on `tests/conftest.py` (a fixed clock and fixed ids) and on test-only switches in the hooks (`GTM_FAKE_NOW`, `GTM_GUARD_TEST_RAISE`), which do nothing unless set. SessionStart's stale-index warning compares file lists, so it catches new and deleted files but not an edited one; `gtm start` and `gtm validate` catch edits.
