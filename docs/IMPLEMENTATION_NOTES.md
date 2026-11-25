# Implementation notes

Confirmed mechanics, deviations from the build spec, and open TODOs. Where the Claude Code or Sending docs disagree with the spec, the docs win and the deviation is logged here (spec §0.2).

## Phase 0: confirmed mechanics

Checked on 2026-11-25 against the live Claude Code docs (code.claude.com/docs/en: hooks, skills, plugins, plugins-reference, plugin-marketplaces, plugins/marketplace-reference, plugins/host-marketplace, settings-reference, managed-settings, mcp, headless, cli-reference, github-actions, tools-reference, env-vars) and the Sending MCP docs (sender.example/mcp/quickstart, /mcp/authentication, /mcp/tools).

None of the deviations below changes the architecture. D1 and gaps G-1/G-2 need an owner decision and are marked ⚠.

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
- Fail the job if the `system/init` event has `plugin_errors` or lacks `gtm` in `plugins`. Same event is the evidence for acceptance test 15.
- Alternative: `anthropics/claude-code-action@v1` (pin by SHA) with `plugin_marketplaces`, `plugins: gtm@gtm-platform`, `prompt: "/gtm:friday-review"`, `claude_args`.

### 0.6 Managed settings (ADMIN_GUIDE.md, optional)
- File: `/Library/Application Support/ClaudeCode/managed-settings.json` (macOS), `/etc/claude-code/managed-settings.json` (Linux); drop-ins in `managed-settings.d/`; MDM profiles also work.
- `extraKnownMarketplaces` (register the private marketplace) + `enabledPlugins: {"gtm@gtm-platform": true}` (force-enable).
- `allowManagedHooksOnly: true` runs only managed hooks plus hooks of force-enabled plugins (matched on full `plugin@marketplace`). That is the "users can't turn off the gtm hooks" control.
- `strictKnownMarketplaces` limits which marketplaces users can add. `allowedMcpServers` + `allowManagedMcpServerAllowlistOnly` are a native MCP allowlist (G-2).

### 0.7 `.mcp.json` env expansion
- `${VAR}` / `${VAR:-default}` expand in a remote server's `url` and `headers`. A missing var stays as literal text with a warning, so G9's key check is still needed.
- Claude Code blanks known credential names (e.g. `ANTHROPIC_API_KEY`, `NPM_TOKEN`) in remote headers. `SENDING_API_KEY` isn't one of the listed names; confirm in Phase 6.
- A project `.mcp.json` server needs the operator to accept the workspace trust dialog once; `enabledMcpjsonServers` committed in `.claude/settings.json` is ignored until then. `-p` runs skip trust and connect project servers, so the review workspace must contain no `.mcp.json`.

### 0.8 Sending MCP auth
- Hosted server `https://sender.example/mcp`.
- Header auth: `Authorization: <key>` (raw key, recommended), `Authorization: Bearer <key>` also accepted, or `x-sending-api-key: <key>`. A key-in-URL form (`/mcp/<key>`) exists; Sending calls it a fallback that can leak into logs. Not used.
- Key: Sending **API v2 key** (Settings > Integrations > API Keys) with selectable scopes. Scope names aren't documented, so "analytics read-only" is unconfirmed.
- Transport not stated. Plan `"type": "http"`, verify in Phase 6. Template:
  ```json
  { "mcpServers": { "sending": { "type": "http", "url": "https://sender.example/mcp",
      "headers": { "Authorization": "${SENDING_API_KEY}" } } } }
  ```
- Tools: one per V2 API endpoint, named `{action}_{resource}` (e.g. `list_accounts`, `list_campaigns`, `get_campaign_analytics`, `create_lead`). Categories include Accounts, Campaigns, Subsequences, Leads, Email, Analytics, Webhooks, Enrichment, Workspace, Custom tags, Blocklist, OAuth, API keys, Background jobs. Full list only in the API reference, so Phase 6 discovery is still needed.
- No rate limits on the MCP pages; connector keeps 429 backoff with jitter.

### Phase 0 deviations
| # | Spec | Docs | Plan |
|---|---|---|---|
| D1 ⚠ | `bin/gtm` operator CLI at plugin root | A plugin's `bin/` goes on **Claude's Bash PATH**, and claude.ai/Cowork refuse to install a plugin with a top-level `bin/` | Move to `cli/gtm`, installed on the operator's PATH by a small install script. Needs owner OK; affects the Phase 1 skeleton |
| D2 | Guard fail-closed "if an option exists" | `onFailure: "block"` exists | Set on guard only; guard also prints deny JSON on exception |
| D3 | Matcher relies on `Grep`/`Glob` | On macOS/Linux these tools are **off by default**; searches arrive as `Bash` (`find`/`grep`) | G1/G8 parse path args of `find`/`grep`/`rg` in Bash |
| D4 | `Read\|...\|mcp__.*` | Any non-word char makes it an **unanchored regex** (`Read` matches `ReadMcpResourceTool`) | `^(Read\|Grep\|Glob\|Edit\|Write\|MultiEdit\|NotebookEdit\|Bash\|PowerShell\|Monitor\|WebFetch\|WebSearch\|ReadMcpResourceTool\|ListMcpResourcesTool)$\|^mcp__.*` |
| D5 | Missing tools | `PowerShell`, `Monitor`, `WebSearch`, MCP resource tools exist; `MultiEdit` is legacy | Add (D4); MCP resource tools count as MCP for G9 to G12 |
| D6 | SessionStart `startup\|resume\|clear\|compact` | New source `fork` | Add `fork` |
| D7 | Stop: "documented headless signal" | **None documented** | Exit when `GTM_MODE=review`, `GTM_HEADLESS=1` (set by every workflow), or `CI`/`GITHUB_ACTIONS` set |
| D8 | Stop returns `decision: block` | `additionalContext` is the documented non-error continue | Use it; still honor `stop_hook_active` |
| D9 | "Offer the operator /gtm:crystallize…" | Context should be factual | "Workflow '<name>' has completed 5 times for this client. /gtm:crystallize can turn it into a skill if the operator agrees." |
| D10 | `allowed-tools: … Bash(python3 scripts/*)` | Scripts live in the plugin, not the review workspace | `Bash(python3 ${CLAUDE_PLUGIN_ROOT}/scripts/*)` |
| D11 | Headless with minimal permissions | `--bare` disables plugin hooks | Never `--bare`; pin CLI; CI fails on `plugin_errors` |
| D12 | Audit in `${CLAUDE_PLUGIN_DATA}/audit` | Deleted on uninstall | Keep; webhook/export is the durable record; note in SECURITY.md |
| D13 | Guard is the only path/web control | Native: `permissions.blockReadsOutsideWorkingDirectories`, `blockWritesOutsideWorkingDirectories` (also refuses writes to settings files), `WebFetch(domain:…)` rules, Bash sandbox | Add to client template `.claude/settings.json` as a layer under the guard |
| D14 | Sending trusted by tool name | Trust `mcp_server.source` | G9 to G12 require source `project` for `sending` |
| D15 | G10 verb regex | Tools are `{action}_{resource}` | Match the leading action token; always deny API keys, OAuth and Webhooks tools; G11 reads = `list_`/`get_`, finalized after discovery |

### Phase 0 spec gaps
- **G-1 ⚠ "Same as v1" with no v1.** §3.7 (playbook base fields) and §6.3 (workflow counter base design and `hooks/workflows.json` format) point to a v1 spec that wasn't uploaded. Either upload v1, or we define both and log them as new design.
- **G-2 ⚠ `allowed_mcp_servers` missing from §5.** Proposed `"allowed_mcp_servers": ["sending"]` in `gtm.json`, mirrored by managed `allowedMcpServers`.
- **G-3 WebFetch allowlist source.** G13 names no list. Proposed `gtm.json.webfetch_allowed_domains`, mirrored as `WebFetch(domain:…)` allow rules.
- **G-4 `client.json` min plugin version.** §7.1 checks it; §3.1 example lacks it. Proposed `"min_plugin_version"`.
- **G-5 Audit `operator`.** Source unspecified. Proposed `GTM_OPERATOR` set by `gtm start` from the GitHub handle.
- **G-6 Sending test key.** Phase 6 discovery needs a test-workspace API v2 key; otherwise `TODO(discovery)` per spec.

### Phase 0 open TODOs
- Phase 3: Bash path parsing for embedded `find`/`grep` (D3).
- Phase 6: verify transport, header form, `SENDING_API_KEY` expansion, scope names, full tool list.
- Phase 9: paste `system/init` evidence for acceptance test 15.

## Phase 1: skeleton

Checked against code.claude.com/docs/en/plugins, /plugin-marketplaces and the plugin manifest reference on 2026-11-25, and validated with `claude plugin validate` (Claude Code 2.1.332).

- `.claude-plugin/plugin.json`: only `name` is required. We set `name: gtm`, so skills are invoked as `/gtm:<skill>`. Component paths are left to the default layout (`skills/<name>/SKILL.md`, `hooks/hooks.json`, `bin/`), so the manifest lists none.
- `.claude-plugin/marketplace.json`: requires `name`, `owner` (object with `name`) and `plugins`. The plugin lives at the repo root, so its entry uses `"source": "./"`. The marketplace is named `gtm-platform`, which is not reserved. Install id: `gtm@gtm-platform`.
- Version is kept in two places (`plugin.json` and the marketplace entry). CI fails if they differ, or if a `v*` tag doesn't match.
- `hooks/hooks.json` ships with an empty `hooks` object until Phase 3; skills ship as stubs until Phase 4.
- `requirements.txt` is compiled from `requirements.in` with `uv pip compile --python-version 3.11 --generate-hashes`, and verified with `pip install --require-hashes --no-deps` on Python 3.11. Hooks stay stdlib-only; the pins serve scripts, tests and CI.
- CI pins every third-party action to a full commit SHA (tag in a trailing comment) and uses `contents: read` except for the release job.

### Deviations
- None so far.

### Open TODOs
- Replace `@dontabernard-crypto` in `CODEOWNERS` with org teams once they exist (ADMIN_GUIDE).
- Acceptance test 15 evidence (plugin install from the marketplace, `/gtm:*` skills and 4 hooks in debug output) goes here.
