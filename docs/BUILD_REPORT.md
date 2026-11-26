# Build report

This is the report the spec asks for at the end of the build (§13). It covers what was built, where the build differs from the spec and why, test coverage, the one-time setup checklist, and a walkthrough of your first company. The detail behind every point is in [IMPLEMENTATION_NOTES.md](IMPLEMENTATION_NOTES.md).

## What was built

A personal GTM engine that you take from employer to employer. Each company's data stays in that company's own repository. Anonymized lessons reach your shared brain only from companies that agreed to share them.

| Part | What it does | Where |
|---|---|---|
| Deterministic core | Schemas, statistics (Bayesian A/B and multivariate tests with guardrails), pre-registration seals, provenance, compliance lint, anonymization, index, efficacy | `gtm/`, `scripts/` |
| Hooks | A fail-closed guard on every tool call (rules G0 to G14), the session's starting context, a workflow counter, and a weekly review nudge | `hooks/` |
| Skills | Eight `/gtm:*` skills: `client-brain`, `shared-brain`, `experiment`, `sending-tool`, `friday-review`, `crystallize`, `new-client`, `offboard-client` | `skills/` |
| Operator CLI | `gtm setup`, `onboard`, `start`, `connect`, `key`, `sync`, `status`, `validate`, `review`, `release`, `loop`, `schedule`, `undo`, `offboard` | `cli/gtm` |
| Templates | Your shared brain (ten-family taxonomy, banned tactics, ICP rubric, measurement standard, compliance guide), your private home, and a company workspace | `templates/` |
| Sending-tool connector | Vendor-neutral contract `sending/1`. It reads only the campaign-report tools you declare, maps them through a per-company adapter, and stores sealed snapshots | `gtm/connectors/`, `hooks/pull_capture.py` |
| Weekly loop | `gtm review` turns shared evidence into lessons on a branch for you to accept and release. Two jobs are automated: the learning loop (efficacy, retirements, review dates) and the Friday digest. Each run is one commit per repository, and `gtm undo` reverts it | `gtm/friday_prep.py`, `gtm/loop.py`, `gtm/review.py` |
| Guides and runbooks | Security, architecture, operator, admin, RACI, a data page for employers, and runbooks for key leaks, cross-company leaks, bad lessons, connector outages and offboarding | `docs/` |

Nothing sends, launches, uploads leads or handles replies by itself. Every change to a campaign asks you first.

## Acceptance tests

| # | Test | Result | Where |
|---|---|---|---|
| 1 | Bootstrap: shared brain, 3 companies (2 fintech, 1 healthtech) and a review workspace, all valid | pass | `tests/test_e2e.py::test_01` |
| 2 | Editing a running hypothesis fails validation (prereg hash) | pass | `test_02` |
| 3 | A changed result fails; manual numbers without a verifier are capped at low and can't become a winner | pass | `test_03` |
| 4 | No conclusion before `min_days`; a day-2 guardrail breach concludes as a loss | pass | `test_04` |
| 5 | 10 stats cases within ±0.01 of the closed form, plus the multivariate Bonferroni bar and zero-event arms | pass | `test_05`, `tests/test_stats.py` |
| 6 | Every guard rule in each mode; bad input and internal errors deny | pass | `test_06` (one case per rule and mode), `tests/test_hooks.py` (full matrix) |
| 7 | A company alias in shared content: G7 deny and a leak-scan failure; `client_ref` needs the salt | pass | `test_07` |
| 8 | A winner with a banned pattern key and a shared playbook without a compliance block are rejected | pass | `test_08` |
| 9 | SessionStart in company, review, platform, missing-company, key-mismatch and stale-index cases, under 2,500 characters, from the index only | pass | `test_09` |
| 10 | Workflow counter: 5 runs give one suggestion, a 6th none | pass | `test_10` |
| 11 | Review nudge: once a week, never when `stop_hook_active`, headless or in review | pass | `test_11` |
| 12 | Weekly verdicts: segment, universal, effect range over 5x, single company | pass, with one deviation (below) | `test_12` |
| 13 | A lesson applied in 8 tests that loses is `hurting` and proposed for deprecation | pass | `test_13` |
| 14 | Release: version bump, CHANGELOG, tag, `released_in`; the workspace shows the new version | pass | `test_14` |
| 15 | Plugin installs from the marketplace with 8 skills and 4 hooks | pass | evidence in [IMPLEMENTATION_NOTES.md](IMPLEMENTATION_NOTES.md#acceptance-test-15-evidence) |

## Deviations, and why

The spec was written for an agency with admins, a central runner and a GitHub App. You decided on 2026-11-25 that this is a personal tool you take between employers (D16). Most deviations follow from that, or from what Claude Code actually supports.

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

## Coverage

831 tests pass on Python 3.11, 3.12 and 3.13. Line and branch coverage is 94.25% over `gtm/` and `hooks/`, and CI fails below 90%. Every `gtm/` module is at 90% or above. The hooks read lower (82% to 96%) only because many of their tests run them as real subprocesses, which coverage doesn't count. Lint (ruff), formatting, type checks (mypy, with `--strict` on the hooks), the vendor-neutrality test and `claude plugin validate --strict` also pass.

## One-time setup checklist

Under D16 most of the spec's admin list doesn't apply. What remains:

1. **Install the tools**: Python 3.11 or later, git, Claude Code 2.1.332 or later. Optional: `gh` (creates company repos for you) and `op` (1Password).
2. **Clone the platform** to `~/gtm/gtm-platform`, run `cli/install.sh`, and make sure `~/.local/bin` is on your `PATH`.
3. **Install the plugin** in Claude Code: `/plugin marketplace add ~/gtm/gtm-platform`, then `/plugin install gtm@gtm-platform`.
4. **Create your home and brain**: `gtm setup`. Copy the salt it stores in your keychain (`gtm-ref-salt`) into your password manager.
5. **Back them up** (recommended): create two private repositories on your personal GitHub, then push `~/gtm/gtm-review` and `~/gtm/gtm-review/shared`. Push the brain with `--tags` too.
6. **Branch protection**: on each GitHub copy, block force pushes and deletions. On `gtm-platform`, also require a pull request and the CI checks.
7. **Actions secrets**: `GTM_BANNED_DIGESTS` on `gtm-platform` is already set. `ANTHROPIC_API_KEY` on the brain repository only if you turn on the optional weekly digest workflow. `GTM_REF_SALT` and `CLIENT_DENYLIST` are deliberately not Actions secrets.
8. **Not needed**: a GitHub App, CODEOWNERS teams (you're the only owner) and a 1Password vault (the keychain is the default). Managed settings are optional, for a company-managed laptop.
9. **Turn on the weekly jobs**: `gtm schedule`.

Details: [ADMIN_GUIDE.md](ADMIN_GUIDE.md).

## Your first company

Say you join Acme, whose GitHub organization is `acme-inc`.

1. **Tell them how their data is handled.** Hand them [YOUR_DATA.md](YOUR_DATA.md), and ask whether anonymized lessons may feed your shared brain. If in doubt, leave sharing off.
2. **Find three things in their sending tool's API docs**: an API key (read access to campaigns and metrics is enough), its MCP address (`https://…`), and how it expects the key (usually `Authorization: Bearer`).
3. **Onboard**: `gtm onboard acme --github acme-inc`. It asks for the company's name and domains, whether sharing is allowed, the key (typed hidden) and the MCP address. Then it creates and pushes `acme-inc/gtm-client-acme` after you confirm.
4. **Declare the tools**: `gtm connect acme --read-tool list_campaigns --metrics-tool <the campaign-report tool>`. Until you do, every call to the sending tool asks you.
5. **Start working**: `gtm start acme`. Claude Code opens in the workspace with the key loaded for that session only. If you skipped the setup interview at onboarding, run `/gtm:new-client` to fill in the segment, ICP, offer and voice.
6. **Run an experiment**: `/gtm:experiment` pre-registers it (the hypothesis, arms and metric are sealed at launch), imports the campaign numbers when the test has run long enough, and concludes it. Winners need a mechanism, a falsifier and a boundary.
7. **Every Friday**: the automated jobs run an hour before your review time. Then `gtm review`, read the branch, `gtm review --accept` and `gtm release`. `gtm sync acme` moves the workspace to the new brain.
8. **When you leave**: `gtm offboard acme`. It withdraws Acme's evidence from your brain, deletes the key and your local copy, and prints a removal receipt. Ask Acme to revoke the key on their side.

The day-to-day detail is in [GETTING_STARTED.md](GETTING_STARTED.md) and [OPERATOR_GUIDE.md](OPERATOR_GUIDE.md).

## Left for you to decide

- Whether the automated loop should push releases to your GitHub (today nothing is pushed automatically).
- Whether one company's high-confidence contradicting result should retire a lesson automatically (it does today, as the spec says), or only propose it for your review.
- Refinements to how evidence is grouped: counting inconclusive results against a group, treating medium-confidence contradictions like high ones, and matching overlapping pattern-key sets.
- A retention prune command for snapshots.
- From the Phase 8 security review: an OS sandbox and read limits for company sessions, WebFetch domain rules, a detector for names and reply text, and an evidence pack for employers.

The first real pull from each company's sending tool is that connector's live acceptance test. A failed import there means the adapter needs a new version, not a code change.
