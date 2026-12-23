# Runbook: connector outage

Use this runbook when the company's sending tool can't be reached from Claude Code: the MCP server is down, the key stopped working, or the tool changed its responses. Experiments keep running in the sending tool itself, so the only thing at risk is getting numbers into the workspace. Nothing is ever sent on your behalf while you work around it.

## Detect

You may have an outage if:
- `/mcp` in the session shows the `sending` server as failed or disconnected, or session start warns that the sending tool isn't connected.
- Calls fail with 401 or 403 (key or header), 404 (address changed), timeouts or 5xx errors (tool down).
- `sending_import.py` refuses a pull: "this pull is partial", a label the adapter neither counts nor ignores, or a counter path that no longer exists. That isn't an outage. The tool changed shape, and the fix is an adapter update ([SENDING_ADAPTER.md](../SENDING_ADAPTER.md)).

Work out which one it is:
- **401/403** ("not allowed"): store the key again with `gtm key <company-id>`, and check how it's sent with `gtm connect <company-id> <mcp-url> --header <name> --scheme <word or none>`.
- **404**: the MCP address moved. Find the new one in the tool's docs, then run `gtm connect <company-id> <new-url>`. That resets the header to `Authorization: Bearer`, so if the tool uses a different one, repeat it: `gtm connect <company-id> <new-url> --header <name> --scheme <word or none>`.
- **Down**: check the tool's status page. Wait if it's short.

## Fallback (manual snapshot, capped confidence)

If an experiment needs numbers before the tool is back, for example to conclude on schedule, record them by hand:
1. Export or read the per-variant numbers from the tool's own web app: contacted, delivered, replies, positive replies, meetings, bounces, spam complaints, unsubscribes. Use aggregate counts only, never contact lists.
2. Ask Claude to record a manual snapshot. It writes the counts to a small JSON file and runs `scripts/snapshot.py --source manual --file <numbers.json>`, then attaches it to the decision as usual.
3. Manual numbers are capped at **low** confidence. They can't become a winner or count toward a lesson until they're verified. Ask someone at the company who can see the tool to check them, then record it: `new_entry.py verify <decision-id> --by @their-github-handle`. The decision id is the file name in `decisions/`. The engine records the name you give; it can't confirm the check happened.

Don't conclude early just because numbers are late. If the planned days pass while the tool is down, the experiment simply waits. The digest keeps listing it as ready to conclude once fresh numbers are in.

## Recover

1. When the tool is back, check `/mcp` shows `sending` as connected, and pull once to confirm the import works.
2. Pull fresh numbers for every running experiment and re-attach them. An API snapshot replaces the manual one as the decision's source, and confidence is no longer capped.
3. If the tool changed its responses, update `connectors/sending.json` (or the channel's own file, such as `connectors/sending-linkedin.json`), bump its `version`, and commit it before the next import. Validation flags a mapping changed under a version that's already been used.
4. If the outage lasted past a planned conclusion, add a note to the decision so the delay is on record.
