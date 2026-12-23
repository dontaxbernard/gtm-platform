# AI review (llm-council): engine audit PR 1, 2026-12-17

Skill: llm-council (approved by the owner). Five advisors answered on their own, five reviewers judged the
anonymized answers, then a chairman gave the verdict. Every advisor, reviewer and chairman finished. The
advisors' answers are kept as condensed summaries (the full text lives in the project's council folder).

## The question

Is this change ready to propose as one pull request, with zero follow-up pull requests? If not, exactly what
must change first? The change: PR 1 of 4 from the 17 Dec engine audit. (1) Exact `p_beat` instead of 40,000
draws, which flipped a call at the 0.90 bar; engine label `gtm.stats/1` to `/2`. (2) A sample-size check
printed by plan and lock. (3) A snapshot refuses bounces plus delivered above contacted. (4) A look-alike
character fold for company names (G7, redaction, leak scan). The audit had found a planned 230-contact pilot
(115 per arm) far too small to answer its test.

## Advisors (anonymized as A to E for review)

- **A, Outsider.** Not ready. `smallest_lift_found` reads as an observed result; show rates; "8 in 10" and
  "normal result" undefined; the `expected_positive_per_arm` name is wrong for `reply_rate`. `baseline_from`
  says "no concluded test yet" when a company's concluded controls had zero events, and counts arms as tests.
  Every `gtm.stats/1` result fails `verify_results` after the upgrade, so "none is affected" is false.
- **B, Contrarian.** Not ready. Folding `|` and `$` into letters turns separators into word characters:
  `|Northwind|` and `$Northwind` were no longer caught (fail-open in G7). Digits fold into short names
  ("501" matched "Sol"). With two arms `p_best` (draws) and `p_beat` (exact) disagree across 0.90. Four docs
  still say 40,000 draws. The speed note understated the cost.
- **C, Executor.** One CI blocker: ruff RUF007 in `tests/test_stats.py`. Types, coverage and 3.11 fine.
- **D, Expansionist.** Add the inverse (contacts needed for a given lift), a lift ladder and rates.
- **E, First Principles.** The check sizes the test from the medium bar (500 per arm), not the plan's real
  audience, so the 230-contact pilot is told "+117%" and never warned. Record the planned size and make lock
  refuse a plan too small to answer, with an explicit, recorded override.

## Peer review

All five reviewers named B the strongest (they re-ran its fail-open examples) with E a close second (one
named E first), and C the biggest blind spot (it checked style, not behavior). Raised only in review: a
"nothing worse than before" test for the name matcher; invisible and combining characters (`North\u200bwind`)
still passed; folding works both ways (a small `i` read as `l` flags ordinary words); nobody had run the full
suite with coverage.

## Chairman's verdict (must-fix list)

1. Match names on the original text; strip invisible and combining characters; note the remaining gaps.
2. A test that everything the old matcher caught is still caught, and that digits and plain words are not.
3. Size `detectable` from a required, locked planned size; lock refuses (fail closed) below the plan's minimum
   or under the minimum expected replies, with an explicit override recorded in the plan; test the 230 pilot.
4. With two arms, `p_best` equals `p_beat`.
5. Results under `gtm.stats/1` still verify.
6. Fix `baseline_from` and test zero control events.
7. Clear output names and wording; define "8 in 10" and "normal result".
8. Fix the stale docs and the CHANGELOG claims.
9. Run ruff and the full suite at 100% coverage.

Not to add: the contacts-for-lift calculator and lift ladder, output at two baselines, a full Unicode
normalisation rewrite, splitting the pull request, anything from PRs 2 to 4.

## What was done

All nine items. One overruled suggestion: two reviewers proposed moving the name fix into its own pull
request; the chairman kept it here because a fifth pull request would itself be a follow-up.
