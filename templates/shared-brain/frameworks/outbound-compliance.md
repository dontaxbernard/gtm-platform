---
schema_version: 1
id: fw-outbound-compliance
title: Outbound compliance guide
status: seed
---

# Outbound compliance guide

**Operational guidance, not legal advice. Confirm with counsel for each company and market.**

## Every message, everywhere
- Accurate From, Reply-To and routing information; no spoofed senders.
- A subject line that reflects the content. No fake `RE:` or `FWD:` prefixes.
- A working, visible opt-out, honored promptly and across every sending tool.
- The sender's valid physical postal address.
- Suppression lists honored: the company's own do-not-contact list, previous unsubscribes and bounces.
- No purchased consumer lists, no impersonation, no false urgency or legal claims (`taxonomy/banned.json`).
- Open and link tracking off by default (shared playbooks require it).

## United States: CAN-SPAM
Applies to commercial email, including B2B. Requirements above, plus opt-outs processed within 10 business days and no charge or extra steps to opt out. The company is responsible even when a vendor sends for it.

## EU and UK: GDPR and UK PECR
- B2B cold email to corporate addresses usually relies on legitimate interest: document the interest, why the message is relevant to the recipient's role, and the balancing test.
- Tell recipients where their data came from and how to object; stop on any objection (right to object).
- Collect only what you need, keep it only as long as needed (`data_retention_days`), and never store prospect-level data in these repos.
- Under PECR, emails to individual subscribers (including sole traders and some partnerships) need prior consent; corporate subscribers may be emailed with an opt-out.

## Canada: CASL
Commercial electronic messages need consent. Implied consent can apply to conspicuously published business addresses when the message is relevant to the recipient's role and there is no "no unsolicited email" statement. Identify the sender, include contact information and an unsubscribe mechanism that works for 60 days, and process requests within 10 business days.

## Before each new market or list source
Confirm the legal basis, the source of the data, and the suppression process with the company's legal or compliance owner, and record the answer in `context/disqualifiers.md`.
