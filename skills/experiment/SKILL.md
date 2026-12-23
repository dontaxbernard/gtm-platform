---
name: experiment
description: Run an outbound experiment end to end with scripts/new_entry.py. Pre-register the hypothesis, primary metric, arms and minimum sample (plan), lock it at launch, attach metric snapshots, conclude with computed statistics and peeking rules enforced, then promote a winner with its mechanism, log an anti-pattern, or abandon.
when_to_use: Use when the operator wants to test copy, targeting, offers, sequences, deliverability or channels, record a strategic decision, check whether a test is ready, read a result, or write up why something won or lost.
---

# /gtm:experiment

Every experiment is pre-registered and every number comes from a hashed snapshot. You run the scripts; you never type results, hashes or arm mappings yourself (the guard denies it, rule G4). Field details, metrics and the interview guide are in [reference.md](reference.md).

All commands run from the company workspace root. Write each command in full, starting with `python3 ${CLAUDE_PLUGIN_ROOT}/scripts/`: shell variables don't carry over between commands, and the guard asks before running a command that starts with one.

## Lifecycle

`planned` → (`lock`) → `running` → (`conclude`) → `concluded`, or `abandoned` at any point before conclusion.

### 1. Plan (pre-register)
1. Read context first (`/gtm:client-brain`) and search the shared brain (`/gtm:shared-brain`) for the pattern keys involved.
2. Agree with the operator on: one falsifiable hypothesis naming the buyer and the mechanism; arms (one `control`, one or more `treatment`); pattern keys from `shared/taxonomy/patterns.json`; segment; any shared lessons that shaped the design.
   Optional, and frozen at lock like the rest of the design: `--audience` (the list in the sending tool), `--holdout-pct` (share of the audience sent nothing, at most 50), and how contacts were split: `--randomization-unit contact|account`, `--randomization-method sending_tool|hash|manual`, and `--seed` (required for `hash`).
3. Leave the primary metric, `min_delivered_per_arm` and `min_days` at the defaults (from `shared/config/gtm.json` and the channel) unless the operator has a reason. Low volume means fewer conclusive tests, not lower bars.
4. Check `shared/taxonomy/banned.json`. Never plan a banned tactic.
   Ask how many contacts each arm will be sent to (the list size divided by the number of arms) and pass it as `--planned-per-arm` (required for an experiment).
   Ask how many emails the campaign sends per day and pass it as `--daily-sends` (required for an experiment). All running campaigns together must stay within the company's daily cap, `limits.daily_send_cap` in `client.json` (350 unless the operator set another number for this company).
5. Run:
   ```bash
   python3 ${CLAUDE_PLUGIN_ROOT}/scripts/new_entry.py plan --slug question-subjects --daily-sends 200 --planned-per-arm 600 --hypothesis "Question subjects lift positive replies for VP Engineering buyers with an active audit trigger." \
     --arm A:control:"Statement subject" --arm B:treatment:"Question subject" \
     --pattern-key subject_line.question \
     --segment vertical=fintech --segment persona="VP Engineering" \
     --lesson les-20261010-trigger-event-angle-q7d1 --rationale "Audit season; prior lesson suggests trigger angles work."
   ```
   Slugs and ids never contain company names. Show the operator the new file path and the pre-registration.

6. Offer the skeptic's read (below) while the plan can still be changed for free.

### The skeptic's read (optional; before lock, and again before acting on a result)
`gtm:test-skeptic` is an agent that only looks for reasons the test would mislead: mismatched lists, two changes at once, uneven sending. It is set to a different model from yours. Offer it in one sentence at those two moments and start it only when the operator says yes.
1. Ask the operator what the files can't show, and accept "I don't know": where each arm's contacts came from and how they were split; whether both arms share mailboxes, start time, volume and follow-ups; whether the sending tool shifts traffic to a leading arm; who labels replies; if the copy states facts about each company, whether they were matched by domain or only by name, with two or three examples and their sources; and, after launch, what changed mid-test.
2. Start it with the Agent tool. It is set to Sonnet. If you are a Sonnet model yourself, pass `model: opus`; otherwise pass no model. Give it only the decision file's path, every arm's full copy (all steps, word for word) and the operator's answers in their words. Never give it contact details or your own opinion of the test.
3. Show its one-page verdict (blockers with evidence, and what it doesn't know) unedited. Its first line names its model: if that is the same model as yours, or unknown, say this was not an independent second look. If it counts facts as unknown, say the test is not cleared on those points, even with no blockers, and offer to run it again once they are answered. If it could not run, say the test was not checked; never write the read yourself instead.
4. The operator decides. A problem found before lock: plan the test again. While it runs: abandon and replan, or carry on and record the doubt in the decision's notes. After conclusion: record it in the notes and raise it before promoting. Never change a computed result, and never quote the skeptic as evidence that an arm won or lost.

### 2. Lock (at launch)
Lock when the campaign actually starts sending. Locking freezes the design with `prereg_hash`; any later edit to the pre-registration fails validation. Lock refuses an experiment that could reach the same contacts as one already running (segments overlap and they don't name two different audiences, on any channel). Tell the operator which one clashes; they narrow the segment, split by `--audience`, or conclude or abandon the other first. An experiment planned without `--segment` covers the company's whole segment, so it clashes with every other one unless both name an audience. Two audience names are your promise that those lists share no contacts; the tool can't see the lists, so it takes your word. Lock also refuses a campaign whose `--daily-sends` would push all running campaigns together over the company's daily cap; it names the campaigns using the room. Lower the plan's daily sends (plan it again), or conclude or abandon a running one first. Lock also refuses while a running experiment states no daily sends, because the cap can't count it. Never raise the cap yourself to get a launch through: the operator sets it per company in `client.json` (see the platform's `docs/CALIBRATION.md`). Concluded and abandoned experiments never block, so the same accounts can be tested again later. There is no cool-off: replies to the last test can keep arriving after it is concluded, so leave a gap before reusing the same audience if that matters. History here is kept per experiment, segment and audience; which individual accounts were in which test lives in the sending tool and the CRM.
```bash
python3 ${CLAUDE_PLUGIN_ROOT}/scripts/new_entry.py lock dec-20261104-question-subjects-k2p9
```
Plan and lock print `detectable` for an email experiment, worked out from `--planned-per-arm`: `min_detectable_lift` is the smallest real lift the test would call a win 8 times in 10 (80% power), shown with the rates (for example "+117% (2.0% to 4.3%)"); `best_confidence` is the highest confidence tier the planned size can reach (`medium` is a normal result); `baseline_rate` and `baseline_from` say which rate it used (the company's own concluded tests, else an assumed 2% positive-reply or 5% reply rate); and the expected count of the metric's replies per arm. Tell the operator the smallest lift in plain words before launch. `lock_refuses` lists why the plan is too small to answer the test: fewer contacts per arm than the plan's own `min_delivered_per_arm`, or fewer expected replies per arm than the 5 any confidence needs. Lock refuses such a plan. Quote the problems to the operator word for word and suggest sending to more people per arm (plan it again). Only if the operator decides to launch it anyway, in their own words, run lock with `--accept-small-sample "<their reason>"`: the reason and the problems are sealed into the plan. Never add that flag on your own.

Lock prints `earliest` for an experiment: two dates, worked out from the plan's `daily_sends` and arm count. Tell the operator both, with their labels, and say they are the earliest possible dates, not forecasts. `alarms_armed` is when every arm has the plan's `guardrail_min_delivered`, so a bounce, spam or unsubscribe alarm can stop the test. `normal_result` is the earliest the test can give a normal (medium-confidence) result: every arm at the plan's minimum or 500 delivered, whichever is larger, and `min_days` passed. `waits_on` says which of the two sets the date (`send_days` is how long the sending alone takes), and `required_p_beat` is the win probability the winner must clear (stricter with more challengers; more arms do not raise the 500). It also needs `min_positive_per_arm` replies on every arm and may still come back inconclusive. Bounces, days off and late replies push the dates later. Reading results before `normal_result` is peeking. A test counted in anything other than delivered emails (LinkedIn, phone) gets `{"none": reason}` instead of dates. At conclude, `sample` shows the delivered each arm needed to be called (`required_per_arm`), the bar for a normal result, what each arm had, and `required_p_beat`.
Launching the campaign itself is a sending-tool write: the guard asks the operator, and you state company, campaign and effect first (`/gtm:sending-tool`).

### 3. Attach snapshots
Pull metrics with `/gtm:sending-tool` (it stores a sealed snapshot through `scripts/sending_import.py metrics --pull <id>`), then map each arm to a snapshot arm:
```bash
python3 ${CLAUDE_PLUGIN_ROOT}/scripts/new_entry.py attach-snapshot dec-20261104-question-subjects-k2p9 \
  --arm A=snap-20261121T2104Z-sending-camp7f3:arm-a --arm B=snap-20261121T2104Z-sending-camp7f3:arm-b
```
Re-attach newer snapshots as data accrues: attach every arm in one call, to one pull taken after launch. Attaching arms to two different pulls of one campaign, or to a pull from before launch, is refused. Hand-entered numbers use `snapshot.py --source manual --file <numbers.json>` (or `--stdin`), with `--channel linkedin` or `--channel phone` for those tests; they cap confidence at `low` until a second person runs `new_entry.py verify <id> --by @handle`.

### 4. Conclude
```bash
python3 ${CLAUDE_PLUGIN_ROOT}/scripts/new_entry.py conclude dec-20261104-question-subjects-k2p9
```
The script refuses before `min_days` have passed and before every arm reaches `min_delivered_per_arm` (peeking rule). The only early exit is a guardrail breach (bounce, spam complaint or unsubscribe rate clearly over the limit: if the true rate were exactly the limit, a count this high would happen 5% of the time or less), which concludes as a loss. A rate over the limit on too few events to be clear (one complaint in a few hundred sends) is a `guardrail_watch` warning, not a breach, at any point in the test: tell the operator, and don't call the arm a loss. A win on a watched arm is capped at `low` confidence, so it can't be promoted: say it won but its safety is unproven. A breach only counts once every treatment arm has at least the plan's `guardrail_min_delivered` delivered (100 by default, copied from `client.json` limits at planning). Below that it is a warning. It never means "keep sending": tell the operator right away and recommend pausing or slowing the campaign in the sending tool if the rate looks real, then abandoning the test. Two breaches count at any sample: spam (3 or more complaints and a rate of 1% or more) and bounces (10 or more and a rate of 9% or more). If it refuses because a newer pull of the campaign is stored, that is not a workaround: attach the newer pull to every arm (step 3) and conclude again; if that pull is wrong (the import warned it went backwards), tell the operator and let them retire it with `scripts/snapshot.py retire`, never retire it yourself. For any other refusal, report what is missing (days, per-arm sample) and stop; don't look for a workaround.

Report the computed result exactly as written in the file: outcome, confidence, `p_beat_control`, relative lift with its 95% interval, guardrails, validation level. A guardrail listed in `guardrails_not_measured` (its rate is empty) was not measured: say "not measured", never 0% or "passed". `guardrails_ok` covers only the measured guardrails, and a win with a guardrail not measured on the winning arm is capped at low confidence, so it is never offered for promotion. Explain it in plain words, including what an `inconclusive` or `insufficient` result means. Never round up a result or call an inconclusive test a win.

### 5. After conclusion
Before promoting a winner or logging an anti-pattern, offer the skeptic's read (above).
- **`outcome: win` with confidence medium or higher, guardrails ok and no `guardrail_watch` on the winning arm** → offer to promote a winner. Interview the operator for `why_it_won` (see the guide in reference.md): a mechanism of at least 80 characters naming the buyer-side cause, a falsifier, and a boundary.
  ```bash
  python3 ${CLAUDE_PLUGIN_ROOT}/scripts/new_entry.py promote-winner <id> --mechanism "..." --falsifier "..." --boundary "..." --title "..."
  ```
- **`outcome: win` with `guardrail_watch` on the winning arm** → the test won, but its safety is unproven. It gets one re-check, which is a safety check, not a second chance for the lift: confidence can't rise above what the numbers at conclusion supported. Conclude prints `recheck`: the winning arm and the running total of delivered it must reach, twice what it had (1 complaint in 690 delivered sets a total of 1,380, so about 690 more, not 1,380 more). That number is fixed now, so the re-check can't wait for a lucky dip. Tell the operator:
  - Keep the same campaign sending the winning arm to the same audience, with the same copy and sending domain: don't add leads, change the copy or swap domains, or the re-check no longer tests the winner. The engine can't see this, so it is the operator's promise: before the extra sends start, write in the decision's notes which leads they go to. Stopping the losing arms is fine; their counts stay as they were.
  - This sends that arm to more people while its safety is unproven. If complaints look real in the sending tool, pause it and abandon the re-check.
  - Pull numbers often as the arm nears the number (`/gtm:sending-tool`), and pause or slow that arm once it reaches it. Every rate is worked out against exactly the number (1,380), and every bounce, complaint and unsubscribe up to the later pull counts against it, so sends past the number can only raise the rates. If the first pull past it is more than 10% past the number (over 1,518 for 1,380), the re-check is spent and the win stays at `low`.
  - Pull again at least 7 days later: bounces, complaints and unsubscribes are read from the first pull after those 7 days, because complaints and unsubscribes arrive late.
  - A clean re-check only means the sending tool saw no more complaints. Some inboxes don't report complaints one by one (Gmail only shows totals in Postmaster Tools), so check those too before promoting.
  Then run:
  ```bash
  python3 ${CLAUDE_PLUGIN_ROOT}/scripts/new_entry.py recheck <id>
  ```
  It picks those two pulls itself; you never choose numbers. While a pull is missing it refuses, says what it waits for and changes nothing, and that refusal doesn't use up the re-check. It also refuses while any snapshot can't be read or a pull of this campaign fails its seal: restore it from git. The new results replace the old ones: a cleared watch can be promoted as above, a watch that stays keeps it at `low`, and a breach makes it a loss. It can't be run again. If the new numbers were typed by hand, a second person must run `new_entry.py verify <id> --by @handle` after the re-check before it can be promoted. If the arm never reaches the number, the win stays at `low`.
- **`outcome: loss`** → offer to log an anti-pattern with the failure mode, suspected cause and what to do instead. Guardrail losses are tagged `failure_class: deliverability` automatically, on every channel (on LinkedIn and phone it means people asked to stop).
  ```bash
  python3 ${CLAUDE_PLUGIN_ROOT}/scripts/new_entry.py log-anti-pattern <id> --failure-mode "..." --suspected-cause "..." --do-instead "..."
  ```
- **`inconclusive`** → record what was learned in the notes; suggest a larger or sharper follow-up test as a new decision.

### Results recorded under an older rule
When `validate.py` says results "do not match a recomputation", a rule may have changed since the test concluded (for example the guardrail rule, which once called one spam complaint a loss). List them; this changes nothing:
```bash
python3 ${CLAUDE_PLUGIN_ROOT}/scripts/new_entry.py rejudge
```
Each row shows `was` and `now`. Show the operator every row and let them approve each one; never apply one they haven't. `now` may say `abandoned`: the test was stopped early on a breach the current rule doesn't count, so its numbers can't give a result. `recheck` means it is now a watched win (see above); its re-check uses pulls made after the test's original conclusion, so one taken months later is likely to be far past the number and spent. `blocked_by` names a winner or anti-pattern in this workspace built from the old result: it must be deleted first, with the operator's yes, so say plainly that it will be gone. It doesn't see a lesson already released into the shared brain: check `/gtm:shared-brain` for one whose evidence names this decision and tell the operator before applying. Then, for one approved decision:
```bash
python3 ${CLAUDE_PLUGIN_ROOT}/scripts/new_entry.py rejudge <id> --apply
```
The old result is kept in full under `rejudged`.

### Abandon
Changing the design of a running test means abandoning it and planning a new one:
```bash
python3 ${CLAUDE_PLUGIN_ROOT}/scripts/new_entry.py abandon <id> --reason "Sending domain paused for warm-up; design changes."
```

### Strategic decisions
Decisions without arms (`--type strategy|targeting|offer|channel`) record the rationale and the owner; they are planned and locked the same way so the reasoning is on record.

## After every step

```bash
python3 ${CLAUDE_PLUGIN_ROOT}/scripts/validate.py .
```
Scripts rebuild `index.json` themselves. Commit on a branch and open a PR; never push without the operator's go-ahead (the guard asks).

## Rules

- You may edit a decision's notes and `rationale`. Everything else after locking is computed or frozen.
- Opens are never a success metric. The primary metric for email is positive replies per delivered.
- Ready-to-conclude tests and tests running past 3 × `min_days` show up in the session's context; raise them with the operator.
