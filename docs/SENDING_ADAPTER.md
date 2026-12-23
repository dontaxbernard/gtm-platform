# Reading a sending tool's numbers: the adapter

Every company you work with has its own sending tool, and every tool reports its numbers in its own shape. The brain never guesses what those numbers mean. Each company workspace has one small file, `connectors/sending.json`, that says where each number lives. The importer reads the tool's real response through that file and stores a sealed snapshot.

## How a pull works

1. In a session started with `gtm start <company>`, Claude reads the campaign's report with a tool listed in `client.json` under both `connectors.sending.read_tools` and `connectors.sending.metrics_tools`.
2. The capture hook saves that response exactly as the tool returned it, to `~/.config/gtm/pulls/<company>/<hash>.json`, and tells Claude the pull id. The folder is outside every repository. Claude's tools can't write there: the guard blocks writes outside the workspace and any command that names the folder. An unread capture is deleted after a day, and on offboarding.
3. Claude runs `scripts/sending_import.py metrics --pull <id>`. If the report came in pages, it repeats `--pull` once for each page.
4. The importer checks that each capture is unchanged and came from a declared read. It then reads the numbers through the adapter and checks them: delivered can't exceed contacted, and counts can't go down since the last pull. It stores a snapshot recording the capture hashes and the adapter's version and hash, and deletes the captures.

If a check fails, nothing is stored, the captures are deleted, and the error names the field or label to fix.

`--campaign-ref` is only for adapters that don't map `campaign_ref`; if the tool returns a campaign id, a different `--campaign-ref` is refused.

## The counters (glossary)

| Counter | Meaning |
|---|---|
| `contacted` | People the arm's first email was sent to. |
| `delivered` | Contacted minus bounces: emails that reached an inbox. |
| `replies` | People who replied at all, including out-of-office and "not interested". |
| `positive_replies` | Replies showing interest, asking a qualifying question, or referring you to the right person (the shared brain's measurement standard). |
| `meetings` | Meetings booked from the campaign. |
| `bounces` | Emails that couldn't be delivered, hard and soft. |
| `spam_complaints` | Recipients who marked an email as spam. |
| `unsubscribes` | Recipients who opted out. |

LinkedIn and phone add their own:

| Counter | Meaning |
|---|---|
| `connection_requests_sent` | LinkedIn: people sent a connection request. |
| `connection_requests_accepted` | LinkedIn: people who accepted. A LinkedIn test is judged on this number, where an email test uses `delivered`. |
| `calls` | Phone: calls made. One person can be called more than once. |
| `connects` | Phone: people who picked up. A phone test is judged on this number. |

On these two channels `unsubscribes` means people who asked not to be contacted again.

Other terms:
- An **arm** is one variant in an A/B test. `arm_ref` is the tool's id for it.
- `campaign_ref` is the tool's id for the campaign.
- Counts are **cumulative**: each counter is the campaign-to-date total at the moment of the pull.

## The file

```json
{
  "schema_version": 1,
  "contract": "sending/1",
  "version": "1.0.0",
  "metrics": {
    "counts": "cumulative",
    "campaign_ref": "campaign.id",
    "arms": "report.variants",
    "arm_ref": "key",
    "counters": {
      "contacted": "sent",
      "bounces": { "sum": ["bounce.hard", "bounce.soft"] },
      "delivered": { "difference": ["contacted", "bounces"] },
      "replies": "replied",
      "positive_replies": {
        "labels": "reply_labels",
        "count": ["interested", "referral"],
        "ignore": ["not_interested", "out_of_office"]
      },
      "unsubscribes": "opt_outs"
    }
  }
}
```

- `schema_version` and `contract` describe the file format and what the brain asks for. Never edit them.
- `version` is this company's mapping. **Bump it every time you change anything else in the file.** The validator flags a mapping that changed while keeping a version already used by a snapshot.
- Paths are dotted: `report.variants` means the `variants` field inside `report`. A number in a path picks a list item (`rows.0`). An empty `arms` path means the response itself is the list.
- A counter can be:
  - a path (`"sent"`);
  - a sum of paths (`{"sum": [...]}`);
  - a label table (`{"labels": path, "count": [...], "ignore": [...]}`), which adds up the counted labels. Every label the tool returns must appear in one of the two lists, so a renamed label stops the import instead of silently counting zero. Labels match without regard to case.
  - one counter minus another (`{"difference": [a, b]}`), using counters that are mapped directly.
- Leave out any counter the tool doesn't report. Every counter you map must be present in every arm.

The file is protected. The guard asks you before Claude changes it, and Claude can't write it from a shell command.

## Worked example

The tool returns this:

```json
{ "campaign": { "id": "camp-91", "name": "Q1 fintech" },
  "report": { "variants": [
    { "key": "arm-a", "sent": 500, "bounce": { "hard": 6, "soft": 4 }, "replied": 20,
      "reply_labels": { "Interested": 7, "referral": 2, "not_interested": 9, "out_of_office": 2 },
      "opt_outs": 2 } ] } }
```

With the file above, arm `arm-a` is stored as contacted 500, bounces 10, delivered 490, replies 20, positive_replies 9 and unsubscribes 2. The campaign name is dropped, because snapshots keep only the counters and ids. `tests/test_sending_connector.py` maps this exact example, so these numbers can't drift from the code.

Suppose the tool later renames `Interested` to `Interested - hot`. The next import stops with: "the tool returned label 'Interested - hot', which connectors/sending.json neither counts nor ignores". Add the label to `count`, bump `version` to `1.1.0`, and pull again.

## LinkedIn and phone

`connectors/sending.json` is email's file, and the one every channel reads until it has its own. When the LinkedIn or phone report has other fields, copy it to `connectors/sending-linkedin.json` or `connectors/sending-phone.json` and map that channel's counters there. If that channel was already read through `sending.json`, give the new file a new `version`: a changed mapping under a version the channel already used is refused at import. No other file name is read, and validation fails on a JSON file in `connectors/` whose name has `sending`, `email`, `linked` or `phone` in it and isn't one of the three (`sending-linkdin.json`, `linkedin.json`).

Import with the channel: `sending_import.py metrics --pull <id> --channel linkedin`. Without `--channel` the report is read as email.

Each channel has its own safety stops, because LinkedIn and phone have no bounces or spam complaints:

| Channel | Stops a test when | Out of | Limit |
|---|---|---|---|
| Email | bounces, spam complaints or unsubscribes are too high | `contacted` for bounces, `delivered` for the rest | 3%, 0.1%, 1% |
| LinkedIn | too many people ask to stop | `connection_requests_accepted` | 1% |
| Phone | too many people ask to stop | `connects` | 1% |

Map `unsubscribes` on every channel. Without it the stop can't fire, and a win stays at low confidence.

**The stop needs numbers.** It can end a test early only once every version except the control has 100 accepted requests or connects (`guardrail_min_delivered` in `client.json`). Below that, each import only warns, naming any version over the limit, the control included. The Friday digest doesn't repeat it. In a small campaign, read the import's warnings and stop it yourself.

**One test per person at a time.** Lock refuses a LinkedIn or phone test that could reach the same accounts as a running email test, unless the two name different `--audience` lists. When one campaign uses all three channels on the same people, test one thing on one channel and import the others' counts to watch their stops.

A LinkedIn or phone test must use that channel's own measure (`linkedin_positive_reply_rate`, `phone_meeting_rate`). A plan with an email measure, such as `meetings_per_1k`, is refused. The minimum per version counts accepted requests or connects, not people contacted, so plan for the share who won't accept or pick up.

## Why soft bounces count

Map every bounce, hard and soft, to `bounces`. A soft bounce can be a full mailbox, but a mail provider slowing down or deferring a sender it no longer trusts is reported as a soft bounce too, and that is the damage the 3% bounce stop exists to catch. Some tools also never turn an unresolved soft bounce into a hard one. Counting both can stop a test early, never late. A tool that reports one bounce total is mapped as is.

## When the tool returns pages

If a report covers some arms per call, capture every page and pass each one: `--pull <id1> --pull <id2>`. All pages must belong to the same campaign, and each arm can appear only once.

A pull that misses part of the campaign is caught in three places:
- Arms that were in the previous snapshot but are missing from this pull are refused.
- A lower `contacted` count than last time (a date window, or a missing page) is refused. So is a lower `connection_requests_sent` or `calls`.
- Attaching a snapshot to an experiment needs every planned arm, so a first pull that lacks an arm can't be used.

Other counters can legitimately go down between pulls: late bounces lower `delivered`, and a reply that gets relabelled changes `positive_replies`. The importer reports those drops as warnings and still stores the snapshot. After a mapping change (a new `version`), every drop from an older pull is only a warning, because the new mapping may count differently: check that the pull has every page.

## What this does and doesn't prove

A snapshot from the sending tool records the hash of every report it was read from and the hash of the mapping. Claude's file tools and ordinary shell commands can't write a capture. Running any program other than the platform's own scripts (a file in the workspace, a module, or code typed into the command) needs your approval. That protects the numbers from transcription mistakes and from instructions hidden in tool output. It is not a sandbox. The guard recognizes risky commands by their shape and asks or refuses, so an unusual command it doesn't recognize could still get through, and you, or a program you approve, can still write anything on your own computer.
