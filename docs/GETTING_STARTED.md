# Getting started

For the operator: the person who runs the GTM engine for one or more companies from their own computer. To install it on a customer's computer instead, use [CUSTOMER_GUIDE.md](CUSTOMER_GUIDE.md).

You take the engine from company to company: each company's data stays with that company, and only anonymized lessons from companies that agree to it ever reach your shared brain.

```
~/gtm/gtm-review/                       your private home (registry of companies, offboarding receipts)
~/gtm/gtm-review/shared/                your shared brain: anonymized lessons, frameworks, taxonomy
~/gtm/gtm-review/clients/gtm-client-<id>/   one company's workspace, pushed to that company's GitHub
```

## Once, on your computer

1. **Install the tools**: Python 3.11 or later, git, and Claude Code (2.1.332 or later). Optional: the GitHub CLI (`gh`) to create company repos for you, and the 1Password CLI (`op`) if you keep keys there.
2. **Get the platform**: clone your `gtm-platform` repo, for example into `~/gtm/gtm-platform`.
3. **Install the CLI**: run `cli/install.sh`. It links `gtm` into `~/.local/bin`; make sure that folder is on your `PATH`.
4. **Install the plugin** in Claude Code:
   ```
   /plugin marketplace add ~/gtm/gtm-platform
   /plugin install gtm@gtm-platform
   ```
5. **Create your home**: `gtm setup`. It creates your personal home and shared brain under `~/gtm`, and stores a random anonymization salt in your keychain. Save a copy of that salt (`gtm-ref-salt`) in your password manager.
6. **Back up your side (recommended)**: create two private repos on your personal GitHub and push `~/gtm/gtm-review` and `~/gtm/gtm-review/shared` to them. The company workspaces are never part of either.

## At each new company

1. **Tell the company** how the tool handles their data. Hand them [YOUR_DATA.md](YOUR_DATA.md), and ask whether anonymized lessons may feed your shared brain. If you aren't sure, leave sharing off.
2. **Look up three things in the company's sending tool** (the product that sends its outbound email), usually on its developer or API docs page:
   - an **API key**. Read access to campaigns and metrics is enough for measuring. Add write access only if you'll create or launch campaigns from Claude Code; every change still needs your approval.
   - its **MCP address**: the `https://` web address Claude Code uses to talk to the tool (MCP is the standard way AI assistants connect to other software). The docs may call it the "MCP server" or "MCP endpoint".
   - **how it expects the key**: most tools want the header `Authorization: Bearer <key>`, which is the default. Some want a different header name (for example `X-Api-Key`) or the key on its own, with no word such as `Bearer` before it.

   If the tool has no MCP address, Claude Code can't reach it. You can still run experiments: you record each campaign's numbers by hand and Claude stores them the same way.
3. **Run one command**:
   ```
   gtm onboard acme --github acme-inc
   ```
   It asks for the company's name, web domains, whether lesson sharing is allowed (default no), the key (typed hidden) and the MCP address. Then it saves the key in your keychain (save keys only through `gtm onboard` or `gtm key`: gtm doesn't use a key you add in Keychain Access yourself, because offboarding could not delete it), creates the workspace, connects the sending tool with the default header, registers the company, creates the private repo `acme-inc/gtm-client-acme` and pushes it (after you confirm), and offers the 10-minute setup interview. Leave out `--github` to keep the workspace local for now.

   If the tool expects the key differently, reconnect it with the header name and the word before the key (`--scheme`), or `none` for the key on its own, for example `gtm connect acme https://mcp.example.com/mcp --header X-Api-Key --scheme none`.

   If the sending tool runs on your own computer (a local MCP server), give its full path instead of an address, for example `gtm connect acme "/Users/you/tools/sending-bridge"`. gtm starts it with the key as `GTM_SENDING_KEY` in its own environment, never as an argument and never in the assistant's session. Keep it outside the company's workspace (connect refuses a program there, because Claude could edit it). The path is saved in the workspace's repo and works only on this computer. Changing the sending tool clears the read tools you declared, so declare them again.
4. **Work**: `gtm start acme` opens Claude Code in the workspace. The key is not loaded into the session: the sending tool's connection fetches it from your keychain when Claude Code connects it. The first time, Claude Code asks whether to trust the workspace's `sending` server.
5. **Stop approving reads (optional).** At first, every call to the sending tool asks you, and each prompt names the tool. Once you know which tools only read (they list or report, and never change anything), declare them with `gtm connect <company-id> --read-tool list_campaigns` (repeat the flag for each tool). This adds them to `connectors.sending.read_tools` in the workspace's `client.json`. Those then run without asking. Only list a tool you're sure can't change anything: anything listed runs without your approval.
6. **Name the campaign-report tool.** Declare the tool that returns a campaign's per-variant numbers with `gtm connect <company-id> --metrics-tool fetch_campaign_report`. That adds it to both `read_tools` and `metrics_tools`. Only these responses are saved for import, so list report tools, never tools that return contacts or replies. If your tool names its numbers differently, see [SENDING_ADAPTER.md](SENDING_ADAPTER.md).

Useful later:
- `gtm key acme` replaces the key (rotation); `gtm key acme --remove` deletes it.
- `gtm connect acme <mcp-url>` connects or reconnects the sending tool.
- `gtm sync acme` updates the workspace's copy of your shared brain to the newest release.
- `gtm status acme` shows open experiments and lesson warnings.

## Every week

- **Turn on the automated jobs once**: `gtm schedule`. Every Friday, an hour before the review time in your shared brain's config (so 12:00 with the default 13:00, on your computer's clock), `gtm loop` runs two things, and nothing else is automated:
  - the **learning loop**: it updates how well each lesson works when applied, retires lessons that are hurting results or that strong new evidence contradicts, moves review dates for lessons that still hold, checks the result the same way `gtm release` does, and releases it as a patch of your shared brain. It never adds or publishes a lesson: new lessons wait for your review and your `gtm release`. While a review is open or waiting for `--accept`, or a reviewed change hasn't been released yet, it leaves the shared brain alone and says so in its log.
  - the **Friday digest**: a page in each company's own workspace (`digests/<date>.md`) saying which experiments are running and which are ready to conclude, what concluded, which lessons in use were retired, and whether the workspace needs `gtm sync`. It never shows the results of a running experiment.

  Each run is one commit per repository, and nothing is pushed anywhere: the results stay on your computer until you push. The log (`~/gtm/logs/loop.log`) lists what each company's digest asks of you, using company codes instead of names, and ends with the exact `gtm undo <run>` command that takes the run back. `gtm loop` runs it now; `gtm schedule --show` and `--remove` check or stop it. If your computer is asleep at that time, a Mac runs the job when it wakes; Linux skips it until the next week (run `gtm loop` by hand).
- **Review new lessons**: `gtm review`. It copies only the companies that allow lesson sharing (read-only, committed files only) into a review folder, opens Claude Code there to write up what the numbers support, and brings the result back as a branch of your shared brain. Read it (the command prints how), then `gtm review --accept` and `gtm release`, which picks the right version number itself (a minor release when new lessons are published, otherwise a patch). If you stop halfway, `gtm review --resume` picks it up; typing plain `gtm review` again never throws the unfinished work away (`gtm review --fresh` does, after asking).
- **Optional, on GitHub**: if you back up your shared brain to a **private** GitHub repository, [templates/github/shared-brain-digest.yml](../templates/github/shared-brain-digest.yml) opens a weekly summary issue there, written by Claude from the brain's anonymized files. It reads what you last pushed, so push after each release. The file lists the steps to turn it on, including adding an `ANTHROPIC_API_KEY` secret.

## When you leave a company

```
gtm offboard acme
```

Quit every Claude Code session first: offboarding refuses to start while one is running inside the company's workspace. It shows what it will do and warns you about anything not yet pushed to the company's GitHub. After you type the company id, it:

0. first writes a breakdown of the company's data and a copy of its workspace as a zip file (to `~/Downloads` unless you pass `--breakdown FILE`; the zip goes next to it). gtm keeps no other copy. If this is your own business, keep both files: they may be your only record. If you ran the engine for another company, send both, check it can open them, then delete yours;
1. withdraws every lesson and piece of evidence that came from the company from your shared brain, always, and deletes any weekly review you haven't accepted yet (redo it with `gtm review --fresh`);
2. deletes the company's sending-tool key from your keychain, including a copy you saved by hand (if it can't, the receipt says NOT COMPLETE and tells you how);
3. deletes your local copy of the company's workspace, the plugin's session state and audit-log lines for it, and Claude Code's history of that workspace (transcripts, file backups, typed prompts and its settings entry);
4. marks the company inactive in your registry (its names stay on the blocklist);
5. prints a removal receipt and saves it in `~/gtm/gtm-review/offboarding/`. Read its "Still on this computer" section, if it has one, and do what it says.

Offboarding is final. If you work with the company again, onboard it again: it starts clean and nothing from before comes back. The company keeps that copy, and its own repository if it has one. Ask the company to revoke the sending-tool key on its side, then push your shared brain and home to your personal GitHub.

Details: [runbooks/client-offboarding.md](runbooks/client-offboarding.md).
