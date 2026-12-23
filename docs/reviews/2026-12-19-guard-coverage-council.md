# AI review (llm-council): safety guard coverage, 2026-12-19

Skill: llm-council (approved by the owner). Five advisors answered on their own, five reviewers judged the
anonymized answers, then a chairman gave the verdict. Every advisor, reviewer and chairman finished. Answers and
reviews are kept as condensed summaries, with every finding they raised.

## The question

Is this change correct, complete and safe, with zero follow-up pull requests? The owner chose (19 Dec, decision
card in the project thread) to make `hooks/` (the safety guard and the other Claude Code hooks) count in the 100%
line and branch coverage gate, in its own pull request, and to test the gaps. The change as reviewed: coverage
source `gtm` and `hooks` with coverage's `patch = ["subprocess"]`; CI and `.claude/CLAUDE.md` run
`pytest --cov=gtm --cov=hooks --cov-fail-under=100`; G0 refuses a built-in tool call whose text fields are
missing or not text; G4 asks before replacing a file it can't read; `>&2` no longer read as a file write; dead
code removed; the anonymizing salt written whole; `tests/test_hook_edges.py`; docs.

## Advisors

Mapping for review: A = Executor, B = Outsider, C = Contrarian, D = Expansionist, E = First Principles.

- **A, Executor.** Fix first: reproduced `test_guard_latency_under_200ms` failing on Python 3.12 in 4 of 4 runs
  (median 0.21 to 0.25 s), because every hook subprocess now starts coverage; 3.11 close to the limit; the
  webhook timing test at risk. Checked fine: `patch = ["subprocess"]` in coverage 7.17.5, identical numbers on
  3.11 to 3.13, data files combine, `hook_env` passes coverage's settings, the pre-commit hook is unaffected.
  Also: README still showed `pytest --cov=gtm`; write and check the PR description.
- **B, Outsider.** Fix first, on wording: say what `pull_capture` is; the old coverage figures disagreed between
  the changelog and the build report; the README test count was stale; `c-unsalted` still happens when the salt
  can't be written; G0 now refuses in platform mode too; "G4 asks (denies in review)" is jargon; two loose test
  assertions; a full-reason string match; Windows file permissions.
- **C, Contrarian.** Fix first: `<>` (open for reading and writing) was never a write, so `echo x 1<> clients/a/x.md`
  passed in a review workspace; the salt race (`exists()` then `os.replace`) overwrites a good salt for good, and
  the `shortcut:` said "for one call"; `os.link` had no fallback for disks without hard links; G0's fields were
  never checked against what Claude Code sends (Monitor; the notebook `file_path` fallback).
- **D, Expansionist.** Ship, with cheap additions: a test that every field a rule reads is in G0's list (found
  the notebook drift); a test per rule id; a property test of `guard.evaluate`; a test keeping future hooks in
  the gate; `skills/shared-brain/query.py` is outside any gate.
- **E, First Principles.** Fix first: coverage shows a line ran, not that a refusal is needed. Confirmed the
  redirect and G4 fixes. Found the salt race and a salt file that isn't UTF-8 raising on every call (every audit
  line lost until a hand edit). Wants a per-rule attack table, a mutation check, a property test of the shell
  parser, or those gaps in Known limitations.

## Peer review

- Strongest: E (three reviewers), C (one), A (one). Biggest blind spot: B (four), D (one).
- Missed by all five: `writer_id()`, the audit chain's name, has the same write pattern (no hard-link fallback,
  and a damaged file made the guard ask on every call until deleted by hand); no way back if G0 wrongly refuses a
  tool after a Claude Code update; no fsync before the link; advisors ran only pytest.

## Chairman's verdict

Fix first. In this pull request: time the two timing tests without coverage inside the hook and run the CI
command on 3.11, 3.12 and 3.13; one helper for the salt and the writer id that writes whole, re-reads before
replacing, falls back when hard links fail, and replaces an empty, undecodable or invalid file; `<>` and `N<>`
as writes with a review-workspace test; notebook fields agreeing with G0, and a test that every field a rule
reads is checked; pin the loose assertions; docs (README command and count, one source for the old figures,
`c-unsalted`, platform mode, how to recover if G0 wrongly refuses). May go in Known limitations: no mutation
check, no property tests of the guard or the shell parser, `skills/shared-brain/query.py` outside the gate,
POSIX-only permission checks, no fsync (a crash now leaves no file, which is safe).

## What was done

All of the above. Checking Claude Code's own tool input types (`sdk-tools.d.ts`, 2.1.332) for the recorded-payload
point showed that Monitor's `command` is optional and it can watch a WebSocket address instead, which went past
the guard unchecked: Monitor is now checked on its own in G0, and its address is held to the web allowlist (G13).
Recorded payloads from a live session were not added (no live session here); the field list is taken from those
types and pinned by `test_every_field_the_rules_read_is_checked_by_g0`. The per-rule attack table, mutation check
and property tests are in the README's Known limitations, not built.
