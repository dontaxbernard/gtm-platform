# Runbook: leaving a company (offboarding)

**Goal:** when you leave, nothing of the company's data stays on your side, and you can show it.

## Before your last day

1. If the company has its own GitHub repository, commit and push everything it should keep (if it has none, the copy offboarding writes is its record): `git status`, then `git push`. `gtm offboard` warns you if anything isn't pushed, but it can't push for you.
2. If someone takes over, give them access to the company's `gtm-client-<id>` repo on the company's GitHub. It belongs to the company. A company with no repository gets everything in the zip file instead.
3. Know that offboarding is final. Every lesson and piece of evidence from the company is withdrawn, every copy of its key is deleted, and any unaccepted weekly review is thrown away. There is no option to keep lessons. If you work with the company again, onboard it again: it starts clean, with a new anonymous code, and nothing from before is read or restored.

## Run it

```
gtm offboard <company-id>
```

Quit every Claude Code session first, and run it from a plain terminal. It refuses, before changing anything, while a Claude Code session is running inside the company workspace, and it leaves Claude Code's settings file alone (and says so) while any session is running anywhere, because a running Claude Code writes both back. It also refuses, before changing anything, if any file in the shared brain can't be read (a half-written lesson, say): the message names each one; fix it or restore it with `git -C ~/gtm/gtm-review/shared checkout -- <file>`, then run it again.

Read the plan, then type the company id to confirm. Add `--yes` to skip the prompt in scripts.

What happens, in order:

| Step | Effect | Where to check |
|---|---|---|
| Withdraw evidence | The company's `client_ref` is removed from every lesson, pattern, anti-pattern and playbook. An entry or playbook built only from this company is deleted; one that no longer meets the promotion bar is demoted. A patch release is tagged (a new tag even if a run before this one stopped halfway) | `~/gtm/gtm-review/shared`: `git log -1`, `git tag` |
| Data breakdown | Before anything is deleted, a breakdown of the company's data is written: its tests and results, the other files in your copy of its workspace, its part of each shared lesson and playbook and what happens to each, and where its key was kept. Default `~/Downloads/<id>-data-breakdown-<date>.md` (a rerun adds `-2`, `-3`); choose another with `--breakdown FILE`. It is written before the key or anything else is deleted, and can't go inside any of gtm's folders (`~/gtm`, `gtm-review`, the workspace, the plugin's data, `~/.config/gtm`); gtm keeps no other copy. If this is your own business, keep both files: they may be your only record. If you ran the engine for another company, send both, check it can open them, then delete yours. A rerun of an already-offboarded company writes a short updated copy that records the re-check It lists only that company's part, never another company's code or numbers | the file named in the plan and at the end |
| Company's copy | Every file in the workspace and its git history (`history.bundle`) are written to `<breakdown name>-workspace.zip`, next to the breakdown and with the same path rules, then read back. Only after that is anything deleted. Your shared brain is never in it. Lead lists and spreadsheets (`*.csv`, `*.xls`, `*.xlsx`), key files (`*.key`, `*.pem`), `exports/`, `.env` and `*.local.*` files are left out, in upper or lower case, and named in the plan and the breakdown: move out any the company should keep. A link inside the workspace, or a copy that can't be written, stops offboarding with nothing deleted. Keep it or send it, as for the breakdown | the file next to the breakdown |
| End open reviews | Every unaccepted weekly-review branch and the unfinished review workspace are deleted, because each was prepared while the company was in. Collecting, accepting or undoing anything that carries the company's code is refused from now on | `git branch --list 'friday-review/*'` in the shared brain prints nothing |
| Review-log record | `review-log/offboarding-<date>-<rand4>.md` with the `client_ref` only | shared brain |
| Delete the key | The keychain item `gtm-sending-<id>` is deleted, even if the workspace is already gone, and so is any copy of it you saved by hand in Keychain Access. If a copy can't be deleted (you clicked Deny, say), the receipt starts with **NOT COMPLETE** and the steps to delete it, and the command exits with an error; run it again afterwards for a complete receipt. For `op://`, `vault:` or `env:` references you are told to delete it there | macOS: `security find-generic-password -a gtm -s gtm-sending-<id>` should fail. Linux: `secret-tool lookup service gtm account gtm-sending-<id>` should print nothing |
| Delete local data | The company's audit log in `audit/` is committed first (push it, with any other unpushed work, before you confirm). Then the workspace folder, the plugin's per-company session state and audit lines, any unread sending-tool captures, and Claude Code's history of the workspace are deleted: each transcript whose recorded folder is inside the workspace, its file backups, to-do lists and session files, the typed prompts in `history.jsonl`, and the workspace's entry in `.claude.json`. Afterwards the same search runs again | `ls ~/gtm/gtm-review/clients`, `ls ~/.claude/projects` |
| Deactivate | The registry entry becomes `inactive` with sharing off; its names stay on the blocklist | `~/gtm/gtm-review/registry/clients.json` |
| Complete or not | The receipt starts with **NOT COMPLETE** and numbered steps while anything is left: a key copy gtm couldn't delete, a key kept in 1Password, Vault or your shell (delete it, then run `gtm offboard <id> --key-deleted`), or the company's name still in the shared brain. The command exits with an error until a rerun finds nothing left. Releases of the shared brain are refused while it holds a departed company's code | the top of the receipt |
| Receipt | Printed and saved to `~/gtm/gtm-review/offboarding/<date>-<id>.md`, with "Still on this computer" (what the second search found) and "Not touched by this command" sections | that file |

## After

1. Ask the company to revoke the sending-tool API key on its side.
2. Push your shared brain and `gtm-review` to your personal GitHub.
3. Run `gtm sync <id>` in your other company workspaces to pick up the new shared-brain release.
4. If this is your own business, keep both files: they may be your only record. If you ran the engine for another company, send both, check it can open them, then delete yours. Share the receipt if they ask for it.

## If something fails

`gtm offboard` is safe to run again: finished steps are skipped and the rest is re-checked.

- **"has no client_ref and GTM_REF_SALT is not set"**: an entry created before refs were recorded, and `gtm offboard` couldn't read your salt from where `GTM_REF_SALT_REF` points (default `keychain:gtm-ref-salt`). Check the salt is there (macOS: `security find-generic-password -a gtm -s gtm-ref-salt` shows an item; Linux: `secret-tool lookup service gtm account gtm-ref-salt` prints something), or point `GTM_REF_SALT_REF` at your password-manager copy, and rerun.
- **Leak check reports mentions**: run `gtm validate ~/gtm/gtm-review`, remove the mentions in the shared brain, commit, and rerun.
- **Workspace not deleted** because of an error: fix the cause and rerun; nothing else is repeated.
- **"Claude Code is still running inside"**: quit those sessions (the message names the process ids) and rerun.
- **Receipt lists transcripts it could not tell apart**: Claude Code names its folders after the workspace path with every symbol turned into `-`, so a folder such as `...-gtm-client-acme-old` might be yours or another folder's. Open each listed transcript and delete it if it was the company's.
- **Settings file left alone**: a Claude Code session was running. Quit them all and rerun.

What the command doesn't reach: the shared brain's git history (below), any copy of it you pushed elsewhere (including weekly-review branches you pushed: delete them there with `git push origin --delete friday-review/<date>`), other workspaces until their next `gtm sync`, transcripts of sessions run from `gtm-review`, Claude Code's shell snapshots, and backups Claude Code made of its settings file. The receipt lists these too.

Git history: the shared brain's earlier commits and tags still hold the evidence as it was (a `client_ref` and aggregate numbers, never the company's name). Releases from now on don't, and `gtm sync` moves your other workspaces to them.

## Rules

- Never delete a registry entry; `inactive` is the terminal state, and it keeps the company's names blocked.
- Never write the company's name, aliases, domains or repo name into the shared brain or its review log.
