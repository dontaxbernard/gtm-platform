# AI review (llm-council): sales playbook, 2026-12-23

**Verdict: not ready as first written; every blocker below is fixed.** Five advisors, five peer reviewers and the
chairman all finished, on the first version. The fixed version was checked by the tests named here, not by a second
council. Kept to blockers and evidence, as the owner asked on 23 Dec.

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
| The stress run couldn't see page faults | Swapping Do and Don't survived 600 runs | Reviewer 4 | It reads the page; 11 planted faults must be noticed |

**Overruled by the chairman:** guessing that differently worded versions are the same message, tracing files copied by
hand, message copy, grouping by role and pipeline figures (over-building); taking bounces out of Don't (kept as a safety
stop that says to check the list first). **Changed anyway:** a weak result no longer cancels a strong one.
