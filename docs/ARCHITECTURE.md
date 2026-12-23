# Architecture

How the GTM engine is put together: which repositories exist, where data moves, which boundaries it never crosses, how a sending tool plugs in, and how the shared brain is versioned. Deviations from the build spec are numbered D1 to D25 in [IMPLEMENTATION_NOTES.md](IMPLEMENTATION_NOTES.md). The biggest one is D16: one person uses the engine at each company they work for, so there is no agency, central runner or GitHub App.

## Topology (four repository types)

```
Operator's computer ($GTM_HOME, default ~/gtm)                 GitHub (optional backup)
───────────────────────────────────────────────                ──────────────────────────────────
gtm-platform        the plugin + cli/gtm (this repo)   ──────► operator's account (private)
gtm-review/         home: registry/clients.json,        ──────► operator's account (private)
                    offboarding receipts
  shared/           shared brain: anonymized lessons,   ──────► operator's account (private)
                    patterns, playbooks, frameworks
  clients/
    gtm-client-acme/    company workspace: decisions,   ──────► Acme's GitHub organization
                        snapshots, winners, digests
      shared/           git-ignored clone of the brain,
                        pinned by SHARED_VERSION
review-session/     temporary weekly review workspace   (never pushed; deleted after review)
logs/loop.log       scheduled-run log (company codes only)
```

| Repository | Owner | Holds | Never holds |
|---|---|---|---|
| `gtm-platform` | operator | Plugin (skills, one agent, hooks), `cli/gtm`, Python package `gtm/`, scripts, templates, schemas | Any company's data |
| home (`gtm-review`) | operator | Registry of companies (names, domains, `client_ref`, sharing opt-in, status), offboarding receipts | Company workspaces or the brain (both git-ignored) |
| shared brain | operator | Anonymized lessons, patterns, anti-patterns, playbooks, taxonomy, banned tactics, frameworks, review log, `VERSION`, `CHANGELOG.md` | Company names (blocked by the registry denylist), prospect data, keys |
| company workspace | the company | `client.json`, segment and context files, pre-registered decisions, snapshots, winners, client playbooks, Friday digests, the sending adapter | Other companies' names, prospect data, keys, the brain itself (git-ignored copy, D17) |

Each workspace pins the shared brain to a release tag recorded in its tracked `SHARED_VERSION` file, so you can always tell which lessons an experiment applied. `gtm sync` moves it to the latest release (D17). Generated repositories have no CI. A local `.githooks/pre-commit` runs `gtm validate` (D18).

## Data flow

```
                    ┌──────────────── one company's Claude Code session (gtm start acme) ───────────────┐
 sending tool ──MCP─┼─► campaign report ──capture hook──► ~/.config/gtm/pulls/acme/<sha>.json            │
 (company's key)    │                                            │ sending_import.py (adapter mapping)   │
                    │                                            ▼                                       │
                    │  decisions/ (sealed prereg) ◄── attach ── snapshots/ (aggregate counts per arm)    │
                    │        │ conclude (stats.py)                                                     │
                    │        ▼                                                                         │
                    │  results (computed) ──► winners/, anti-patterns/                                 │
                    └──────────────────────────────────────────────────────────────────────────────────┘
                                 │ committed files of opted-in companies only, read-only copy
                                 ▼
   gtm review ─► report.json (friday_prep.py) ─► Claude Code in review mode writes lessons on
                 friday-review/<date> ─► operator reads ─► gtm review --accept ─► gtm release (tag)
                                 │
                                 ▼
   gtm sync acme ─► workspace's shared/ moves to the new tag ─► SessionStart loads matching lessons

   gtm loop (weekly, automated): efficacy, retirements, review dates ─► patch release of the brain
                                 Friday digest ─► digests/<date>.md in each company's workspace
```

1. **Pull.** In a company session the operator asks for numbers. Claude calls a declared campaign-report tool, and a PostToolUse hook saves the response byte for byte outside every repository. `sending_import.py` maps it through the company's adapter into a sealed snapshot of counts per arm, recording the capture hashes. Claude never types a number.
2. **Decide.** Experiments are pre-registered (hypothesis, arms, metric, minimum days and sample) and sealed with a hash before launch. `conclude` computes results from snapshots with `stats.py`. A win becomes a winner, a loss an anti-pattern, both in the company's own repository.
3. **Learn.** Weekly, `gtm review` builds a temporary workspace with read-only copies of only the companies that opted in to sharing, and `friday_prep.py` groups their evidence by channel, pattern keys and direction. Claude, in review mode with no key, writes the lessons the numbers support onto a branch. The operator reads it, accepts and releases.
4. **Apply.** `gtm sync` gives each workspace the new release. At session start, a hook loads the lessons that match the company's channel, segment and offer, from the index only, in under 2,500 characters.
5. **Automate (only two jobs).** `gtm loop` recomputes lesson efficacy, retires lessons that hurt or that high-confidence evidence contradicts, and releases a patch. It also writes each company's Friday digest. Both are local and deterministic, use no model or network, make one commit per repository, push nothing, and can be undone. (The optional GitHub digest template is separate: it runs on GitHub and sends the brain's anonymized files to Anthropic. See [SECURITY.md](SECURITY.md).) Claude Code sessions themselves send their content to Anthropic's model API.

## Trust boundaries

| Boundary | What crosses it | What can't | Enforced by |
|---|---|---|---|
| Company workspace ↔ another company | Nothing. Lessons travel only through the shared brain, anonymized. | Files, names, numbers | Separate repositories and sessions, guard G1 (paths). Names: the pre-commit validation with the registry denylist (G7 applies only to shared-brain writes in review mode) |
| Company workspace → shared brain | Concluded evidence of opted-in companies, as `client_ref` plus decision id, through the operator's review | Opted-out companies' files and evidence (only their names and domains go into the review, inside the registry, as the denylist). Prospect data. Names. | `share_lessons` gate in `friday_prep.py` and `review.py`, G3 and read-only copies, denylist validation, sign-off |
| Shared brain → company workspace | Released, validated lessons, by tag | Unreleased or unvalidated content | `gtm release` and the loop validate first; `gtm sync` moves only to a tag |
| Sending tool ↔ Claude | Declared reads run without a prompt. Everything else asks. | Credential, OAuth and webhook tools (always denied). Any call in review mode. | Guard G9 to G12, `mcp_server.source == "project"` (D14) |
| Key ↔ everything else | The key goes from the keychain into one Claude Code process, then into the sending tool's header | Files, commands, tool inputs, logs (a program the guard can't inspect asks first, G8) | `gtm start`, guard G14 and G8, secret scan |
| Web ↔ Claude | `WebFetch` to allowlisted domains; `WebSearch` in company sessions | Other domains without a prompt (company) or at all (review); `WebSearch` in review | Guard G13 (no native web rules are set in the workspace template) |
| Automated jobs ↔ the rest | Efficacy, retirements and review dates in the brain. A digest file in each workspace. | New lessons, first-time publication, sends, any other company-repo change, pushes | `gtm/brain/loop.py` (refuses while entries wait for a release or a review is open; commits only the digest path) |

## Connector interface

Every outside tool connects the same way, through a contract and a per-company adapter, so the brain never depends on one product (D24).

**Sending tool, contract `sending/1`** (built; guide in [SENDING_ADAPTER.md](SENDING_ADAPTER.md)). The brain asks a sending tool for four things:
1. list campaigns (read);
2. per-arm counts using the measurement standard's counters (read, captured and imported);
3. describe a sequence (read, imported as a draft playbook);
4. change a campaign: create, start, pause or enroll (always approved by the operator).

Each workspace's `connectors/sending.json` maps the tool's response fields onto the contract, under its own version and hash. Snapshots record which mapping produced them. LinkedIn and phone can each have a file of their own (`connectors/sending-linkedin.json`, `connectors/sending-phone.json`), so one company can hold results from several channels at once. Two tests on the same accounts still can't run together.

**Future connectors** (interface only, not built, per spec §11 and §14):
- **CRM** (for example HubSpot or Salesforce) would fill the decision's existing `crm_outcomes` field (opportunities, pipeline and closed-won amounts, as aggregates). It would use a contract `crm/1` with the same pattern: declared read tools, a capture hook, an adapter that maps fields to contract counters, and import into a sealed snapshot.
- **Enrichment** (for example Clay) would record an `enrichment_source` label on a decision, never the enriched records. That field isn't in the decision schema yet; adding it is a schema version bump with a migration.
- **LinkedIn tools that act** (send a request or a message) would come under their own contract, with the same approval rule for anything that sends. LinkedIn and phone counts already come in through `sending/1`.
- **Warehouse**: `scripts/export_jsonl.py` already exports a workspace or the brain as JSON Lines, one object per entry.

A new connector needs: a contract document, an adapter schema, a capture hook entry, an importer that reads only captures, guard declarations for its read tools, and tests. It never needs a change to how lessons are learned.

## Versioning and release

- **Shared brain**: semantic versioning in `VERSION`, a `CHANGELOG.md` entry per release, and an annotated tag `v<version>`. Tags are never moved or reused.
  - `gtm release` validates first. With no part named, it picks `minor` when the release publishes new lessons and `patch` otherwise. Publishing sets `released_in` on each entry released for the first time.
  - The automated loop releases a patch only for efficacy, retirements and review dates. It never publishes a new entry.
  - Rollback is a revert and a new patch release: [runbooks/bad-lesson-rollback.md](runbooks/bad-lesson-rollback.md).
- **Company workspaces** follow the brain by tag through `SHARED_VERSION`. SessionStart and the Friday digest say when a newer release exists.
- **Platform**: semantic versioning in `plugin.json` and `cli/gtm`, a tag per release, and the release job in CI. `client.json` may require a minimum plugin version (G-4), which `gtm start` checks.
- **Schemas**: every entry carries `schema_version`. `scripts/migrate.py` reports entries below the current version and applies registered migrations with `--apply`. None exist yet, since every schema is at version 1.
