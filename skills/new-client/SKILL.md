---
name: new-client
description: Onboarding interview for a new company workspace. Fills client.json and the six context files using the shared ICP rubric and offer-messaging matrix, validates the repo, and prepares the entry for your personal company registry, with lesson sharing off unless you opt in.
disable-model-invocation: true
---

# /gtm:new-client

Run by the operator inside a freshly bootstrapped company workspace. In this platform a "client" is the company you work at: its workspace repo lives on the company's GitHub, while the plugin, the shared brain and your company registry stay in your personal accounts. `gtm new <client-id>` creates the workspace from the template (status `paused`) and opens this session. If `client.json` is missing, stop and tell the operator to run `gtm new <client-id>` first.

Interview one topic at a time, write as you go, and show each file before moving on. Context files describe segments and personas, never individual people: no names, emails or phone numbers (the guard blocks them).

## 1. `client.json`

Ask for and fill:
- `display_name`, `aliases` (every name the client is known by, including abbreviations) and `domains`. These feed the identity denylist that keeps the client out of the shared brain, so be thorough.
- `segment`: `verticals`, `company_sizes` (`1-10`, `11-50`, `51-200`, `201-400`, `401-1000`, `1001-5000`, `5000+`), `personas`, `geos`. Use the vertical and persona names already used in `shared/` lessons where they fit, so lessons match.
- `offer_type` (kebab-case), `channels` (`email` first; `linkedin`, `phone` when connectors exist).
- `connectors.sending.secret_ref`: a reference only, `op://<vault>/<item>/<field>`, `vault:<path>#<field>` or `env:<VAR>`. Never accept or write a raw key; if the operator pastes one, tell them to rotate it (key-leak runbook) and give a reference instead.
- `crm` (`system`, `attribution_enabled`), `owners` (GitHub handles or teams), `data_retention_days` (contract term, default 730), optional `min_plugin_version`.
Keep `status: paused` until step 4.

## 2. Context files (`context/`)

Use the shared frameworks as the structure:
- `icp.md`: score the target segment with `shared/frameworks/icp-rubric.md` (firmographics, trigger events, pains, buying committee, disqualifying signals). Record the scores and the reasoning.
- `offer.md`: fill the client's row of `shared/frameworks/offer-messaging-matrix.md` (persona × pain → outcome, proof, CTA), plus proof points the company allows you to use and pricing posture.
- `voice.md`: tone, reading level, words to use and avoid, sign-off conventions.
- `copy-examples.md`: two to five approved examples with prospect details replaced by `{{placeholders}}`.
- `disqualifiers.md`: segments, account types and situations never to contact, plus the client's suppression sources (named, not copied).
- `competitors.md`: main alternatives and how the client wins against each.

## 3. Validate

```bash
python3 ${CLAUDE_PLUGIN_ROOT}/scripts/validate.py .
python3 ${CLAUDE_PLUGIN_ROOT}/scripts/build_index.py --root .
python3 ${CLAUDE_PLUGIN_ROOT}/scripts/scan_leaks.py --root .
```
Fix every finding.

## 4. Activate and register

1. Set `"status": "active"` in `client.json`, rebuild the index and re-validate.
2. Ask whether this company may contribute anonymized lessons to the shared brain. Default to **no**, and suggest the operator checks their employment agreement (IP and confidentiality clauses) before saying yes. This is not legal advice.
3. Write the registry entry to `.gtm/registry-entry.json` (git-ignored):
   ```json
   { "id": "<id>", "display_name": "...", "aliases": [], "domains": [], "repo": "<company-org>/gtm-client-<id>",
     "owners": ["@..."], "status": "active", "share_lessons": false }
   ```
4. Tell the operator the remaining steps, which happen outside this session:
   - Push the workspace to a private repo on the company's GitHub (the operator approves the push).
   - Add the entry to `registry/clients.json` in their personal `gtm-review` workspace and commit it there. The registry is the identity denylist, so the company's names can never reach the shared brain.
   - Clone the company repo into `gtm-review/clients/gtm-client-<id>` so the local Friday review can read it.
   - Store the Sending key in the password-manager path named by `secret_ref`; use a least-scope API v2 key from the company's workspace.
5. Commit the onboarding on a branch in the company repo.

## Rules

- Operator-only, user-invoked. Never infer client details from the web without the operator's go-ahead (the guard asks for unlisted domains).
- Never write secrets, prospect data or another client's information.
