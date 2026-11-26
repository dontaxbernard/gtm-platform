# Runbook: leaving a company (offboarding)

**Goal:** when you leave, nothing of the company's data stays on your side, and you can show it.

## Before your last day

1. In the company workspace, commit and push everything the company should keep: `git status`, then `git push`. `gtm offboard` warns you if anything isn't pushed, but it can't push for you.
2. If someone takes over, give them access to the company's `gtm-client-<id>` repo on the company's GitHub. It belongs to the company.
3. Decide about lessons. The default is to **withdraw** them. Keep them (`--keep-lessons`) only if the company agreed in writing to share anonymized lessons and the registry entry says `"share_lessons": true`.

## Run it

```
gtm offboard <company-id>
```

Quit every Claude Code session first, and run it from a plain terminal. It refuses, before changing anything, while a Claude Code session is running inside the company workspace, and it leaves Claude Code's settings file alone (and says so) while any session is running anywhere, because a running Claude Code writes both back.

Read the plan, then type the company id to confirm. Add `--yes` to skip the prompt in scripts.

What happens, in order:

| Step | Effect | Where to check |
|---|---|---|
| Withdraw evidence | The company's `client_ref` is removed from every lesson, pattern, anti-pattern and playbook. An entry or playbook built only from this company is deleted; one that no longer meets the promotion bar is demoted. A patch release is tagged (a new tag even if a run before this one stopped halfway) | `~/gtm/gtm-review/shared`: `git log -1`, `git tag` |
| Review-log record | `review-log/offboarding-<date>-<rand4>.md` with the `client_ref` only | shared brain |
| Delete the key | The keychain item `gtm-sending-<id>` is deleted, even if the workspace is already gone. For `op://`, `vault:` or `env:` references you are told to delete it there | macOS: `security find-generic-password -a gtm -s gtm-sending-<id>` should fail. Linux: `secret-tool lookup service gtm account gtm-sending-<id>` should print nothing |
| Delete local data | The workspace folder, the plugin's per-company session state and audit lines, any unread sending-tool captures, and Claude Code's history of the workspace are deleted: each transcript whose recorded folder is inside the workspace, its file backups, to-do lists and session files, the typed prompts in `history.jsonl`, and the workspace's entry in `.claude.json`. Afterwards the same search runs again | `ls ~/gtm/gtm-review/clients`, `ls ~/.claude/projects` |
| Deactivate | The registry entry becomes `inactive` with sharing off; its names stay on the blocklist | `~/gtm/gtm-review/registry/clients.json` |
| Receipt | Printed and saved to `~/gtm/gtm-review/offboarding/<date>-<id>.md`, with "Still on this computer" (what the second search found) and "Not touched by this command" sections | that file |

## After

1. Ask the company to revoke the sending-tool API key on its side.
2. Push your shared brain and `gtm-review` to your personal GitHub.
3. Run `gtm sync <id>` in your other company workspaces to pick up the new shared-brain release.
4. Share the receipt with your employer if they ask for it.

## If something fails

`gtm offboard` is safe to run again: finished steps are skipped and the rest is re-checked.

- **"has no client_ref and GTM_REF_SALT is not set"**: an entry created before refs were recorded, and `gtm offboard` couldn't read your salt from where `GTM_REF_SALT_REF` points (default `keychain:gtm-ref-salt`). Check the salt is there (macOS: `security find-generic-password -a gtm -s gtm-ref-salt` shows an item; Linux: `secret-tool lookup service gtm account gtm-ref-salt` prints something), or point `GTM_REF_SALT_REF` at your password-manager copy, and rerun.
- **Leak check reports mentions**: run `gtm validate ~/gtm/gtm-review`, remove the mentions in the shared brain, commit, and rerun.
- **Workspace not deleted** because of an error: fix the cause and rerun; nothing else is repeated.
- **"Claude Code is still running inside"**: quit those sessions (the message names the process ids) and rerun.
- **Receipt lists transcripts it could not tell apart**: Claude Code names its folders after the workspace path with every symbol turned into `-`, so a folder such as `...-gtm-client-acme-old` might be yours or another folder's. Open each listed transcript and delete it if it was the company's.
- **Settings file left alone**: a Claude Code session was running. Quit them all and rerun.

What the command doesn't reach: the shared brain's git history (below), any copy of it you pushed elsewhere, other workspaces until their next `gtm sync`, transcripts of sessions run from `gtm-review`, Claude Code's shell snapshots, and backups Claude Code made of its settings file. The receipt lists these too.

Git history: the shared brain's earlier commits and tags still hold the evidence as it was (a `client_ref` and aggregate numbers, never the company's name). Releases from now on don't, and `gtm sync` moves your other workspaces to them.

## Rules

- Never delete a registry entry; `inactive` is the terminal state, and it keeps the company's names blocked.
- Never write the company's name, aliases, domains or repo name into the shared brain or its review log.
