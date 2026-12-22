# Admin guide

The one-time setup behind the engine: its repositories, GitHub settings, secrets and optional company-wide enforcement. You are the operator and the admin, so this guide is short. The spec's agency setup (a GitHub App, teams, a central runner) isn't needed under D16 (see the implementation notes in the engine's repository). Each section below says what replaced it.

## Create the four repository types

| Repository | How it's created | Where it lives | GitHub copy |
|---|---|---|---|
| `gtm-platform` (this repository) | already exists | `~/gtm/gtm-platform` | your personal account, **private** |
| home (`gtm-review`) | `gtm setup` | `~/gtm/gtm-review` | your personal account, **private**: create an empty repository, then `git -C ~/gtm/gtm-review remote add origin <url>` and `git push -u origin main` |
| shared brain | `gtm setup` (tagged `v1.0.0`) | `~/gtm/gtm-review/shared` | your personal account, **private**: same steps, then also `git push --tags` |
| company workspace | `gtm onboard <id> --github <org>` | `~/gtm/gtm-review/clients/gtm-client-<id>` | the **company's** organization, private. `--github` creates it with `gh` after asking you. Without it, add a remote later. |

The home ignores `shared/` and `clients/`, so pushing it never uploads the brain or a company's data. Push the brain after each `gtm release` with `git push && git push --tags`. Nothing automated pushes anything.

**Spec's review runner and GitHub App: not used.** The weekly review runs on your computer (`gtm review`) over read-only local copies of opted-in companies (D16, D25), so no app needs access to company repositories.

## Permissions (no GitHub App)

No GitHub App is needed. Access is controlled by where each repository lives:
- **Company workspaces** belong to the company. You need write access to your workspace repository and nothing else in the company's organization. When you leave, the company removes your access; offboarding removes your local copy.
- **Your personal repositories** (platform, home, brain) are private to you. Don't add collaborators, and never make the brain or home public.
- **Optional GitHub digest** ([templates/github/shared-brain-digest.yml](../templates/github/shared-brain-digest.yml)) runs with the workflow's own token, limited to `contents: read` and `issues: write` on the brain repository. It never touches a company repository.

## Actions secrets

| Secret | Repository | Needed for | Notes |
|---|---|---|---|
| `GTM_BANNED_DIGESTS` | `gtm-platform` | CI's neutrality check (vendor names stored as digests) | already set |
| `ANTHROPIC_API_KEY` | shared brain | only the optional weekly digest workflow | Settings > Secrets and variables > Actions > New repository secret. Use a key from console.anthropic.com with a spending limit. |

**Not stored in Actions, on purpose:**
- `GTM_REF_SALT` stays in your keychain (`gtm-ref-salt`). No CI job computes `client_ref`, and offboarding doesn't need the salt (D20).
- `CLIENT_DENYLIST` isn't needed, because the denylist is built from your registry on your computer.
- Company sending-tool keys never go anywhere near GitHub.

## Branch protection and CODEOWNERS teams

On each GitHub copy (Settings > Branches > Add branch ruleset, target the default branch):
- block force pushes and deletions on all repositories;
- on `gtm-platform`, require a pull request and the CI status checks before merging, so every change runs the tests;
- on the shared brain and home, a pull request isn't required: changes come from `gtm review` and `gtm release` on your computer, which validate first. Blocking force pushes keeps released tags and history intact.
- on a company workspace, follow the company's own rules. The pre-commit hook validates every commit locally (D18).

`CODEOWNERS` in `gtm-platform` names you as the owner of every path, and calls out the trust boundaries (hooks, plugin manifests, CI, dependency pins, the anonymizer and leak scanners, this guide's security pages). If more people ever maintain the platform, replace the handle with a team and require code-owner review in the ruleset. The spec's two-maintainer approval for universal lessons is replaced by a flag in the review log, since one person can't approve their own change twice (D16).

## Managed settings (optional)

Use these when a company wants the engine's hooks enforced on a laptop it manages. They need administrator rights on the computer.
- **File**: `/Library/Application Support/ClaudeCode/managed-settings.json` (macOS) or `/etc/claude-code/managed-settings.json` (Linux). Drop-in files in `managed-settings.d/` and MDM profiles also work.
- **Contents**, the minimum:
  ```json
  {
    "extraKnownMarketplaces": {
      "gtm-platform": { "source": { "source": "directory", "path": "/Users/<you>/gtm/gtm-platform" } }
    },
    "enabledPlugins": { "gtm@gtm-platform": true },
    "allowManagedHooksOnly": true
  }
  ```
  - `enabledPlugins` force-enables the plugin.
  - `allowManagedHooksOnly` runs only managed hooks and the hooks of force-enabled plugins, so the guard can't be turned off from a project. Whoever administers the computer can still change the file, so on your own laptop this guards against mistakes, not against you.
- **Optional extras**:
  - `strictKnownMarketplaces` limits which marketplaces can be added.
  - `allowedMcpServers` with `allowManagedMcpServerAllowlistOnly` mirrors `allowed_mcp_servers` from the brain's `config/gtm.json` as a native allowlist (spec gap G-2 in IMPLEMENTATION_NOTES).
- **Check it**: open `/plugin` in a Claude Code session. The `gtm` plugin should show as enabled by managed settings, with no way to turn it off.

Setting names and the marketplace source format can change between Claude Code releases. Check the current settings documentation before you deploy.

## 1Password vault layout

The default is the operator's OS keychain, so no vault is needed:

| Item | What | Created by |
|---|---|---|
| `gtm-sending-<company-id>` | the company's sending-tool key | `gtm onboard`, `gtm key` |
| `gtm-ref-salt` | the anonymization salt for `client_ref` | `gtm setup` |

Back up `gtm-ref-salt` in your password manager. Without it you can't compute refs for new companies on a new computer, though offboarding still works (D20).

To keep keys in 1Password instead, use one vault for the engine and pass a reference at onboarding:
```
Vault "GTM"
  ├── gtm-sending-acme      field: credential   → gtm onboard acme --secret-ref op://GTM/gtm-sending-acme/credential
  ├── gtm-sending-globex    field: credential
  └── gtm-ref-salt          field: password      (copy of the keychain salt)
```
`gtm start` reads the reference with `op read` to check it, and the sending tool's connection reads it again when Claude Code connects it, so the key is never in the session. Vault (`vault:<path>#<field>`) works the same way. Claude Code removes variables named like a credential from that connection's environment, so sign the `op` CLI in through the 1Password app (not a service-account token in the environment) and keep Vault's token in its token file (not `VAULT_TOKEN`). An environment variable (`env:VAR`) is refused for the sending key, because it would leave the key in the session's shell. Keep one key per company, with the least access the work needs: read-only for campaigns and metrics unless you'll change campaigns from Claude Code. Rotation: [runbooks/key-leak.md](runbooks/key-leak.md).
