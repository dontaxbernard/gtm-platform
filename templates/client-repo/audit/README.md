# Audit log

This folder is the company's own record of what the AI assistant did in this workspace. The gtm engine's hooks
write it on the operator's computer; the assistant can't edit it (the engine refuses any change here, even with
the operator's yes). `gtm start` commits it, and the operator pushes it with the rest of the work.

## What's in it

One folder per computer that worked here (`w-` and 8 characters), one file per month, one line per event:

```json
{"seq":12,"ts":"2026-12-18T17:02:11Z","tool":"mcp__sending__start_campaign","tool_use_id":"toolu_01AB","call_ref":"9b1e04c2d7a35f18","decision":"ask","rule_id":"G10","permission_mode":"default","operator":"@alex-operator","prev":"3f9c…"}
```

- `tool`: what the assistant used. Names starting `mcp__sending__` are the company's sending tool; others are
  file reads, edits and shell commands.
- `decision`: `pass` (the engine had no objection), `allow` (a read the operator listed as safe), `ask` (the
  operator must say yes at a prompt), `deny` (refused); then `prompted` (the prompt was shown), `ran` (the tool
  ran) or `failed` (it ran and errored). `break` marks a line damaged by a crash, see below.
- `tool_use_id` ties the lines for one call together; `prompted` lines carry no `tool_use_id` (Claude Code doesn't
  give one there), so `call_ref`, a short hash of the tool's name and input, pairs them with their `ask`. `rule_id` names the engine's rule behind the decision.
  `permission_mode` is the assistant's permission setting at the time. `operator` is the GitHub username the
  operator's computer reports.
- No tool input or output is recorded. To see what a sending-tool call changed (which campaign, which leads),
  use the sending tool's own activity history at the same time.

## What it shows, and what it doesn't

- An `ask` followed by `prompted` and `ran` means the prompt was shown and the call went ahead. It doesn't record
  who clicked; an `ask` that `ran` with no `prompted` was answered by a permission rule or mode, not a person.
- Each line's `prev` is the SHA-256 of the line before (the first: 64 zeros), so changing, adding or removing a
  line breaks the chain. The operator checks it with `gtm audit <company-id>`.
- The log is written by the operator's own computer, so someone with that computer could rewrite a whole chain
  consistently before pushing it. What pins it is your git history: each audit commit's message records each
  chain's length and last hash, so a later rewrite no longer matches a pushed commit.
- Lines exist only for sessions on a computer with the engine's hooks.
- A `prompted` with no matching `ask` is a prompt Claude Code showed on its own (its own rules for a tool the
  engine let through); the check counts these as other prompts.
- The chain shows changes; it doesn't prove who wrote a line. Anyone who can write to this repository could add
  a well-formed line, a `break` included, so read a `break` together with the commit that brought it.
- `break`: if a crash cut a line off, the next write records a `break` and the chain goes on; the check warns.
- `accepted.json`, if present, lists problems the operator looked into and recorded a reason for
  (`gtm audit <company-id> --accept "reason"`, in their own terminal: the assistant is refused), with the date;
  the check shows them as warnings with that reason, and git history shows when the file changed.
