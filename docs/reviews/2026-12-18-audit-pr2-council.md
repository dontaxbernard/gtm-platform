# AI review (llm-council): engine audit PR 2, 2026-12-18

Skill: llm-council (approved by the owner). Five advisors answered on their own, five reviewers judged the
anonymized answers, then a chairman gave the verdict against the code after the fixes. Every advisor, reviewer
and chairman finished. Advisors' answers are kept as condensed summaries. The five peer reviews are kept as a
recorded summary: their full text was lost when the working session's context was reset before this file was
written (the votes and every finding they raised are below).

## The question

Is this change ready to propose as one pull request, with zero follow-up pull requests? If not, exactly what
must change first? The change: PR 2 of 4 from the 17 Dec engine audit. H4: the sending key leaves the session's
environment (a `headersHelper` for a remote sending tool, a launcher for a local one; the session gets only a
fingerprint). H3: a tool named like a write is never a read, even when `client.json` lists it as one; protected
paths are compared without case. M1/M2: shell routes the guard missed (in-place editors, globs, archives,
package installs, DNS and other network tools, gist uploads) now ask or are denied.

## Advisors (anonymized as A to E for review)

- **A, Executor.** Not ready. (1) `gtm start` swept the operator's unfinished work into a commit (`git add -A`).
  (2) No Claude Code version check. (3) 1Password service-account and Vault tokens are stripped from the helper's
  environment. (4) A moved local server stopped every session.
- **B, Contrarian.** Not ready. (1) Two calls defeat H4: write a script that blanks the fingerprint and sets the
  server name, then `source` it. (2) The dirty-tree commit. (3) Old local servers with arguments are rewritten
  without them. (4) The write-verb list drops real reads such as `get_reply_stats`.
- **C, Outsider.** Not ready. (1) Docs still say the key is loaded into the session. (2) Connection failures
  don't reach the operator. (3) The verb rule is wider than the CHANGELOG says; no upgrade note. (4) The commit to
  a company repository isn't in the operator docs.
- **D, First Principles.** Not ready. A regex guard run as the same OS user can't be a boundary. `env -i` with
  the helper's settings passes. Word the claim exactly ("environment"), mark the denylist as a shortcut, test
  `env -i`, and name the root fix (separate OS user or a broker).
- **E, Expansionist.** Check tool output for the key too (PostToolUse); note re-encoded keys; say restart after
  a rotation; cap the scan size so a huge input can't time out the hook; fix comments that name their own file.

## Peer reviews (recorded summary)

Mapping: A = Executor, B = Contrarian, C = Outsider, D = First Principles, E = Expansionist.
- Strongest: B (3 votes, a concrete two-call bypass plus the dirty-tree commit), D (2 votes).
- Biggest blind spot: C, E and A (each missed the bypass).
- Missed by all five, fixed in round 2: the output watch must block on failure and match every tool; compound
  names (`get_and_delete_leads`) are writes; `tar x`, versioned `pip3.12` and `eval` of a substitution ask;
  quoted or escaped helper names and `env -i`/`-u` are denied; the upgrade keeps the inside-workspace check; a
  failed commit says how to finish; an old Claude Code gets a warning; stale and over-broad docs claims.

## Chairman

Agrees: the design is sound (the key leaves the session; the session holds only a fingerprint); round 2 fixed
nearly every concrete defect. Clash: D (redesign) versus B (close the bypasses); the change takes B's route with
D's framing (a marked shortcut on the guard's shell analysis, a Known limitations entry). Every raised point was
checked against the code: fixed, or documented as a limit.

Three new gaps, all fixed before commit:
1. `gtm sending-server` would start any absolute program with the key. Now it starts only the program the
   workspace's `.mcp.json` names, never one inside the workspace or the engine (negative tests: another program,
   one inside the workspace, missing and broken `.mcp.json`).
2. "The session stops" was false: `continue: false` ends Claude's turn. Every message and doc now says Claude
   stops and the operator closes the session; output too large to check is withheld, not shown.
3. A non-string value in `read_tools` raised instead of being skipped. Fixed, with a test.

Verdict after the fixes: ready to propose as one pull request.
