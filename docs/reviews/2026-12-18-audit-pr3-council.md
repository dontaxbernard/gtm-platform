# AI review (llm-council): engine audit PR 3, 2026-12-18

Skill: llm-council (approved by the owner). Five advisors answered on their own, five reviewers judged the
anonymized answers, then a chairman gave the verdict against the code after the fixes. Every advisor, reviewer
and chairman finished. Advisors' answers and the peer reviews are kept as condensed summaries, with every finding
they raised.

## The question

Is this change ready to propose as one pull request, with zero follow-up pull requests? If not, exactly what
must change first? The change: PR 3 of 4 from the 17 Dec engine audit, finding M3: the employer had no audit
trail of its own (the guard's log was a local file on the operator's laptop, deleted at offboarding, unchained,
recording the guard's decision and not what happened at the prompt). Fix: in a company workspace the hooks write
a chained log in `audit/` of the company's own repository; `gtm audit` checks it; `gtm start` and `gtm offboard`
commit it; the assistant can't write there.

## Advisors (round 1)

Mapping for review: A = Outsider, B = Expansionist, C = Executor, D = Contrarian, E = First Principles.

- **A, Outsider.** "Approved" overstated (a permission rule gives the same ask then ran pair); the log is
  self-attested; the company-facing doc oversold "every tool call"; jargon undefined; the runbook can't say which
  campaign changed; the template README told the company to run an engine script.
- **B, Expansionist.** Lockout: a damaged or cut last line made every later write fail, silently. A cut line
  glued to the next one; strict UTF-8 decode mid-character; two computers fork one chain; clock skew across a
  month. Upside: record each chain's head hash in the audit commit.
- **C, Executor.** The same lockout. PostToolUse fires only on success, so a call approved then failed counted
  as not run. Multi-computer forks; log volume; month skew.
- **D, Contrarian.** The lockout; a failed audit write still let the call run (fail-open); the lock had no
  timeout; `fcntl` is POSIX only; the operator can rewrite the whole log; justify `--no-verify`.
- **E, First Principles.** The lockout; `gtm validate` turned audit problems into errors that block every
  workspace commit; forks read as tampering; approval overclaimed; uncommitted lines swept up by other commits;
  the log is forgeable by the operator until pushed.

## Fixes after round 1

One chain per computer (`audit/<writer>/YYYY-MM.jsonl`); a damaged last line gets a `break` line and the chain
goes on; a cut line is ended first; `surrogateescape` decoding; the month never goes backwards; the lock gives up
after 3 seconds and is marked as a shortcut; a failed write turns pass or allow into an ask; counts say "ran after
the prompt was shown" and "ran with no prompt shown" instead of "approved"; a PostToolUseFailure hook records
`failed`; the audit commit records each chain's length and last hash; the check moved out of the commit path.

## Peer reviews (round 2)

Mapping: A = Executor, B = Outsider, C = Contrarian, D = Expansionist, E = First Principles.
- Strongest: E (3 votes), B (1), C (1). Biggest blind spot: B (4), E (1).
- New findings, all fixed: an empty newest month restarted the chain at 1 (reproduced twice); an ask repeated
  twice counted as two calls; any break with a matching hash excused problems, and a break with no damage wasn't
  flagged; a race on the writer-id file; `RecursionError` on deeply nested junk; the line count after a break;
  `git reset --hard`, `stash`, `clean` and forced `checkout` can drop uncommitted lines (now they ask);
  PermissionRequest carries no `tool_use_id` (prompts are paired by `call_ref`, a hash of tool and input); no way
  to record a problem as looked-into (`gtm audit --accept`); offboarding committed inside a function named for
  warnings; a log failing its check was committed with no warning; Claude Code's own prompts counted separately;
  the `fcntl` shortcut marker; a silent failure in the output watch.
- Documented as limits: POSIX only; hooks outside the coverage gate; `prompted` and `failed` tested with recorded
  inputs, not yet in a live session; a line shows what was written, not who wrote it.

## Chairman

Agrees: the lockout, the overclaimed "approved", forks across computers, the operator's ability to forge, and the
unverified event shapes; all addressed or documented. Clash: blocking the call when a line can't be written
versus availability; the change takes the middle path (the call asks). Every raised point was checked against the
code with file and line.

Two gaps, both fixed before commit:
1. The assistant could run `gtm audit <id> --accept "x"` and turn every problem, "ran after the guard denied it"
   included, into a warning. Now any shell command in a company workspace that runs the check with `--accept`
   (directly, through `audit_log.py` or `-m`, quoted, escaped, abbreviated, or inside `bash -c`) is denied (G4),
   with eight negative tests; `--accept` takes no abbreviation; each accepted reason is stamped with the date and
   operator, and the file is committed with the log.
2. When the 64 KB tail read held only damaged lines, the break line was numbered from the window, not the chain,
   so the check stayed red. Now the writer reads the whole month, then the months before, and numbers the break
   from the last good line (tests for the same month and a new month).

Verdict after the fixes: ready to propose as one pull request.
