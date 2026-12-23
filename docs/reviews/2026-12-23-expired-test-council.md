# AI review (llm-council): a test that expired, 2026-12-23

Skill: llm-council (approved by the owner). Five advisors answered on their own, five reviewers judged the
anonymized answers, then a chairman gave the verdict. Every advisor, reviewer and chairman finished. Answers and
reviews are kept as condensed summaries, with every finding they raised.

## The question

Is this test-only change ready to propose as one pull request, with no follow-up needed? If not, exactly what must
change first? `test_open_experiment_lines` compared a fixed start date (1 Dec 2026) with the real clock, so it began
failing at 00:00 UTC on 23 Dec 2026 on main and every pull request. The change sets the tests-only clock
(`GTM_FAKE_NOW`) and checks both sides of the overdue line.

## Advisors

Mapping for review: A = Expansionist, B = Outsider, C = Contrarian, D = Executor, E = First Principles.

- **A, Expansionist.** Ready. Report what the scan 400 days ahead found, and only that. Later and separately: a run
  with the clock set ahead would warn before a test expires.
- **B, Outsider.** Ready. Wording: say 7 is the default minimum; "= day 21" read as if day 21 were overdue; "no
  code changed" is clearer; "test" meant two things. All four were applied.
- **C, Contrarian.** Ready; no defect found. `>=` or an off-by-one would now fail, and the fake clock reaches
  `today()`. Don't claim there are no other expiring tests: nothing stops a new one. Other pull requests need
  updating from main after this merges.
- **D, Executor.** Ready. Don't widen it. State that the scan used one date and may not have reached hook processes.
- **E, First Principles.** Ready. The test was wrong, not the engine, and the fix uses the clock the hooks already
  have. A repository-wide guard goes beyond the smallest complete change.

## Peer reviews

- Strongest: C (5 of 5). Biggest blind spot: B (5 of 5), which judged the diff alone.
- Missed by all five: the security scan and plugin validation weren't among the listed checks; nobody had shown this
  is the only failing test; check for a duplicate fix; run the description check before opening.
- Done since: in every finished test run on main and the five open update pull requests, this was the one failure
  (2,399 others passed). No other branch fixes it. Plugin validation, Bandit and pip-audit pass.

## Chairman

Ready as one pull request; the code needs no change. State the limits of the scan, and tell the owner that "branch
rules" stays red until main's required checks are saved in GitHub.

## Not done here

Semgrep needs a rules repository this session can't read, so it runs only in the pull request's security scan.
