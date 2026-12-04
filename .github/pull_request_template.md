<!-- The six numbered headings are required (CLAUDE.md, "How to present it"). Write plainly. -->

## 1. Root cause

<!-- One sentence: the actual failure this change addresses. If it fixes a symptom, name the root cause deferred and why. -->

## 2. What changed

<!-- Which part of the engine, and what it does now. -->

## 3. Test coverage

- [ ] 100% line and branch coverage (CI enforces it)
- [ ] Positive tests: <!-- list -->
- [ ] Negative tests (bad input refused with a clear message): <!-- list -->
- [ ] Retry, repeat and crash behavior tested where relevant; secrets or config tested for missing, malformed, rotated and leaked values where touched
- [ ] Any new kind of output is added to the quality gate (`quality/cases/` or `quality/gate.json`)

Blessed cases and why: none

## 4. Shortcuts

<!-- Every `shortcut: <limit>, <when to revisit>` added, one per line. "None" if none. -->

## 5. Follow-up prediction

<!-- What would the next review flag, and what was done now to pre-empt it? Any follow-up that is truly unavoidable, and why. Does this resemble a named anti-pattern in CLAUDE.md? -->

## 6. Hook-readiness

- [ ] `ruff`, `mypy`, the full suite, `python3 scripts/quality_gate.py` and the security scan pass
- [ ] AI review (llm-council) run; transcript linked: <!-- link -->
- [ ] Meets `CLAUDE.md` and `docs/ENTERPRISE_RULES.md`; any exception is named here with the owner's approval

## Safety

- [ ] Nothing here sends, launches, uploads or changes a campaign without the operator's approval
- [ ] No new scheduled job, or the new job only reads, reports or runs tests
- [ ] No new tool, action, dependency, hook or service, or the owner approved it (name it here)
- [ ] No company data, contact data, keys or vendor names in the diff
- [ ] Any result number in docs is marked real or simulated

## Rollback

<!-- How to undo this if it goes wrong (usually: revert the merge commit, or install the previous tag). -->
