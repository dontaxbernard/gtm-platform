# Customer guide

For a business that has the GTM engine installed on its own computer, and for the person who installs it. **Your installer does the setup with you on a call: don't start it alone.** You need about 1,000 deliverable email addresses for each test; with fewer, this isn't for you yet. This guide covers what the engine does, setup, the weekly routine, updates and leaving.

An "arm" below means one version of the email in an A/B test. "Your installer" is the person or company you bought this from.

## What it does, and what it doesn't

The engine helps you test cold emails properly. You write down what you are testing before you start, it locks that plan, reads the counts from your sending tool, and says whether one version really did better.

| It does | It doesn't |
|---|---|
| Check a lead list for bad, duplicate and do-not-contact addresses | Find leads, or prove that a mailbox exists |
| Plan and lock an A/B test, and refuse one too small to answer the question | Send email: your sending tool does that |
| Read counts from your sending tool's report, or take numbers you type in | Connect to every sending tool (see "Your sending tool") |
| Call a win, a loss or "not enough data" with fixed statistics | Promise more replies, meetings or sales |
| Write a page of all your tests (`gtm report`), a playbook for new sales hires (`gtm sales-playbook`) and a weekly status page | Track revenue or connect to a CRM |
| Ask you before anything changes a campaign | Run on Windows, update itself, or have a web page to log in to |

**Where it stands today:** the engine has been tested with made-up data and a simulator. It has not yet measured a real customer campaign, so check the first imported numbers against your sending tool's own screen before you rely on them.

**What a test needs:** at least 7 days, and 5 positive replies and 500 delivered emails per arm for a normal (medium-confidence) result. That finds only big differences: at a 2% positive-reply rate, 500 per arm reliably catches only a bit more than a doubling. Smaller differences need far more. Many tests end as "no clear difference", and that is a real answer. If your sending tool doesn't report spam complaints, a win stays at low confidence.

## Before the install

- **A Mac or Linux computer** that one named person will use for this. Windows is not supported.
- **Python 3.11 or later** and **git**, with your name and email set in git (the installer prints the two commands).
- **On Linux only:** `secret-tool` (Debian or Ubuntu: the `libsecret-tools` package), and `cron` if you want the weekly job.
- **Claude Code** 2.1.332 or later, signed in with your own paid Claude account.
- **Your sending tool's API key**, with read-only access if the tool offers it. Type it only when `gtm` asks. Never put it in an email or a chat.
- **Your do-not-contact list** as a CSV file.
- **One person to run it.** They will type a few commands in a terminal and read Claude's prompts before saying yes.

## Your sending tool

The engine connects to a sending tool that has an MCP address (the standard way AI assistants connect to other software) starting with `https://` and accepts an API key. A small program on your computer that speaks MCP works too. A tool that only lets you sign in through a browser can't be connected.

Without a connection you can still run tests: type in each campaign's counts. Those results stay at low confidence until a second person at your business checks the numbers.

## Install

1. Unpack the package file you were sent.
2. In a terminal, run `cli/install-customer.sh` from the unpacked folder. It checks that the programs above are there, and if one is missing it says which and changes nothing. Then it installs into `~/gtm/gtm-platform` and turns on the Claude Code plugin. If one of those last steps fails, it says so: fix it and run the same command again.
3. If it prints a line starting with `export PATH`, add that line to your shell settings (on a Mac, the file `~/.zshrc`) and open a new terminal.
4. Run `gtm setup`. It creates your folders and a random code in your keychain, called `gtm-ref-salt`. Keep a copy of that code in your password manager: it stands in for your business's name in the lessons folder, and a new computer should use the same one.
5. Run `gtm onboard <company-id>`, with a short name for your business such as `bluebird`. It asks for your name, web domains, the API key and the MCP address. If it asks for a GitHub username and you have none, type a short name such as `jane-smith`: it only labels who did what.
6. Say no to sharing lessons, unless you run several businesses and want to share between them. Either way they stay on your computer.
7. Turn on a backup of your computer, such as Time Machine. Until you put the workspace in a repository of your own, this computer has the only copy: the engine has no backup or restore command.
8. Name the report tool with `gtm connect <company-id> --metrics-tool <tool>`, and match its fields as [SENDING_ADAPTER.md](SENDING_ADAPTER.md) describes. Your installer does this with you.

## Every week

1. Check each new list before you upload it: `gtm leads check list.csv --suppress do-not-contact.csv`.
2. Open the workspace with `gtm start <company-id>` and tell Claude what you want to test, in plain words. Lock the plan when the campaign goes live.
3. Ask Claude to pull the numbers. Don't judge a test before its end date: the engine won't call it early.
4. Run `gtm loop` for the weekly status page, or `gtm schedule` once to have it run by itself each Friday.
5. Run `gtm report <company-id> --out ~/Desktop/tests.html` for a page you can share with your team.
6. When a sales leader or rep joins, run `gtm sales-playbook <company-id> --out ~/Desktop/playbook.html`: a short guide to what your own tests showed, what didn't work and how sure each result is. Early on it will be short, and anything not proven is marked as a hint, not advice. It's a snapshot, so run it again after new tests finish.

You stay responsible for the email law where your recipients are, including your postal address, a working unsubscribe and honoring opt-outs.

More detail: [OPERATOR_GUIDE.md](OPERATOR_GUIDE.md). How many emails a day is safe: [CALIBRATION.md](CALIBRATION.md).

## Your data

- Everything the engine stores is on your computer: plans, counts and results in `~/gtm`, your key in your keychain, campaign reports waiting to be read in `~/.config/gtm`, and session records in `~/.claude`. The person who sold you the engine gets none of it, and the engine reports nothing back to them. They see only what you show or send them, for example on a support call.
- The engine stores counts, not people. Keep names, email addresses and reply text out of the workspace. Automated checks block email addresses and phone numbers, but can't recognize names.
- What you work on in Claude Code, including what your sending tool returns, is sent to Anthropic under your own Claude account and its terms. Check that account's privacy settings first.
- What protects the key, and where that protection stops: [SECURITY.md](SECURITY.md).

## Updates

The engine never updates itself. When you are sent a new package:

1. Quit every Claude Code session.
2. Unpack it and run its `cli/install-customer.sh`. Your tests, key and settings are not touched. The version you had before is kept as `~/gtm/gtm-platform.previous`.
3. Check with `gtm version`, then `gtm validate ~/gtm/gtm-review/clients/gtm-client-<company-id>`.

To go back: delete `~/gtm/gtm-platform` and rename `~/gtm/gtm-platform.previous` to `gtm-platform`.

## Getting help

If Claude Code refuses every action after a Python update, run `cli/install-customer.sh` from the package again.

Send your installer the output of `gtm version` and the exact error message. Never send your API key or a lead list. If a key may have leaked, revoke it in your sending tool first, then follow [runbooks/key-leak.md](runbooks/key-leak.md).

## If you stop using it

1. Quit every Claude Code session and run `gtm offboard <company-id>`. It writes a copy of your workspace and a list of what was held into your Downloads folder, then deletes your key and its own copy. **Lead lists, spreadsheets, key files, exports and settings files are not in the copy and are deleted: move out any you want first** (the plan it shows names them). Keep both files: the plans and results are plain text you can read without the engine.
2. Revoke the API key in your sending tool.
3. If you turned on the weekly job, run `gtm schedule --remove`.
4. Remove the plugin with `claude plugin uninstall gtm@gtm-platform`, then `claude plugin marketplace remove gtm-platform`, and run `~/gtm/gtm-platform/cli/install.sh --uninstall`.
5. Open the zip file and check your tests are in it. Then delete `~/gtm` and `~/.config/gtm`: this erases everything for every business set up here.
6. Delete the `gtm-ref-salt` item from your keychain.
