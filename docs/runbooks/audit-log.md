# Runbook: the company's audit log

Use this runbook when a company asks what the AI assistant did in its account, or when `gtm audit` or
`gtm validate` says the audit log doesn't match how the hooks write it.

**What it is.** In a company workspace the engine's hooks write `audit/<computer>/YYYY-MM.jsonl` in the company's
own repository: the guard's decision before each tool call it checks (`pass`, `allow`, `ask`, `deny`),
`prompted` when Claude Code shows you a permission prompt, and `ran` or `failed` afterwards. No tool input or
output is recorded. Each line carries the SHA-256 of the line before it. The format is explained, with an example
line, in the workspace's `audit/README.md`. The assistant can't write there (guard G4 and G8 refuse it, even with
your yes). If a line can't be written (a full disk, say), the guard asks you before the call runs instead of
letting it through unrecorded.

**Answering "what did the AI change in our account?"**
1. `gtm audit <company-id>`: checks every chain and counts the calls that asked for a yes: how many ran after you
   were shown the prompt, ran with no prompt (a permission rule or mode answered), failed, or didn't run. It ends
   with each chain's length and last hash.
2. Sending-tool calls are the lines whose `tool` starts with `mcp__sending__`; those that could change something
   are `ask` lines. The log says which tool and when, not which campaign: give the company the times, and their
   sending tool's activity history shows the details.
3. The folder is already in the company's repository once you push.

**Keeping it with the company.** `gtm start` commits the lines written since the last commit, on a commit of their
own (`chore: company audit log`) whose message records each chain's length and last hash. `gtm offboard` does the
same before it looks for unpushed work. Push as you would any other work.

**If the check reports an error:**
1. Don't edit the log to make it pass: a log that only passes after a hand edit is the thing the check exists to
   show.
2. Find when it changed: `git log -p -- audit/` shows every committed version, and each audit commit's message
   gives the chain's length and last hash at that time.
3. Tell the company what the check found and when, then commit the log as it is:
   `git add audit && git commit -m "chore: company audit log (check failed, see note)" -- audit`. New lines keep
   being written, and `gtm audit` keeps reporting the old break, which is the point: it stays on record.

4. If you looked into it and the company agrees on what happened, record that: `gtm audit <company-id> --accept
   "what happened and who agreed"`. It writes `audit/accepted.json`; those problems then show as warnings carrying
   your reason, the date and `GTM_OPERATOR`, and only a new problem fails the check. Commit it like the log (`gtm
   start` does). Run it in your own terminal: in a session the guard refuses it (G4), so the assistant can't wave
   problems through.

**A warning, not an error:** `the line before was damaged (a write cut off)` means a crash cut a line off and the
hooks recorded a `break` before carrying on. Nothing to fix.

**Commands that ask in a company workspace.** `git reset --hard`/`--merge`/`--keep`, `git stash` (except `list`
and `show`), `git clean` (except `-n`), and `git checkout`/`switch`/`restore` with `-f`, `.` or `--` can throw away
audit lines not yet committed, so the guard asks first (and refuses in review mode).

**Where the check runs.** `gtm audit` and `gtm validate` (in a company workspace) both run it and fail on an error.
`gtm start` and `gtm offboard` commit the log even when the check fails, and say so, so a damaged log never
blocks the work or goes uncommitted.

**Limits.** The log is written on your computer, so it shows changes made after the fact, not a chain rewritten
whole before it was pushed; the pushed commits are what pin it. It doesn't record who answered a prompt, only that
one was shown. Lines exist only for sessions on a computer with the engine's hooks. The lock that keeps two sessions from
writing at once is a POSIX file lock (macOS and Linux, the platforms the engine supports). `prompted` comes from
Claude Code's PermissionRequest hook and `failed` from PostToolUseFailure: both follow Claude Code's documentation
and are tested with recorded inputs, not yet in a live session. Anyone who can push to the company's repository
can add well-formed lines: the log shows changes, it is not a signature.
