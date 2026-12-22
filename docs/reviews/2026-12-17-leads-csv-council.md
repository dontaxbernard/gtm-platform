# Council: port of the do-not-contact CSV check from Ralu's branch (2026-12-17)

Thread: Debug and audit engine every 4 hours. Diff reviewed: reports/debug-audit-4h/n3-port.diff (first version). 5 advisors, 5 anonymous peer reviews, chairman; all finished.

# Question
Should the CSV-hardening port into `gtm leads check` ship as-is? (csv strict=True for lead + do-not-contact lists; record/multiline counts on the do-not-contact stderr line; optional --suppress-count N per --suppress file, mismatch = exit 2.) Diff: /mnt/project-files/reports/debug-audit-4h/n3-port.diff. Stakes: a suppressed person emailed = legal problem; a new lockout for normal exports blocks launches; owner wants zero follow-up PRs.

**Response A:** Fix first, small fixes. leads tests pass except test_cli (sandbox lacks email-validator in cli venv); 100% coverage of leads.py; ruff check, mypy, quality gate 19/19 pass. Issue: strict=True also rejects text after a closing quote (`a,"Smith" Jr`, `"x" ` with trailing space) which lax read fine; undocumented, untested behaviour change with only "row N could not be read as CSV". Fixes: negative test for `"x" y` in lead and --suppress file; widen CHANGELOG/OPERATOR_GUIDE to "any malformed quoting stops the check"; error message should name the cause; README hygiene row (line 38) should mention --suppress-count/strict reading; list the shortcut in the PR body.

**Response B:** Fix first. A stray quote closed later (`ana@example.org,"old\njo@example.org,recent\nend"`) parses identically lax and strict: jo@ swallowed into a note cell, exit 0 unless the optional --suppress-count is passed. Strict only catches quote-open-to-EOF, the less likely shape; CHANGELOG claim "can't lose addresses that way" is overstated. Strict also newly rejects `"Jo" ` and `"Jo "the" A"` (launch blocker for exports that worked; fails closed so no legal risk). --suppress-count counts non-blank cells incl. duplicates and @domain rows, but docs say use "the count your sending tool shows" (usually unique contacts) -> false exit 2s -> operators drop the flag. Multiline count covers every column so legit notes look the same as folds.

**Response C:** Fix first on messages. Open-quote error never mentions a quote and line_num at EOF points at the last line, not where the stray quote is; should name the cause and what to do. The common failure (closed stray quote) still exits 0; "multiline fields: 1" has no explanation; warn when multi>0 or say plainly only the count catches it. Too many words: entries/records/nonempty entries/multiline fields vs "cells that span several lines". Count-mismatch error is raised before the status line, hiding the counts that would explain it. Strict now applies to the lead list too, undocumented. Explain what exit 2 means (fix input, run again).

**Response D:** Fix first, small. Root problem: the checker and a human see different rows; unseen do-not-contact rows = people who get emailed. Strict catches only one shape; a balanced fold parses fine both ways and only the optional count catches it; CHANGELOG overstates. Simpler, more complete fix: in a do-not-contact list, refuse (exit 2) any cell that spans lines and has an `@` after a line break, in any column; ordinary multiline notes still pass; or add those addresses to suppression (over-suppress is the safe direction). ~5 lines + one test; makes the count a backup. Lead list: a balanced fold hides lead rows too and gets no multiline count. Strict rejects `"a@example.org" ,ok`; document it. Keep the rest.

**Response E:** Fix first, in scope. The counts hook only reaches do-not-contact lists; check() calls read_cells without a counter. Reproduced: lead list `ana@example.org,"old\nbo@example.org,x\nend"` with bo@ on the suppression list -> main returned 0, "Checked 2 rows": suppressed person folded into a note and emailed. Cheap addition: count records/multiline cells for the lead list too, or treat any multiline cell in the lead list as blocking, naming the row not the value (~5 lines + test). Second must-fix: the `# shortcut: ... Revisit if...` comment is a built-in follow-up; decide now or state it as a documented limit. Otherwise sound: count/file mismatch and count-without-suppress both exit 2; test_cli failure is the sandbox env.

# Mapping
A = Executor, B = Contrarian, C = Outsider, D = First Principles, E = Expansionist

# Peer reviews (condensed faithfully)
R1: Strongest E (only one that ran the legal-risk failure on the lead list: check() calls read_cells with no counter, leads.py:366; flags "shortcut ... Revisit" as built-in follow-up); D has the best fix. Blind spot A (misses the balanced fold). All missed: full suite not shown green (test_cli dismissed as sandbox); nobody tested real-shaped exports; the check is advice-only and nothing in the send path re-checks suppression.
R2: Strongest D (root cause, fail-closed ~5-line fix, removes shortcut), E close second. Blind spot A; C treats it as wording. All missed: the new test asserts the folded list passes (`--suppress-count 1 == 0`), locking the bad outcome in; --suppress-count accepts 0/negative.
R3: Strongest E, D second. Blind spot A. All missed: suite isn't green (test_cli); new test locks in the leak; nobody checked how the sending tool parses the CSV.
R4: Strongest D, E close. Blind spot A. All missed: risk sits at upload; the sending tool parses with its own parser; check should write out the rows it vetted and the operator uploads only that file.
R5: Strongest D, E second. Blind spot A. All missed: new test locks the hole in; suite not green (hard gate 4); the gap isn't in README "Known limitations" ("say only what is enforced").

# Chairman verdict (full)
Fix first. One PR, ~15 lines of code plus tests.
1. Refuse (exit 2) any cell spanning lines with an "@" after a line break, any column, in the do-not-contact AND lead lists (D over E: notes without "@" still pass). Name file and row, never the value.
2. Keep --suppress-count as a backup (also catches a cut-off export). Reject N < 1. Doc: counts non-blank email cells incl. duplicates and @company rows, not the tool's unique-contact count. Mismatch error carries rows and multi-line counts.
3. Delete the shortcut comment: item 1 closes the hole it describes.
4. Rewrite the test asserting a folded list passes to assert exit 2; add tests for the lead-list fold, a legit multi-line note passing, `"x" y` in both files, --suppress-count 0.
5. Name the quote cause in errors.
6. Keep stricter-quoting lockouts (`"x" y`): fail closed; exports don't write them. Document "any malformed quoting stops the check".
7. Correct README/CHANGELOG: drop the overstated claim; mention strict reading, --suppress-count and the line-break refusal in the README row; Known limitations: the check is advice and the sending tool parses with its own reader.
8. R4's "write out vetted rows": out of scope; covered by the limitation line.
9. test_cli: sandbox lacks email-validator for cli/gtm; run the full suite in a venv from requirements.txt; don't dismiss it.
First thing: flip the folded-list assertion to == 2, add E's lead-list fold as a failing test, then write the refusal.

# What was done (all 9 applied)
1 done (gtm/sending/leads.py read_cells, LINE_BREAK + FIX_QUOTES). 2 done (N<1 refused; help/doc wording; mismatch message has rows + cells spanning lines). 3 done. 4 done (test_partial_and_multiline_suppression, test_a_lead_list_with_folded_or_misquoted_rows_stops_the_check). 5 done (csv error text + "look for a lone or misplaced quote"). 6 done + documented. 7 done. 8 out of scope, limitation line added to README. 9 full suite run with requirements.txt venv first on PATH (cli/gtm finds email-validator).
