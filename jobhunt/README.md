# Job-hunt team

Ten Claude Code hunter agents and a small job-board fetcher that find GTM Engineer and SDR/BDR
roles, score them against a candidate profile, find the people behind them, draft outreach, and
write one daily **Breakdown**. Separate from the GTM engine in the rest of this repo; it shares
nothing with it except Python and PyYAML.

> **Status: built, not started.** No hunting runs until `python -m jobhunt.hunt go`. Nothing is
> ever sent or applied to automatically: the team drafts, the candidate sends.

## The team
| # | Hunter | Job | Model |
|---|---|---|---|
| 1 | [funding-scout](.claude/agents/funding-scout.md) | Startups with Seed/Series A in the last 12 months, with sources | Sonnet |
| 2 | [gtme-hunter](.claude/agents/gtme-hunter.md) | GTM / Growth / RevOps Engineer roles at those startups, incl. founder posts | Sonnet |
| 3 | [sdr-hunter](.claude/agents/sdr-hunter.md) | SDR/BDR roles at established security, devtools, infra, AI, fintech companies | Sonnet |
| 4 | [board-crawler](.claude/agents/board-crawler.md) | Runs the fetcher, fixes dead boards, sweeps YC, Wellfound, Built In, community boards | Haiku |
| 5 | [geo-filter](.claude/agents/geo-filter.md) | Confirms SF / LA / San Diego / US-remote, office rule, pay range | Haiku |
| 6 | [fit-scorer](.claude/agents/fit-scorer.md) | 0-100 fit against the profile with reasons; picks today's top 5 | Opus |
| 7 | [contact-finder](.claude/agents/contact-finder.md) | Hiring manager, GTM leader or founder, recruiter, warm paths | Sonnet |
| 8 | [outreach-writer](.claude/agents/outreach-writer.md) | Email + LinkedIn drafts in the candidate's voice (never sends) | Opus |
| 9 | [tracker](.claude/agents/tracker.md) | Pipeline from shortlisted to offer; follow-ups due | Haiku |
| 10 | [breakdown-editor](.claude/agents/breakdown-editor.md) | The daily Breakdown | Sonnet |

The lead recruiter ([CLAUDE.md](CLAUDE.md)) runs them in that order every morning.

## Layout
```
jobhunt/                      (public, in this repo)
  CLAUDE.md                   lead recruiter: rules and run order
  .claude/agents/             the ten hunters
  .claude/settings.json       allowed tools; mail-send, apply, curl and git push are denied
  config/targets.yaml         title patterns per track, locations, funding window, prescore weights
  config/boards.yaml          seed list of Greenhouse / Lever / Ashby boards
  schemas/                    role, company, contact, pipeline records (JSON Schema)
  templates/                  Breakdown, outreach draft, profile placeholders
  hunt/                       python -m jobhunt.hunt  (init | go | pause | fetch | status)
  run_daily.sh                fetch + headless Claude run
  schedule/                   macOS launchd job (not installed)

$JOBHUNT_HOME                 (private: NOT in this repo)
  GO                          exists = hunting allowed
  profile/                    resume.md, wins.md, voice.md, preferences.md
  data/                       roles, companies, contacts, pipeline (.jsonl) + raw/ fetch logs
  outreach/<date>/            drafts for review
  breakdowns/<date>.md        the daily Breakdown
```

**Why the split:** this repository is public. A resume, contact names and emails, and a job
search a current employer could find do not belong in it. `$JOBHUNT_HOME` defaults to
`jobhunt/private/`, which is git-ignored; better is a separate **private** repo or a local folder.

## Set up
```bash
export JOBHUNT_HOME=~/job-hunt          # or a clone of a private repo
python -m jobhunt.hunt init             # creates the workspace and profile placeholders
# fill in $JOBHUNT_HOME/profile/*.md (resume first)
python -m jobhunt.hunt status
```
When it is time: `python -m jobhunt.hunt go`, then `./jobhunt/run_daily.sh` once by hand, then
install the launchd job in `schedule/` for a daily 6:30 AM run (Breakdown ready by 7).
`python -m jobhunt.hunt pause` stops everything.

## Data sources and keys
| Source | Used by | Key needed |
|---|---|---|
| Greenhouse, Lever, Ashby public job-board APIs | fetcher | none |
| Web search and pages (funding news, careers pages, YC, Wellfound, Built In, LinkedIn public posts) | all hunters | none (Claude Code web tools) |
| SEC EDGAR Form D search | funding-scout | none |
| Clera job search connector | board-crawler | connect in claude.ai (optional) |
| Crunchbase API | funding-scout | `CRUNCHBASE_API_KEY` (optional, paid) |
| Harmonic API | funding-scout | `HARMONIC_API_KEY` (optional, paid) |
| Apollo (connector or API) | contact-finder | connector, or `APOLLO_API_KEY` (optional) |
| Clay (connector) | contact-finder | connector (optional) |

Without the optional keys the hunters fall back to public pages; results are thinner, not wrong.

## Known limits
- Seed slugs in `config/boards.yaml` were written from memory and not yet checked live (the build
  environment could not reach the job-board APIs). The Board Crawler verifies them on run one.
- Companies on Workday, iCIMS or their own careers site are covered by web search, not the fetcher.
- LinkedIn Jobs is read only through public pages; no logged-in scraping.
