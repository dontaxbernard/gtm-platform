# AI review (llm-council): engine audit PR 4, 2026-12-18

Skill: llm-council (approved by the owner). Five advisors answered on their own, five reviewers judged the
anonymized answers, then a chairman gave the verdict against the code after the fixes. Every advisor, reviewer
and chairman finished. Answers and reviews are kept as condensed summaries, with every finding they raised.

## The question

Is this change ready to propose as one pull request, with zero follow-up pull requests? If not, exactly what
must change first? The change: PR 4 of 4 from the 17 Dec engine audit, gap "Lack 6": results lived as markdown
files in git, with no single ledger of every test a manager could open. Fix T8: `gtm report`, one page (HTML or
CSV) with a row per test.

## Advisors

Mapping for review: A = Executor, B = Contrarian, C = Outsider, D = First Principles, E = Expansionist.

- **A, Executor.** It runs. "1 tests" plural; raw HTML in the terminal without `--out`; say `open <file>`; the
  "Made" date was UTC; "I keep no copy" in YOUR_DATA is unenforced; a synced Desktop or Documents folder copies
  the file to a cloud drive.
- **B, Contrarian.** Not ready. The outcome names were invented (the engine emits win, loss, inconclusive); a
  guardrail breach was hidden behind "some not measured"; the gate test still counted 8 cases; a failed write
  gave a traceback; `--out` could write into another company's workspace; missing provenance showed blank; lift
  shown on losses with no version named; unenforced docs claim.
- **C, Outsider.** For a manager with no context: internal codes and jargon, "Best version: B" without saying
  of what, "+150%" with no base rates or counts, "high" confidence beside a wide range, pipeline beside a win
  implies cause, the "early signal" flag dropped, no Real or Simulated.
- **D, First Principles.** Can a manager act on a row without opening the file? Interim results on a running
  test showed as a result (peeking); the engine's own warnings were dropped; lift with no version; source
  inconsistent with the Friday digest; no Real or Simulated; recorded results are not recomputed.
- **E, Expansionist.** Add what was done about each test (winners and anti-patterns are already exported);
  Real or Simulated on every row; a fuller summary line. Later: rollups, win rate over time, scheduling.

## Peer reviews

- Strongest: B (5 of 5), D second. Biggest blind spot: A (4), E (1).
- Missed by all five, all fixed: "Confidence" is certainty of the direction (a loss can be "high"), so the
  column now says so; 99.96% rounded to "100.0%"; a guardrail-breach loss could show a positive lift above the
  bar with no reason; the control was never named; the output guard was empty when the script ran directly;
  the stdout path had no keep-it-with-the-company warning; CHANGELOG said "computes nothing new"; usage text
  disagreed across files; the Enterprise Rules gate sentence was stale.
- Kept out as scope (reviewers agreed): cross-company rollup, win rate over time, scheduled regeneration,
  "what to test next", a narrower on-screen layout.

## Chairman

Agrees: the ledger has to be honest before it is useful; interim numbers must not show; a loss must not read
like a win; scope creep waits. Clash: C's 8-column layout against fixing the full set; the change keeps every
column but adds counts and rates per version and a plain explanation of each column. D's recompute: the page says
it shows results as recorded and the README says `gtm validate` recomputes them.

Every raised point was checked against the code: fixed with a test, or documented. Three more gaps, all fixed
before commit:
1. A concluded decision that wasn't a measured test was labelled "Real: entered by hand, not yet verified"
   although it has no numbers. Now it reads "decided (not a measured test)" with no source claimed (tested).
2. Run directly, the script refused only the engine folder. It now finds gtm's folders itself, the way `gtm`
   does (home, review and companies folders, plugin data), tested both ways.
3. An unknown metric with results blanked the counts. It now stops with the file named (tested).

Verdict after the fixes: ready to propose as one pull request.
