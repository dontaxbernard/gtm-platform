## What this changes and why

<!-- One or two plain sentences. Which part of the engine, and what problem it fixes. -->

## How it was checked

- [ ] New logic has at least one negative test (bad input is refused, not just good input accepted)
- [ ] AI review (llm-council: five AI reviewers, anonymous peer review, an AI chairman) run; transcript linked below
- [ ] Shortcuts marked in code as `shortcut: <limit>, <when to upgrade>` and listed below

- [ ] Any new kind of output is added to the quality gate (`quality/cases/` or `quality/gate.json`); any approved answer changed with `--bless` is listed below

Blessed cases and why: none
- [ ] Meets `docs/ENTERPRISE_RULES.md`; any exception is named here with the owner's approval

CI runs the full suite, lint, type checks, the quality gate and the security scan on this pull request; no need to tick them here.

## Safety

- [ ] Nothing here sends, launches, uploads or changes a campaign without the operator's approval
- [ ] No new scheduled job, or the new job only reads, reports or runs tests
- [ ] No new tool, action, dependency or service, or the owner approved it (name it here)
- [ ] No company data, contact data, keys or vendor names in the diff
- [ ] Any result number in docs is marked real or simulated

## Council transcript and skipped items

<!-- Link the council transcript. List what was skipped or not checked, and any risk. -->

## Rollback

<!-- How to undo this if it goes wrong (usually: revert the merge commit, or install the previous tag). -->
