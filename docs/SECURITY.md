# Security

This page covers what can go wrong with the GTM engine, what stops it, and where each control lives. The engine is one person's tool, used at each company they work for (D16 in [IMPLEMENTATION_NOTES.md](IMPLEMENTATION_NOTES.md)). The spec's agency controls (GitHub teams, a central review runner, two-maintainer approvals) are replaced by controls one operator can actually run. The tables say which is which.

Words used here:
- **Operator**: the person using the engine.
- **Company**: an employer the operator works at. Each one has its own **workspace** repository on that company's GitHub.
- **Shared brain**: the operator's personal repository of anonymized lessons, fed only by companies that opted in to sharing.
- **Home**: the operator's private `gtm-review` folder, which holds the registry of companies and the offboarding receipts.
- **Guard**: the plugin's PreToolUse hook (`hooks/guard.py`). It checks every tool call Claude makes before it runs.

## Threat model

| Threat | What stops it | Where |
|---|---|---|
| **One company's data reaching another company, or the shared brain** (by the operator or by Claude) | Each company has its own repository and Claude Code session. `gtm start` loads one company's key, and only for that session. The guard denies any path outside the workspace (G1), writes into the brain copy (G2), and company names in shared-brain content (G7, denylist from the registry). Sharing is off by default (`share_lessons: false`). `gtm review` copies only opted-in companies, read-only and committed files only. Validation and the leak scan run on every shared-brain change, so `gtm release`, `gtm review --accept` and the automated loop refuse content that names a registered company. `check_diff_isolation.py` checks a change against the registry. | `hooks/guard.py`, `gtm/anonymize.py`, `gtm/review.py`, `gtm/validation.py`, `scripts/scan_leaks.py` |
| **Prompt injection through pulled data** (reply text, lead fields, web pages, a tool's response) | Numbers are never typed in by Claude. A hook captures the sending tool's own response, and the importer reads only that capture (`sending/1`). Reply text is never stored. Every sending-tool call that isn't a declared read asks the operator (G10). Credential and webhook tools are always denied. `WebFetch` outside the allowlist asks (G13). Review mode runs with no key and no network write. | `hooks/pull_capture.py`, `scripts/sending_import.py`, guard G10 to G13 |
| **Secret leakage** | Keys live in the OS keychain (or 1Password, Vault, an environment variable), never in a file. They are never passed as a command-line argument, and `gtm start` puts the key only into the Claude Code process it starts. G14 denies any tool input that contains the key, any command that names `GTM_SENDING_KEY` or reads the environment, and secret-store reads. The secret scan blocks key-shaped strings, and the key's own value, in commits. | `cli/gtm`, guard G14, `scripts/scan_leaks.py`, [runbooks/key-leak.md](runbooks/key-leak.md) |
| **Unapproved sends or launches** | The engine never sends on its own (out of scope). Every sending-tool call that could change anything asks the operator and names the tool, company and target (G10). Review mode denies the sending tool entirely. The automated jobs use no sending tool and no network. | guard G9 to G11, `gtm/loop.py` |
| **Poisoned or overfit lessons spreading to every company** | A lesson needs concluded, sealed experiments from at least two companies at `min_confidence` or above. Universal scope needs two verticals and an effect range within `max_effect_ratio`. Banned tactics and guardrail failures are rejected. Only the operator's review writes a lesson, and only `gtm release` publishes it. The automated loop never adds or publishes one, and it retires lessons that hurt or that strong evidence contradicts. Rollback is a revert plus a patch release. | `gtm/promotion.py`, `gtm/friday_prep.py`, `gtm/release.py`, [runbooks/bad-lesson-rollback.md](runbooks/bad-lesson-rollback.md) |
| **Tampering with hooks, skills or settings** | Claude can't write `.claude/`, `.mcp.json`, `CODEOWNERS`, `.github/` or the adapter without the operator saying yes (G5), and shell writes there are denied (G8). Claude Code's native `blockWritesOutsideWorkingDirectories` also refuses writes to settings files. The guard fails closed (`onFailure: "block"`, deny on any exception). Managed settings can lock the plugin on (optional, [ADMIN_GUIDE.md](ADMIN_GUIDE.md)). | `hooks/hooks.json`, `templates/client-repo/.claude/settings.json` |
| **Falsified results** | Each experiment is pre-registered and sealed with a hash, and an edit to a sealed field fails validation. Results are computed by scripts from snapshots, and the guard denies hand edits to `results:`, `prereg_hash`, `snapshots/` and `index.json` (G4). Snapshots record the capture hashes and the adapter version. Numbers entered by hand are capped at low confidence unless someone verifies them, and can't become winners. Concluding before `min_days` counts as peeking and is rejected. | `gtm/prereg.py`, `gtm/provenance.py`, `scripts/snapshot.py` |
| **Supply-chain compromise** (Actions, pip, npm) | Python dependencies are pinned by hash in `requirements.txt`. Every GitHub Action is pinned by commit SHA, the Claude Code action included. Dependabot watches the platform repository. Hooks use only the standard library. Generated repositories install nothing. | `requirements.txt`, `.github/workflows/`, `.github/dependabot.yml` |
| **Loss of data** | Everything is plain files in git. The operator pushes the home and shared brain to their own private GitHub, and each workspace to the company's GitHub. Every automated run is one commit per repository and can be undone with `gtm undo`. Releases are tags and are never moved. | `gtm/loop.py`, `gtm/release.py` |
| **A former company's data lingering after offboarding** | `gtm offboard` withdraws the company's evidence from the shared brain by default and tags a release. It then deletes the keychain key, the local workspace, plugin state, captures, audit lines, the review workspace copy and Claude Code's history of the workspace. It refuses while a Claude Code session runs there, and prints a receipt that lists anything still on the computer. | `gtm/offboard.py`, `gtm/claude_history.py`, [runbooks/client-offboarding.md](runbooks/client-offboarding.md) |

### What the guard is, and isn't

The guard inspects each tool call by pattern. For file tools (Read, Write, Edit) that check is exact. For shell commands (G8) it is **heuristic**. It splits compound commands, follows `cd`, expands variables it knows, looks inside `bash -c` and `eval`, and asks or denies when it can't tell what a command does. That raises the bar a long way for a confused or manipulated session. It does not prove a negative, and it is not a sandbox against the operator or against a program the operator approves to run. The backstops behind it are:
- repository separation (one company per repository and session);
- validation, the leak scan and the pre-commit hook on every commit;
- the operator's sign-off on every release.

### Audit trail

Every guard decision, including the ones that let a call through, appends one line to `${CLAUDE_PLUGIN_DATA}/audit/` with seven fields: time, operator, mode, client ref, tool, rule and decision. No tool content is recorded. Claude Code deletes plugin data when the plugin is uninstalled (D12), so treat the audit stream as a working record. Export it if you need to keep it.

## Controls and SOC 2 Common Criteria mapping

The engine is a personal tool, so these are the controls one person can run, mapped to the Common Criteria for anyone who needs to show them.

| Area | Control in this engine | Spec control it replaces (D16) |
|---|---|---|
| **Access (CC6)** | One repository per company, owned by the company. The operator's personal repositories (home, shared brain) are private. Company keys are held in the operator's keychain and loaded for one session. Review copies are read-only. No GitHub App, and no token in CI. | Teams, GitHub App with read-only client access |
| **Change management (CC8)** | Every entry passes `validate.py` in the pre-commit hook (D18). Shared-brain changes arrive only through `gtm review` (a branch the operator reads) and `gtm release` (validated, tagged, with a changelog). Automated runs are tagged commits that `gtm undo` can revert. Branch protection is recommended on the GitHub copies ([ADMIN_GUIDE.md](ADMIN_GUIDE.md)). | Branch protection plus two maintainer approvals |
| **Monitoring (CC7)** | Guard audit stream. `$GTM_HOME/logs/loop.log` for scheduled runs (companies appear by code, never by name). Weekly ops metrics in `report.json` (guard denials and asks, pull frequency). Friday digest in each workspace. | CI alerts, Slack webhook |
| **Secrets** | OS keychain (`keychain:`), with `op://`, `vault:` and `env:` as alternatives. One least-scope key per company (read-only where the tool allows). Rotation with `gtm key`. The `client_ref` salt lives in the keychain and is never needed to offboard (D20). | 1Password or Vault, Actions secrets |
| **Supply chain** | Hashed pip requirements, Actions pinned by SHA, Dependabot on the platform repository, pinned Claude Code version in CI, standard-library-only hooks. | Same |
| **Managed enforcement (optional)** | Claude Code managed settings can turn the plugin on and stop it being turned off ([ADMIN_GUIDE.md](ADMIN_GUIDE.md)). | Same |

## Data handling

- **No prospect-level data in any repository.** No names, emails, phone numbers or reply text. The guard (G6) and the validator reject email addresses and phone numbers that aren't on the placeholder allowlist.
- **Snapshots are aggregate counts per arm**, taken from the sending tool's own report. Raw captures stay outside every repository, in `~/.config/gtm/pulls/<company>/`, and are deleted once imported, after a day, or on offboarding.
- **Retention**: each workspace records `data_retention_days` (730 by default), the company's retention period for snapshots. The engine doesn't delete snapshots on a schedule, because the owner limited automation to the learning loop and the digest. There is no prune command yet either: validation re-checks every decision's results against its snapshots, so a snapshot can't simply be deleted. Snapshots hold only aggregate counts, never prospect data. A prune step that keeps the results verifiable is an open item in [IMPLEMENTATION_NOTES.md](IMPLEMENTATION_NOTES.md).
- **The shared brain holds only anonymized lessons.** Evidence is identified by `client_ref`, a salted hash that can't be reversed without the salt, and by the decision id. Company names are blocked by the denylist.
- **Claude Code's own history** (transcripts, file backups) stays on the operator's computer. Offboarding deletes it for the company's workspace.

The plain-language version for employers is [YOUR_DATA.md](YOUR_DATA.md).

## Company offboarding

`gtm offboard <company-id>` is the one command. It refuses while Claude Code runs in the workspace or the review workspace. It warns about work not yet pushed to the company's GitHub, and it asks the operator to type the company id. Then it:
1. withdraws the company's evidence from the shared brain and tags a release (unless the company opted in and the operator passes `--keep-lessons`);
2. deletes the keychain key;
3. deletes the local workspace, the plugin's state, the captures, the audit lines, the review workspace copy and Claude Code's history of the workspace;
4. marks the company inactive (its names stay on the blocklist);
5. saves a receipt.

The receipt is truthful: anything it couldn't remove is listed under "Still on this computer". Step by step: [runbooks/client-offboarding.md](runbooks/client-offboarding.md).

## Reporting a vulnerability

The platform is a private repository with one maintainer. Report a security problem privately to the repository owner: open a private security advisory on the repository (Security > Advisories > Report a vulnerability), or contact the owner directly. Don't open a public issue. If the problem exposed a key or a company's data, follow [runbooks/key-leak.md](runbooks/key-leak.md) or [runbooks/cross-client-leak.md](runbooks/cross-client-leak.md) first.
