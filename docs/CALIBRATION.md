# Calibrating a company's sending limits

Each company's `client.json` has a `limits` section with two numbers:

```json
"limits": { "daily_send_cap": 350, "guardrail_min_delivered": 100 }
```

- `daily_send_cap` is the most emails that all running campaigns together may send in one day. `new_entry.py lock` refuses a launch that would go over it.
- `guardrail_min_delivered` is how many delivered emails each tested arm needs before a bounce, spam or unsubscribe alarm may stop a test early. Below it, the alarm is only a warning. Extreme spam (3 or more complaints at 10 times the limit) stops a test at any size.

Onboarding writes the defaults above. This guide is advice for choosing your own numbers when you start at a company. You decide, and you can change them whenever you want. A change applies to tests planned afterwards, because each test seals the numbers it was planned with.

These limits are the engine's own checks. The sending tool's own limits and the company's rules still apply, and the lower one wins.

## 1. The daily cap comes from the sending setup, not the company's size

Inbox providers judge each mailbox and domain by its history. A large company and a 20-person startup with the same setup can safely send about the same amount. What sets the safe number is:

- **How many sending mailboxes there are**, and on how many domains.
- **How old and warmed up they are.** A new mailbox starts low and ramps up over several weeks.
- **The domain's reputation.** That covers past bounces and complaints, whether authentication (SPF, DKIM, DMARC) is set up, and whether cold email goes out from the main domain or from separate sending domains.
- **How clean the list is.** Verified addresses keep bounces down.

A common rule of thumb:

> daily cap ≈ warmed mailboxes × 30 to 50 cold emails per mailbox per day

Ask these at the first meeting, then fill in the formula:

1. How many mailboxes send cold email, and on which domains?
2. How long has each been sending? Is it warmed up?
3. Does cold email go out from the main domain? (If it does, be careful: a reputation problem there also hurts the company's normal email.)
4. What bounce and spam complaint rates has the company seen recently?
5. Is there a company or legal limit already? (Your last company capped at 350 a day.)

**Ramping a new setup.** For mailboxes under about four weeks old, start at about 10 to 20 per mailbox per day. Raise the cap each week while the numbers stay healthy (see section 4) until you reach the rule of thumb.

## 2. Starting points by company stage

These are starting points to adjust, not rules.

| Stage | Typical setup | Starting `daily_send_cap` | Starting `guardrail_min_delivered` |
|---|---|---|---|
| Early startup (about 10 to 50 people, still finding fit) | 2 to 5 mailboxes, often on new domains | 60 to 150 at first, ramping to mailboxes × 40 (often 200 to 400+) | 50 to 100 |
| Growth company (fit found, building a team) | 5 to 15 mailboxes on several warmed domains | 250 to 600 | 100 |
| Established company (strong brand to protect) | Many mailboxes, with strict brand and legal rules | Whatever the company allows, often conservative (350 at your last company) | 100 to 200 |

**Why a startup can go above 350, but not on day one.** A startup usually wants more volume and has less brand to lose, so a higher cap can make sense. It usually also has few mailboxes and young domains, so it has to earn that volume. Ramp up to it rather than starting there. If a startup wants 500 a day, it needs around 10 to 12 warmed mailboxes, not 3.

**Why an established company runs lower.** Its domain reputation and brand are worth more than extra volume. Legal or marketing teams often set the cap, and the engine should match it.

## 3. Choosing the minimum sends

The minimum is there so a handful of early bounces or unsubscribes can't end a test on noise.

- **Default: 100 delivered per arm.** At normal limits, that is enough to tell a real problem from bad luck.
- **Very small tests (lower volume, or two arms at a low cap): about 50.** Below 50, a single bad address can trip the alarm.
- **High volume (around 1,000 or more a day): 200 or more.** You reach it quickly, and the larger sample makes an early stop more trustworthy.

**Check that it can be reached.** The minimum should be reachable within a few days at the test's own daily sends:

> days to reach the minimum ≈ guardrail_min_delivered ÷ (daily sends ÷ number of arms)

For example, at 300 a day with two arms, each arm gets about 150 a day, so 100 is reached in under a day. At 60 a day with two arms, each arm gets 30 a day, so 100 takes about 3 to 4 days. That is fine. If it would take more than about 5 days, lower the minimum or give the test more daily sends.

The minimum doesn't replace the test's own sample size (`min_delivered_per_arm`, 500 by default for a medium test). That is still what a normal conclusion needs.

## 4. When to recalibrate

Look at the numbers in the weekly review.

**Raise the cap** by about 20 to 25% when all of these hold for 2 clean weeks in a row:

- bounces under 2% (the alarm is at 3%)
- spam complaints under 0.05% (the alarm is at 0.1%)
- unsubscribes under 0.5% (the alarm is at 1%)
- no alarm warnings

Also raise it when the company adds warmed mailboxes. Recompute it with the formula in section 1.

**Cut the cap** by about a third, and hold it there until you have two clean weeks, when:

- any alarm warning or alarm stop happens
- bounces go above 2% or spam complaints go above 0.05%
- the sending tool or an inbox provider warns about the account

**Raise the minimum** when daily volume grows a lot, using the high-volume row above. **Lower it** only when tests can't reach it within about 5 days.

To change either number, edit `limits` in the company's `client.json`, then run `gtm validate`. Only tests planned after the change use the new numbers.
