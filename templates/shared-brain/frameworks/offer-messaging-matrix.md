---
schema_version: 1
id: fw-offer-messaging-matrix
title: Offer and messaging matrix
status: seed
---

# Offer and messaging matrix

One row per persona and pain. Fill it in `context/offer.md` of each company workspace before writing copy, then pick one row per experiment arm so a result can be traced to a message.

| Persona | Pain (in their words) | Outcome they want | Proof | Offer (taxonomy `offer.*`) | CTA (taxonomy `cta.*`) |
|---|---|---|---|---|---|
| {{persona}} | {{pain}} | {{outcome}} | {{proof_point}} | e.g. `offer.benchmark` | e.g. `cta.soft_interest` |

**Rules**
- Pain before product. The first line names a pain or trigger the persona would recognize, not a feature.
- One outcome per message. Several outcomes split attention and make a result impossible to attribute.
- Proof must be usable. Only proof points the company allows you to cite, with numbers you can source.
- Match the ask to the pain. Acute, owned pain supports `cta.meeting_ask`; latent pain usually needs `cta.soft_interest` or `cta.resource_offer` first.
- Tag every message with its taxonomy keys in the decision's arms, so the Friday review can group results across companies.

**Positioning check (answer before launch):** Who is this for and not for? What do they do today instead? Why is the status quo costly now? What do we do differently, in one sentence? What proof makes that believable?
