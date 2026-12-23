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
2. Before changing anything, writes the company's data breakdown to `~/Downloads/<id>-data-breakdown-<date>.md` (or `--breakdown FILE`, never inside any of gtm's folders): its tests and results, the rest of the workspace by kind, its part of each shared lesson and playbook and what happens to each, and where its key was kept. Only that company's part; gtm keeps no other copy. It is written before the key is deleted, and a bad path stops offboarding with nothing changed. Next to it goes `<same name>-workspace.zip`: every file in the workspace and its history, read back before anything is deleted, so a company with no GitHub keeps its records. Lead lists, spreadsheets, key files, exports and local settings are left out and named in the plan. If this is your own business, keep both files: they may be your only record. If you ran the engine for another company, send both, check it can open them, then delete yours: never tell someone to delete the files before you know which it is.
3. Withdraws every piece of the company's evidence from the shared brain, always (offboarding is final; there is no option to keep lessons): removes its `client_ref` from every lesson, pattern, anti-pattern and playbook, recomputes effect ranges, demotes entries that no longer meet the promotion bar (universal → segment, `active` → `candidate`, no evidence left → `deprecated`), retires playbooks with no sources, and releases a patch version. It also deletes every unfinished or unaccepted weekly review, since each was prepared while the company was in (redo it with `gtm review --fresh`). From then on, accepting a review, collecting one and undoing a learning-loop run all refuse anything that carries the company's code.
4. Writes `review-log/offboarding-<date>-<rand4>.md` in the shared brain with the `client_ref` only.
5. Refuses, before changing anything, while a Claude Code session is running inside the company workspace (it would keep writing that session's history). It also refuses, before changing anything, if a shared-brain file can't be read or has a field of the wrong shape, and names each bad file.
6. Deletes the company's sending-tool key from the keychain, including a copy the operator saved by hand in Keychain Access (if one can't be deleted, the receipt opens with NOT COMPLETE and the exact steps, and the command exits with an error until a rerun finds no copy), or reminds the operator to delete it in 1Password, Vault or their shell), the local workspace, the plugin's per-company session state and audit-log lines, and Claude Code's history of the workspace: session transcripts, file backups, to-do lists, typed prompts and its settings entry. The settings entry is left (and reported) while any Claude Code session is running.
7. Marks the company `inactive` in the registry and keeps its names there, so they stay blocked from the shared brain.
8. If the company is onboarded again later, it starts clean: a new anonymous code, its old codes stay blocked, and its tests from before the new onboarding are never read.
9. Prints a removal receipt and saves it to `gtm-review/offboarding/<date>-<id>.md`. The receipt lists anything still on the computer that it could not attribute for sure, and what the command does not touch.

## Before the operator runs it (in the company workspace)

- Check `git status` and whether the branch is pushed. Help the operator commit and push anything the company should keep. Don't push yourself.
- Remind them that the company's own GitHub repo, if it has one, is the company's and stays as it is. A company without one keeps only the zip file, so an operator who ran the engine for another company checks it was received and opens before deleting theirs, and one whose own business it is keeps it.
- Tell them to quit every Claude Code session first, including this one, and run `gtm offboard` from a plain terminal.

## After it runs

- Read the receipt with the operator. Work through its "Still on this computer" list: transcripts it could not attribute are listed with their folder, and a settings entry left because Claude Code was running is removed by running `gtm offboard` again with every session closed. A non-zero leak-check count means the company's name or domain still appears in the shared brain: find it with `python3 ${CLAUDE_PLUGIN_ROOT}/scripts/scan_leaks.py --root shared --registry registry/clients.json` from `gtm-review` and help remove it through a commit in the shared brain.
- Remind them to push the shared brain and `gtm-review` to their personal GitHub, and to ask the company to revoke the sending-tool key on its side.
- Other company workspaces pick up the new shared-brain release with `gtm sync <id>`.

## If a step failed

The command is safe to run again: it skips what is already done and re-checks the rest. Read the error with the operator, fix the cause (a missing salt is the usual one when an old registry entry has no `client_ref`: set `GTM_REF_SALT_REF`), and rerun `gtm offboard <company-id>`.

## Rules

- Operator-only, user-invoked. Never delete files, keys or repos yourself.
- Never remove the company from the registry; `inactive` is the terminal state.
- Never write the company's identity into any shared-brain file or log.
