# AI review (llm-council): sales playbook, 2026-12-23

**Verdict, both rounds: not ready as reviewed; every blocker below is fixed.** Five advisors, five peer reviewers and
the chairman all finished in each round. One separate reviewer then re-checked the round 2 fixes and found two more
faults, and the million stress runs that followed found two more. Those four fixes were checked by tests and a fresh
million runs, not by another review. Kept to blockers and evidence,
as the owner asked on 23 Dec.

## Round 1: the first version

| Blocker | Evidence | Raised by | Now |
|---|---|---|---|
| Opposite orders, both "Strong evidence" | A retest that reversed a win put both versions under Do | Contrarian, First Principles | Advice compares which message won across tests; `test_a_reversed_retest_is_never_two_opposite_orders` |
| Recommended a version a later test found unsafe | Safety was judged one test at a time | Contrarian | Never recommended; `test_a_version_unsafe_in_any_test_is_never_recommended` |
| An unsafe third version was missing from Don't; a version that only lost was called unsafe | "Don't use A or B. Clearly over a safety limit" when only A was | First Principles | One warning per version over a limit, with its rate and the limit |
| "Stay with A. Strong evidence" while A's own safety was unproven | Spam complaints on watch or never measured | Reviewer 4 | Says don't use B, never to stay with A |
| Safety warnings could drop off the short list | Six newer failures pushed one below the cut | Reviewer 1 | Warnings come first and are never cut |
| Short lines left out who and where | A win for owners and a loss for CFOs read as opposite orders | Outsider, Expansionist | Each line names channel, contacts, limits and date |
| "Stay with X" sat under Don't; a running test's idea read as fact; the page read as live | Sample page | All five; Outsider; Reviewer 3 | Reworded; "a snapshot" |
| Another company's workspace in the wrong folder gave that company's page | Northwind's files in `gtm-client-ledgerly` | Reviewer 2 | Refused; `test_gtm_sales_playbook` |
| Claimed more than it checks | "nobody else's"; names only in `CLIENT_DENYLIST` were missed | Contrarian, Executor, Reviewer 2 | Reworded, denylist checked, the rest in Known limitations |
| Damaged files gave tracebacks; an untested refusal | `client.json` = `[1]`, settings = `[]`, review days = null | Executor | Refused plainly, tested, 100% coverage |
| The stress run couldn't see page faults | Swapping Do and Don't survived 600 runs | Reviewer 4 | It reads the page; planted faults must be noticed (17 since round 2) |

**Overruled by the chairman:** guessing that differently worded versions are the same message, tracing files copied by
hand, message copy, grouping by role and pipeline figures (over-building); taking bounces out of Don't (kept as a safety
stop that says to check the list first). **Changed anyway:** a weak result no longer cancels a strong one.

## Round 2: the fixed version

| Blocker | Evidence | Now |
|---|---|---|
| Evidence against the advice was dropped | A retest at 400 v 380 of 20,000, a loss as a third version, an unmeasured reversal and a retired message were all ignored | Every test of the same messages is added up, and any clear loss counts; `test_every_test_of_the_same_two_messages_counts`, `test_a_message_that_lost_as_a_third_version_is_not_recommended`, `test_a_retired_message_is_not_recommended_by_another_test` |
| Another customer's name could reach the page | O'Reilly, stored with a doubled apostrophe; another company's domain claimed in `client.json` | The text is checked again as the page shows it; only the company's own entry in the list of companies is exempt |
| Clear wins called weak because complaints weren't measured | 400 v 120 of 12,000 shown as "Weak evidence" | "Not settled", with what to check |
| Stopped tests read as "nothing learned" | One stopped for spam complaints | Names the versions and says to ask why before reusing them |
| Damaged files crashed `gtm validate` | `limits: "350 a day"`, `arm_map: lost` | Reported plainly |
| Dead-end advice when a company is missing from the list | It said to run onboarding again | Gives the command that restores the list |
| "Don't change these" for running tests | A rep can't know what to leave alone | Says to ask who runs the test before contacting anyone in it |

**Overruled by the chairman:** letting any small, unclear retest cancel a clear win; scanning the finished page for names;
message copy, merged cards and matching reworded messages (over-building).

## Re-check of the round 2 fixes

| Blocker | Evidence | Now |
|---|---|---|
| "Use" and "Don't use" for one message on one page | Retail bounces hid the test in which a rival won with fintech buyers | A winner's safety is judged on the contacts it won with; `test_a_rival_unsafe_for_other_contacts_still_counts_where_it_won` |
| Later steps of `gtm validate` still crashed | `arm_map: lost`, `"domains": 5`, `client.json` = `[1]` | Every step reports it; `test_every_validate_step_reports_a_damaged_client_file` |

## Stress run after the re-check: 1,000,000 made-up companies, 6 broke

| Fault | Evidence | Now |
|---|---|---|
| "Use" and "Don't use" for one message, 5 pages | One test sent the same message twice; its advice also counted the tests near it, which the other line didn't see | A message is dropped if any related test's own advice turns it down; `test_a_message_another_tests_advice_turns_down_is_never_recommended`. The stress check now also covers "stay with" |
| Crash on a damaged number, 1 file | A count of infinity | Refused; `test_a_number_too_big_to_be_real_is_refused` |
