---
name: offboard-client
description: Explains and supports leaving a company. gtm offboard does the work in one command (withdraws the company's evidence from the shared brain, deletes its key and local workspace, deactivates it, writes a receipt); this skill prepares for it, reads the receipt, and recovers if a step failed.
disable-model-invocation: true
allowed-tools: Read Grep Glob Bash(python3 ${CLAUDE_PLUGIN_ROOT}/scripts/*)
---

# /gtm:offboard-client

The promise this procedure keeps: when the operator leaves a company, nothing of the company's data stays on their side. The command is `gtm offboard <company-id>`, run in a terminal. It needs no Claude session, so never run it yourself; it deletes local data after the operator types the company id. Runbook: `docs/runbooks/client-offboarding.md` in gtm-platform.

## What `gtm offboard` does

1. Shows the plan and warns about anything the company could lose: uncommitted changes, commits not pushed to the company's GitHub, or a workspace that was never pushed.
2. Withdraws the company's evidence from the shared brain **by default**: removes its `client_ref` from every lesson, pattern, anti-pattern and playbook, recomputes effect ranges, demotes entries that no longer meet the promotion bar (universal → segment, `active` → `candidate`, no evidence left → `deprecated`), retires playbooks with no sources, and releases a patch version. With `--keep-lessons` the anonymized lessons stay, but only if the registry entry has `"share_lessons": true` (the company agreed).
3. Writes `review-log/offboarding-<date>-<rand4>.md` in the shared brain with the `client_ref` only.
4. Deletes the company's sending-tool key from the keychain (or reminds the operator to delete it in 1Password, Vault or their shell), the local workspace, and the plugin's per-company session state.
5. Marks the company `inactive` in the registry and keeps its names there, so they stay blocked from the shared brain.
6. Prints a removal receipt and saves it to `gtm-review/offboarding/<date>-<id>.md`.

## Before the operator runs it (in the company workspace)

- Check `git status` and whether the branch is pushed. Help the operator commit and push anything the company should keep. Don't push yourself.
- Remind them that the company's own GitHub repo is the company's and stays as it is.

## After it runs

- Read the receipt with the operator. A non-zero leak-check count means the company's name or domain still appears in the shared brain: find it with `python3 ${CLAUDE_PLUGIN_ROOT}/scripts/scan_leaks.py --root shared --registry registry/clients.json` from `gtm-review` and help remove it through a commit in the shared brain.
- Remind them to push the shared brain and `gtm-review` to their personal GitHub, and to ask the company to revoke the sending-tool key on its side.
- Other company workspaces pick up the new shared-brain release with `gtm sync <id>`.

## If a step failed

The command is safe to run again: it skips what is already done and re-checks the rest. Read the error with the operator, fix the cause (a missing salt is the usual one when an old registry entry has no `client_ref`: set `GTM_REF_SALT_REF`), and rerun `gtm offboard <company-id>`.

## Rules

- Operator-only, user-invoked. Never delete files, keys or repos yourself.
- Never remove the company from the registry; `inactive` is the terminal state.
- Never write the company's identity into any shared-brain file or log.
