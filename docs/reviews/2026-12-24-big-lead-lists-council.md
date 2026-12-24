# AI review (llm-council): lead check on 40,000-lead lists, 2026-12-24

Skill: llm-council (approved by the owner). Five advisors, five reviewers and a chairman, all finished. The round-one
answers reached the reviewers as condensed summaries. The council looked at this change together with the matching one in
GTM Stack; only what concerns the Engine is here.

## The question

Is the change ready to propose with no follow-up needed? `gtm leads check` looks up 20 domains at a time instead of
one, a run of five silent domains stops it only when the root servers are silent too, 50 in a row always do, and long
reports end with their counts. `tests/test_stress_big_lead_list.py` checks three made-up lists of 40,000 leads.

## Findings

- **Advisors:** no blocker (5 of 5). One lesser point: after 50 silent domains the message blamed DNS, when a run of
  dead companies can do the same. Reworded.
- **Reviewer who tried to break it:** no blocker. Against a local DNS stand-in, 2,000 mixed domains were all sorted right;
  1,000 silent ones stopped it after 21.7 s; 49 silent then a good one finished; Ctrl-C stopped it in 3.6 s with no
  threads left; old and new code gave identical rows, in order, on 4,000 leads.
- **Likeliest follow-up, fixed here:** each row was compared with every blocked `@company` entry, about 2.7 minutes for
  40,000 leads and 10,000 entries. The domain and its parents are now looked up instead, and the stress list has
  10,000 such entries.

## Chairman

Ready. Old and new matching of blocked companies agreed on 100,000 random cases. Dissent: none on the Engine.
