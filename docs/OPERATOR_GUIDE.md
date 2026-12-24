# Operator guide

The day-to-day reference for using the GTM engine. For first-time setup and joining a new company, start with [GETTING_STARTED.md](GETTING_STARTED.md). This guide assumes you've done that.

You talk to Claude in plain language. The skills (`/gtm:...`) and scripts below are what Claude runs for you; you rarely type them yourself. The `gtm` commands are the ones you run in your terminal.

## Install the gtm plugin

Once per computer (details in [GETTING_STARTED.md](GETTING_STARTED.md)):
1. Install Python 3.11 or later, git and Claude Code 2.1.332 or later.
2. Clone `gtm-platform` and run `cli/install.sh`, which puts `gtm` on your `PATH`.
3. In Claude Code, run `/plugin marketplace add <path to gtm-platform>`, then `/plugin install gtm@gtm-platform`.
4. Run `gtm setup` once to create your home and shared brain.

If the engine was installed for you from a package, follow [CUSTOMER_GUIDE.md](CUSTOMER_GUIDE.md) to install and update instead. With your own clone, update with `git pull` in `gtm-platform`, then update the `gtm` plugin from Claude Code's `/plugin` menu. `gtm version` prints the version you have. If a workspace needs a newer plugin than you have, `gtm start` says so.

Check it's working: open Claude Code in a company workspace with `gtm start <company-id>`. The first message should show the company, its open experiments and the lessons that apply. Type `/` and you should see the eight `/gtm:` skills.

## Daily workflow

1. **Open the company**: `gtm start acme`. Claude Code opens in Acme's workspace. Acme's key stays in your keychain: the sending tool's connection fetches it when Claude Code connects it, so the session never holds it. A workspace connected before 18 Dec 2026 is switched to this on its first start, and only `.mcp.json` is committed (your other changes are left as they are). Before it opens, it checks that the company is active, the plugin is new enough and the workspace's index is current. If any check fails, it refuses and prints the command that fixes it. For example, a stale index prints the `build_index.py` command to run. It also tells you about uncommitted work and a brain copy that's behind.
2. **Read the session start.** Claude shows:
   - running experiments and how far along they are;
   - the shared-brain lessons that match this company's channel, segment and offer;
   - any warnings (a newer brain release, the sending tool not connected, no read tools declared).
3. **Work in plain language.** For example:
   - "What do we know about subject lines for fintech VPs?" (searches the brain: `/gtm:shared-brain`)
   - "What has worked here before?" (this company's own winners and anti-patterns: `/gtm:client-brain`)
   - "Plan a test of question subjects against statement subjects." (`/gtm:experiment`)
   - "Pull the numbers for the audit campaign." (`/gtm:sending-tool`)
4. **Approve or refuse each prompt.** Claude Code asks before anything that changes the sending tool, edits the workspace's settings, or reaches a website that isn't on the allowlist. Each prompt names what it will do. If you don't recognize it, say no.
5. **Commit.** Ask Claude to commit when you're done. The pre-commit hook validates every entry and blocks anything with personal data, a broken seal or a company name that doesn't belong. Push to the company's GitHub as you normally would.

What Claude **can't** do, by design:
- read or write outside the company's workspace;
- edit computed results or snapshots by hand;
- send, launch or change a campaign without you saying yes;
- see the sending tool's key;
- write to your shared brain from a company session.

If you hit one of these, Claude explains which rule stopped it.

`gtm status [company-id]` shows the same summary in your terminal without opening Claude Code.

`gtm report <company-id> --out ~/Desktop/<company-id>-tests.html` writes one page with every test the company ran, then `open ~/Desktop/<company-id>-tests.html` shows it: what each test tried, when, each version's counts and rate, the result and why, the lift and its 95% range, the chance it beats the control against the bar it needed, how sure the engine is of the direction, guardrails, the engine's own warnings, what was done about it (rolled out, or recorded as what not to repeat), pipeline if recorded, and whether the numbers were read from the sending tool or entered by hand. A result appears only once a test has concluded. It is what to put on screen for a manager. `--csv` gives the same rows for a spreadsheet. For a demo on made-up numbers, add `--simulated`: every result is then labelled Simulated. It reads only what the engine recorded and changes nothing. The file holds the company's results: send it to them and delete your copy (`gtm offboard` can't find it, and a folder that syncs to a cloud drive copies it there).

`gtm sales-playbook <company-id> --out ~/Desktop/<company-id>-playbook.html` writes the page to hand a new sales leader or rep: a short do and don't list first, then what worked, what didn't, what went over a safety limit, what isn't settled, hints and open questions, each with its numbers, who it applies to and how sure the engine is. It shows only that company's own results, never the shared brain's lessons. To print it or make a PDF, open it in a browser and print. If the workspace has a problem in its files (a result changed by hand, another company's name, an email address), or holds a different company, it makes no page and says why. Two habits make the page better: describe a version in the same words every time you test it, because that is how gtm counts a retest, or spots that a later test beat it or found it unsafe, and write down why a winner won. It is a snapshot, so make a new one after each test. Send it to the company and delete your copy, as with a report.

Every tool call in a company workspace is logged in its `audit/` folder, the company's own record (`gtm start` commits it; push it with the rest of your work). `gtm audit <company-id>` checks it and counts the calls that asked for your yes and what happened to each: see [runbooks/audit-log.md](runbooks/audit-log.md).

## Running an experiment

An experiment is a decision you register **before** you launch, so the result can't be bent to fit afterwards. Ask Claude to plan it, and it walks you through these steps with `/gtm:experiment`:

1. **Plan.** You give:
   - the hypothesis, phrased as "X lifts Y for Z because…";
   - the primary metric (for example positive replies per delivered);
   - the arms;
   - the pattern keys from the taxonomy, so lessons can be matched later;
   - any lessons you're applying;
   - how many emails it sends per day.

   Claude records the minimum days and minimum delivered per arm from your config. Nothing is sealed yet, so you can still change it.
   Claude then offers a second look from the test skeptic, an AI agent set to a different model that only looks for reasons the test would mislead you, such as mismatched lists or two changes at once. Have ready: where each version's contacts came from and how they were split, whether both versions send the same way, and who labels replies. It answers in one page: blockers with their evidence, and what it wasn't told. It is optional advice; you decide, and the engine still does all the math. Claude offers it again before you act on a result.
2. **Lock at launch.** When the campaign goes live, Claude locks the decision. Locking is refused if all running campaigns together would send more per day than the company's daily cap. That seals the hypothesis, arms, metric and thresholds with a hash. From then on, any edit to those fields fails validation.
3. **Attach numbers as they come in.** Each pull creates a snapshot (see the next section). Claude maps each arm to the snapshot's arm. Re-attach newer snapshots as data builds up. Every arm must read the same pull, taken after the test launched, and a test is concluded on its campaign's newest pull: attaching arms to two different pulls of one campaign, or a pull from before launch, is refused, and so is concluding while a newer pull of the campaign is stored. Running results are never shown in the Friday digest, so nobody is tempted to stop early.
4. **Conclude.** Once the minimum days and sample size are reached, Claude concludes. `stats.py` computes the lift, its 95% interval, the chance each arm beats control and a confidence level. Concluding early is refused unless a guardrail was breached (for example a spike in spam complaints), and that counts as a loss. A breach only counts once each treatment arm has a minimum number delivered. Before that you see a warning, unless the spam or bounces are extreme. A warning still means you should pause or slow the campaign if the rate looks real.
5. **Record what it means.**
   - A **win** becomes a winner: Claude asks why it worked, what would prove it wrong, and where it stops applying.
   - A **loss** becomes an anti-pattern, with what to do instead.
   - An experiment that couldn't run properly is **abandoned**, with a reason.

**Company limits.** Each company's `client.json` has a `limits` section you can change for that company: `daily_send_cap` (350 emails a day by default) and `guardrail_min_delivered` (100 delivered per arm by default). A change applies to tests planned afterwards. [CALIBRATION.md](CALIBRATION.md) suggests numbers for each new company, based on its sending setup and stage.

Numbers typed in by hand (when the tool can't be reached) are capped at low confidence. Ask someone else at the company who can see the tool to check them against it. Then record their check with `new_entry.py verify <decision-id> --by @their-github-handle`. Without that, a manual result can't become a winner or feed a lesson. The engine records who you say checked; it can't confirm it, and it refuses only the decision owner's own handle. The decision id is the file name in `decisions/` (for example `dec-20261104-question-subjects-k2p9`), and Claude shows it whenever it plans or attaches.

## Checking a lead list

Before you upload contacts to the company's sending tool, check the list in a terminal:

```
gtm leads check leads.csv
```

It finds the email column on its own (or name it with `--column "Work Email"`), then prints how many addresses are valid, risky or invalid, a count for each reason, and the spreadsheet row of each one to look at:

- **Invalid** (fix or remove before you send): blank, bad format, or a domain that can't receive email (it doesn't exist, or its DNS records say it accepts no mail).
- **Risky** (worth a look): a duplicate of an earlier row, a role address such as `info@` or `sales@` that reaches a team rather than a person, a fourth or later contact at the same company domain, a domain with no mail server record, or a domain that didn't answer in time.

**Do-not-contact lists.** Add `--suppress dnc.csv` (repeatable) to mark as invalid every row on a do-not-contact list: people who unsubscribed or bounced (export them from the sending tool), existing customers, or a list you already uploaded. The file needs a header row; its email column is found the same way as the lead list's (a header such as `Email`). Each entry is an address, or `@company.com` to block that company and its subdomains (`@acme.example` also blocks `eu.acme.example`). Matching ignores upper and lower case and any `+tag` (`jo+news@acme.example` matches `jo@acme.example`), but not Gmail's dots. For each list it prints, on the error stream, which column it read and how many entries: check that it is the column you meant (an export with a "Sender Email" column before the contact's may need that column removed or renamed). A list with no entries, a cell with no `@`, or a cell holding a display name (`Jane <jane@acme.example>`), `mailto:` or several addresses stops the check and names the file (and row) (for a company, write `@company.com`), so a typo can't quietly let someone through. The check still blocks nothing: delete the flagged rows yourself before upload. When any are found the command exits with code 1, so a script that uploads only on success stops. **Broken quoting stops the check (exit 2: fix the file and run it again).** That means a quote left open (`"jo@acme.example` with no closing `"`), text after a closing quote (`"Jo" Smith`), or a cell that spans several lines with an address after a line break. The last one is what a stray quote closed further down the file looks like: the rows in between fold into one cell, and their addresses would otherwise be missed. Spreadsheet and CRM exports don't produce these; hand-edited files can. The message names the row; look for a lone or misplaced `"`. A notes cell that spans lines with no address in it is fine. This applies to the lead list and to every do-not-contact list. For each do-not-contact list, the error-stream line also gives its rows and its cells spanning lines. If you know how many non-blank cells a list's email column holds (duplicates and `@company` entries included, so not necessarily the sending tool's count of unique contacts), add `--suppress-count N` once per `--suppress`, in the same order; a different count, which also catches a cut-off export, stops the check (exit 2).

**One company at a time.** More than 3 cold emails to one company's mail server in a campaign looks like a blast to its spam filter. From the fourth contact at the same domain in the file, rows are marked risky; move them to a later send. From the sixth, rows are invalid (the hard limit): take them out of this list, and the command exits with code 1. It counts within this file only, and `eu.acme.com` separately from `acme.com`. Common personal mail domains (Gmail, Outlook, Yahoo, iCloud, GMX, web.de and similar) are never counted as one company.

**How old the list is.** Addresses go bad as people change jobs. Add `--verified-on 2026-11-30` with the date the list was pulled or last verified; without it, a date in the file name (`pilot-leads-verified-2026-11-30.csv`) is used, and with neither the report says the age is unknown. Up to 90 days is fine. Over 90 days, verify the addresses again before upload. Over 180 days the list is too old to send and the command exits with code 1. A date in the future, or one that isn't a real date, stops the check.

What it can't tell you: whether a mailbox really exists, or whether a domain accepts mail for any name. "Valid" means no problem was found, not that the person is there. For a bought or very old list, run a mailbox check before you send as well.

It is advice only. It never prints an address, saves nothing and blocks nothing: you decide what to fix in your spreadsheet. To check a domain it asks DNS (the internet's address book) for the domain's mail servers. Only domain names leave your computer, each once, but your DNS provider (your internet provider, the company network or a public resolver) can see, and may log, which company domains are on the list. `--offline` checks the format only and makes no lookups, so even the domains stay private; the count then reads "Format OK". If DNS isn't working on your network (every domain comes back dead, five in a row don't answer and DNS itself doesn't either, or 50 in a row don't answer), the check stops with exit code 2 and says to use `--offline`, rather than marking every address invalid. `--json` prints the same report as JSON. Domains are checked 20 at a time; on a list with thousands of companies this can still take minutes, and a progress line appears every 200 domains. A report with more than 40 rows to look at says its counts again at the end.

Save the file as "CSV UTF-8" (an Excel `.xlsx` file is refused with that advice). Commas, semicolons and tabs all work. Keep the list in a folder outside every company workspace and repository, for example `~/Downloads`, so it can never be committed. Claude, in a company session, doesn't need to see it: run the check yourself.

## Pulling metric snapshots

Ask "pull the numbers for <campaign>". Behind the scenes:
1. Claude calls the campaign-report tool you declared with `gtm connect <company-id> --metrics-tool <tool>` (it runs without a prompt because it only reads).
2. A hook saves the tool's response exactly as it came back, outside every repository, in `~/.config/gtm/pulls/<company>/`, and tells Claude the pull id.
3. `sending_import.py metrics --pull <id>` maps that response through the company's adapter (`connectors/sending.json`) into a sealed snapshot of counts per arm: contacted, delivered, replies, positive replies, meetings, bounces, spam complaints and unsubscribes. For LinkedIn or phone numbers it adds `--channel linkedin` or `--channel phone`, and reads that channel's own adapter if there is one ([SENDING_ADAPTER.md](SENDING_ADAPTER.md#linkedin-and-phone)).
4. The capture is deleted once imported.

A count the tool doesn't report (the pilot's report has no spam complaints) is not read as zero: the snapshot lists it under `not_measured`, the result says `guardrails_not_measured`, and its rate shows as empty, not 0%. Import warns about it every time. Watch that rate in the sending tool. A win whose winning arm has a guardrail not measured is capped at low confidence, so it can't be promoted to a lesson until the count is measured.

**Counting spam complaints yourself.** Some mailbox providers send a complaint report each time someone presses "report spam" (an ARF report). They go to the address registered with that provider's feedback loop, which is usually the sending tool's, so you only have them if you registered your own address or the tool forwards them. Save them as `.eml` files and run:

```
python3 scripts/complaints.py reports/*.eml
```

It prints how many complaints arrived, by type and by day, and which providers sent them; nothing is saved and no address is printed. The same report saved twice counts once. A file that isn't a complaint report stops the count and is named. Gmail sends no such reports, so complaints from Gmail users are not in this count. Compare it with what the campaign delivered over the same days; the guardrail limit is 0.1%. The count is not split by test arm and does not feed the guardrail: the engine only judges counts that come in through a pull.

When an import fails:
- **"arms … were in … but not in this pull"** or **"this pull is partial"**: the tool returned fewer arms, or a smaller `contacted` count, than last time. That usually means a date filter or a missing page. Capture every page, without a date range, and import them together (one `--pull` per page). If the count is right because a person was erased or a contact recorded by mistake was taken back, the older snapshot is the wrong one: retire it (`scripts/snapshot.py retire <id> --reason "..."`), then pull again. Never delay an erasure for this. A snapshot that a concluded result used can't be retired, and later pulls of that campaign stay refused: that test is finished, so start the next one as a new campaign.
- **"returned label …, which connectors/sending.json neither counts nor ignores"**: the tool started using a new reply label. Update the adapter and bump its version ([SENDING_ADAPTER.md](SENDING_ADAPTER.md)).
- **"already stored this minute"**: you pulled the same campaign twice in one minute. Wait for the minute to turn.
- **The tool is down**: see [runbooks/connector-outage.md](runbooks/connector-outage.md).

## Every week

- **The automated jobs** (`gtm schedule` once): on your review day, an hour before your review time, `gtm loop` updates lesson efficacy, retires lessons that hurt, and writes each company's Friday digest (`digests/<date>.md` in its workspace). It never adds or publishes a lesson. `gtm undo` takes a run back. The log is `~/gtm/logs/loop.log`.
- **The review** (`gtm review`): turns new evidence from companies that share lessons into lessons on a branch. Read it, then run `gtm review --accept` and `gtm release`. Afterwards, `gtm sync <company-id>` gives each workspace the new release.

More detail: the "Every week" section of [GETTING_STARTED.md](GETTING_STARTED.md).

## Getting help

- `gtm help` lists every command. Each command's errors say what to do next.
- `gtm validate [dir]` runs every check on a workspace or your shared brain and lists what's wrong.
- Ask Claude "why was that blocked?" after a refusal. The message names the rule (G0 to G14). The table at the end of [SECURITY.md](SECURITY.md#guard-rules) says what each one checks and what to do.
- Something went wrong:
  - a key may have leaked: [runbooks/key-leak.md](runbooks/key-leak.md);
  - one company's data reached another: [runbooks/cross-client-leak.md](runbooks/cross-client-leak.md);
  - a bad lesson went out: [runbooks/bad-lesson-rollback.md](runbooks/bad-lesson-rollback.md);
  - the sending tool is down: [runbooks/connector-outage.md](runbooks/connector-outage.md);
  - you're leaving a company: [runbooks/client-offboarding.md](runbooks/client-offboarding.md).
- Who does what: [RACI.md](RACI.md).
