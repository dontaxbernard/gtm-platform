---
name: new-client
description: Setup interview for a company workspace that gtm onboard just created. Fills the segment in client.json and the six context files using the shared ICP rubric and offer-messaging matrix, then validates and commits. The workspace, key and registry entry already exist.
disable-model-invocation: true
---

# /gtm:new-client

`gtm onboard <company-id>` has already done the mechanics: the company's sending-tool key is in the operator's keychain, the workspace exists with `client.json` (`status: active`), the company is in the operator's registry with lesson sharing off unless they opted in, and `shared/` holds a local copy of the shared brain. It offers to open this interview at the end; the operator can also run it later from the workspace. File and field names say "client" (`client.json`, `client_ref`) for historical reasons; in this platform a client is simply the company the operator works at.

If `client.json` is missing, stop and tell the operator to run `gtm onboard <company-id>` in a terminal.

Interview one topic at a time, write as you go, and show each file before moving on. The operator can stop at any point; whatever is written stays. Context files describe segments and personas, never individual people: no names, emails or phone numbers (the guard blocks them).

## 1. `client.json`

Confirm or fill:
- `aliases` (every name the company is known by, including abbreviations) and `domains`. These feed the identity denylist that keeps the company out of the shared brain, so be thorough. If you add any, tell the operator to add them to the registry entry in `gtm-review/registry/clients.json` too.
- `segment`: `verticals`, `company_sizes` (`1-10`, `11-50`, `51-200`, `201-400`, `401-1000`, `1001-5000`, `5000+`), `personas`, `geos`. Use the vertical and persona names already used in `shared/` lessons where they fit, so lessons match.
- `offer_type` (kebab-case), `channels` (`email` first; `linkedin`, `phone` when connectors exist).
- `limits` (`daily_send_cap`, `guardrail_min_delivered`): onboarding wrote the defaults (350 a day, 100 per arm). Ask the questions in the platform's `docs/CALIBRATION.md` (how many sending mailboxes and domains, their age and warmup, recent bounce and spam rates, any company limit, the company's stage). Suggest numbers using its formula and stage table, and show your working. The operator decides; write only the numbers they choose.
- `crm` (`system`, `attribution_enabled`), `data_retention_days` (the company's retention policy, default 730), optional `min_plugin_version`.

Never touch `connectors.sending.secret_ref`, and never accept a raw key. If the operator pastes one, it is now in this session's history: tell them to revoke it in the sending tool and create a new one right away, then run `gtm key <company-id>` in a terminal to store the new key. Don't repeat the key back.

## 2. Context files (`context/`)

The template has a skeleton for each. Use the shared frameworks as the structure:
- `icp.md`: score each target segment with `shared/frameworks/icp-rubric.md` (firmographics, trigger events, pains, buying committee, ability to pay, proof). Record the scores and the reasoning.
- `offer.md`: fill rows of `shared/frameworks/offer-messaging-matrix.md` (persona × pain → outcome, proof, offer, CTA), plus the proof points the company allows the operator to cite and its pricing posture.
- `voice.md`: tone, reading level, words to use and avoid, sign-off conventions.
- `copy-examples.md`: two to five approved examples with prospect details replaced by `{{placeholders}}`.
- `disqualifiers.md`: segments, account types and situations never to contact, the company's suppression sources (named, not copied), and the legal basis per market from `shared/frameworks/outbound-compliance.md`.
- `competitors.md`: main alternatives, including the status quo, and how the company wins against each.

## 3. Validate and commit

```bash
python3 ${CLAUDE_PLUGIN_ROOT}/scripts/build_index.py --root .
python3 ${CLAUDE_PLUGIN_ROOT}/scripts/validate.py .
python3 ${CLAUDE_PLUGIN_ROOT}/scripts/scan_leaks.py --root .
```
Fix every finding, then commit on a branch (`setup/context`) and show the operator the summary. Pushing to the company's GitHub is the operator's call.

## 4. Wrap up

Tell the operator what is filled, what is still empty, and the next step: `/gtm:shared-brain` to see what has worked elsewhere for this segment, then `/gtm:experiment` to plan the first test.

## Rules

- Operator-only, user-invoked. Never infer company details from the web without the operator's go-ahead (the guard asks for unlisted domains).
- Never write secrets, prospect data or another company's information.
