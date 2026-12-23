# Implementation notes

Confirmed mechanics, deviations from the build spec, and open TODOs. Where the Claude Code docs disagree with the spec, the docs win and the deviation is logged here (spec §0.2).

## Phase 0: confirmed mechanics

Checked on 2026-11-25 against the live Claude Code docs (code.claude.com/docs/en: hooks, skills, plugins, plugins-reference, plugin-marketplaces, plugins/marketplace-reference, plugins/host-marketplace, settings-reference, managed-settings, mcp, headless, cli-reference, github-actions, tools-reference, env-vars).

None of the deviations below changes the architecture. D1, G-1 and G-2 were decided on 2026-11-25.

Minimum Claude Code version implied by the features used: **v2.1.332**. Pin it in CI and set `plugin.json` `engines: { "claude-code": ">=2.1.332" }` (the `engines` field needs v2.1.323+).

### 0.1 Plugin structure
- Manifest at `.claude-plugin/plugin.json`; only `name` is required. `gtm` is not a reserved name.
- Default locations: `skills/<name>/SKILL.md`, `hooks/hooks.json`, `.mcp.json`, `bin/`. `hooks/hooks.json` loads automatically, so don't also list it under `hooks` in `plugin.json` (it would load twice).
- `version` in `plugin.json` pins users until it changes and wins over the marketplace entry's version.
- A `CLAUDE.md` at the plugin root is not loaded; instructions go in skills.
- Private marketplace: Claude Code runs non-interactive `git` with the machine's existing credentials (SSH key in agent, or stored HTTPS credential, e.g. `gh auth setup-git`). No token field exists. `CLAUDE_CODE_PLUGIN_PREFER_HTTPS=1` skips the SSH probe. CI runners need the App token configured as a git credential.

### 0.2 Plugin env vars
| Var | Value | Available in |
|---|---|---|
| `CLAUDE_PLUGIN_ROOT` | installed version's dir; changes on update, never write state here | hook `command`/`args` and process env; skill body; skill `allowed-tools` |
| `CLAUDE_PLUGIN_DATA` | `~/.claude/plugins/data/<sanitized plugin id>/`; survives updates | same |
| `CLAUDE_PROJECT_DIR` | project root | hook command/args and env; skill body |

- None of these are in the env of commands Claude runs through Bash. Skills must write `${CLAUDE_PLUGIN_ROOT}/scripts/...` literally in the SKILL.md body; Claude Code substitutes it on load.
- `CLAUDE_PLUGIN_DATA` is **deleted on uninstall** by default (D12).

### 0.3 Hooks
- Spec §6 registration shape is right (event → `[{matcher, hooks:[{type:"command", ...}]}]`).
- Use **exec form**: `"command": "python3", "args": ["${CLAUDE_PLUGIN_ROOT}/hooks/guard.py"]`. No quoting problems; `claude plugin validate` warns on unquoted shell-form paths.
- Print exactly one JSON object on stdout and exit 0. Nothing else on stdout.
  - PreToolUse: `hookSpecificOutput.{hookEventName:"PreToolUse", permissionDecision: allow|deny|ask|defer, permissionDecisionReason}`. Top-level `decision/reason` is deprecated for this event. Across hooks: deny > defer > ask > allow. Settings deny/ask rules still apply after an allow.
  - SessionStart / PostToolUse: `hookSpecificOutput.additionalContext`.
  - Stop: `decision:"block"` + `reason`, or `hookSpecificOutput.additionalContext` (continues the turn without a "hook error" label).
- `additionalContext` cap: 10,000 chars per field (spec's 2,500 budget fits). Docs advise factual statements, not imperative instructions, which can trip prompt-injection defenses.
- Exit 2 blocks (stderr = reason). Other non-zero exits are non-blocking **unless** `onFailure: "block"`.
- **Fail-closed on timeout exists:** `"onFailure": "block"` (v2.1.295+) blocks on can't-start, exit other than 0/2, timeout, and invalid JSON.
- In `-p` runs, `ask` with nobody to answer is denied.
- MCP calls carry `mcp_server: {name, source}` in hook input (v2.1.274+). Docs say base trust on `source`, not the tool-name prefix.

### 0.4 Skills
- Plugin skills are `/gtm:<name>` (frontmatter `name` or directory name).
- `description` + `when_to_use` truncated at **1,536** chars combined (matches spec).
- `disable-model-invocation: true` hides the description and blocks auto-invocation; a user or a `-p` prompt can still run `/gtm:friday-review`.
- `allowed-tools`: space/comma string or YAML list; grant lasts for the invoking turn; plugin vars expand inside it.
- No frontmatter for "invocable after consent" (`crystallize`): model-invocable, with the consent rule in the body.

### 0.5 Headless invocation of a plugin skill
- `claude -p "/gtm:friday-review"` works (user-invoked skills expand in `-p`).
- **Never `--bare`**: bare mode doesn't run plugin hooks, so the guard would be off. Docs say bare will become the `-p` default in a future release, hence the CLI pin plus the CI check below.
- Flags: `--permission-mode dontAsk --permission-prompts none --max-turns N --max-budget-usd X --output-format stream-json`, with `CLAUDE_CODE_SYNC_PLUGIN_INSTALL=1` so the plugin installs before turn one.
- A headless job that loads the plugin should fail if the `system/init` event has `plugin_errors` or lacks `gtm` in `plugins`. Not built: no shipped job loads the plugin headlessly (the optional digest workflow reads only the brain's files, without the plugin), so there is nothing to check yet.
- Alternative: `anthropics/claude-code-action@v1` (pin by SHA) with `plugin_marketplaces`, `plugins: gtm@gtm-platform`, `prompt: "/gtm:friday-review"`, `claude_args`.

### 0.6 Managed settings (ADMIN_GUIDE.md, optional)
- File: `/Library/Application Support/ClaudeCode/managed-settings.json` (macOS), `/etc/claude-code/managed-settings.json` (Linux); drop-ins in `managed-settings.d/`; MDM profiles also work.
- `extraKnownMarketplaces` (register the private marketplace) + `enabledPlugins: {"gtm@gtm-platform": true}` (force-enable).
- `allowManagedHooksOnly: true` runs only managed hooks plus hooks of force-enabled plugins (matched on full `plugin@marketplace`). That is the "users can't turn off the gtm hooks" control.
- `strictKnownMarketplaces` limits which marketplaces users can add. `allowedMcpServers` + `allowManagedMcpServerAllowlistOnly` are a native MCP allowlist (G-2).

### 0.7 `.mcp.json` env expansion
- `${VAR}` / `${VAR:-default}` expand in a remote server's `url` and `headers`. A missing var stays as literal text with a warning, so G9's key check is still needed.
- The sending server doesn't use `${VAR}` expansion for its key any more (audit H4, 17 Dec 2026): it uses `headersHelper`. Claude Code runs a project server's helper in the project directory, only after the workspace trust dialog, re-runs it on 401/403, gives up after 10 seconds, sets `CLAUDE_CODE_MCP_SERVER_NAME`, and removes every variable named like a credential (KEY, TOKEN, SECRET, PASSWORD, AUTH) from its environment (code.claude.com/docs/en/mcp, "Use dynamic headers for custom authentication", read 18 Dec 2026). That removal means a 1Password service-account token or `VAULT_TOKEN` in the environment doesn't reach the helper: use the 1Password app's CLI sign-in or Vault's token file. It can only be confirmed against a live server: `/mcp` in the session shows `sending` connected, and a 401 means the key is wrong.
- A project `.mcp.json` server needs the operator to accept the workspace trust dialog once; `enabledMcpjsonServers` committed in `.claude/settings.json` is ignored until then. `-p` runs skip trust and connect project servers, so the review workspace must contain no `.mcp.json`.

### 0.8 Sending-tool MCP server (vendor-neutral, D24)
- The platform names no sending tool. A company's tool is connected as one remote MCP server named `sending` in the workspace's `.mcp.json`, with header auth only; a key in the URL is never used, because URLs end up in logs.
- The key never reaches the session. `gtm connect <id> <mcp-url> [--header NAME] [--scheme WORD|none]` (or `gtm onboard --mcp-url`) writes the workspace's `.mcp.json`; Claude Code runs the helper when it connects, and the helper reads the company's `connectors.sending.secret_ref` and prints the header (default `Authorization: Bearer <key>`):
  ```json
  { "mcpServers": { "sending": { "type": "http", "url": "https://<the tool's MCP address>",
      "headersHelper": "/path/to/engine/cli/gtm mcp-headers Authorization Bearer" } } }
  ```
  The helper refuses unless `CLAUDE_CODE_MCP_SERVER_NAME` is `sending`, `GTM_SENDING_KEY_FP` is absent (Claude Code strips it from a project helper; a command in the session has it), the working directory has a `client.json` and `GTM_CLIENT` matches it. `gtm start` passes `GTM_SENDING_KEY_FP` (length in bytes and SHA-256 of the key) so G14 and the secret scan can find the key in text, and rewrites a `.mcp.json` written the old `${GTM_SENDING_KEY}` way (`bootstrap.py upgrade-mcp`).
  The URL must be https with no credentials, query or fragment. The assistant can't write `.mcp.json` (G5 protects it), so connecting is always the operator's command.
- A local sending tool (an MCP server on the operator's computer, over stdio) is connected with `gtm connect <id> /absolute/path`. Symlinks are resolved and the real path is stored, so the file that runs is the one that was checked. It must be an executable outside the workspace and the engine (G1/G8 keep the assistant from editing files there); inside either, the assistant could rewrite a program that holds the key. Both paths may hold only `[A-Za-z0-9 ._~/+@-]` with no `/../`: that keeps out `${...}` expansions, quotes, queries and line breaks, not a key-like file name. It takes no arguments; `gtm sending-server` reads the key and starts it with the key as `GTM_SENDING_KEY` in its own environment:
  ```json
  { "mcpServers": { "sending": { "type": "stdio", "command": "/path/to/engine/cli/gtm",
      "args": ["sending-server", "/Users/you/tools/sending-bridge"] } } }
  ```
- `.mcp.json` is committed, so a local path (with the operator's user name) goes into the company's repo, and the connection works only on that computer.
- Changing the sending server (type, URL or command) clears `read_tools` and `metrics_tools`, since they were declared for the old server.
- shortcut: the program is checked once, at connect; nothing pins its bytes, its interpreter or its libraries. Upgrade with a sha256 pin re-checked by `gtm start`, and a guard rule on `gtm connect` from inside a session.
- The guard never infers what a tool does from its name (D15): only tools listed in `connectors.sending.read_tools` run without a prompt.
- The connector still uses capped, jittered 429 backoff whatever the tool documents.

### Phase 0 deviations
| # | Spec | Docs | Plan |
|---|---|---|---|
| D1 (decided 2026-11-25) | `bin/gtm` operator CLI at plugin root | A plugin's `bin/` goes on **Claude's Bash PATH**, and claude.ai/Cowork refuse to install a plugin with a top-level `bin/` | **Decided:** move to `cli/gtm`, installed on the operator's PATH by a small install script |
| D2 | Guard fail-closed "if an option exists" | `onFailure: "block"` exists | Set on guard only; guard also prints deny JSON on exception |
| D3 | Matcher relies on `Grep`/`Glob` | On macOS/Linux these tools are **off by default**; searches arrive as `Bash` (`find`/`grep`) | G1/G8 parse path args of `find`/`grep`/`rg` in Bash |
| D4 | `Read\|...\|mcp__.*` | Any non-word char makes it an **unanchored regex** (`Read` matches `ReadMcpResourceTool`) | `^(Read\|Grep\|Glob\|Edit\|Write\|MultiEdit\|NotebookEdit\|Bash\|PowerShell\|Monitor\|WebFetch\|WebSearch\|ReadMcpResourceTool\|ListMcpResourcesTool)$\|^mcp__.*` |
| D5 | Missing tools | `PowerShell`, `Monitor`, `WebSearch`, MCP resource tools exist; `MultiEdit` is legacy | Add (D4); MCP resource tools count as MCP for G9 to G12 |
| D6 | SessionStart `startup\|resume\|clear\|compact` | New source `fork` | Add `fork` |
| D7 | Stop: "documented headless signal" | **None documented** | Exit when `GTM_MODE=review`, `GTM_HEADLESS=1` (for the operator's own `claude -p` scripts), or `CI`/`GITHUB_ACTIONS` set. The only shipped headless run, the digest workflow, is covered by `GITHUB_ACTIONS` |
| D8 | Stop returns `decision: block` | `additionalContext` is the documented non-error continue | Use it; still honor `stop_hook_active` |
| D9 | "Offer the operator /gtm:crystallize…" | Context should be factual | "Workflow '<name>' has completed 5 times for this client. /gtm:crystallize can turn it into a skill if the operator agrees." |
| D10 | `allowed-tools: … Bash(python3 scripts/*)` | Scripts live in the plugin, not the review workspace | `Bash(python3 ${CLAUDE_PLUGIN_ROOT}/scripts/*)` |
| D11 | Headless with minimal permissions | `--bare` disables plugin hooks | Never `--bare`; pin CLI. No shipped job runs the plugin headlessly, so no `plugin_errors` check is needed yet |
| D12 | Audit in `${CLAUDE_PLUGIN_DATA}/audit` | Deleted on uninstall | Keep; webhook/export is the durable record; note in SECURITY.md |
| D13 | Guard is the only path/web control | Native: `permissions.blockReadsOutsideWorkingDirectories`, `blockWritesOutsideWorkingDirectories` (also refuses writes to settings files), `WebFetch(domain:…)` rules, Bash sandbox | Add to client template `.claude/settings.json` as a layer under the guard |
| D14 | Sending tool trusted by tool name | Trust `mcp_server.source` | G9 to G12 require source `project` for `sending` |
| D15 | G10 verb regex; G11 allows reads | A name says nothing reliable about what a tool does (`get_or_create_contact` writes) | G11 allows only the exact tools a workspace declares in `connectors.sending.read_tools`; every other sending-tool call asks (G10); names mentioning API keys, credentials, OAuth or webhooks are always denied, even if declared |
| D16 | Agency topology: admins, central review runner with a GitHub App, maintainer approvals | Personal use across employers (owner decision, 2026-11-25) | Personal home + shared brain; company workspaces on company GitHub; opt-in sharing; local review; offboarding withdraws by default (Phase 4 notes) |
| D17 | `shared/` is a submodule pinned to a tag; Dependabot bumps it | A submodule links the company repo to a private personal repo it can't read | Git-ignored local clone pinned by `SHARED_VERSION`; `gtm sync` |
| D18 | Generated repos run CI and pre-commit | Company CI can't install the private platform; pre-commit isn't an approved tool | `.githooks/pre-commit` running `gtm validate` |
| D19 | `secret_ref` is `op://`, `vault:` or `env:` | "As simple as adding or removing an API key" (owner, 2026-11-25) | Adds `keychain:<item>`; `gtm onboard`/`gtm key` store keys without argv exposure. Since audit H4 (17 Dec 2026) `env:` is refused for the sending key, because it leaves the key in the shell that starts the session; it still works for the client-reference salt |
| D20 | Offboarding computes `client_ref` with the salt in the review runner | A lost salt would block a withdrawal | `client_ref` recorded in the registry at onboarding |
| D21 | New client starts `paused` until the interview | One-command onboarding | Created `active` with required fields; interview optional |
| D24 | §11 names one specific sending vendor for MCP, connector and skill | Owner decision (2026-11-25): the platform is built zero to one on the owner's own playbook and names no vendor | One MCP server named `sending` connected by `gtm connect`, key `GTM_SENDING_KEY` from `connectors.sending.secret_ref`, declared reads (D15), skill `sending-tool`, definitions from the shared brain's measurement standard; a test bans vendor names by digest. Contract `sending/1` with a per-company adapter, below |

### Phase 0 spec gaps
- **G-1 (resolved 2026-11-25) "Same as v1" with no v1.** The owner confirmed v2 is the only spec. §3.7 and §6.3 are now defined in the addenda below.
- **G-2 (decided 2026-11-25) `allowed_mcp_servers` missing from §5.** Decided: add `"allowed_mcp_servers": ["sending"]` in `gtm.json`, mirrored by managed `allowedMcpServers`.
- **G-3 WebFetch allowlist source.** G13 names no list. Proposed `gtm.json.webfetch_allowed_domains`, mirrored as `WebFetch(domain:…)` allow rules.
- **G-4 `client.json` min plugin version.** §7.1 checks it; §3.1 example lacks it. Proposed `"min_plugin_version"`.
- **G-5 Audit `operator`.** Source unspecified. Proposed `GTM_OPERATOR` set by `gtm start` from the GitHub handle.
- **G-6 (superseded 2026-11-25) vendor discovery.** The platform is vendor-neutral (D24); there is no vendor-specific discovery step.

### Phase 0 spec addenda (G-1 resolved 2026-11-25: v2 is the only spec, so these replace "same as v1")

#### A1. Playbook schema (§3.7)
One file per playbook. Client raw: `playbooks/<channel>/pb-YYYYMMDD-<slug>-<rand4>.yaml` in the client repo. Shared anonymized: `playbooks/<channel>/` in `gtm-shared-brain`. Same schema; `scope` tells them apart.

```yaml
schema_version: 1
id: pb-20261121-audit-trigger-3step-m4k8
title: "3-step audit-trigger sequence for technical buyers"
scope: client                # client | shared
status: active               # draft | active | retired   (shared adds: candidate | deprecated)
channel: email
connector: sending
connector_version: "1.0.0"
source:                      # client: refs only. shared: client_ref list, no campaign refs
  campaign_ref: camp-7f3a91c2       # client scope only; removed by anonymize.py
  decision_refs: [dec-20261104-question-subjects-k2p9]
  client_refs: []                  # shared scope only (HMAC refs)
applies_to: { verticals: [], personas: [], company_sizes: [], offer_types: [], geos: [] }
pattern_keys: [angle.trigger_event, subject_line.question, cta.soft_interest]
lessons_applied: []          # shared lesson ids
sequence:
  - step: 1
    delay_days: 0            # days after previous step (step 1 = 0)
    send_window: { days: [mon, tue, wed, thu], local_start: "08:00", local_end: "11:00" }   # optional
    variants:
      - id: A
        subject: "{{trigger_event}} at {{company}}?"          # shared: {{placeholders}} only
        body_template_ref: bodies/step1-A.md                  # client: path in repo; shared: inline `body_template`
        pattern_keys: [subject_line.question]
        winner: true                                          # set from a concluded decision only
    stop_on: [reply, bounce, unsubscribe]
  - step: 2
    delay_days: 3
    variants: [ { id: A, subject: null, body_template_ref: bodies/step2-A.md, thread_reply: true } ]
deliverability:              # aggregate settings, no mailbox identities
  daily_cap_per_inbox: 30
  warmup_required: true
  tracking: { opens: false, links: false }
compliance:                  # required; compliance.py fails shared playbooks without it
  opt_out_mechanism: true
  physical_address: true
  suppression_honored: true
  tracking: { opens: false, links: false }
performance_refs: [snap-20261121T2104Z-sending-camp7f3]   # client only; shared gets effect_range from lessons
created: 2026-11-21
updated: 2026-11-21
```
Rules:
- `normalize_playbook(campaign)` builds the client version from connector output: structure, delays, variant ids, subjects and bodies saved to `bodies/` in the client repo. Never lead data or reply text.
- `anonymize.py` builds the shared version: drops `campaign_ref`, `performance_refs` and `body_template_ref`, turns client refs into `client_refs`, replaces names, domains, products and numbers that identify the client with `{{placeholders}}`, and inlines a generalized `body_template`. It refuses any text that matches the denylist or PII patterns.
- `compliance.tracking` must equal `deliverability.tracking`, and opens/links must be false in shared playbooks (in line with spec §4: opens are never a metric).
- Only `friday-review` writes shared playbooks, and only behind a winning decision (spec §10.3 step 6).

#### A2. Workflow counter (§6.3)
`hooks/workflows.json` holds named, ordered signatures. Tool names are regexes, so a signature doesn't depend on any product's tool names.

```json
{
  "schema_version": 1,
  "window": { "max_calls": 40, "max_minutes": 120 },
  "suggest_after": 5,
  "workflows": [
    {
      "id": "weekly-metrics-pull",
      "name": "Pull campaign metrics and snapshot them",
      "steps": [
        { "tool": "^mcp__sending__" },
        { "tool": "^Bash$", "input_match": { "command": "scripts/snapshot\\.py" } }
      ],
      "allow_gaps": true
    }
  ],
  "ngram": { "min_len": 3, "max_len": 6, "min_repeats": 5, "ignore_tools": ["^Read$", "^Grep$", "^Glob$", "^TaskUpdate$"] }
}
```
Algorithm (`workflow_counter.py`, PostToolUse, stdlib only, under 200 ms):
1. Load state `${CLAUDE_PLUGIN_DATA}/workflow/<client_ref>.json`: a ring buffer of the last 40 `{ts, tool, input_digest}` entries (`input_digest` is a short hash of the matched `input_match` fields; never raw content), per-workflow completion counts, `suggested` flags, and the `session_id` that last got a suggestion.
2. Append the current call, then drop entries older than 120 minutes or beyond 40 calls.
3. For each signature, match the steps in order as a subsequence of the buffer (gaps allowed when `allow_gaps`). A run counts once: when the last step matches, increment the count and record the index of the last matched entry so the same calls can't complete it twice.
4. When the count reaches `suggest_after`, `suggested` is false, and this session hasn't had a suggestion yet: return `additionalContext` (factual phrasing, per D9) and set both flags.
5. N-gram mining for unknown repeats: count tool-name sequences of length 3 to 6 in the buffer, ignoring `ignore_tools`. A sequence seen `min_repeats` times that matches no signature is suggested as "unnamed workflow: A → B → C", with the same once-per-session rule. Its state key is the hash of the sequence.
6. Append an audit line `{rule_id: "WF", workflow_id, count}` for the weekly ops metrics.
7. Write state atomically (temp file + `os.replace`) under an advisory lock (`fcntl.flock`) so parallel hooks don't corrupt it. Any error: exit 0 silently (fail open).

Tests (acceptance #10): 5 runs give exactly one suggestion; the 6th gives none; interleaved noise calls still count; a run spread over more than 120 minutes doesn't count; one set of calls never counts twice; a new session after a suggestion stays silent for that workflow.

#### A3. Other gaps closed
- G-2: `gtm.json` gets `"allowed_mcp_servers": ["sending"]`.
- G-3: `gtm.json` gets `"webfetch_allowed_domains": ["code.claude.com"]`, mirrored as `WebFetch(domain:…)` allow rules in the client template.
- G-4: `client.json` gets an optional `"min_plugin_version": "1.0.0"`.
- G-5: `gtm start` exports `GTM_OPERATOR` (the GitHub handle from `gh api user` or `git config github.user`). Audit lines use it, or `"unknown"`. With neither set, on a terminal `gtm start` (and the `gtm onboard` owner question) asks once and saves the answer as `github.user` in the global git config.

### Phase 0 open TODOs
- Phase 3: Bash path parsing for embedded `find`/`grep` (D3).
- Phase 9: acceptance test 15 evidence. Done; see Phase 9 below.

## Phase 1: skeleton

Checked against code.claude.com/docs/en/plugins, /plugin-marketplaces and the plugin manifest reference on 2026-11-25, and validated with `claude plugin validate` (Claude Code 2.1.332).

- `.claude-plugin/plugin.json`: only `name` is required. We set `name: gtm`, so skills are invoked as `/gtm:<skill>`. Component paths are left to the default layout (`skills/<name>/SKILL.md`, `hooks/hooks.json`), so the manifest lists none.
- `.claude-plugin/marketplace.json`: requires `name`, `owner` (object with `name`) and `plugins`. The plugin lives at the repo root, so its entry uses `"source": "./"`. The marketplace is named `gtm-platform`, which is not reserved. Install id: `gtm@gtm-platform`.
- Version is kept in two places (`plugin.json` and the marketplace entry). CI fails if they differ, or if a `v*` tag doesn't match.
- The operator CLI lives at `cli/gtm`, not `bin/gtm` (D1). `cli/install.sh` symlinks it into `~/.local/bin` (or `--prefix DIR`) after checking for Python 3.11+, and `--uninstall` removes only its own link. `cli/gtm` resolves its symlink to find `plugin.json`.
- `plugin.json` declares `engines.claude-code: >=2.1.332`.
- `hooks/workflows.json` follows addendum A2.
- `hooks/hooks.json` ships with an empty `hooks` object until Phase 3; skills ship as stubs until Phase 4.
- `requirements.txt` is compiled from `requirements.in` with `uv pip compile --python-version 3.11 --generate-hashes`, and verified with `pip install --require-hashes --no-deps` on Python 3.11. Hooks stay stdlib-only; the pins serve scripts, tests and CI. email-validator (with dnspython and idna) is the one runtime library added for `gtm leads check`; only `gtm/sending/leads.py` imports it, so other commands run without it. Hypothesis (property tests) and SciPy with NumPy (the answer key for the stats math) are test-only: nothing in `gtm/` or `hooks/` imports them, and `tests/test_prop_support.py` fails if anything does. SciPy is held at the newest release that still supports Python 3.11 (1.17.x), so one pin serves 3.11 to 3.13.
- CI pins every third-party action to a full commit SHA (tag in a trailing comment) and uses `contents: read` except for the release job.

### Deviations
- None so far.

### Open TODOs
- Replace `@dontaxbernard` in `CODEOWNERS` with org teams once they exist (ADMIN_GUIDE).
- Acceptance test 15 evidence: see Phase 9.

## Phase 2: deterministic core

Delivered: `gtm/` (schemas, `stats`, `prereg`, `provenance`, `compliance`, `anonymize`, `index`, `efficacy`, `validation`, `entries`, `snapshots`, `leaks`, `config`, `util`), thin CLIs in `scripts/` (`validate.py`, `new_entry.py`, `snapshot.py`, `build_index.py`, `scan_leaks.py`), and `tests/` (unit tests plus fixtures for three fictional clients on `.test` domains). Module map and the `index.json` contract: `gtm/README.md`. Lint, type-check and test config live in `pyproject.toml` (ruff with E/F/W/I/B/UP/SIM/RUF at 120 columns, mypy `strict`, branch coverage on `gtm/`).

Verified on Python 3.11, 3.12 and 3.13: all tests pass, ruff and `mypy --strict gtm` are clean, and line+branch coverage on `gtm/` is 98%. Stats results are byte-identical across the three interpreters.

### Design decisions (spec silent or ambiguous)
- **Sampler.** `stats.py` draws Beta variates with its own Marsaglia-Tsang gamma sampler on top of `random.Random(20261121).random()`, whose output is stable across Python versions. `random.betavariate` is not guaranteed stable, and `results` must be recomputable by CI forever (§3.8.2). Draw order: arms in pre-registered order, 40,000 each, one stream. Since `gtm.stats/2` the draws give only the lift interval and, with three or more arms, the chance each arm is best; `p_beat` is exact (Evan Miller's closed form), because 40,000 draws were off by up to 0.004 and flipped a call at the 0.90 bar (audit 2026-12-17). A stored result is re-checked with the engine it names (`provenance.recorded_engine`), so results concluded under `gtm.stats/1` still verify.
- **Expected values in tests** come from the closed-form P(B > A) for Beta posteriors and grid integration for P(best), not from the sampler itself.
- **Confidence tier** uses directional certainty `max(p_beat, 1 - p_beat)` so a clear loss can be `high` confidence (anti-patterns inherit it). Tier sample floors apply to the smaller of the two compared arms (the control and the judged treatment). `insufficient` when either of them has fewer than `min_positive_events_per_arm` positive events. Other treatments don't count: their samples say nothing about this comparison (before 10 Dec 2026 the minimums were taken over every arm, so a third arm with few replies lowered the confidence of a call it wasn't part of).
- **Which treatment is judged.** The strongest treatment by `p_beat` among those that pass guardrails; if none pass, the outcome is `loss` and `guardrails_ok: false`. Results always list every treatment under `results.treatments`, plus `p_best` per arm.
- **Guardrail denominators.** Bounce rate = bounces / contacted (falls back to delivered + bounces). Spam complaint and unsubscribe rates = count / delivered. That is email. LinkedIn and phone have one guardrail, unsubscribes (people who asked to stop), out of accepted connection requests and connects (`CHANNEL_GUARDRAILS`, engine `gtm.stats/3`). A test's guardrails follow its primary metric, and a result from an older engine is still re-checked with email's.
- **Early conclusion.** A guardrail breach lifts the peeking block only when every treatment breaches (the analysis reports `guardrails_ok: false`), and the outcome is then `loss`. A breach on the control alone cannot end a test early; abandon it instead. Numbers pulled before `min_days` had passed also count as peeking, even if `conclude` runs later, and every snapshot must be for the decision's channel. *(Tightened in the phase 0-5 verification pass.)*
- **What the hash covers.** `prereg_hash` covers the prereg block plus the decision's `type` and `channel`, so an experiment can't be turned into a strategy decision to skip its checks. A non-experiment decision may not carry experiment fields, and every running or concluded decision must be locked.
- **Seals are not signatures.** A sha256 seal on a snapshot or pre-registration catches careless or accidental edits, but anyone can recompute it. Real tamper evidence comes from git history (every change is a reviewed commit) and the guard (G4 refuses hand edits to computed fields). `--now`, the fake clock the tests use, works only when `GTM_TEST_CLOCK=1`, and the guard refuses commands that name that variable.
- **Winners are copies.** A winner's `channel`, `lift`, `validation_level` and `segment` must equal its decision's, and a decision has at most one winner.
- **Thin wins.** Efficacy counts a win below `min_confidence` as inconclusive. A control with zero positive events adds a `results.warnings` entry, since relative lift is undefined.
- **`validation_level`** follows the primary metric: `positive_reply_rate` → leading, `meetings_per_1k` → meetings, `opportunities_per_1k` → pipeline, `closed_won_per_1k` → revenue.
- **Rounding.** Every float in `results` is rounded to 4 decimals so YAML round-trips compare exactly.
- **New decision fields.** `concluded_at` (timestamp used for the after-the-fact peeking check) and `abandon_reason`. `new_entry.py verify <id> --by @handle` records the second-person check for manual provenance and recomputes results; the verifier must differ from the owner.
- **Abandoning a planned experiment** locks its design first so the abandoned design stays on record.
- **Experiments require at least one `pattern_keys` entry**, otherwise the result can never feed the learning loop.
- **Shared entries.** `status` also accepts `seed` (§0.2 "mark seed content `status: seed`"). An `active` lesson/pattern/anti-pattern must pass `promotion.scope_problems`: evidence from `min_clients_segment` (segment) or `min_clients_universal` (universal) distinct `client_ref`s, each at `min_confidence` or better, all pointing the same way as `polarity`; universal scope also needs a vertical on every item, `min_verticals_universal` verticals, and an effect range within `max_effect_ratio`. `confidence` must equal the weakest evidence and `effect_range_relative` the evidence's range. An `active`/`candidate` mechanism must contain `{{placeholders}}`.
- **Snapshot ids.** `snap-YYYYMMDDTHHMMZ-<source>-<ref>` where `<ref>` is the first 7 alphanumerics of `campaign_ref` (matches the §3.2 example). Snapshots are immutable; `store` refuses to overwrite.
- **Playbooks** follow addendum A1: YAML at `playbooks/<channel>/<id>.yaml`. `compliance.tracking` must equal `deliverability.tracking`; shared playbooks must not track opens or links and must not carry `campaign_ref`, `performance_refs` or `body_template_ref`.
- **Leak heuristics.** Emails and formatted phone numbers are PII unless they use `example.com/.org/.net`, a `.test/.example/.invalid/.localhost` domain, a `{{…}}` local part, or a 555-01xx number. Key-like secrets: known prefixes (`sk-`, `ghp_`, `github_pat_`, `xox?-`, `AKIA`, PEM headers) or a 24+ character token mixing upper, lower and digits with Shannon entropy ≥ 3.5. Hex digests, GTM entry ids and hyphen/slash-structured identifiers are excluded. Findings are printed redacted. Like G8, these are heuristics; access control and CI are the backstops.
- **Index freshness** is a byte-equal rebuild. `index.json` holds no timestamps and carries `source_digest`.
- **Config** adds `allowed_mcp_servers` and `webfetch_allowed_domains` (A3) to the schema and to `DEFAULT_CONFIG`.

### Deviations
- None from the spec's mechanics. The additions above fill gaps.

## Phase 3: hooks and operator CLI

Delivered: `hooks/common.py`, `guard.py` (PreToolUse, G1 to G13), `session_start.py`, `workflow_counter.py` (A2), `review_nudge.py`, the full `hooks/hooks.json` registration, `cli/gtm` (`start`, `status`, `validate`), recorded hook-input fixtures in `tests/fixtures/hooks/`, and `tests/test_hooks.py` + `tests/test_cli.py`. `claude plugin validate . --strict` (2.1.332) accepts the exec-form registration (`command` + `args`) and `onFailure: "block"` on the guard. Hooks stay stdlib-only and `mypy --strict` clean; CI now type-checks `hooks/` too.

### Guard behavior
- **Decisions.** Rules run in order; the first `deny` wins, then the first `ask`. The guard returns an explicit `allow` only for G11 (sending-tool reads); otherwise it prints `{}` and Claude Code's own permissions decide. Returning `allow` everywhere would skip the operator's permission prompts.
- **Fail closed.** Malformed stdin, a missing `tool_name`, a non-object `tool_input` or any exception prints a `deny`; `onFailure: "block"` covers crashes and timeouts (D2). Every decision, pass-through included, writes one audit line with the spec's seven fields and no tool content. In a company workspace it first writes a chained line to the company's `audit/<writer>/YYYY-MM.jsonl` (audit M3): `seq`, `ts`, `tool`, `tool_use_id`, `decision`, `rule_id`, `permission_mode`, `operator`, `prev` (SHA-256 of the line before), one chain per install (`<writer>` is a random id in the plugin's data), under a lock that gives up after 3 s. A line it can't write turns a pass or allow into an ask (rule `AUDIT`). A damaged last line gets a `break` line and the chain goes on. `hooks/key_watch.py` adds `ran` after each tool; `hooks/company_log.py` adds `prompted` (PermissionRequest) and `failed` (PostToolUseFailure). `gtm/safety/audit_log.py` checks the chains (`gtm audit`, `gtm validate`).
- **Platform mode** passes everything through except the sending tool, which is denied (G9) because there is no client.
- **G4** compares the `results:` block and `prereg_hash` before and after the write (Edit/MultiEdit are applied in memory), so Claude can edit notes and rationale in a decision but cannot add, change or remove computed fields. If an Edit cannot be simulated and touches those keys, it is denied.
- **G6** applies to file writes and Bash commands, using the same patterns as `gtm/safety/anonymize.py` (a test keeps them identical) plus `noreply@…` addresses so commit trailers pass. It does not inspect MCP inputs: sending-tool writes are already behind G10's ask, and reading contact data is the sending tool's job.
- **G7** builds its denylist from `registry/clients.json`, every `clients/*/client.json` and `CLIENT_DENYLIST`, ignoring terms shorter than 3 characters. Hyphenated ids also match with spaces or no separator.
- **G8** (heuristic, see SECURITY.md) splits compound commands (`;`, `&&`, `||`, `|`, newlines, `$(…)`, backticks, process substitution), follows `cd` within a line, expands `$VAR` from the hook environment, recurses into `bash|sh -c` and `eval`, and checks every path-like argument, redirect target and attached option value (`-C../x`, `--out=/x`). Writes into `shared/` (client), `clients/` (review), `snapshots/`, `index.json`, `.claude/`, `.github/`, `.git/`, `.mcp.json` and `CODEOWNERS` are denied. In review mode, shell writes into `shared/` are also denied so all shared-brain writes go through G7. Unparseable commands and unresolved variables in paths are `ask` in client mode and `deny` in review mode. Network tools may reach only `webfetch_allowed_domains`, never with a request body or write method.
- **G9** requires a client workspace, `status: active`, `GTM_CLIENT == client.json.id`, a well-formed `GTM_SENDING_KEY_FP` and no `GTM_SENDING_KEY` in the session (audit H4), and `mcp_server.source == "project"` on MCP calls (D14; a missing `mcp_server` field is denied).
- **G10/G11** (D15): only tools in the workspace's `connectors.sending.read_tools` and MCP resource reads are allowed without a prompt; every other sending-tool call asks, with the target id (`id` or any `*_id` input) in the prompt. Names mentioning API keys, credentials, OAuth or webhooks are always denied, even when declared.
- **G12** asks for any server not on `allowed_mcp_servers` (client) and denies in review. MCP resource tools count as MCP calls (D5).
- **G13**: `WebFetch` to a non-allowlisted domain asks (client) or denies (review). `WebSearch` passes in client mode and is denied in review mode.
- **G14 (added in the phase 0-5 verification pass)**: the sending key never leaves the sending tool's connection. Any tool input containing the key's value is denied, and so is a shell command that names `GTM_SENDING_KEY`, reads `/proc/*/environ`, `os.environ`, `process.env` or `getenv`, or lists the environment (`env`, `printenv`, `set`, `export -p`, `declare -p`, `compgen -e`). `GTM_TEST_CLOCK` is denied too. The secret scan also matches the key's literal value, so an all-hex key can't be committed. Since audit H4 (17 Dec 2026) the session holds only the key's fingerprint and both checks find the value by hashing each run of that many bytes; G14 also denies commands and written files that name `mcp-headers` or `sending-server`, and the environment listers behind `command`, `exec`, `busybox`, `sudo` and similar. `hooks/key_watch.py` (PostToolUse on every tool) is the backstop: when the key's value is in a tool's output it returns that output with the key replaced (`updatedToolOutput`), stops Claude (`continue: false`, which ends the turn; the operator closes the session) and writes a `G14-output` audit line; output over 8 MB is withheld and Claude stops, and a check that can't run stops Claude too. `gtm sending-server` starts only the program `.mcp.json` names, outside the workspace and the engine.
- **Commands held in variables**: a command whose first word contains `$` asks (client) or is denied (review), because the guard can't see what it runs.
- **PowerShell** is not parsed: `ask` in client mode, `deny` in review mode. `Monitor` commands go through G8.

### SessionStart
- Reads `client.json`, `index.json`, `shared/index.json`, `shared/VERSION`, `config/gtm.json` and the submodule's git refs (`refs/tags/` and `packed-refs`), never entry files; a test enforces this.
- The stale-index warning compares the paths in `index.json` with a one-level listing of each indexed directory, so added or deleted files are caught at session start. Edited files are caught by `build_index.py --check` in pre-commit and CI; hashing every file would break the latency budget.
- Lessons are filtered to `active`, not `hurting`, matching channel, overlapping `applies_to` (universal lessons skip the segment check) and offer type, then ranked by confidence, efficacy, validation level. If the text would exceed 2,500 characters, lessons are dropped from the end before anything is truncated.
- `session_start.py --status` prints the same summary for `gtm status`.

### Workflow counter and nudge
- Each buffered call stores its tool name, a 12-character digest of the matched `input_match` fields and the workflow steps it matched, never raw input. N-grams that only rearrange a named workflow's steps are not reported as unnamed workflows.
- The review nudge is per client and per ISO week in the configured timezone, and fires only when at least one experiment is running.

### `client_ref` on operator machines
- Operators never hold `GTM_REF_SALT` (§3.6), but audit lines and workflow state need a stable per-client key. Without the salt, hooks use a random per-install salt stored at `${CLAUDE_PLUGIN_DATA}/ref-salt` (mode 0600). Those refs never leave the machine except through the optional audit webhook, and they cannot be matched to the shared brain's refs. The review runner, which has the salt, produces the shared-brain refs. (Under D16/D20 the operator holds the real salt in their keychain, but `gtm start` unsets `GTM_REF_SALT`, so hooks still use the per-install salt and session state can't be linked to shared-brain refs.)

### CLI
- `gtm start` checks the id, `status: active`, `min_plugin_version` (G-4), the submodule, index freshness and a dirty tree, resolves `secret_ref` (`op read`, `vault kv get -field=…` from `vault:<path>#<field>`, or the keychain; `env:VAR` is refused for the sending key) to check it, then `exec`s Claude Code with the key's fingerprint `GTM_SENDING_KEY_FP`, `GTM_CLIENT` and `GTM_OPERATOR` (G-5), never the key. `GTM_MODE` is cleared. The key is never echoed or written.
- `gtm new` arrives with `bootstrap.py` in Phase 5, `gtm offboard` with the skill in Phase 4, and `gtm review` with `friday_prep.py` in Phase 7. Commands appear in `gtm help` only once they work.
- Bash 3.2 compatible (macOS default shell).
- The hidden key question (`read_secret`) drops lines pasted before it through `python3`, because bash 3.2's `read -t 0` never reports waiting input. CI tests it on Linux with a pseudo-terminal. On a Mac, check it by hand after changing it: `/bin/bash scripts/paste_check.sh` should print PASS (manual smoke step, not a CI gate).

### Deviations
- None beyond D1 to D15. Design choices above fill gaps the spec leaves open.

## Phase 4: skills

### Personal-use topology (D16)
The spec assumes an agency: platform admins, a central `gtm-review` runner with a GitHub App that reads every client repo, and maintainer approvals. Donta uses the platform alone, at each company they work for, so "client" means "the company you work at" (decided 2026-11-25):
- The plugin, the shared brain and the `gtm-review` workspace (registry, `GTM_REF_SALT`) live in the operator's personal accounts. Each company's workspace repo lives on that company's GitHub.
- The Friday review runs locally (`gtm review`, Phase 7) over the operator's clones of company workspaces. No GitHub App reads company repos.
- Lesson sharing is opt-in per company: registry entries gained `share_lessons` (boolean, default `false`). `friday_prep.py` will skip companies without it and report only a count (`skipped_clients`).
- Offboarding withdraws the company's evidence from the shared brain **by default**, so the operator can tell an employer that nothing of theirs stays behind. Lessons stay only with `share_lessons: true` and an explicit request. The skill ends with a removal receipt.
- Two-maintainer approval for universal promotions is replaced by a flag in the review log, since a solo operator can't require it.
- Single-command onboarding and offboarding (`gtm onboard`, `gtm offboard` with key storage and cleanup) are built in Phase 5 (below).

### Skills
- Eight skills with spec frontmatter. `friday-review`, `new-client` and `offboard-client` set `disable-model-invocation: true`; the model-invoked five carry `when_to_use`. `tests/test_skills.py` checks names, the 1,536-character listing limit, the 200-line limit, relative links and referenced scripts.
- `shared-brain/query.py` searches `index.json` only (standard library, read-only) and ranks results like the SessionStart loader, marking out-of-segment entries as hypotheses.
- `friday-review` depends on `scripts/friday_prep.py` (Phase 7). Its `report.json` contract is fixed now in `skills/friday-review/report-format.md` so Phase 7 implements against it.
- `sending-tool` documents the guard's tool classes for whichever tool the company connects.

### Offboarding core
- `gtm/experiments/promotion.py` holds the promotion bars as pure functions (`scope_problems`, `effect_range`, `effect_ratio`, `weakest_confidence`), shared by offboarding now and `friday_prep.py` later.
- `gtm/offboarding/offboard.py` (`scripts/offboard_evidence.py`) removes one `client_ref` from every lesson, pattern, anti-pattern and playbook, recomputes effect ranges and confidence, demotes (universal → segment, active → candidate, no evidence → deprecated with `deprecation_reason`), retires playbooks with no sources left and rebuilds the index. The lesson schema has no field for a demotion note, so it goes in the body. The summary carries `client_ref` only.
- Phase 5 replaced the interim `gtm offboard` (which opened the skill) with the one-command flow below.

## Phase 5: templates, bootstrap and the company lifecycle

### Layout (D16, continued)
Everything local lives under `$GTM_HOME` (default `~/gtm`): `gtm-review/` is the operator's private home (registry, offboarding receipts), `gtm-review/shared/` is the shared-brain repo, and `gtm-review/clients/gtm-client-<id>/` are company workspaces. `shared/` and `clients/` are separate git repos, git-ignored by `gtm-review`, so nothing of a company or of the brain is ever committed to the home repo. GitHub is optional backup: the operator's own repos for the home and brain, the company's org for each workspace. No GitHub Actions or App are needed.

### Deviations from the spec's repository design
- **D17: `shared/` in a company workspace is a git-ignored local clone, not a submodule.** A submodule would put a link to the operator's private brain into the company's repo, company CI and Dependabot couldn't read it anyway, and the brain's content would be tied to a repo the operator loses access to. The clone is pinned to a release tag recorded in the tracked `SHARED_VERSION` file (reproducibility of `lessons_applied`); `gtm sync` moves it; `gtm start` fetches tags locally so SessionStart reports the version gap. SessionStart and guard messages now say `gtm sync` instead of `git submodule update` and Dependabot.
- **D18: local git hooks instead of CI and pre-commit in generated repos.** Company repos can't install the operator's private platform in their CI, and the pre-commit framework isn't an approved tool. Every generated repo gets `.githooks/pre-commit` (runs `gtm validate`), enabled with `core.hooksPath`. Bootstrap commits use `--no-verify` because bootstrap validates the content itself first.
- **D19: secrets in the OS keychain.** `secret_ref` gains `keychain:<item>` (macOS Keychain through `security`, Linux Secret Service through `secret-tool`). The CLI never passes a key as a command-line argument: `security -i` reads the command from stdin and `secret-tool store` reads the secret from stdin. Keys are limited to `[A-Za-z0-9._~+/=:-]`. gtm saves and reads items as service `<item>`, account `gtm`, and uses no other: offboarding deletes only what gtm saved. On macOS, when its item is not found (exit 44), gtm checks the item's attributes under any account (never the secret) and, if one was saved by hand, says so and points to `gtm key`. `op://`, `vault:` and `env:` still work with `--secret-ref`.
- **D20: `client_ref` is recorded in the registry at onboarding.** Offboarding then needs no salt, so a lost salt can never block a withdrawal. The salt (`GTM_REF_SALT_REF`, default `keychain:gtm-ref-salt`) is generated by `gtm setup` and is needed only to compute new refs. `repo_kind` treats a directory with `registry/clients.json` as a review workspace, so a fresh clone of the home validates.
- **D21: company workspaces are created `active`.** `gtm onboard` fills the required fields (name, at least one domain, owner, key reference), so the workspace is usable immediately; `/gtm:new-client` is an optional interview for the segment and context files.
- **Templates without CI workflows, Dependabot, CODEOWNERS or `.mcp.json`.** CI and Dependabot don't apply (D17, D18), CODEOWNERS has no meaning for a solo operator, and `.mcp.json` is written by `gtm connect` (D24).

### Commands
- `gtm setup` (idempotent): home, brain (`v1.0.0` tag), salt.
- `gtm onboard <id>` (alias `gtm new`): prompts for name, domains, sharing opt-in (default no) and the key (hidden); `--yes` plus flags runs it unattended. Creates and commits the workspace, registers the company, commits the registry, optionally runs `gh repo create --private --push` after a confirmation, and offers the interview. If any step fails, the workspace and any stored key are removed.
- `gtm key <id> [--remove]`: add, rotate or delete the keychain item.
- `gtm sync [id]`: move `shared/` to the brain's latest release.
- `gtm offboard <id> [--yes]` (final: `--keep-lessons` was removed): plan with warnings (uncommitted, unpushed, never pushed), typed confirmation, key deletion, then `scripts/offboard_company.py run`: withdraw evidence (default) and tag a patch release, review-log entry (`client_ref` only), leak scan of the brain for the company's names, workspace and plugin-state deletion (`workflow/` and `nudge/` files for both the per-install and real refs), registry `inactive` with sharing off, receipt in `gtm-review/offboarding/`, commits. Safe to rerun.
- `gtm validate` uses the home registry as the denylist for workspaces and the brain, and scans only `shared/` when validating the home (the registry legitimately names companies).

### Seed content
- `config/gtm.json` is spec §5 plus `allowed_mcp_servers` and `webfetch_allowed_domains`. The taxonomy has all ten families with three to eight keys each; `banned.json` covers the spec's tactics plus deceptive subjects, false legal claims and spoofed senders. Frameworks: ICP rubric, offer and messaging matrix, measurement standard, outbound compliance (labeled "not legal advice").
- `docs/GETTING_STARTED.md` (setup and the company lifecycle) and `docs/YOUR_DATA.md` (a one-page summary for employers) are written now because onboarding depends on them; the client-offboarding runbook is complete. The other guides remain Phase 8.

### Requirements on Phase 7
- `friday_prep.py` must read only companies whose registry entry is `active` with `share_lessons: true`, and `gtm review` must build a temporary review workspace containing only those workspaces, so a review session can't even read an opted-out company's files.
- `gtm release` reuses `gtm/brain/release.py`.

## Vendor neutrality (D24)

### What changed
- One sending-tool connection per company: an MCP server named `sending` in the workspace's `.mcp.json`, written by `gtm connect` (or `gtm onboard --mcp-url`) with a configurable header and scheme. The key is stored as `gtm-sending-<id>`, referenced by `connectors.sending.secret_ref`, and fetched by `gtm mcp-headers` or `gtm sending-server` when Claude Code connects the tool (it reaches a local tool as `GTM_SENDING_KEY`).
- The guard no longer guesses from tool names (D15). A workspace declares its read-only tools in `connectors.sending.read_tools`; only those run without a prompt. SessionStart warns when the tool isn't connected or no reads are declared.
- The workflow counter's metrics-pull signature is any sending-tool call followed by `scripts/snapshot.py` or `scripts/sending_import.py`, so it doesn't depend on any product's tool names.
- Positive replies and meetings follow the shared brain's measurement standard; a tool's own labels are mapped once, in the workspace adapter.
- `tests/test_neutrality.py` fails the build if a banned vendor name appears in any tracked path or file, including inside domains and identifiers. Names are stored as SHA-256 digests, so the test never spells them.
- No migration is needed: no release shipped the previous names, and no workspace was created with them outside tests.

### Sending-tool contract `sending/1` (adopted 2026-11-26)
The owner delegated the naming on 2026-11-26 ("lets just continue"), so the placeholder nouns (campaign, arm, sequence, company) are the contract's terms until the owner renames them; a rename is a `sending/2` with a migration. The brain asks four things of any sending tool:
1. **List campaigns**: id, name, status. Read.
2. **Report per-arm counts**: for each arm of a campaign, the measurement standard's counters (contacted, delivered, replies, positive replies, meetings, bounces, spam complaints, unsubscribes). Read.
3. **Describe a sequence**: steps, delays, send window, stop conditions, variants and their copy, tracking and daily cap. Read.
4. **Change a campaign**: create, start, pause, enroll contacts. Always operator-approved (G10).

How it is built (`hooks/pull_capture.py`, `gtm/sending/connector.py`, `scripts/sending_import.py`; operator guide in `docs/SENDING_ADAPTER.md`):
- **Captures, not transcription.** A PostToolUse hook saves the response of each tool declared in `connectors.sending.metrics_tools` (and also in `read_tools`) verbatim to `~/.config/gtm/pulls/<company>/<sha256>.json`. The name is the hash of the file's bytes, and the hook tells Claude the pull id. Only campaign-report tools are captured, never contact or reply tools.
  - The folder is under the account's real home folder (from the password database, not `$HOME`), outside every workspace and repository.
  - Claude's Write and Edit can't reach it, and shell paths outside the workspace are denied (G1, G8). Any command that names the folder is denied too, as is a `cd` the guard can't follow (bare `cd`, `cd ~`, `cd -`, option-only `cd`, `pushd`, `popd`) and any command that sets `HOME`, `CDPATH`, `OLDPWD` or `PWD`. `find -exec` and awk programs that write or run commands ask. In client and review modes, an interpreter running anything other than a script under the plugin root (a workspace file, `-m`, standard input), or a program run by path from the workspace, asks the operator (G8; review mode denies).
  - The importer accepts only intact captures from a declared metrics tool, so numbers come from the tool's response, not from text Claude typed. Each snapshot records its capture hashes.
  - Captures are deleted once imported (successfully or not), pruned after a day (on the next capture or session start), and deleted on offboarding. The employer data page says so, and notes that Claude Code's own session history also keeps tool responses locally.
  - This protects against transcription mistakes and injected instructions. The guard inspects commands by pattern, so it raises the bar rather than proving a negative; four Council rounds found and closed every bypass a confused session would plausibly use. It is not a sandbox against the operator or a program the operator approves.
  - Several captures (pages) can make one snapshot, as long as they share a campaign and arm refs are unique.
  - `--campaign-ref` only fills in a campaign id the adapter doesn't map. It can't relabel an id the tool returned.
- **The adapter.** Each company workspace has `connectors/sending.json` (schema `sending-adapter`, semver), which maps the tool's output onto the contract. A counter can be a dotted path, a sum of paths, a label table, or a one-step difference (delivered = contacted minus bounces). Every mapped counter must resolve in every arm; a counter the tool doesn't report is left unmapped. A label table must classify every label as counted or ignored, so a renamed label fails the import instead of counting zero. New workspaces get the identity adapter. The adapter is a control file: an edit asks the operator (G5), and a shell command can't write it. LinkedIn and phone may each have their own (`connectors/sending-<channel>.json`, same schema and guard rule); a channel without one reads `sending.json`.
- **Versions are enforced.** Snapshots record the adapter version (`connector_version`) and its hash (`adapter_sha256`). `validate.py` flags one version used with two mappings, and a current file whose mapping changed under a version already used.
- **Counts are cumulative.** `metrics.counts` is `cumulative` in `sending/1`: counters are campaign-to-date totals as of `pulled_at`. Against earlier snapshots of the same campaign and adapter, a pull that drops an arm, or reports a lower `contacted`, is refused as partial (a missing page or a date window). Drops in other counters are legitimate (late bounces lower `delivered`, relabelled replies), so they are returned as warnings. A first pull that lacks an arm can't be attached, because `resolve_arm_map` needs every pre-registered arm. Windowed counts would need a `sending/2`. An adapter that doesn't map a guardrail's counter (bounces, spam complaints, unsubscribes) reads it as zero, so every import warns that the guardrail can't fire. A test's arms must all read one pull of a campaign taken after launch, and `conclude` refuses while a newer pull of that campaign is stored (`provenance.pull_problems`); arms on different campaigns (one campaign per arm) are still allowed.
- **Same-minute pulls.** Snapshot ids keep minute resolution (A1/§3.2 filenames are referenced across decisions and playbooks). A second pull of a campaign in the same minute fails with a plain message to pull again after the minute turns.
- **Sequences.** Claude transcribes the tool's sequence into the contract's neutral sequence shape. This is copy, not numbers, and the full validator checks it. `sending_import.py sequence` builds a draft client playbook (A1) with bodies under `bodies/`, then runs the validator. If the new files add any problem (PII in copy, a banned tactic, a compliance gap), nothing is kept, including any folders the import created. The compliance fields are the operator's attestation: the guard asks the operator before any import that passes `--opt-out`, `--physical-address` or `--suppression` (G8). The sequence fields (`send_window`, `stop_on`, `daily_cap_per_inbox`, `warmup_required`) are the owner's A1 playbook schema from Phase 1, not a vendor's.
- The metrics-pull workflow signature accepts `sending_import.py` as well as `snapshot.py`. `snapshot.py --source manual` remains for numbers entered by hand.
- **Not yet proven against a live tool.** The capture hook handles the response shapes Claude Code documents (structured content, text blocks, a JSON string). The first real pull from each company's tool is its acceptance test. A failed import there is an adapter change (a new version), not a code change.


## Phase 7: the weekly loop

### What runs where (D25)
The spec's weekly loop is a GitHub Actions workflow in a central `gtm-review` repo that reads every client repo through a GitHub App and runs Claude Code headlessly. Under D16 the company workspaces live on each company's GitHub and the operator's files on the operator's computer, so the loop runs locally, and the owner decided (2026-11-25) that only two things are automated: the learning loop and a Friday digest.
- **`gtm review`** (human, weekly): `scripts/review_session.py prepare` builds `$GTM_HOME/review-session/` with the registry, a clone of the shared brain on `friday-review/<date>`, and read-only copies of the committed files of only the companies that are `active` with `share_lessons: true` (requirement from Phase 5). `friday_prep.py` writes `report.json` there; on a no-op week it writes the no-op log itself. Claude Code opens there with `GTM_MODE=review`, no sending-tool key, and `/gtm:friday-review`. `collect` commits the session's work, validates it with the registry as blocklist, and fetches the branch into the operator's shared brain; `--resume` reopens an unfinished review; `--accept` merges it (rolled back if the merged result doesn't validate). `gtm release` validates and tags. Nothing is released without the operator.
- **`gtm loop`** (automated): `scripts/learning_loop.py run`. The learning loop applies only `friday_prep.py --apply --mode loop` (efficacy, deprecating lessons that hurt or that high-confidence evidence contradicts, review dates for supported lessons), writes `review-log/loop-<date>-<run>.md` and releases a patch so workspaces get it with `gtm sync`. It never adds a lesson or evidence and skips a shared brain with uncommitted changes or on a review branch. The Friday digest is written to `digests/<date>.md` in each active company's own workspace and committed alone (other uncommitted work there is left as it is). It shows progress (days, smallest arm's delivered count from the last pull, readiness), concluded results, lessons in use and whether they were retired, and the brain version gap, but never results of running experiments. Nothing of it is written to the operator's personal files.
- **Undo**: every automated commit carries a `Gtm-Run: <run id>` trailer; `gtm undo [run-id]` reverts that run's commits with one new commit per repository (`Gtm-Undo` trailer; the shared brain's revert is released as a new patch, never by moving a tag).
- **Schedule**: `gtm schedule` installs a per-user launchd agent (macOS) or a marked block in the user's crontab (Linux, `%` escaped) one hour before the shared brain's `review_day`/`review_local_time`, on the computer's own clock, so the loop never edits the brain while the operator is reviewing. File and branch dates (digests, `friday-review/<date>`, release dates) use the date in the shared brain's `timezone`, not UTC; run ids stay UTC. The log (`$GTM_HOME/logs/loop.log`) names companies only by `client_ref`.
- **Optional digest on GitHub**: `templates/github/shared-brain-digest.yml` uses `anthropics/claude-code-action` (pinned to v1.0.270 by SHA, approved by the owner) to open a weekly issue summarizing the shared brain from its own anonymized files. It needs an `ANTHROPIC_API_KEY` repository secret; the file explains the steps. It never reads company data.

### Council fixes before the PR (2026-11-26)
The Council review of this phase found that the automated path could do things that need sign-off. Fixed:
- **The loop never publishes.** `release.release(..., mark=False)` (used by the loop and by `gtm undo`) never sets `released_in`, and the loop refuses to touch the shared brain while any live entry has no `released_in` (accepted but not released), while a review session exists, or while a `friday-review/*` branch waits for `--accept`. It rebuilds the index and runs `validate_repo` with the registry blocklist before releasing; if that fails it discards its own edits (the tree was clean when it started) and releases nothing. One run or undo at a time (`flock` on `<review home>/.gtm/loop.lock`).
- **Undo is safe and repeatable.** It checks every repository first, untracked files included, so it never stops half way on a dirty one or commits the operator's files. A conflict only in `VERSION`, `CHANGELOG.md` or `index.json` (a later release) is settled by keeping the current files, since the undo's own patch release rewrites them; any other conflict aborts that revert and says so. Repositories already reverted carry `Gtm-Undo`, so running `gtm undo <run>` again finishes the rest.
- **Reviews are never thrown away by accident.** `prepare` refuses while a session or an unaccepted `friday-review/*` branch exists; `gtm review --fresh` starts over after asking. `--accept` merges with `--no-commit`: generated-file conflicts are settled (main line's `VERSION`/`CHANGELOG.md`, index rebuilt), anything else aborts and leaves the brain as it was.
- **Digest window**: concluded experiments are listed when their end date is on or after the last earlier digest (the same day counts), and rewriting today's digest doesn't treat itself as the last one.
- **`gtm release`** without a part picks `minor` when new entries would be published and `patch` otherwise, and refuses a `patch` that would publish new entries.

Left for the owner to decide (not built):
- Pushing the loop's commits and tags automatically. Today nothing automated pushes; the operator pushes.
- Whether one high-confidence contradicting experiment from one company should retire a lesson automatically (it does today, as the spec's weekly step 4 says), or only propose it for the review.
- Statistics refinements raised in review: counting inconclusive results against a group, treating medium-confidence contradictions like high ones, and treating overlapping (not only identical) pattern-key sets as contradictions.

### Report and verdicts
- Evidence comes from every concluded experiment of the contributing companies, plus evidence already in an entry, so a lesson can grow across weeks. Groups are keyed by channel, the set of pattern keys and polarity (wins positive, losses negative); inconclusive results form no group. A group's opposite-polarity evidence is its contradictions.
- `promote_*` entries are built only from evidence at `min_confidence` or above, so the validator's scope check holds; candidate entries keep all their evidence. An active entry is never downgraded by the report.
- `deprecations` is a report field added to the Phase 4 contract (documented in `report-format.md`), alongside `new_evidence`, `existing_status`, `used_decisions` and `validation_level` per group.
- Validation fails on any `TODO(review)` left in the shared brain, so an unfinished review can't be accepted or released. Releases set `released_in` on entries released for the first time (spec §10.4).

### Offboarding
- Offboarding refuses while a Claude Code session runs in the review workspace too, deletes the company's copy there (and `report.json`), and deletes the review sessions' Claude Code history when the company shared lessons. Digests live in the company's workspace, so they go with it.

### Maintenance tools
- `check_diff_isolation.py`, `export_jsonl.py` and `migrate.py` (all in `gtm/brain/maintenance.py`). No migrations exist yet; `CURRENT` and `MIGRATIONS` show where they go.

### Not built, and why
- Snapshot pruning by `data_retention_days` (spec §9.3): a scheduled job would be a third automated job, which the owner ruled out, and validation re-checks every decision's results against its snapshots, so deleting one would break verification. Open item: a prune command that keeps a hash of each removed snapshot so results stay verifiable.
- Dependabot configs for generated repos and a shared-brain release workflow (spec §10.4): D17 and D18 replaced them with `gtm sync` and local `gtm release`. The platform repo keeps its Dependabot config and release-on-tag job.

## Phase 8: guides and runbooks

- The guides describe the engine as built for one operator (D16): no GitHub App, teams or central runner. `ADMIN_GUIDE.md` and the SOC 2 table in `SECURITY.md` say what replaced each agency control. `GTM_REF_SALT` and `CLIENT_DENYLIST` are not Actions secrets: the salt stays in the keychain (D20) and the denylist comes from the local registry.
- `SECURITY.md` states that G8 (shell commands) is heuristic, and names the enforced backstops: separate repositories and sessions, validation and the leak scan on every commit and release, and the operator's sign-off on releases.
- `RACI.md` uses the roles that exist: operator, employer, Claude, and the two automated jobs.
- Runbooks use only commands that exist. `gtm sync --version X.Y.Z` was added so a workspace can pin an earlier brain release during a rollback. History rewriting points to GitHub's own guide rather than installing a tool.
- `tests/test_docs.py` reads the CLI's dispatch table and each command's own option parser, and runs each quoted script's `--help`, so a renamed command or option breaks the build instead of a runbook.
- G8 now denies skipping git hooks (`--no-verify` on commit, merge, push, rebase, cherry-pick, revert, am and pull; `commit -n`; any `core.hooksPath` change). The values of `-m`, `-F`, `-c`, `-C`, `-t` and their long forms are skipped, so a message that mentions `-n` is not refused. This is still a heuristic over shell text, like the rest of G8.
- `gtm offboard` resolves `GTM_REF_SALT` from the keychain when neither the environment nor the registry entry provides the company's `client_ref`.
- `SECURITY.md` and `YOUR_DATA.md` now disclose that session content is processed by Anthropic, that the optional digest workflow sends content to it from GitHub Actions, and that the automated checks catch emails and phone numbers but not names or reply text. The SOC 2 table is marked self-assessed.
- Left to the owner, from the Council review: an OS sandbox and `blockReadsOutsideWorkingDirectories` for company sessions, WebFetch domain rules, a name and reply-text detector for G6, a retention prune command, and an evidence pack for employers.

## Phase 9: acceptance tests

- `tests/test_e2e.py` automates acceptance tests 1 to 14 in a temp dir. Every test starts from the shipped templates through `bootstrap`, and runs the real scripts and hooks as subprocesses where the operator or Claude Code would: `bootstrap.py`, `validate.py`, `new_entry.py`, `scan_leaks.py`, `friday_prep.py`, `review_session.py`, `release_shared.py`, `learning_loop.py`, and the four hook scripts reading JSON on stdin. `HOME` is a temp folder and `cli/` is on `PATH`, so the workspaces' own pre-commit check runs on every commit.
- Two steps are stubbed, as the spec allows. Sending-tool numbers are stored through `gtm.sending.snapshots` (the connector's job, which needs a live tool). The review's LLM step is `reviewer_stub`, which writes the reviewer's text into every drafted entry.
- Test 1 builds the review workspace with `review_session.py prepare` rather than a template copy, because under D16 the review workspace is generated each week from the home.
- Test 14's "submodule bump" is `bootstrap.py sync` (D17): the workspace's `SHARED_VERSION` and SessionStart's "Shared brain: vX pinned" line both move to the new release.
- Writing the tests found one bug, and the Council review found another: `gtm connect --read-tool` changed `client.json` without rebuilding `index.json`, so the next `gtm start` refused to open. `declare_tools` now rebuilds the index, and `tests/test_cli.py` runs connect then start.
- Writing the tests found one bug. Applying a weekly report in the review workspace left `shared/index.json` stale until `collect` rebuilt it, so a `validate` run inside the session failed. `friday_prep.apply` now rebuilds the index.

### Deviations
- **A single-company pattern is a candidate, not a reject.** Acceptance 12 says `reject: single_client`. The verdict is `candidate` with reason code `single_client`: it is never promoted, but §10.2 step 3 keeps it as an unproven `status: candidate` entry so a second company's result can promote it later. The test asserts the reason code and that nothing is promoted.
- **"Downgraded to segment" narrows the audience.** When effect sizes differ more than `max_effect_ratio` (5x), the lesson is built only from the verticals where enough companies (`min_clients_segment`) agree on their own, and `applies_to` lists only those, so companies elsewhere never see it. The verdict is `promote_segment` with reason `heterogeneous_effect`. If no vertical clears the bar alone, it stays a `candidate` with the same reason.
- **Test 15 is partly proven.** Installing the plugin and listing its components needs no model, so it ran here. Seeing the skills and hooks registered inside a live session needs a model call, which would spend the owner's usage, so it wasn't run. To finish it, run `claude -p --output-format stream-json --verbose --max-turns 1 "/gtm:shared-brain"` in a company workspace and check that the first (`system/init`) line lists `gtm` under `plugins`, the `/gtm:*` skills, and no `plugin_errors`.

### Acceptance test 15 evidence
Claude Code 2.1.332, a fresh config folder, the marketplace added from a clone of `build/v1`:
```
$ claude plugin marketplace add <clone>
√ Successfully added marketplace: gtm-platform (declared in user settings)
$ claude plugin install gtm@gtm-platform
√ Successfully installed plugin: gtm@gtm-platform (scope: user)
$ claude plugin details gtm@gtm-platform
GTM Brain (gtm) 0.1.0
  Source: gtm@gtm-platform
Component inventory
  Skills (8)  client-brain, crystallize, experiment, friday-review, new-client, offboard-client, sending-tool, shared-brain
  Hooks (4)  SessionStart, PreToolUse, PostToolUse, Stop  (harness-only — no model context cost)
  MCP servers (0)
Projected token cost
  Always-on:   ~1,140 tok   added to every session
```
The plugin is named `gtm`, so the skills run as `/gtm:client-brain`, `/gtm:experiment` and so on (0.4).


## Build tools (not shipped)

The tools used to build and review the engine, and their pins, are listed in [BUILD_TOOLS.md](BUILD_TOOLS.md).
