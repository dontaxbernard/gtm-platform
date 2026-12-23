# Calibrating a company's sending limits

Each company's `client.json` has a `limits` section with two numbers:

```json
"limits": { "daily_send_cap": 350, "guardrail_min_delivered": 100 }
```

- `daily_send_cap` is the most emails that all running campaigns together may send in one day, follow-up steps included. Every experiment states its own `--daily-sends` when it is planned. `new_entry.py lock` adds up what the running campaigns stated and refuses a launch that would go over the cap. `gtm validate` flags running campaigns that add up to more than the cap, for example after you lower it.
- `guardrail_min_delivered` is how many delivered emails each treatment arm needs before a bounce, spam or unsubscribe alarm may stop a test early, as a loss. It is separate from `min_delivered_per_arm` (500 by default), the sample a test needs for a normal conclusion. On LinkedIn the same number counts accepted connection requests, and on phone it counts people who picked up; their one alarm is people asking to stop. Below the minimum, the alarm shows as a warning. Two kinds of breach stop a test at any size:
  - spam: 3 or more complaints and a complaint rate of 1% or more
  - bounces: 10 or more bounces and a bounce rate of 9% or more

**A warning still means act.** If an alarm fires on a small sample and the rate looks real, pause or slow the campaign in the sending tool. The minimum only decides whether the engine records an early stop as a loss. It never means "keep sending".

**The cap is a planning check, not a meter.** The engine never sends email. It counts the daily sends each campaign stated, not what the sending tool actually sent, and it can't see campaigns started outside the engine. Make the stated numbers honest, and set the sending tool's own daily limits to match.

**When a launch is refused,** you can:
- plan the test again with lower `--daily-sends`
- conclude or abandon a running campaign
- raise the company's cap, if the sending setup supports it (section 1)

Onboarding writes the defaults above, but treat them as placeholders: replace them for each company using this guide. You decide, and you can change them whenever you want. Each test seals its own daily sends and its alarm minimum when it is planned, so a change to the minimum applies to tests planned afterwards. The cap itself is read fresh at every launch and every `gtm validate`.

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
5. Is there a company or legal limit already? (Some companies set one, for example 350 a day.)

**Ramping a new setup.** For mailboxes under about four weeks old, start at about 10 to 20 per mailbox per day. Raise the cap each week while the numbers stay healthy (see section 4) until you reach the rule of thumb.

## 2. Starting points by company stage

These are starting points to adjust, not rules.

| Stage | Typical setup | Starting `daily_send_cap` | Starting `guardrail_min_delivered` |
|---|---|---|---|
| Early startup (about 10 to 50 people, still finding fit) | 2 to 5 mailboxes, often on new domains, so plan to add more | 20 to 100 at first (10 to 20 per mailbox), ramping to mailboxes × 40 (80 to 200 with 2 to 5 mailboxes, 400+ once there are 10) | 50 to 100 |
| Growth company (fit found, building a team) | 5 to 15 mailboxes on several warmed domains | 250 to 600 | 100 |
| Established company (strong brand to protect) | Many mailboxes, with strict brand and legal rules | Whatever the company allows, often conservative (350 a day is a typical company limit) | 100 to 200 |

**Why a startup can go above 350, but not on day one.** A startup usually wants more volume and has less brand to lose, so a higher cap can make sense. It usually also has few mailboxes and young domains, so it has to earn that volume. Ramp up to it rather than starting there. If a startup wants 500 a day, it needs around 10 to 12 warmed mailboxes, not 3.

**Why an established company runs lower.** Its domain reputation and brand are worth more than extra volume. Legal or marketing teams often set the cap, and the engine should match it.

## 3. Choosing the minimum sends

The minimum is there so a handful of early bounces or unsubscribes can't end a test on noise.

- **Default: 100 delivered per arm.** At normal limits, that is enough to tell a real problem from bad luck.
- **Very small tests (lower volume, or two arms at a low cap): about 50.** Know the trade-off: at 50 delivered, one unsubscribe is 2%, over the 1% alarm, so a single person can end the test as a loss. At 100 it takes two. Don't go below 50.
- **High volume (around 1,000 or more a day): 200 or more.** You reach it quickly, and the larger sample makes an early stop more trustworthy.

**Check that it can be reached.** The minimum should be reachable within a few days at the test's own daily sends:

> days to reach the minimum ≈ guardrail_min_delivered ÷ (daily sends ÷ number of arms)

For example, at 300 a day with two arms, each arm gets about 150 a day, so 100 is reached in under a day. At 60 a day with two arms, each arm gets 30 a day, so 100 takes about 3 to 4 days. That is fine. Bounced emails aren't delivered, so allow a little longer. If it would take more than about 5 days, lower the minimum or give the test more daily sends.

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

To change either number, edit `limits` in the company's `client.json`, then run `gtm validate`. A new cap applies to the next launch. A new minimum applies to tests planned after the change.
