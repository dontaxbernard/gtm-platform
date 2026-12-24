# How this tool handles your company's data

*A summary for a company I run the engine for on my own computer, as a customer or an employer. If the engine is installed on your computer instead, read [CUSTOMER_GUIDE.md](CUSTOMER_GUIDE.md).*

I use the GTM engine to run outbound more rigorously: every campaign change is planned as an A/B test before it launches, results are measured with consistent statistics, and what worked (or didn't) is written down so the team doesn't repeat mistakes. It runs inside Claude Code on my computer and uses your outbound sending tool through its API. Claude Code is Anthropic's AI assistant: what I work on in a session (plans, copy, aggregate numbers, and what the tools return) is sent to Anthropic's AI service to be processed, under the terms of my Anthropic account. If your policies restrict which AI services may see your data, tell me before I start.

## Where your data lives

- **In a workspace that belongs to you.** Your ideal customer profile, messaging, experiment plans, aggregate campaign metrics and results live in one workspace, named `gtm-client-<id>`. If you have a GitHub organization, it is kept in a private repository there: you control access to it, and it stays with you. If you don't, the only copy until I leave is on my computer. You can ask me for a copy at any time, and you get one before I delete mine (item 4 of "When I leave" says what it leaves out).
- **No prospect-level data in that workspace.** The tool stores segment descriptions and aggregate numbers (for example, "1,150 delivered, 31 positive replies"), never prospects' names, email addresses, phone numbers or reply text. Automated checks block email addresses and phone numbers from being written; keeping out names and reply text is my responsibility, because no automated check can recognize every name.
- **Lead lists stay on my computer.** Before I upload contacts to your sending tool, I check the list's email addresses on my computer. The check prints only counts and row numbers, saves nothing, and sends only domain names (never addresses) to the internet's address book, DNS, whose provider can see which domains were looked up. It can also run fully offline.
- **Campaign reports are checked, then deleted.** When I pull a campaign's numbers, the report from your sending tool (aggregate campaign figures, from tools I've marked as campaign reports, never contact lists or replies) is saved on my computer, outside any repository. It's deleted as soon as the numbers are read from it. A report that's never read is deleted the next time I use the tool or start a session after a day, and when I offboard. Keeping the report until then means every stored number can be traced back to it. Like any Claude Code session, my local session history also keeps what the tools returned during a session, which can be more detailed than the aggregates; it stays on my computer, never goes into any repository, and is deleted when I offboard.
- **You get a record of what the AI assistant did.** While I work with the tool's checks running, each tool call the assistant makes in your workspace is logged in the `audit/` folder of your workspace: which tool, when, the automated check's decision, whether a permission prompt was shown to me, and whether the call ran. It never records what the tool was given or returned, so your sending tool's own history says which campaign a change touched. Each line is linked to the one before it, so a line changed or deleted after it was written shows up when the log is checked, and the assistant can't write to it. It is written on my computer, so the copies pushed to your repository, if you have one, are what pin it: each one records how long the log was and the fingerprint of its last line. `audit/README.md` explains how to read it.
- **Your sending-tool key stays in my computer's keychain** (or my password manager). The AI assistant's session isn't given it: the connection to your sending tool fetches it from the keychain when it connects, and if it ever showed up in what a command printed, it would be removed before the assistant saw it, and the assistant would stop. The tool never writes it to a file, log or repository. Automated checks stop the common ways a session could reach it, print it, save it or send it elsewhere, and ask me before running anything they can't inspect; they are checks on the commands it runs, not a guarantee against every possible command. Campaign changes in your sending tool always need my explicit approval: only tools I have marked as read-only run without asking.

## How results stay honest

Before a campaign change launches, its plan (the hypothesis, the variants, the metric, the sample size and when to stop) is sealed with a fingerprint, so it can't be quietly changed once results come in. Numbers read from your sending tool record a fingerprint of the report they came from, and an experiment whose numbers were read before its planned end date is flagged as peeked, not reported as a result.

## What I keep, and only with your permission

The engine has a "shared brain", kept by me, of general lessons, such as "question-style subject lines lift replies from technical buyers". If, and only if, you agree, anonymized lessons from our results can be added to it:

- Lessons never contain your company's name, domains, products, customers, copy or any figure that identifies you. Each source is a random code, and an automated check blocks your name and domains from ever being written there.
- A lesson becomes established only when the same result shows up independently at two or more companies.

If you don't agree, nothing from your company reaches it. That is the default.

You can ask me at any time for a one-page ledger of every test (`gtm report`): what each tried, the result and how sure it is, and whether the numbers came from your sending tool or were entered by hand. You can also ask for a sales playbook (`gtm sales-playbook`) for a new hire: what your own tests showed worked and didn't, never another company's lessons. I delete my copy once it's sent (gtm can't check that, so it's my promise, not the tool's).

## When I leave

One command removes your company from my side:

1. Every piece of evidence that came from your company is **withdrawn** from my shared brain. A lesson or playbook built only from your results is deleted outright; one that other companies also support keeps only their evidence. This always happens, even if you agreed to sharing: nothing of yours stays, and no review I prepared before you left can put any of it back.
2. Your sending-tool key is deleted from my keychain, every copy of it. Please also revoke it in your sending tool.
3. My local copy of your workspace is deleted, along with Claude Code's session history for it (transcripts, file backups, the prompts I typed there and its settings entry). The command won't run while a Claude Code session is still open in your workspace. If you have a repository on your GitHub, it is untouched.
4. Before anything is deleted, the tool writes a breakdown of your data for me to send you: the tests run for you and their results, what else was in my copy of your workspace, your part of each general lesson and what happened to it, and where your key was kept. It shows only your company's part, never another company's. With it comes a zip file holding your workspace and its history. Lead lists, spreadsheets, key files, exports and local settings are left out of the zip and deleted with my copy, so tell me before I leave if you want any of them; the breakdown names them. Once I have sent you both and you can open them, I delete mine.
5. The tool prints a removal receipt listing what was removed, anything it found but couldn't attribute to you for certain (which I then check by hand), what it doesn't touch, and confirming that your company's name and domains appear nowhere in my shared brain. I'm happy to share it with you.

What I keep: your company's name and domains in my private blocklist, because that is what stops them from ever being written into my shared brain, and a one-line record in my private registry that you were offboarded, with the random codes your results were filed under (so nothing under those codes can ever come back). That registry is the only place that links a code to your company. To be precise about history: my shared brain is a git repository, so its past versions still contain the anonymized evidence as it was before withdrawal (a random code and aggregate numbers, never your name). The current version, and every version released after you leave, no longer does.

If we work together again later, it's a fresh start: nothing from before is read or restored.

Questions are welcome, and I'll adjust to your policies.
