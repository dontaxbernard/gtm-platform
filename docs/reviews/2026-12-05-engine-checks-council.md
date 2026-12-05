# AI review (llm-council): engine checks, 2026-12-05

Skill: llm-council (approved by the owner). Five advisors answered on their own, five reviewers judged the
anonymized answers, then a chairman gave the verdict. Every advisor, reviewer and chairman finished.
The chairman's verdict below is recorded as its must-fix list; its full prose was not kept when the working
session's context was reset, so it is summarized here, not quoted.

## The question

QUESTION: Is this change ready to propose as one pull request, with zero follow-up pull requests? If not, exactly what must change first?
QUESTION: Is this change ready to propose as one pull request, with zero follow-up pull requests? If not, exactly what must change first?


CONTEXT
CONTEXT
- Repo: gtm-platform, a personal tool a GTM engineer uses to run cold-outbound A/B tests at a company and learn from them. Python package `gtm/`, Claude Code plugin, CI on GitHub. Nothing sends email on its own; the operator approves every send. 0 real emails sent so far; a pilot of ~20-230 contacts is about to start.
- Repo: gtm-platform, a personal tool a GTM engineer uses to run cold-outbound A/B tests at a company and learn from them. Python package `gtm/`, Claude Code plugin, CI on GitHub. Nothing sends email on its own; the operator approves every send. 0 real emails sent so far; a pilot of ~20-230 contacts is about to start.
- Owner's hard rules (repo `.claude/CLAUDE.md`, read it): every follow-up PR is a defect; 100% line+branch coverage; a negative test for every new behavior; every intentional shortcut marked `shortcut: <limit>, <when to revisit>`; fail closed on missing/malformed input; say only what is enforced; code, tests, docs, CHANGELOG and the quality gate change together; no new dependency or tool without owner approval; no vendor names; no company data in the repo.
- Owner's hard rules (repo `.claude/CLAUDE.md`, read it): every follow-up PR is a defect; 100% line+branch coverage; a negative test for every new behavior; every intentional shortcut marked `shortcut: <limit>, <when to revisit>`; fail closed on missing/malformed input; say only what is enforced; code, tests, docs, CHANGELOG and the quality gate change together; no new dependency or tool without owner approval; no vendor names; no company data in the repo.
- Named anti-patterns: a spam re-check that needed 3 review rounds (untested edge cases), a pasted-key fix that needed a second PR, a first sending-tool trial run that needed 6 fix PRs (real integration input first met in production).
- Named anti-patterns: a spam re-check that needed 3 review rounds (untested edge cases), a pasted-key fix that needed a second PR, a first sending-tool trial run that needed 6 fix PRs (real integration input first met in production).


WHAT THE CHANGE DOES (diff: /tmp/council/diff.patch; full repo at /home/claude/gtm-platform, staged)
WHAT THE CHANGE DOES (diff: /tmp/council/diff.patch; full repo at /home/claude/gtm-platform, staged)
1. "Spam not measured": a guardrail count (bounces, spam_complaints, unsubscribes) the sending tool's report doesn't carry is stored and shown as not measured, never 0. Snapshot gets `not_measured` (sealed, schema enum); stats.analyze gives the rate as None, adds `guardrails_not_measured` per arm and overall plus a warning; a re-check's late pull lacking a count drops it (provenance.with_late_counts) instead of filling 0; the Friday digest evidence/report carries it. Decision: an unmeasured guardrail does NOT block a win or a lesson promotion (only marked + warned). The 3 approved quality-gate stats answers were re-blessed because their inputs lacked those counts and used to show 0% rates.
1. "Spam not measured": a guardrail count (bounces, spam_complaints, unsubscribes) the sending tool's report doesn't carry is stored and shown as not measured, never 0. Snapshot gets `not_measured` (sealed, schema enum); stats.analyze gives the rate as None, adds `guardrails_not_measured` per arm and overall plus a warning; a re-check's late pull lacking a count drops it (provenance.with_late_counts) instead of filling 0; the Friday digest evidence/report carries it. Decision: an unmeasured guardrail does NOT block a win or a lesson promotion (only marked + warned). The 3 approved quality-gate stats answers were re-blessed because their inputs lacked those counts and used to show 0% rates.
2. Real read fixture test: the one real read so far (pilot campaign per-variant report, all counts 0, transcribed from a screenshot, not raw bytes) imports through the adapter drafted from it; a cut-off/renamed answer is refused.
2. Real read fixture test: the one real read so far (pilot campaign per-variant report, all counts 0, transcribed from a screenshot, not raw bytes) imports through the adapter drafted from it; a cut-off/renamed answer is refused.
3. New checks: (a) branch rules: a new workflow reads `gh api repos/$REPO/rules/branches/main` with the run's token on PRs and pushes to main (not scheduled, because the existing no-send rule forbids the token in unattended runs) and fails unless main requires 8 named checks and requires none that no workflow reports; repo is likely private on GitHub Free, where rulesets may not be enforced, so it may be red until the owner fixes settings or upgrades. (b) README/doc link lint in the quality gate: relative links, #anchors, backticked repo paths must exist. (c) Stale list in `gtm leads check`: `--verified-on` or a YYYY-MM-DD in the file name; <=90 days fresh, 91-180 warn, >180 exit 1; unknown date = warning only; future/impossible date = error. (d) Domain concentration: existing warning (risky) past 3 contacts per company domain; new hard limit past 5 = invalid + exit 1. (e) Complaint report (ARF, RFC 5965) counter `scripts/complaints.py`: counts by type/day/provider, dedupes by sha256(recipient+Message-ID), refuses non-ARF/unknown type/no User-Agent/version!=1/bad date/>10MB, fails the whole run on one bad file, never prints addresses, keeps no suppression list; can't split by arm; Gmail sends none. (f) Friday digest quality gate: new runner gates the digest's verdict function (promote/candidate/reject) on 4 cases, not a full report.json.
3. New checks: (a) branch rules: a new workflow reads `gh api repos/$REPO/rules/branches/main` with the run's token on PRs and pushes to main (not scheduled, because the existing no-send rule forbids the token in unattended runs) and fails unless main requires 8 named checks and requires none that no workflow reports; repo is likely private on GitHub Free, where rulesets may not be enforced, so it may be red until the owner fixes settings or upgrades. (b) README/doc link lint in the quality gate: relative links, #anchors, backticked repo paths must exist. (c) Stale list in `gtm leads check`: `--verified-on` or a YYYY-MM-DD in the file name; <=90 days fresh, 91-180 warn, >180 exit 1; unknown date = warning only; future/impossible date = error. (d) Domain concentration: existing warning (risky) past 3 contacts per company domain; new hard limit past 5 = invalid + exit 1. (e) Complaint report (ARF, RFC 5965) counter `scripts/complaints.py`: counts by type/day/provider, dedupes by sha256(recipient+Message-ID), refuses non-ARF/unknown type/no User-Agent/version!=1/bad date/>10MB, fails the whole run on one bad file, never prints addresses, keeps no suppression list; can't split by arm; Gmail sends none. (f) Friday digest quality gate: new runner gates the digest's verdict function (promote/candidate/reject) on 4 cases, not a full report.json.
- Skipped on purpose: workflow lint (the existing no-send workflow check covers safety; an actionlint-style tool would be a new tool needing approval); gitleaks/DNS audit (awaiting owner permission).
- Skipped on purpose: workflow lint (the existing no-send workflow check covers safety; an actionlint-style tool would be a new tool needing approval); gitleaks/DNS audit (awaiting owner permission).


Reviewers: read the diff and any code you need. Look for real defects, missing tests, false claims in docs, things the next review would flag, and wrong policy choices.
Reviewers: read the diff and any code you need. Look for real defects, missing tests, false claims in docs, things the next review would flag, and wrong policy choices.

## Advisor answers

### The Contrarian
Not ready. One defect undercuts the main safety claim of the PR, and two others guarantee follow-up PRs.

**1. Fatal: the re-check now hides doubt instead of resolving it.** `provenance.with_late_counts` drops any late count that the later pull doesn't carry. The first pull shows 1 complaint in 300 delivered, so the guardrail is on watch and the win gets a re-check. If the later pull comes from an adapter that omits `spam_complaints`, the key is dropped; `guardrail_rates` and `_guardrail_checks` then read the missing count as 0, the watch clears, no breach, `guardrails_ok` True, and the result promotes. The only test checks the dict merge, not this path through `analyze`. Required fix: when a count measured in an earlier pull goes missing later, refuse (fail closed), with an end-to-end negative test.

**2. Wrong policy.** Fail closed on missing input. Spam complaints are never measured on the pilot, so every pilot lesson would enter the shared brain with an unknown complaint rate. A guardrail on watch already caps confidence at low and blocks promotion. An unmeasured guardrail is less known than one on watch, so it should get at least the same cap.

**3. False claims:** "Numbers map": the real-read fixture is all zeros, so a swapped column still maps 0 to 0. "Requires none that no workflow reports": `workflow_checks` collects every job whatever its trigger; a required schedule-only job would pass this check while blocking every merge. README says `complaints.py` covers complaints "when the tool's report has none": its count never fills the `not_measured` slot.

**4. Branch rules is knowingly red** on this PR and on Free private plans, and lists itself. Either the owner fixes the settings first, or it ships as advisory and the docs say so.

Also: `tests/test_leads.py::test_cli` failed locally because python3 can't find email_validator; confirm it's only the local environment.

### The First Principles Thinker
The question that matters is "what has to be true before contact #1 gets an email?" Two things block it.

**1. The spam policy contradicts the engine's own logic.** stats.py already caps a win at `low` when a guardrail is on watch ("a win whose safety is unproven stays below the promotion floor"). Not measured is weaker evidence than watch, yet this diff lets it promote and pins that with `digest-spam-not-measured-still-promotes`. Fix: treat `guardrails_not_measured` on the chosen arm like watch (cap at low, same warning); flip the gate case; fix README/CHANGELOG.

**2. A check you expect to be red is not a check.** Branch rules is probably failing on day one and lists itself. Get the owner's answer on plan and settings before merging; if rules can't be enforced, report "not enforceable on this plan" as a distinct documented state, not a permanent failure.

**3.** Six things in one PR; the rule forbids follow-up fixes, not sequencing. The link lint and the digest gate runner don't protect the pilot. Split only if the owner agrees; otherwise fix 1 and 2 and ship.

### The Expansionist
Close, but the parts measure the gap and never close it. `complaints.py` is "the operator's own measure of that rate", yet nothing feeds its count back into the snapshot, stats or digest. Add an import path that writes the deduped count into the snapshot as a labelled separate source; otherwise wiring them later is a follow-up PR. Arm attribution is one header away (a per-arm token in each draft). Stale-list age and domain concentration could become per-contact lead-quality fields to test whether list age predicts bounces. Branch rules: the red check on Free private is the useful part; write it up as "GitHub Free can't enforce your safety rules". Verdict: not ready; connect the complaint count to `not_measured` first.

### The Outsider
Not ready; three claims promise more than the code does.
1. **The hard limit has a hole.** In `classify()` the hard-limit check comes after the `no_mx` and `unknown` DNS checks, so a 7th contact at a company whose DNS times out is only RISKY and the command exits 0. Move the check above.
2. **The complaint counter sounds like it fills the blind guardrail.** It doesn't. And the guide never says where the .eml reports come from: providers send them to whoever signed up for their complaint feeds, usually the sending tool, not the operator. Also it calls auth-failure and not-spam reports "complaint reports".
3. **"Guardrails ok" can be true when spam was never measured**, and the experiment skill offers promotion when "guardrails ok".
4. **The list age can come from a guessed date** (first date in a name like `leads-2026-01-01-to-2026-11-30.csv`) and nobody is told. Print the source.
5. **Branch rules may never go green** on Free private; say the plan requirement up front in CI_CD.md. If the `gh api` read fails, the run shows GitHub's raw error.
6. The leads.py docstring still opens "Advise only ... never blocks anything".

### The Executor
CI will not be green on the first push.
1. Three tests fail: `test_review_standards.py::test_every_ci_check_the_rules_name_is_a_real_job` (exact set lacks `branch rules`); `test_stats.py::test_a_clean_test_has_no_watch_or_warning` and `test_zero_event_control_is_flagged` (new warning on inputs with no guardrail counts; give them counts).
2. Branch rules is red by design; the rules API may even return 403 on a private Free repo. Say so in Known limits.
3. PR description traps: new `uses:` lines need each action with approval date and link; commit the council transcript under docs/reviews/; snapshot schema changed so stored state isn't "no"; name the 3 re-blessed stats answers and why; list all 7 new `shortcut:` lines word for word.
After merge the owner adds 7 required checks, and decides on plan/visibility or branch rules stays red.

## Peer reviews (anonymized)

Mapping: A = The Outsider, B = The Contrarian, C = The Executor, D = The Expansionist, E = The First Principles Thinker.

### Review 1
Strongest: B. Its #1 holds: `with_late_counts` drops a late count the later pull lacks; `guardrail_watch` and `_guardrail_checks` read it through `counts.get(key, 0)`, so a complaint on watch clears and the win can promote. Correction: the old code filled 0, which cleared the watch the same way, so "now hides" overstates it, but the PR claims fail-closed and leaves the gap. B's `workflow_checks` point is real. E makes the same policy point. Blind spot: D (more scope, no defects, no CI check). Missed by all: in `classify()` a role inbox is matched before the hard limit, so a 6th+ `info@` is only RISKY; put the limit above every RISKY branch with one negative test per branch. The "real read" is a hand-copied screenshot of zeros and the ARF tests are synthetic: get raw bytes of one report export before the pilot.

### Review 2
Strongest: B, confirmed in code (`_int` reads the dropped key as 0). B's trigger claim holds (ruleset.py:71). A second: hard-limit hole real (leads.py:260-265). Blind spot: D. Missed by all: the "real" fixture is not real input (typed from a screenshot): get a raw export or mark it `shortcut:`. The complaint dedupe key sha256(recipient+Message-ID) has no salt, so a holder of the hashes and a candidate list can match recipients. Re-blessing the 3 stats answers needs the owner's explicit yes.

### Review 3
Strongest: B; C most useful mechanically (confirmed: test_review_standards.py:58 exact set; test_stats `counts()` helper lacks guardrail counts, so CI red). Blind spot: D. Missed by all: the role-inbox branch (leads.py:258) also precedes the hard limit. `guardrail_breaches` and `guardrail_watch` still read an unmeasured count as 0: the fix belongs in `_guardrail_counts` (skip unmeasured numerators), closing both B1 and A3. If `bounces` is missing, the `contacted` fallback denominator silently shrinks.

### Review 4
Strongest: C (only hard blocker; confirmed). B close second; A's classify hole real. Blind spot: D. Missed by all: "not measured" exists only in `stats.analyze`; `prereg.py` (early stop and readiness, lines 304 and 340-344) and `any_guardrail_breach` still read a missing count as 0 with no mark, so the safety stop silently cannot fire on unmeasured spam and nothing says so. One place should decide "missing means not measured", with negative tests on those callers. No response ran the full suite.

### Review 5
Strongest: B (confirmed provenance.py:202-206 + stats.py:196,219). E's policy point matches B#2: two votes. Blind spot: D. Missed by all: role inboxes also precede the hard limit (leads.py:258-264); the hard limit must come before role, no_mx and unknown. The real-read fixture was typed from a screenshot: save the raw response, or say plainly the format is unproven.

## Chairman's verdict (summary)

**Not ready as it stood.** Must fix before proposing:

1. One place decides "not measured": skip unmeasured counts in the stats guardrail counts, so a missing count can
   neither trip nor clear a guardrail (stats, watch, breaches, pre-registration stops). A re-check whose later pull
   lacks a count the first pull had is refused. End-to-end tests for both.
2. Treat a guardrail not measured on the winning arm like a guardrail on watch: cap the win at low, so it can't be
   promoted. Flip the digest gate case; fix the experiment skill's "guardrails ok" wording, README and CHANGELOG.
3. The per-company hard limit comes before role inbox, no MX and unknown, with a test per branch.
4. CI green: the standards test's named-check set and the stats test helper.
5. Branch rules counts only jobs that run on pull requests; a failed read gets its own plain message.
6. Docs say only what is enforced: mark the real-read fixture `shortcut:` (typed from a screenshot, all zeros);
   drop the claim that the complaint counter fills the blind guardrail; say where complaint reports arrive;
   print where the list's date came from; fix the leads docstring.

Not taken (out of scope, stated as limits instead): feeding the complaint count into snapshots, per-arm complaint
split, lead-quality fields (Expansionist). Splitting the pull request (First Principles) was not needed once the
fixes were in.

## What was fixed

All six. Item 2 was put to the owner as a decision; the owner chose "No: cap it at low" on 2026-12-05. The unsalted complaint hash (Review 2) is held only in memory for one
run and never printed or saved; the docstring says so. Re-blessing: the three stats cases now give their made-up
arms measured zero counts, so their approved answers did not change.
