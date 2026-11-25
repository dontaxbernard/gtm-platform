# Getting started

The GTM Brain is your personal toolkit. You take it from company to company: each company's data stays with that company, and only anonymized lessons from companies that agree to it ever reach your shared brain.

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

1. **Tell your employer** how the tool handles their data. Hand them [YOUR_DATA.md](YOUR_DATA.md), and ask whether anonymized lessons may feed your shared brain. If you aren't sure, leave sharing off.
2. **Get an Sending API key** for the company's workspace (API v2, least scope).
3. **Run one command**:
   ```
   gtm onboard acme --github acme-inc
   ```
   It asks for the company's name, web domains, whether lesson sharing is allowed (default no) and the Sending key, typed hidden. Then it saves the key in your keychain, creates the workspace, registers the company, creates the private repo `acme-inc/gtm-client-acme` and pushes it (after you confirm), and offers the 10-minute setup interview. Leave out `--github` to keep the workspace local for now.
4. **Work**: `gtm start acme` opens Claude Code in the workspace with the key loaded for that session only.

Useful later:
- `gtm key acme` replaces the key (rotation); `gtm key acme --remove` deletes it.
- `gtm sync acme` updates the workspace's copy of your shared brain to the newest release.
- `gtm status acme` shows open experiments and lesson warnings.

## When you leave a company

```
gtm offboard acme
```

It shows what it will do and warns you about anything not yet pushed to the company's GitHub. After you type the company id, it:

1. withdraws every lesson and piece of evidence that came from the company from your shared brain (unless the company opted in to sharing and you pass `--keep-lessons`);
2. deletes the company's Sending key from your keychain;
3. deletes your local copy of the company's workspace and the plugin's session state for it;
4. marks the company inactive in your registry (its names stay on the blocklist);
5. prints a removal receipt and saves it in `~/gtm/gtm-review/offboarding/`.

The company keeps its own repository. Ask the company to revoke the Sending key on its side, then push your shared brain and home to your personal GitHub.

Details: [runbooks/client-offboarding.md](runbooks/client-offboarding.md).
