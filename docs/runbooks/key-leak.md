# Runbook: API key leak

Use this runbook when a company's sending-tool key, the `gtm-ref-salt`, or any other credential may have been exposed. For example, it was committed, pasted into a chat or log, shown on screen, or left on a lost computer. The key belongs to the company, so the company has to revoke it.

**If you only do three things:**
1. `gtm schedule --remove`, and quit Claude Code.
2. Tell the company, so they can revoke the key.
3. `gtm key <company-id>`, to store the new one.

Words used below:
- **workspace**: the company's folder, `~/gtm/gtm-review/clients/gtm-client-<company-id>`;
- **brain**: your shared brain, `~/gtm/gtm-review/shared`;
- **the guard**: the plugin check that runs before every Claude tool call. Its rules are listed in [SECURITY.md](../SECURITY.md#guard-rules).

## Detect

You may have a leak if any of these happened:
- `gtm validate` or the pre-commit hook reports a secret. The scan always matches key-shaped strings. Inside a `gtm start` session, it also matches the key's own value (by its fingerprint). If the key shows up in a command's output, the key is removed from that output, Claude stops, and it says to close the session and rotate the key.
- The guard refused a call under **G14**: the key appeared in what Claude tried to run, or a command tried to read the environment. A refusal means it was stopped, but still check what tried and why (see "Review").
- GitHub's secret scanning, or the sending tool, emails you about an exposed key.
- The sending tool shows activity you didn't approve, such as campaigns started, contacts added or unfamiliar API calls.
- A laptop holding your keychain was lost or stolen.

## Contain

1. **Pause the automated jobs**: `gtm schedule --remove`. They don't use the key, but this keeps the computer quiet while you work. You'll turn them back on at the end.
2. **Stop using the key.** Quit every Claude Code window for that company: type `/exit` in each, or close the terminal window it runs in.
3. **If it reached a git repository, don't push.** If you already pushed, carry on anyway. Removing it from history comes after revocation, because a key that was pushed must be treated as public.
4. **Tell the company now.** Use whoever gave you the key, or the security or data contact you agreed at onboarding. Give them:
   - the key's name in the tool;
   - when and where it was exposed;
   - that you're rotating it.

   If you can't reach anyone and the tool lets you revoke keys yourself, revoke it (Rotate, step 1) and tell them first thing.
5. **Check the tool's activity log** for changes you didn't make. Your guard audit file, `~/.claude/plugins/data/gtm-gtm-platform/audit/<YYYY-MM>.jsonl`, lists when Claude called which sending-tool tool. It doesn't record the campaign or your answer to the prompt, but it lets you match times.

## Rotate

1. **Revoke the old key** in the sending tool. The company does this, or you do it with their permission.
2. **Create a new key** with the least access the work needs. If you only measure campaigns, read-only access is enough. Add write access only if you create or change campaigns from Claude Code.
3. **Store it**: `gtm key <company-id>`. It asks for the key without showing it and replaces the keychain item. If the key lives in 1Password or Vault, update the item there instead.
4. **Test it**: run `gtm start <company-id>`, then type `/mcp` in the session. The `sending` server should show as connected.
   - If `sending` shows as failed (not a 401), the connection couldn't fetch the key. In your own terminal (not in Claude), from the company's workspace, run `CLAUDE_CODE_MCP_SERVER_NAME=sending GTM_CLIENT=<company-id> gtm mcp-headers Authorization Bearer >/dev/null` to see why (the key goes to `/dev/null`; only the error shows). Common causes: Claude Code older than 2.1.332, a 1Password service-account token or `VAULT_TOKEN` in your environment (Claude Code doesn't pass those to the connection; sign `op` in through the 1Password app, keep Vault's token in its token file), or a workspace you haven't accepted the trust prompt for.
   - A 401 or 403 error ("not allowed") means the key or the way it's sent is wrong. Reconnect with the full form: `gtm connect <company-id> <mcp-url> --header <header-name> --scheme <word or none>` (the defaults are `Authorization` and `Bearer`).
5. **Remove it from history** if it was committed. The old key is already revoked, so this is tidying up, not containment.
   - **Committed but not pushed**, and it's the last commit: `git -C <workspace> reset --soft HEAD~1`. This keeps your changes and undoes only the commit. Remove the key from the file, then commit again.
   - **Pushed to a company repository**: ask the company before rewriting its history, because their rules apply. Then follow GitHub's guide "Removing sensitive data from a repository", and ask the company to have GitHub support purge cached views.
6. **The salt (`gtm-ref-salt`)** is not an access key. It only makes `client_ref` hard to reverse. If it leaked, someone holding both the salt and your registry could link lessons in your brain to companies. Generate a new salt only if your brain will be shared beyond you. Existing refs are recorded in the registry (decision D20), so offboarding keeps working either way.
7. **Turn the automated jobs back on**: `gtm schedule`.

**You're done when:**
- the old key no longer works in the tool;
- `/mcp` shows `sending` connected with the new key;
- `gtm validate <workspace>` reports no secret;
- `gtm schedule --show` shows the job scheduled.

## Review

Within a day, write down what happened in your home's notes. Don't put the key or company details in the brain. Cover:
- how the key got out;
- whether the guard or the scanner caught it, and if not, why not;
- whether the company was told, and when.

If a guard rule should have stopped it and didn't, that's a bug in the engine. If someone installed the engine for you, report it to them, without the key. If you maintain it, fix it with a test in the repository's `tests/test_hooks.py`. Either way, don't use the engine at that company again until it's fixed.
