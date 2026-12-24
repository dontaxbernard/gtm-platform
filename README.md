# gtm-platform

**The funnel problem:** outbound teams change subject lines, angles and sequences every week, but almost nobody can say which change actually got more positive replies. Results sit in a sending tool's dashboard, get read by eye after a few days, and are lost when the person who ran it moves on. The next campaign starts from zero, and "what worked" is a hunch.

**What this engine does:** it runs every outbound A/B test as an experiment written down and locked before launch (hypothesis, versions, metric, minimum sample), reads each version's numbers directly from the sending tool's report instead of anyone retyping them, and calls a winner only when the statistics support it, never by peeking at an unfinished test. Each win or loss is stored in that company's own repository. Only anonymized lessons, from companies that opt in, go into the operator's personal lesson library (the "shared brain"), so the playbook gets better with each company instead of resetting. No company's data or contacts leave with the operator: offboarding deletes them and prints a receipt.

Funnel stage: **top of funnel, cold outbound email** (list hygiene, send, reply, meeting). Primary metric: **positive reply rate per delivered email**. Meetings are recorded but do not decide winners.

Targeting for the first pilot: small IT-services firms that won a federal contract in the last six months, written to with that award as the reason for the email (a public buying signal, from USASpending).

> **Status: beta, pre-launch. 0 real sends, 0 replies, 0 meetings (as of 1 Dec 2026).** The first real campaign (two first-email versions) is built in the sending tool but not started; it holds 20 verified contacts so far, toward a planned ~230. At that size it tests the plumbing end to end and can catch a broken list or a bounce problem, but it is too small to pick a winning email (see Known limitations). Every number below is marked real or simulated.

## How it works

An "arm" below means one version of the email in an A/B test.

```mermaid
flowchart LR
    L["Lead list CSV"] -->|"gtm leads check"| H{"Hygiene: format, dead domains,<br/>role addresses, duplicates"}
    H -->|"operator uploads"| S["Sending tool<br/>sends, unsubscribes,<br/>bounce pause"]
    P["Experiment plan<br/>locked with a hash"] -->|"operator approves launch"| S
    S -->|"read-only report"| C["Capture hook<br/>saves raw report"]
    C --> I["Import<br/>counts per arm"]
    I --> D["Conclude: Bayesian stats<br/>plus bounce, spam, unsubscribe guardrails"]
    D --> W["Winner or loser<br/>in the company repo"]
    W -->|"opted-in companies only, anonymized"| B[("Shared brain<br/>versioned lessons")]
    B -->|"gtm sync"| N["Next company's sessions<br/>start with matching lessons"]
```

Every step that sends, launches, uploads or changes a campaign asks the operator first. Only two jobs run on their own: the weekly learning loop and the Friday digest. Both run on the operator's computer, change only files, and `gtm undo` takes any run back. Scheduled runs on GitHub only test, scan and build; a test checks the workflow files so none can read a sending key or call a mail program (limits in [docs/CI_CD.md](docs/CI_CD.md)). More detail: [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md).

## Protecting the sending domain

The company's sending tool does the sending. The engine checks lists before upload, refuses launches over the daily volume, and stops tests that damage the domain.

| Risk | How it is handled |
|---|---|
| Bad or dead addresses | `gtm leads check`: format, domains that accept no mail, no mail-server record, role inboxes (info@, sales@), duplicates within the file, addresses or domains on a do-not-contact list (`--suppress FILE`, which also catches `+tag` and subdomain variants), more than 3 contacts at one company domain (risky) or more than 5 (invalid, the hard limit), and the list's age (`--verified-on`, or a date in the file name: over 90 days needs a fresh verification, over 180 is too old). Broken CSV quoting (an open quote, text after a closing quote, or a cell folding an address across lines) stops the check, and `--suppress-count` checks that each do-not-contact list holds the number of entries you expect. A do-not-contact match, a row past the hard limit or a list over 180 days old makes the check exit with an error; everything else is advice. Never prints an address. It cannot tell whether a mailbox exists, so lists also go through an email-verification service before upload. |
| Too much volume | Every test states its planned daily sends. The engine refuses to lock a test for launch if that plan plus the running tests' plans exceeds the company's daily cap (default 350 a day, `limits.daily_send_cap`), and validation flags it if running tests ever add up to more. Per-inbox caps (`daily_cap_per_inbox`) are checked on every imported sequence and enforced by the sending tool. |
| Bounces, spam complaints, unsubscribes | Guardrails on every test (`gtm/core/config.py`): bounce rate over 3% of contacted, spam complaints over 0.1% and unsubscribes over 1% of delivered. A breach stops an arm only when it is statistically clear (5% significance) and the arm has 100+ delivered, or at once when it is extreme (10+ bounces at 9%+, or 3+ complaints at 1%+). A win with a guardrail still in doubt gets one re-check before it counts. The sending tool is also set to pause a campaign at 3% bounces. A count the tool doesn't report is stored and shown as "not measured", never as 0%. A win with a guardrail not measured on the winning arm is capped at low confidence, so it can't become a lesson. `scripts/complaints.py` counts spam complaints from complaint reports (ARF) that you saved; it doesn't feed the guardrail. |
| Missing opt-out | The compliance lint fails any playbook without a working opt-out, a physical address and `suppression_honored: true`. Sequence stop rules (reply, bounce, unsubscribe, meeting) are kept on import, and an unknown one is refused. |
| Deceptive tactics | A banned list (fake RE: prefixes, false urgency, false legal threats, impersonation, hidden opt-out, purchased consumer lists) is enforced by the same lint. |

## Results so far

| What | Number | Real or simulated |
|---|---|---|
| Emails sent to prospects | **0** | Real |
| Replies / meetings booked | **0 / 0** | Real |
| Pilot lead list | 24 contacts found; 20 kept after an email-verification service (83%); 13 of the 20 have a recent federal award to cite | Real (list building only; nothing sent) |
| Rehearsal (29 Nov 2026) | 50 A/B tests on 5 made-up companies, about 245,000 pretend sends over 26 simulated weeks. Of 35 tests with a real difference built in, 34 reached a result and none picked the wrong version (one was stopped early by a guardrail). Of 15 tests with no real difference, 2 wrongly named a winner. Peeks at unfinished tests: 49 of 49 refused. | **Simulated** |
| False-win rate when there is no real difference | 10.6% across 3,000 simulated tests, slightly above the 10% it is designed for; 5.2% at the high-confidence level | **Simulated** |
| Automated tests | 2,400 test cases (pytest count) on Python 3.11, 3.12 and 3.13 on every pull request; 100% line and branch coverage of the `gtm/` package and of `hooks/` (the safety guard and the other Claude Code hooks, including hook runs started as separate processes) | Real (test suite) |

The simulated rows come from a simulator built for this project: they show the statistics behave as designed on data that follows the simulator's assumptions, not that the engine works on real email. The simulator and its report are build tooling kept outside this repository. Real reply rates and meetings will be added here only after the pilot sends, read from the sending tool's own report.

## Known limitations

- **A `gtm report` file is the operator's to keep track of.** It holds the company's test results (no contacts). gtm refuses to write it inside the engine, gtm's home (the shared brain and every company's workspace) or plugin data, but a file saved elsewhere is outside what `gtm offboard` deletes, and a folder that syncs to a cloud drive (on many Macs, Desktop and Documents) copies it there: send it to the company and delete it. A page labels results Real unless run with `--simulated`; the engine can't tell demo numbers loaded into a workspace from real ones. It shows results as recorded and doesn't recompute them: a hand-edited result is caught by `gtm validate`, not by the report.
- **A sales playbook is only as good as the tests behind it.** `gtm sales-playbook` uses one company's own tests, so a new company's page is short and says so. It gives advice only from medium or high confidence results, about replies, not revenue, and "why it worked" is the team's explanation, not something the test proves. It counts every test of the same two messages together, but it knows a message is the same only when each test describes it in the same words, or carries the same pattern keys, so a reworded version can escape a failed retest or an earlier safety warning. A sending tool that doesn't report spam complaints can't give it a "do": a clear win there is listed as unsettled, with what to check. Numbers typed in by hand count with the rest, for or against a message, but never make advice on their own. It checks for other companies' names of three characters or more, not for files copied in from another company with the names taken out. The page is a snapshot: it marks results older than `lesson_review_days` (90) but doesn't update itself. A test file deleted by hand leaves no trace in it unless a winner or anti-pattern still points to it. Like a report, the saved file is the operator's to keep track of.
- **Never run against live sending.** All campaign numbers so far come from test files and a simulator. The first real import must be checked against the sending tool's own report.
- **The engine does not send.** Unsubscribe handling, bounce pausing and per-inbox daily caps are the sending tool's job; the engine checks the settings and watches the rates.
- **One guardrail is blind on the pilot.** The pilot's sending-tool report has no spam-complaint count, so that guardrail can't fire there. The snapshot and the result say "not measured" for it (never 0%), and a win on that arm is capped at low confidence, so it can't be promoted to a lesson; complaints must be watched in the sending tool. `scripts/complaints.py` counts complaints from complaint reports you saved, but those reports usually go to the sending tool's own feedback loop, not to you, Gmail sends none per message, and the count isn't split by test arm or fed into the guardrail.
- **LinkedIn and phone tests have never run on real numbers.** Each can have its own settings file, and has one safety stop, people asking to stop, at email's 1% limit; what is normal on those channels is not known yet. The stop can end a test only after 100 accepted requests or connects on every version but the control; before that each import warns when a version is over the limit, so a person has to act on it in a small campaign. An email test and a LinkedIn or phone test can't run on the same accounts at once: count one beside the other instead. The engine only reads counts there: it opens no LinkedIn page and makes no calls.
- **Lead hygiene is per file.** `gtm leads check` compares one list against the do-not-contact files you pass it with `--suppress` and flags too many contacts at one company within that list. A list's age is one date for the whole file (`--verified-on` or the file name), not per row. It does not remember earlier lists, so a person contacted from last month's file is caught only if they are on a do-not-contact file. It does not remove rows; the operator fixes the list. It is advice: the sending tool reads the uploaded file with its own CSV reader, so upload the same file the check passed.
- **The no-send check on GitHub reads workflow text.** It stops a sending key from reaching CI and catches the usual ways a scheduled job could send, but a step can still reach the network in ways it can't read, and a pull request could loosen the check itself. The owner's review of `.github/` and `gtm/safety/` is part of the control (details in [docs/CI_CD.md](docs/CI_CD.md)).
- **Small samples decide nothing.** A winner needs at least 7 days, 5 positive replies per arm, and 300, 500 or 1,000 delivered emails per arm for low, medium or high confidence. `lock` refuses a plan too small to reach that (`--accept-small-sample REASON` overrides it and is sealed into the plan); the sizing is a normal approximation that counts every planned contact as delivered, at the company's own reply rate or an assumed 2%.
- **The company's audit log is written on the operator's computer.** It shows a line changed, added or removed after it was written, but not a chain rewritten whole, or cut at its end, before it was pushed: the company's pushed commits pin it (each audit commit records the chain's length and last hash), and pushing is the operator's job. It records that a permission prompt was shown and that the call ran, not who answered the prompt. It records which tool and the decision, not the tool's input, so the sending tool's own history says which campaign changed. Lines exist only for sessions with the engine's hooks. Its lock is POSIX only (macOS and Linux). `prompted` and `failed` lines come from Claude Code hook events tested with recorded inputs, not yet seen in a live session. A line in it shows what was written, not who wrote it: anyone who can push to the company's repository can add a well-formed one.
- **The guard reads commands; it can't stop every one.** The sending key is not in the session's environment (the sending tool fetches it from where the company's `secret_ref` points, the keychain or 1Password or Vault, when it connects), so reading the environment no longer reveals it. But the session runs as your own user, and a command can still reach the keychain or the engine's helper in ways the guard doesn't recognize (for example a name built at run time, or a program that sets the helper's expected settings itself), so the operator's approval of an asked command is a real check. The guard denies any command that names the helpers (`mcp-headers`, `sending-server`), so a harmless search for those words in a workspace is denied too. If the key does show up in a tool's output, the `key_watch` hook removes it before the assistant sees it and stops Claude (the operator then closes the session); it can't undo a command that already sent the key somewhere. The connection needs Claude Code 2.1.332 or later, and a 1Password service-account token or `VAULT_TOKEN` in the environment doesn't reach it. After `gtm key` replaces a key, an open session still checks for the old one until it is restarted. A local sending tool runs with the key in its own environment, which a same-user process can read. The key is checked only against its exact value: a key re-encoded (base64, split in parts) is not recognized.
- **Name checks catch common look-alikes, not all.** Digits for letters, a capital I for an l, Cyrillic and Greek look-alikes, full-width letters and invisible characters inside a name are caught. A space or dots inside a name ("North wind"), accented letters written as one character and "vv" for "w" are not.
- **One operator per computer.** One trained person runs it, on macOS or Linux, from a terminal: no Windows, no shared login, no web page. Updates are a new package the customer installs ([docs/CUSTOMER_GUIDE.md](docs/CUSTOMER_GUIDE.md)), never automatic. CI runs on Linux only, so installing on a Mac is checked by hand. No CRM connector yet: pipeline and revenue fields exist in the schema but are unfilled, so results stop at replies and meetings.
- **The quality gate catches changes, not mistakes.** `scripts/quality_gate.py` checks fixed stats-engine answers, required document sections and Real/Simulated labels by exact match. It checks the Friday digest's verdicts (promote, hold, reject and why) but not a whole digest report, and not lessons, lead reports or email copy yet; it does not use AI to grade anything. It also fails a document with a link or quoted repository path that points at nothing. See [docs/ENTERPRISE_RULES.md](docs/ENTERPRISE_RULES.md).
- **Pull request checks are advisory until the owner makes them required,** and GitHub doesn't enforce required checks on a private repository on its Free plan. Today only **security scan** is required, so GitHub would let a pull request merge with a red test. The **branch rules** check reads `main`'s live rules and lists the checks not required yet as a warning, while staying green; it fails only when a check listed in `SAVED_CHECKS` (security scan today) is removed, a required check can't report, or the rules can't be read. It uses the pull request's own copy of that list, so a pull request could shorten it; it runs on pull requests and pushes to `main`, not on a schedule, so a settings change shows at the next pull request. The pull request description check proves the evidence exists (links, test files, listed shortcuts), not that it is good.
- **100% coverage means every line of `gtm/` and `hooks/` ran in a test, not that every unsafe call is refused.** The guard's tests check refusals rule by rule, but nothing yet checks that weakening any one refusal makes a test fail (a mutation test), and the shell-command parser is tested on written examples, not generated ones. Outside the gate: `cli/gtm` (a bash script, run by `tests/test_cli.py`; the Python it starts is in `gtm/`) and `skills/shared-brain/query.py` (run by `tests/test_skills.py`, 96% on 19 Dec). The file-permission checks in the hook tests assume macOS or Linux.
- **The commit hook and reviewer agent are early warnings, not gates.** The hook (off until the owner turns it on) runs only the standards tests, with no coverage check, no tests for the changed code and no security scan, so it can't catch an untested edge case; it is a bash script, so the coverage gate doesn't measure it, and it lints the whole staged copy, so a problem already on `main` blocks commits until fixed or the hook is turned off. The reviewer agent uses the same AI model as the author and has not been tested on a known-bad change. CI runs everything.
- **The test skeptic raises doubts; it proves nothing.** `agents/test-skeptic.md` looks for reasons a test would mislead (mismatched lists, two changes at once). It runs only when the operator says yes, knows only what the files and the operator tell it, so a wrong answer about the lists goes unnoticed. It is told, not forced, never to open a contact list and to leave the statistics alone; it has no tool that runs code or edits a file. It is set to a different model from the session's (Sonnet, or Opus when the session is on Sonnet), but both are Claude models and can share blind spots, and a Claude Code setting that forces or limits models can override that; it names its model so you can see. No test can show it finds every problem: see [the trial](docs/reviews/2026-12-23-test-skeptic-trial.md) for what it was tried on.
- **Hand-entered numbers stay low-confidence** until a second person verifies them, which a solo operator can't do.

Further reading: [docs/GETTING_STARTED.md](docs/GETTING_STARTED.md), [docs/OPERATOR_GUIDE.md](docs/OPERATOR_GUIDE.md), for customers who run it themselves [docs/CUSTOMER_GUIDE.md](docs/CUSTOMER_GUIDE.md), for companies you run it for [docs/YOUR_DATA.md](docs/YOUR_DATA.md), how campaign numbers are read [docs/SENDING_ADAPTER.md](docs/SENDING_ADAPTER.md), and what was built [docs/BUILD_REPORT.md](docs/BUILD_REPORT.md). Changes: [CHANGELOG.md](CHANGELOG.md).

## What is in this repo

- the Claude Code plugin **`gtm`** (skills invoked as `/gtm:<name>`, the `test-skeptic` agent, hooks, schemas) and its private marketplace (`.claude-plugin/`);
- the `gtm` Python package (`gtm/`, one folder per job, see `gtm/README.md`) and the `cli/gtm` operator CLI;
- templates for the shared brain, the operator's `gtm-review` home and each company's `gtm-client-<id>` workspace.

## Install the plugin (operators)

```
/plugin marketplace add dontaxbernard/gtm-platform
/plugin install gtm@gtm-platform
```

## Install on a customer's computer

Send the customer the package that CI's **build plugin** job makes (`git archive` of a commit; `.gitattributes` leaves out tests and build notes), then run `cli/install-customer.sh` from the unpacked folder: [docs/CUSTOMER_GUIDE.md](docs/CUSTOMER_GUIDE.md). It needs no GitHub access.

## Install the operator CLI

```
python3 -m venv ~/.gtm-venv && ~/.gtm-venv/bin/pip install --require-hashes --no-deps -r requirements-runtime.txt
export PATH="$HOME/.gtm-venv/bin:$PATH"   # in your shell profile: the engine's pinned packages come first
cli/install.sh                 # symlinks cli/gtm into ~/.local/bin
gtm setup                      # once: your personal home and shared brain under ~/gtm
gtm onboard <company-id>       # new company: key into your keychain, workspace, registry entry
gtm start <company-id>         # work in that company's workspace (the sending tool fetches the key itself)
gtm key <company-id>           # replace (or --remove) the company's sending-tool key
gtm connect <company-id> <url> # connect its sending tool (https address or local server path); --read-tool / --metrics-tool name report tools
gtm sync <company-id>          # update the workspace's copy of your shared brain
gtm status                     # open experiments, shared-brain version gap, lesson warnings
gtm report <company-id>        # one page of every test and its result for a manager (HTML; --csv; --out FILE; --simulated)
gtm sales-playbook <company-id>  # what the company's own tests taught it, for a new sales leader or rep (HTML; --out FILE; --simulated)
gtm audit <company-id>         # check the company's own audit log (audit/ in its repo) and what each asked call did
gtm audit <company-id> --accept "why"   # record why the problems it found are expected (audit/accepted.json)
gtm offboard <company-id>      # leaving: withdraw its lessons, delete its key and local data, print a receipt
gtm leads check <list.csv>     # before an upload: valid/risky/invalid counts and rows to fix, nothing saved
gtm validate                   # validate + index freshness + leak scan
gtm review                     # weekly: turn shared evidence into lessons on a branch; --accept, then gtm release
gtm loop / gtm schedule        # the two automated jobs (learning loop, Friday digest); gtm undo takes a run back
```

## Develop

Python 3.11+.

```
python -m venv .venv && . .venv/bin/activate
pip install --require-hashes --no-deps -r requirements.txt
ruff check . && mypy gtm && pytest --cov=gtm --cov=hooks --cov-fail-under=100
HYPOTHESIS_PROFILE=deep pytest tests/test_prop_*.py   # slower, much wider bug hunt
claude plugin validate .
```

To change dependencies, edit `requirements.in` (and `pyproject.toml` for an engine dependency) and regenerate both files. `requirements-runtime.txt` holds only what the engine needs, at the same pins:

```
uv pip compile requirements.in --python-version 3.11 --generate-hashes -o requirements.txt
uv pip compile pyproject.toml --python-version 3.11 --generate-hashes -c requirements.txt -o requirements-runtime.txt
```

## License

Proprietary, all rights reserved: [LICENSE](LICENSE). A customer's rights come from its signed agreement.

## Docs

[Enterprise Rules](docs/ENTERPRISE_RULES.md) · [Architecture](docs/ARCHITECTURE.md) · [What runs on PR, merge and schedule](docs/CI_CD.md) · [Security](docs/SECURITY.md) · [Operator guide](docs/OPERATOR_GUIDE.md) · [Admin guide](docs/ADMIN_GUIDE.md) · [RACI](docs/RACI.md) · [Implementation notes](docs/IMPLEMENTATION_NOTES.md) · [Runbooks](docs/runbooks/)
