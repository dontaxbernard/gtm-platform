---
name: offboard-client
description: Offboarding procedure for when you leave a company. Hands the company workspace back, marks the company inactive in your registry, withdraws its evidence from the shared brain when your agreement requires it, removes local copies and keys, and records the offboarding in the review log without identifiers.
disable-model-invocation: true
allowed-tools: Read Grep Glob Write Edit Bash(python3 ${CLAUDE_PLUGIN_ROOT}/scripts/*)
---

# /gtm:offboard-client

Run by the operator in their personal `gtm-review` workspace (`gtm offboard <client-id>` opens it with `GTM_REF_SALT` resolved from `GTM_REF_SALT_REF`). Every step that changes GitHub, the password manager or Sending is done by the operator, outside this session, and confirmed back to you. Runbook: `docs/runbooks/client-offboarding.md` in gtm-platform.

The promise this procedure keeps: when the operator leaves, nothing of the company's data stays on their side. Start by confirming the client id and the last working day. The company's lessons are **withdrawn** from the shared brain by default. They **stay** only when the registry entry has `"share_lessons": true` (the employer agreed) and the operator explicitly says to keep them; otherwise never offer it as the default.

## 1. Company workspace

The company owns `gtm-client-<id>` on its GitHub and keeps it. The operator makes sure everything is committed and pushed, hands ownership to whoever takes over, and loses access when they leave. Never archive or delete the company's repo from here.

## 2. Registry

Edit `registry/clients.json`: set the company's `"status": "inactive"` and `"share_lessons": false`. Keep the entry (names, aliases, domains): it stays in the identity denylist, so the company can never leak into the shared brain later. Validate:
```bash
python3 ${CLAUDE_PLUGIN_ROOT}/scripts/validate.py . --registry registry/clients.json
```
Commit on a branch. Inactive companies are skipped by the local Friday review.

## 3. Evidence removal (default)

`client_ref` is an HMAC keyed by `GTM_REF_SALT`, which only this workspace has. If `GTM_REF_SALT` is not set, stop and tell the operator to set `GTM_REF_SALT_REF` and rerun `gtm offboard <id>`.
1. Create a branch in `shared/` (the shared-brain checkout).
2. Run, writing the summaries outside the repo:
   ```bash
   python3 ${CLAUDE_PLUGIN_ROOT}/scripts/offboard_evidence.py --shared shared --client-id <id> \
     --summary-json .gtm/offboard-summary.json --summary-md .gtm/offboard-summary.md
   ```
   It removes that `client_ref` from the `evidence` of every lesson, pattern and anti-pattern and from playbook `client_refs`, recomputes effect ranges, demotes entries that no longer meet the promotion bar (universal → segment, `active` → `candidate`, no evidence left → `deprecated`), retires playbooks with no sources left, and rebuilds `index.json`.
3. Validate `shared/` with `validate.py shared --registry registry/clients.json` and `scan_leaks.py --root shared --registry registry/clients.json`.
4. Commit and show the operator the summary. The operator pushes the branch and merges it on their shared-brain repo; the release workflow tags a new version.

## 4. Local copies and keys

- The operator deletes the local clone at `clients/gtm-client-<id>` and any exports of company data on their machines. Company data must not leave with them.
- The operator deletes the password-manager item named by the company's `secret_ref` and asks the company to revoke the Sending API key. If the key may have been exposed, follow the key-leak runbook instead.

## 5. Review-log record (no identifiers)

Write `shared/review-log/offboarding-YYYY-MM-DD-<rand4>.md` on the same branch: the date, `client_ref` only (from the summary), withdraw or stay, the number of entries changed and demoted, and the branch or PR link. Never the company's name, aliases, domains or repo name.

## 6. Close out

Give the operator a removal receipt they can show the employer: `client_ref`, entries changed and demoted, playbooks retired, whether the local clone and the key are gone, and that `scan_leaks.py` found no company identifiers in `shared/`. List anything still pending (merge, key revocation by the company) and who owns it.

## Rules

- Operator-only, user-invoked. Never delete files or repos yourself.
- Never remove the company from the registry; `inactive` is the terminal state.
- Never write the company's identity into any shared-brain file or log.
