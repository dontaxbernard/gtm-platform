# Security

This page covers what can go wrong with the GTM engine, what stops it, and where each control lives. It also says plainly where a control is only partial. Each installation has one operator, who runs it for the companies they work with, or for their own business on its own computer ([CUSTOMER_GUIDE.md](CUSTOMER_GUIDE.md)). So the controls are ones a single person can actually run: there is no central server, no team approval step and no outside audit.

Words used here:
- **Operator**: the person using the engine.
- **Company**: a business the engine is run for: a customer, an employer or the operator's own. Each one has its own **workspace**, a git repository on the operator's computer that can also be kept on that company's GitHub.
- **Shared brain**: the operator's personal repository of anonymized lessons. Only companies that opted in to sharing feed it.
- **Home**: the operator's private `gtm-review` folder. It holds the registry of companies and the offboarding receipts.
- **Guard**: the plugin's PreToolUse hook (`hooks/guard.py`). It checks every tool call Claude makes before the call runs. Its rules are listed in the table at the end of this page.

## Threat model

| Threat | What stops it | Where |
|---|---|---|
| **One company's data reaching another company, or the shared brain** (by the operator or by Claude) | Each company has its own repository and its own Claude Code session. `gtm start` opens one company's workspace, and only that company's sending tool can fetch that company's key. In a company session the guard denies paths outside the workspace (G1) and writes into the workspace's copy of the brain (G2). In review mode it denies writes to the company copies (G3) and company names in shared-brain content (G7, denylist from the registry). Sharing is off by default (`share_lessons: false`). `gtm review` copies only opted-in companies, committed files only. Validation and the leak scan run in the pre-commit hook and before every shared-brain change, so `gtm release`, `gtm review --accept` and the automated loop all refuse content that names a registered company. `check_diff_isolation.py` checks a change against the registry. **Partial:** in a company session, nothing in the guard stops Claude from *typing* another employer's name into a file. The pre-commit check catches it before it is committed. | `hooks/guard.py`, `gtm/safety/anonymize.py`, `gtm/digest/review.py`, `gtm/safety/validation.py`, `scripts/scan_leaks.py` |
| **Prompt injection through pulled data** (reply text, lead fields, web pages, a tool's response) | Claude never types the numbers. A hook captures the sending tool's own response, and the importer reads only that capture (contract `sending/1`). Reply text is never stored. Every sending-tool call that isn't a declared read asks the operator (G10). Credential and webhook tools are always denied. `WebFetch` outside the allowlist asks in a company session and is denied in review mode (G13). Review mode has no key and denies the sending tool, web search and network writes. **Partial:** in a company session, `WebSearch` is allowed, and a script the operator approves can reach the network. | `hooks/pull_capture.py`, `scripts/sending_import.py`, guard G10 to G13 |
| **Secret leakage** | Keys live in the OS keychain (or 1Password or Vault), never in a file. They are never passed as a command-line argument. The session never holds the sending key: Claude Code's `headersHelper` runs `gtm mcp-headers` to fetch it when it connects a remote sending tool, and `gtm sending-server` starts a local one with the key in that program's environment only. `gtm start` gives the session only the key's fingerprint (length and SHA-256). An `env:` reference is refused for the sending key, since it would leave the key in the session's shell. G14 denies any tool input that contains the key (found by its fingerprint), any command that names `GTM_SENDING_KEY` or either helper or lists or reads the environment in a way the guard recognizes, and reads of password stores. G9 refuses the sending tool in a session that has the key in its environment. `hooks/key_watch.py` removes the key from any tool output it appears in and stops Claude; the operator closes the session. A program the guard can't inspect, such as a script written into the workspace, gets an ask under G8 instead. The secret scan blocks key-shaped strings in commits. Inside a `gtm start` session it also blocks the key's own value. | `cli/gtm`, guard G8 and G14, `scripts/scan_leaks.py`, [runbooks/key-leak.md](runbooks/key-leak.md) |
| **Unapproved sends or launches** | The engine never sends on its own (out of scope). Every sending-tool call that could change anything asks the operator, and the prompt names the tool, company and target (G10). Review mode denies the sending tool entirely. The automated jobs use no sending tool. | guard G9 to G11, `gtm/brain/loop.py` |
| **Poisoned or overfit lessons spreading to every company** | A lesson needs concluded, sealed experiments from at least two companies at `min_confidence` or above. Universal scope also needs two verticals and an effect range within `max_effect_ratio`. Banned tactics and guardrail failures are rejected. Only the operator's review writes a lesson, and only `gtm release` publishes one. The automated loop never adds or publishes a lesson, and it retires lessons that hurt or that strong evidence contradicts. Rollback is a revert plus a patch release. | `gtm/experiments/promotion.py`, `gtm/digest/friday_prep.py`, `gtm/brain/release.py`, [runbooks/bad-lesson-rollback.md](runbooks/bad-lesson-rollback.md) |
| **Tampering with hooks, skills or settings** | Claude can't write `.claude/`, `.mcp.json`, `CODEOWNERS`, `.github/` or the adapter without the operator's yes (G5), and shell writes there are denied (G8). Claude can't skip the pre-commit check: `--no-verify`, `commit -n` and changing `core.hooksPath` are denied (G8). Claude Code's native `blockWritesOutsideWorkingDirectories` is on in every workspace. The guard fails closed (`onFailure: "block"`, and a deny on bad input or any error, G0). Managed settings can lock the plugin on (optional, [ADMIN_GUIDE.md](ADMIN_GUIDE.md)). **Partial:** the operator can still skip hooks from their own terminal. Generated repositories have no CI (D18), so nothing re-checks a commit after it's pushed. | `hooks/hooks.json`, `templates/client-repo/.claude/settings.json` |
| **A company with no record of what the assistant did** | In a company workspace the hooks record in `audit/` of the company's own repository the guard's decision on each tool call it checks, each permission prompt shown, and whether the tool ran or failed; never the tool's input. Each line carries the hash of the one before, one chain per computer, so a later edit breaks the chain; a line that can't be written makes the guard ask instead of letting the call through. The assistant can't write there, nor accept a problem the check finds (`gtm audit --accept` is refused in a session). `gtm start` and `gtm offboard` commit it, recording each chain's length and last hash in the commit. It is written on the operator's computer: a chain rewritten whole before it was pushed isn't caught, and it doesn't record who answered a prompt. | `hooks/common.py` (`company_audit`), `gtm/safety/audit_log.py`, `gtm audit`, [runbooks/audit-log.md](runbooks/audit-log.md) |
| **Falsified results** | Each experiment is pre-registered and sealed with a hash, and an edit to a sealed field fails validation. Scripts compute results from snapshots. The guard denies hand edits to `results:`, `prereg_hash`, `snapshots/` and `index.json` (G4). Snapshots record the capture hashes and the adapter version. Numbers entered by hand are capped at low confidence and can't become winners until they are attested with `new_entry.py verify <id> --by @handle`. **Partial:** that attestation is recorded, but the engine can't confirm that a second person checked. It only refuses the decision owner's own handle. Concluding before `min_days` counts as peeking and is rejected. | `gtm/experiments/prereg.py`, `gtm/experiments/provenance.py`, `gtm/experiments/entries.py`, `scripts/snapshot.py` |
| **Supply-chain compromise** (Actions, pip, npm) | Python dependencies are pinned by hash (a customer's install uses `requirements-runtime.txt`). In the engine's own repository every GitHub Action is pinned by commit SHA, including the Claude Code action in the optional digest template. Dependabot watches that repository. Hooks use only the standard library. Generated repositories install nothing. | `requirements-runtime.txt`; in the engine's repository, `requirements.txt`, `.github/workflows/` and `.github/dependabot.yml` |
| **Loss of data** | Everything is plain files in git. An operator who uses GitHub pushes the home and shared brain to their own private GitHub, and each workspace to the company's. **Partial:** nothing is pushed for a business without a repository, so a backup of the computer is its only protection, and gtm doesn't check that there is one. gtm has no backup command. Every automated run is one commit per repository and can be undone with `gtm undo`. Releases are tags and are never moved. | `gtm/brain/loop.py`, `gtm/brain/release.py` |
| **A former company's data lingering after offboarding** | `gtm offboard` withdraws the company's evidence from the shared brain by default and tags a release. It then deletes the keychain key, the local workspace, plugin state, captures, audit lines, the review workspace copy and Claude Code's history of the workspace. It refuses while a Claude Code session runs there, and prints a receipt that lists anything still on the computer. | `gtm/offboarding/offboard.py`, `gtm/offboarding/claude_history.py`, [runbooks/client-offboarding.md](runbooks/client-offboarding.md) |

### What the guard is, and isn't

The guard inspects each tool call by pattern. For file tools (Read, Write, Edit) the check is exact. For shell commands (G8) it is **heuristic**. It splits compound commands, follows `cd`, expands the variables it knows, looks inside `bash -c` and `eval`, and asks or denies when it can't tell what a command does. That raises the bar a long way for a confused or manipulated session. It doesn't prove a negative, and it isn't a sandbox against the operator or against a program the operator approves. Claude Code's operating-system sandbox isn't turned on by the workspace template. Whether to turn it on is an open decision for the owner.

The backstops behind the guard:
- repository separation (one company per repository and session);
- validation and the leak scan in the pre-commit hook, which Claude can't skip, and again before every release;
- the operator's sign-off on every release and every sending-tool change.

### Automated and outside processing

- **The two automated jobs** (`gtm loop`: the learning loop and the Friday digest) run on the operator's computer. They are deterministic, use no AI model, no network and no sending tool, and they push nothing.
- **`gtm leads check`** runs on the operator's computer, in a terminal. It reads a lead list, prints counts and row numbers only, and writes nothing. Its DNS lookups send domain names, never addresses, but the resolver can see and log which prospect domains were checked; `--offline` makes none.
- **Claude Code sessions** send what is worked on to Anthropic's model API under the operator's account. That includes plans, copy, aggregate numbers and tool responses. The data page ([YOUR_DATA.md](YOUR_DATA.md)) says so.
- **The optional GitHub digest** (`templates/github/shared-brain-digest.yml`, off unless the operator installs it) runs on GitHub once a week. It sends the shared brain's anonymized files to Anthropic through `anthropics/claude-code-action`, using an `ANTHROPIC_API_KEY` repository secret, and opens an issue (`contents: read`, `issues: write`). It never reads a company workspace. Use it only on a private repository.

### Audit trail

Every guard decision, including the ones that let a call through, appends one line to `~/.claude/plugins/data/gtm-gtm-platform/audit/<YYYY-MM>.jsonl` (the plugin's `${CLAUDE_PLUGIN_DATA}` folder). Each line has seven fields: time, operator, mode, client ref, tool, rule and decision. It records neither the tool's content or target nor the operator's answer to a prompt. Claude Code deletes plugin data when the plugin is uninstalled (D12). To keep the trail, copy those files somewhere safe; there's no export command.

## Controls and SOC 2 Common Criteria mapping

This mapping is **self-assessed for reference, not audited**. It lists the controls one person can run, so anyone who needs to can relate them to the Common Criteria.

| Area | Control in this engine |
|---|---|
| **Access (CC6)** | One repository per company, owned by the company. The operator's personal repositories (home, shared brain) are private. Company keys are held in the operator's keychain and loaded for one session. The review session can't write to its company copies (G3, and the copies are made read-only). No GitHub App. The only CI secret is the optional digest's `ANTHROPIC_API_KEY`, and it is scoped to the brain's repository. |
| **Change management (CC8)** | Every entry passes `validate.py` in the pre-commit hook (D18), which Claude can't skip (G8). Shared-brain changes arrive only through `gtm review` (a branch the operator reads) and `gtm release` (validated, tagged, with a changelog). Automated runs are tagged commits that `gtm undo` can revert. Branch protection is recommended on the GitHub copies ([ADMIN_GUIDE.md](ADMIN_GUIDE.md)). |
| **Monitoring (CC7)** | Guard audit stream, and each company's own chained log in `audit/` of its repository (`gtm audit`). `~/gtm/logs/loop.log` for scheduled runs, where companies appear by code, never by name. Weekly ops metrics in `report.json` (guard denials and asks, pull frequency). The Friday digest in each workspace. |
| **Secrets** | OS keychain (`keychain:`), with `op://`, `vault:` and `env:` as alternatives. One least-scope key per company, read-only where the tool allows. Rotation with `gtm key`. The `client_ref` salt lives in the keychain and is never needed to offboard a company registered with a ref (D20). |
| **Supply chain** | Hashed pip requirements, Actions pinned by SHA, Dependabot on the platform repository, a pinned Claude Code version in CI, standard-library-only hooks. |
| **Managed enforcement (optional)** | Claude Code managed settings can turn the plugin on and stop it being turned off ([ADMIN_GUIDE.md](ADMIN_GUIDE.md)). On a computer the operator administers, this only protects against mistakes; the operator could change it. |

## Data handling

- **No prospect-level data in any repository.** No names, emails, phone numbers or reply text. The guard (G6) and the validator reject email addresses and phone numbers that aren't on the placeholder allowlist. Names and reply text have no automated check: keeping them out is the operator's job, and the skills tell Claude never to write them.
- **Snapshots are aggregate counts per arm**, taken from the sending tool's own report. Raw captures stay outside every repository, in `~/.config/gtm/pulls/<company>/`. They are deleted once imported, after a day, or on offboarding.
- **Retention**: each workspace records `data_retention_days` (730 by default), the company's retention period for snapshots. The engine doesn't delete snapshots on a schedule, because the owner limited automation to the learning loop and the digest. There is no prune command yet either: validation re-checks every decision's results against its snapshots, so a snapshot can't simply be deleted. Snapshots hold only aggregate counts, never prospect data. A prune step that keeps results verifiable is not built yet.
- **The shared brain holds only anonymized lessons.** Evidence is identified by `client_ref` (a salted hash that can't be reversed without the salt) and by the decision id. The denylist blocks company names.
- **Claude Code's own history** (transcripts, file backups) stays on the operator's computer. Offboarding deletes it for the company's workspace. Session content is processed by Anthropic's model API (see above).

The plain-language version for a company the operator works for is [YOUR_DATA.md](YOUR_DATA.md); for a customer running it themselves, [CUSTOMER_GUIDE.md](CUSTOMER_GUIDE.md).

## Company offboarding

`gtm offboard <company-id>` is the one command. It refuses while Claude Code runs in the workspace or the review workspace. It warns about work not yet pushed to the company's GitHub, and asks the operator to type the company id. Then it:
1. withdraws all of the company's evidence from the shared brain and tags a release (always; there is no keep option), and deletes every unaccepted weekly review;
2. deletes the keychain key, including a copy saved by hand (the receipt says NOT COMPLETE if one is left);
3. commits the company's audit log in the workspace (it stays with the company once pushed), writes a copy of the workspace (without lead lists, spreadsheets, key files, exports and local settings, which it names) next to the data breakdown and reads it back, then deletes the local workspace, the plugin's state, the captures, the local audit lines, the review workspace copy and Claude Code's history of the workspace;
4. marks the company inactive (its names stay on the blocklist);
5. saves a receipt.

After that, accepting or collecting a review and undoing a learning-loop run refuse anything carrying the company's anonymous code. A company onboarded again gets a new code; its old codes stay blocked and its tests from before are never read.

The receipt is truthful: anything it couldn't remove is listed under "Still on this computer". Step by step: [runbooks/client-offboarding.md](runbooks/client-offboarding.md).

## Reporting a vulnerability

The engine has one maintainer. Report a security problem privately to them: customers through the support contact in their agreement, anyone with access to the repository through a private security advisory (Security > Advisories > Report a vulnerability). Don't post it publicly. If the problem exposed a key or a company's data, follow [runbooks/key-leak.md](runbooks/key-leak.md) or [runbooks/cross-client-leak.md](runbooks/cross-client-leak.md) first.

## Guard rules

When Claude is refused, the message names one of these rules. "Company" means a company session (`gtm start`) and "review" means `gtm review`. Platform mode (working on `gtm-platform` itself) lets everything through except the sending tool.

| Rule | What it checks | Company | Review | What to do |
|---|---|---|---|---|
| G0 | Bad input to the guard (including a built-in tool call whose command, path or text field is missing or not text; in every mode), or an error inside it | deny | deny | Retry. If it repeats, it's a bug: report it. If every call of one tool is refused as "Malformed hook input" after a Claude Code update (the tool's input changed shape), go back to the version gtm was tested with (`claude --version`; CI validates with 2.1.332) until gtm is updated. `claude plugin disable gtm@gtm-platform` turns off every check, so never do that in a company workspace. |
| G1 | A path outside the workspace (reading the plugin's own files is fine) | deny | deny | Work inside the workspace. |
| G2 | Writes into `shared/`, the workspace's copy of the brain | deny | allowed | Brain changes go through `gtm review`. |
| G3 | Writes into `clients/`, the company copies | n/a | deny | Copies are read-only evidence. |
| G4 | Hand edits to `results:`, `prereg_hash`, `snapshots/`, `index.json` | deny | deny | Use `new_entry.py`, `snapshot.py`, `sending_import.py`, `build_index.py`. |
| G5 | Writes to `.claude/`, `.mcp.json`, `CODEOWNERS`, `.github/`, the sending adapter | ask | deny | Approve only if you asked for that change. |
| G6 | An email address or phone number that isn't a placeholder | deny | deny | Use a placeholder such as `{{first_name}}` or `example.com`. |
| G7 | A registered company's name in shared-brain content | n/a | deny | Describe the company by segment, never by name. |
| G8 | Shell commands: paths outside the workspace, writes to protected paths, network tools, programs it can't inspect, `git push`, skipping the pre-commit check | ask or deny | deny | Read the reason. Approve only commands you understand. |
| G9 | The sending tool without a valid company, key or project server | deny | deny | Start the session with `gtm start <company-id>`. |
| G10 | A sending-tool call that isn't a declared read | ask | deny | Read the tool, company and target in the prompt before approving. |
| G11 | A declared read tool (`connectors.sending.read_tools`) | allow | deny | Nothing. |
| G12 | An MCP server not in `allowed_mcp_servers` | ask | deny | Approve only servers you added on purpose. |
| G13 | `WebFetch` to a domain not in `webfetch_allowed_domains`; `WebSearch` in review | ask | deny | Add the domain to the brain's config if you use it often. |
| G14 | The sending key in a tool input, or a command that reads the environment or a password store | deny | deny | Nothing needs the key except the sending tool itself. |
