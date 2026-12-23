# AI review (llm-council): branch rules warns instead of failing, 2026-12-23

Skill: llm-council (approved by the owner). Five advisors answered on their own, five reviewers judged the
anonymized answers, then a chairman gave the verdict. Every advisor, reviewer and chairman finished. Answers and
reviews are kept as condensed summaries, with every finding they raised.

## The question

Is this change ready to propose as one pull request, with no follow-up needed? `main`'s ruleset requires only
security scan. The branch rules check failed on every pull request because seven other checks aren't saved there,
and saving them needs the owner to confirm their identity in GitHub. The owner asked for the check to stop showing
red. The change makes a check that isn't required yet a warning; real drift still fails.

## Advisors

Mapping for review: A = First Principles, B = Outsider, C = Executor, D = Contrarian, E = Expansionist. All five:
the design is right, fix the messages first, and "no follow-up" is untrue, because `SAVED_CHECKS` must grow once the
owner saves the checks.

- **A, First Principles.** Red should mean "something changed or this pull request is wrong". The reminder to
  extend `SAVED_CHECKS` was a plain line in a green log. The warning is on the run's page, not the merge box.
- **B, Outsider.** "Every check saved so far is still required" can be false: the code only knows its own list. The
  docs repeated it. "7 of 8" was wrong when security scan is lost too. An older changelog entry contradicted the
  new one. "Save them" meant nothing to a newcomer.
- **C, Executor.** Same hidden reminder and same false line. Tell the owner that green doesn't mean protected.
- **D, Contrarian.** Same, and saving only some of the checks gave no reminder to list them.
- **E, Expansionist.** Name the checks that are required but not listed, with a test for a partial save.

## Peer reviews

- Strongest: D (4 of 5), B (1 of 5). Biggest blind spot: A (4 of 5), B (1 of 5).
- Missed by all five: CI runs the pull request's own copy of the list, so a pull request could shorten it; save in
  GitHub first and extend the list second, or every pull request turns red again; requiring the checks could block
  Dependabot's pull requests until `GTM_BANNED_DIGESTS` is also a Dependabot secret; check the other repository's
  rules (one reviewer did: it already requires all of its checks).

## Fixed before proposing

- A required check that isn't in `SAVED_CHECKS` is now a visible warning, for one check or all of them, with tests.
- The messages and docs say `SAVED_CHECKS`, not "saved so far"; the count covers every missing check; the comment on
  where the warning shows is corrected; the older changelog entry points to this change.
- The order (GitHub first, then the list) is written down.

## Raised and not changed

- Running `main`'s copy of the list instead of the pull request's: accepted for now, because only the owner merges
  and a test pins security scan in the list. Marked as a shortcut, and in the README's known limitations.

## Chairman

Ready as one pull request once a workflow comment is re-wrapped (done). No logic needs to change. The description
must list both new shortcuts, declare the later `SAVED_CHECKS` change, and say plainly that this stops the false
alarm and does not protect `main`: until the owner saves the seven checks, look at every check before merging.
