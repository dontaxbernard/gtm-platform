---
schema_version: 1
id: fw-icp-rubric
title: ICP rubric
status: seed
---

# ICP rubric

Score a target segment before any campaign. Use it in `context/icp.md` of each company workspace: record the score for each dimension and one line of reasoning. Segments, never individual people.

| Dimension | 0 | 1 | 2 | 3 |
|---|---|---|---|---|
| **Firmographic fit** (vertical, size band, geo) | Outside every served segment | Adjacent segment, no customers yet | Served segment, few customers | Core segment with several customers |
| **Trigger events** (observable reason to act now) | None identifiable | Generic (for example, "growing") | Specific and occasionally observable | Specific, frequent and observable in public data |
| **Pain intensity** | Nice to have | Known but tolerated | Costly and acknowledged | Costly, urgent, and someone owns it |
| **Buying committee access** | Owner unknown | Owner known, no route in | Owner and one influencer reachable | Economic buyer and champion both reachable |
| **Ability to pay** | No budget line | Budget elsewhere, needs a business case | Budget exists, competing priorities | Budget exists for this problem |
| **Proof available** | None | Generic proof | Proof from an adjacent segment | Proof from this exact segment |

**Reading the total (0 to 18):** 14 or more, prioritize; 9 to 13, test with a small, pre-registered experiment; 8 or less, don't send until something changes.

**Disqualifying signals** override the score: an existing contract with a competitor that has more than a year left, a regulated buyer you can't serve, a recent layoff in the buying team, or anything on the company's do-not-contact list. Record them in `context/disqualifiers.md`.

**How it connects to lessons:** use the same vertical, persona and size-band names that shared lessons use (`applies_to`), so the brain can tell which lessons are in segment.
