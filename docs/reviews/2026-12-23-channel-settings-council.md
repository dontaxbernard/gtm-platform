# AI review (llm-council): settings per channel, 2026-12-23

**Verdict: ready once the last two blockers were fixed; they are fixed.** Five advisors, five peer reviewers and the
chairman all finished. Kept to blockers and evidence, as the owner asked on 23 Dec. The author fixed the chairman's two
after the verdict and tested them; the council did not vote again.

| Blocker | Evidence | Raised by | Now |
|---|---|---|---|
| A plan on the wrong measure could be neither started nor abandoned | `entries.abandon` failed on a LinkedIn plan using `positive_reply_rate` | Reviewer 1 | Abandoning skips that one check; tested |
| Re-checking a win judged by the older engine broke validation for good | Reproduced on a LinkedIn win watched under `gtm.stats/2` | Reviewer 2 | Refused, pointing to `rejudge --apply`; tested |
| A shell command could replace a mapping by writing to its folder | `cp x.json connectors/` passed the guard | Reviewer 3 | The folder is protected; 6 commands tested |
| Docs said the engine warns on small numbers; nothing did | 1 stop in 20 accepted requests imported in silence | Reviewers 4, 5 | Every import warns, for every version |
| A drop in counts after a mapping change was stored in silence | `_check_cumulative` skipped pulls read with another mapping | Reviewer 5 | Warns, and says to check every page is there |
| Nothing said that two tests can't share the same accounts | `prereg.overlaps` refuses it when the test starts | Reviewer 5 | In the README and `SENDING_ADAPTER.md` |
| The new warning crashed on a broken `gtm.json` and lost the report | Four broken files gave tracebacks | Chairman | Plain error, report kept; 6 cases tested |
| Typed numbers never got the warning | 8 stops of 20 through `snapshot.py`: nothing said | Chairman | Same warning; tested |

**Overruled:** the label `deliverability` on a LinkedIn loss (documented, and validation depends on it).
`sending-old.json` failing validation (safe, and the error says how to fix it). Inline Python can still copy into
`connectors/` (true before this change too).
