# AI review (llm-council): ready for customers, 2026-12-22

Skill: llm-council (approved by the owner). Five advisors answered on their own, five reviewers judged the
anonymized answers, then a chairman gave the verdict against the code after the fixes. Every advisor, reviewer
and chairman finished. Answers and reviews are condensed; every finding they raised is kept.

## The question

Is this change ready to propose as one pull request, with zero follow-up pull requests, given that the product will
be sold to and installed at paying small businesses starting tomorrow? If not, exactly what must change first?

## Advisors

Mapping for review: A = Expansionist, B = Contrarian, C = Executor, D = Outsider, E = First Principles.

### A, Expansionist

Ready; nothing bigger blocks it. Ran handover.write on a scratch workspace: zip held an uncommitted edit and history.bundle cloned.
Missing upside: this is a backup product wired only to goodbye; nothing in handover.py:98 depends on offboarding, while guide install step 7 says "this computer has the only copy".
For this change: (1) installer: add `claude plugin update gtm@gtm-platform` after install (on real Claude Code 2.1.356 `install` says already installed; new files still load in place, so polish). (2) Guide, leaving step 4: add `claude plugin marketplace remove gtm-platform`. (3) Guide: say there is no backup/restore command yet.
Later: `gtm backup` weekly + tested restore (a reason to pay for maintenance); support bundle; adapter library; sales demo with --simulated. Don't put backup in this PR: backup without a proven restore is a guaranteed follow-up.

### B, Contrarian

Not ready; four blockers.
1. Offboarding tells the customer to delete their only copy (reproduced). Operator IS the company here. Receipt: "send it with the breakdown, check they can open it, then delete it"; BREAKDOWN_NOTE and the cli/gtm plan say delete once sent; guide says "Keep the copy" and then deletes ~/gtm. Fix receipt, note, plan, skill; test wording.
2. Installer picks python3.13, then cli/install.sh checks bare python3 and dies if it is 3.9 (reproduced with stubs). Engine already swapped in, no link or plugin; rerun hits the same; guide promises it "changes nothing". Fix: $dest/.venv/bin first on PATH before calling install.sh; test old python3 beside 3.13.
3. Rerunning an update destroys the rollback version (reproduced): after a link/plugin failure "run this again" replaces .previous with the new version. Fix: keep .previous when installed version equals the package's; assert it.
4. Half-finished delete locks offboarding (reproduced with injected permission error): shutil.rmtree(workspace) can stop after client.json is gone; every later run dies at offboard.py:550 "No such file client.json"; key already gone, company still active; hand delete needed. Each retry also writes another breakdown and a partial zip under a new number, so the newest zip is incomplete and nothing says which is good. Fix: rename the workspace aside atomically before deleting; let a rerun finish that folder.
5. Guide omits git identity; `gtm setup` stops with "git doesn't know who you are". Add to guide and installer checks.
Not a bug: after an update real Claude Code reads the plugin from the new folder. Not tested: real Mac, Gatekeeper, bash 3.2. Do one clean-Mac install before selling.

### C, Executor

Not ready; fix 1-4, all small edits. Ran the whole guide on Linux with stub claude and real pip, plus real claude 2.1.356 for install, update, go back, uninstall.
1. Offboard output tells the customer to delete their only copy (as in the receipt text); "Ask me if you want any of them" also wrong for a self-run customer. Say "if this is your own business, keep both files".
2. Install can't finish when python3 is older than 3.11 but 3.12 sits beside it; likely Ubuntu 22.04 or a Mac with /usr/bin first.
3. "Run this again" destroys the rollback copy (reproduced 0.2.0 -> 0.3.0).
4. Linux without secret-tool stops at `gtm setup` after a successful install; message suggests --secret-ref, which setup doesn't accept. `gtm schedule` (and --remove, step 3 of leaving) fails without cron: "No such file or directory: 'crontab'". Fix: check secret-tool in the installer; list both in the guide.
5. Git identity isn't a listed prerequisite.
6. Leaving isn't clean: marketplace entry stays, pointing at a deleted folder; gtm-ref-salt stays in the keychain, unmentioned.
7. Packaged OPERATOR_GUIDE.md:15 says update with `git pull`; customers have no repository.
Worked: onboarding, connect, loop, report, validate, zip with history and named omitted CSV; update and go-back showed the right plugin version.

### D, Outsider

No, not tomorrow; with an installer beside us, almost. Read the wording only.
1. Critical: leaving can lose files. "Full copy" / "complete copy", yet CSVs, exports and settings are left out and then deleted; "Ask me if you want any of them": ask whom? Say they are NOT copied, move them first.
2. Critical: the breakdown is in someone else's voice ("What I held", "my computer's keychain", "the companies I work with", "What I keep: your company's name and domains on my private blocklist") while the guide says the seller gets none of it. "I'd call a lawyer." Reword for "this computer".
3. High: setup needs a technician; say first "Your installer does this setup with you on a call. Don't start alone"; exact PATH command; explain "MCP address".
4. High: 1,000 deliverable addresses per test should be the opening line; "not yet measured a real customer campaign" is honest, say it before payment.
5. Medium: LICENSE should open with what a customer with a signed agreement may do.
6. Medium: "your installer" has no contact details; gtm-ref-salt never says why to keep it; "then delete ~/gtm" needs "first check that the zip opens; this erases everything for every business here".
7. Low: "sign in with the customer's own account" -> "your own"; `<company-id>` -> an example.

### E, First Principles

Not ready. The wrong question was fixed: in this sale the operator IS the company, so there is no one to send data to. The zip is right; the words tell the customer to destroy it.
1. Blocker: offboard.py:682, :867, :955-957, cli/gtm plan, runbook :27/:41 say delete; guide :85 says keep. Every surface should say "If this is your own business, keep both files. If you ran this for another company, send both, confirm they open, then delete yours." Test the printed text.
2. Blocker: installer accepts one Python, then fails on another (reproduced with stubs); tests make every Python good.
3. Must fix: breakdown.py:293 "Ask me if you want any of them", but the workspace with those files is then deleted. Before completion say "move these out now", afterwards "these were deleted with the workspace".
4. Should fix: leaving never mentions the gtm-ref-salt keychain item.
Sound: real Claude Code install, update and rollback. Unneeded: nothing to cut; don't build a "customer mode", neutral wording covers both.
Before tomorrow, not code: one full install-to-offboard on a Mac before taking money, or sell Linux only.

## Peer reviews

- Strongest: B (5 of 5), C second. Biggest blind spot: A (5 of 5): it said "ready" after testing only that the zip opens.
- Reviewers 1 and 4, missed by all five: `hooks/hooks.json` ran the computer's plain `python3`. On one older than 3.11
  the guard crashes, and because it fails closed it would block every tool call in every folder, for any session not
  opened with `gtm start`. The installer fix would have made such computers installable. (Crash reproduced by removing
  `datetime.UTC`; not run on a real 3.9 or in a live session.) Also: no test had one old and one new Python, and the
  update test never checked which version `.previous` held.
- Reviewer 2: a retry after a partial failure wrote a false final breakdown ("None: nothing from your company was in
  it"), because the first run had already withdrawn the evidence. Reproduced.
- Reviewer 3: the breakdown always printed "There is no contact-level data in any of this" even when it named a lead
  list below; SECURITY.md said everything is pushed to GitHub; the guide left out `~/.config/gtm` and `~/.claude`.
- Reviewer 5: `Leads.CSV`, `leads.xlsx`, `api.key` and `server.pem` went into the zip unannounced (reproduced); packaged
  documents named files the package leaves out.

## What was fixed before the chairman

1. Wording everywhere (receipt, printed text, plan, runbook, skill, guides): a business that ran the engine itself keeps
   the files; only someone who ran it for another company deletes theirs. Tested.
2. The breakdown says "this computer", never "I"; the contact-data promise is gone. Tested.
3. The installer links the command with the engine's own Python; keeps `.previous` when the same version is installed
   again; checks git's name and email, and `secret-tool` on Linux, before it changes anything. Tested.
4. Hooks run through `hooks/run.sh`, which uses the engine's own Python when it has one. Tested with an old `python3`.
5. The workspace is renamed aside before it is deleted, and the registry records that offboarding started, so a retry
   finishes the job and never reports removed lessons as never there. Tested at both stop points.
6. Spreadsheets and key files are left out of the zip and named, in upper or lower case. Tested.
7. `gtm schedule` without cron: a plain message, no traceback. Tested.
8. Guide, security page, key-leak runbook, operator guide and LICENSE corrected as the findings asked.

Not done, on purpose: `gtm backup` and restore (needs a proven restore; the guide says there is none), a support bundle,
and contact details for the installer in the guide (they belong in the customer's agreement).

## Chairman's verdict (on the fixed code)

- **Checked:** installed the package in a scratch home with real pip and Claude Code 2.1.332 and 2.1.356 (stub
  keychain). The zip held an uncommitted note and the history; `leads.csv` was named as left out; a rerun left the first
  zip alone and finished a half-deleted workspace; update, go back and uninstall worked; the guard ran with a broken
  `python3`. No remaining data-loss or lockout defect found.
- **Agreement:** four of five advisors and all five reviewers said the first version was not ready, and were right.
- **Clashes, settled:** a backup command later, not now; no separate customer mode; a Mac test does not block the pull
  request, but it does block taking money from a Mac customer.
- **Verdict: fix one wording defect, then ship.** `gtm onboard` and SECURITY.md still promised a "full copy" of the
  workspace, although lead lists, spreadsheets, keys, exports and settings are left out and then deleted.
- **Optional:** the offboarding plan listed its steps out of order; the guide should say to run the installer again if a
  Python update breaks the engine's Python; a stop between two moves in the installer can leave a hidden folder.
- **Not verified:** a real Mac, a signed-in Claude session, a real campaign report.

## After the verdict

Fixed: the "full copy" wording in both places, with a test on what `gtm onboard` prints; the order of the plan; the guide
line on a Python update. Left as is: the hidden folder, which only uses disk space and is not read by anything. The full
suite then found that the installer read the version from a different file than `gtm version` prints; both now read
`.claude-plugin/plugin.json`.
