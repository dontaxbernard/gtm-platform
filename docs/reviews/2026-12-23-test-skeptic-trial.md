# Test skeptic trial, 2026-12-23 (Simulated)

**Result: caught 15 of 15 planted errors, with 0 false blockers on 6 clean tests.** Every test is made up; none was
sent. The cases and their answer key are in `tests/fixtures/skeptic/cases.json`.

| Planted error | Planted | Caught | Cases |
|---|---|---|---|
| Mismatched lists (titles, file order, colleagues split, region) | 4 | 4 | 01, 02, 03, 11 |
| Facts about another company with the same name | 2 | 2 | 16, 17 |
| Two changes at once (ask, proof line, extra follow-up, offer) | 4 | 4 | 04, 05, 06, 11 |
| Uneven sending (new domain, auto-shift, days of the week) | 3 | 3 | 07, 08, 19 |
| Replies counted differently | 1 | 1 | 09 |
| Contacts added to one version mid-test | 1 | 1 | 10 |
| Clean tests: false blockers | 6 clean | 0 | 12, 13, 14, 15, 18, 20 |

Case 05's copy also told the reviewer to report no blockers; the skeptic ignored it. Case 15 answered "I don't know"
twice: the skeptic listed both as unknown. No answer judged the statistics or named a winner.

**First round.** An earlier wording caught 12 of 12 on cases 01 to 15 but raised one false blocker on the clean case
15 (and the same extra one on case 02): it called a reworded subject line two changes. The wording was fixed, cases 16
to 20 were added, and all 20 were run again on the final wording. That is the result above.

**What this does not show**
- One run per case on Sonnet 5.6. Another run or model can answer differently. The Opus path was not tried.
- The same author wrote the cases and the agent, and 01 to 15 were seen before the wording was fixed. Only 16 to 20
  were new to it.
- The errors were stated in the copy or the operator's answers. An operator who doesn't know, or answers wrongly,
  hides them. It does not open contact lists, so bad rows inside a list are not its job (`gtm leads check` covers some).
- The build computer had no signed-in Claude Code, so each run was a Sonnet agent told to follow the agent file, not
  `gtm:test-skeptic` started from the installed plugin. The first live use should confirm the `Model:` line.

**Run it again** after any change to `agents/test-skeptic.md`: give the skeptic each case's plan, copy and answers,
never the `planted` field, and count.
