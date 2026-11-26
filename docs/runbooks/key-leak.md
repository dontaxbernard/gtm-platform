# Runbook: API key leak

Use this runbook when a company's sending-tool key, the `gtm-ref-salt`, or any other credential may have been exposed: committed, pasted into a chat or log, shown on screen, or on a lost computer. Act within the hour. The key belongs to the company, so the company has to revoke it.

## Detect

You may have a leak if any of these happened:
- `gtm validate` or the pre-commit hook reports a secret. The scan matches key-shaped strings and the loaded key's own value.
- The guard denied a call under **G14**. That means the key value appeared in a tool input or a command tried to read the environment. A denial means it was stopped, but check what tried and why (see "Review").
- GitHub's secret scanning or the sending tool emails you about an exposed key.
- The sending tool shows activity you didn't approve: campaigns started, contacts added, unfamiliar API calls.
- A laptop holding your keychain was lost or stolen.

## Contain

1. **Stop using it.** Quit every Claude Code session for that company.
2. **If it reached a git repository**, don't push. If you already pushed, keep going: removing it from history comes after revocation, because a pushed key must be treated as public.
3. **Tell the company now.** Give them the key's name in the tool, when and where it was exposed, and that you're rotating it. They may need to check the tool's activity log.
4. **Check the tool's activity** for anything you didn't approve. Every write you approved is in the guard's audit stream (`${CLAUDE_PLUGIN_DATA}/audit/`) with its time and tool, so you can compare.

## Rotate

1. **Revoke the old key** in the sending tool (the company does this, or you do with their permission).
2. **Create a new key** with the least access the work needs: read-only for campaigns and metrics unless you change campaigns from Claude Code.
3. **Store it**: `gtm key <company-id>`. It asks for the key without showing it and replaces the keychain item. For a 1Password or Vault reference, update the item there instead.
4. **Test it**: `gtm start <company-id>`, then `/mcp` in the session. The `sending` server should show as connected. A 401 means the key or the header is wrong (`gtm connect` fixes the header).
5. **Remove it from history** if it was committed. Revoking it first means the old value is useless, so this is clean-up, not containment.
   - Unpushed: `git reset` the commit and commit again without the secret.
   - Pushed to a company repository: ask the company before rewriting history (their rules apply). Follow GitHub's guide "Removing sensitive data from a repository", then ask the company to have GitHub support purge cached views.
6. **The salt (`gtm-ref-salt`)**: it is not an access key. It only makes `client_ref` hard to reverse.
   - If it leaked, someone holding the salt and the registry could link lessons in your brain to companies. Generate a new salt only if your brain will be shared beyond you.
   - Existing refs are recorded in the registry (D20), so offboarding keeps working with either salt.

## Review

Within a day, write down what happened in your home's notes. Don't put the key or company details in the shared brain. Cover:
- how the key got out;
- whether the guard or scanner caught it, and if not, why;
- whether the company was told, and when.

If a guard rule should have stopped it and didn't, that's a platform bug. Fix it with a test in `tests/test_hooks.py` before you use the engine at that company again.
