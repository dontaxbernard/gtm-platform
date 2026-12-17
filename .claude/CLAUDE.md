# Working on gtm-platform

The full standards are in [docs/ENTERPRISE_RULES.md](../docs/ENTERPRISE_RULES.md). This file is the part to act on
before writing. It is authoritative: a change that conflicts with it is wrong unless the same pull request
updates this file and says why. `tests/test_review_standards.py` keeps it short and its references real.

**Every follow-up pull request is a defect that should have been caught before the commit.**

## Named anti-patterns (don't repeat them)

- **Spam re-check:** needed three AI review rounds, because each round found an edge case nobody had tested.
- **Pasted key:** the first fix didn't fix it; a second pull request did. Secrets and config input were not
  tested for missing, malformed, rotated and leaked values.
- **First sending-tool trial run:** produced six separate fix pull requests. Real integration input
  (retries, outages, cut-off and repeated answers) was first met in production, not in tests.

If a change looks like one of these, say so and show how this change breaks the pattern.

## Hard gates (stop and say so if one can't be met; never degrade quietly)

1. 100% line and branch coverage, and no `pragma: no cover` without the owner's yes.
2. A negative test for every new behavior: bad input is refused with a clear message and no traceback.
3. Every intentional shortcut is marked `shortcut: <the limit>, <when to revisit>`. An unmarked one is a bug.
4. The security scan, the quality gate and the full suite pass before the change is proposed.
5. Never bypass this repository's checks or hooks, and never turn on a hook or reviewer agent without asking.

## Rules past reviews kept finding broken

- **Fail closed.** Missing, malformed or unreadable input, or a check that can't run, stops with a plain error.
- **No lockouts.** Save files with `write_text` / `write_json` from `gtm/core/util.py` (whole or not at all).
  After a crash, a retry finishes the job or refuses with what to do next; it never needs a hand edit.
- **Patterns end in `\Z`, not `$`** (`$` also matches before a trailing newline).
- **Say only what is enforced.** "Checked by" names a real test or CI check. Every result says Real or
  Simulated. A gap goes in the README's "Known limitations".
- **Same pull request, same truth.** Code, tests, docs, `CHANGELOG.md` and the quality gate change together.
- **Nothing sends** without the operator's yes. **No vendor names** (campaign, arm, sequence, company).
- **No new tool or package** without the owner's approval; edit `requirements.in`, regenerate with `uv`.

## Before presenting a change

A. Root cause, not symptom (if deferring the root cause, say why).
B. Predict the follow-up: what would the next review flag? Write that test or fix it now.
C. Adversarial pass: happy path, failure modes, retry and repeat behavior, and for secrets or config: missing,
   malformed, rotated and leaked values.
D. `shortcut:` audit and conformance with this file.
E. Run the checks below. If any fails, fix it first.

```
ruff check . && mypy gtm && mypy --strict hooks/*.py
pytest --cov=gtm --cov=pull_capture --cov-fail-under=100
python3 scripts/quality_gate.py
npx --yes @anthropic-ai/claude-code@2.1.332 plugin validate . --strict
```

If the owner turned them on in their clone: `.githooks/pre-commit` runs the first and third lines on what is
staged, plus the standards tests (an early warning; CI is the gate), and the reviewer agent (`docs/agents/reviewer.md`)
answers when asked by name. Then the AI review (llm-council), linked in the pull request. One pull request at a
time; the owner merges.

## How to present it (the pull request template has a place for each; CI checks the description)

1. Root cause
2. What changed
3. Test coverage
4. Shortcuts
5. Follow-up prediction
6. Hook-readiness
