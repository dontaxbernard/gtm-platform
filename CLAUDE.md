# Working on gtm-platform

The standards are in [docs/ENTERPRISE_RULES.md](docs/ENTERPRISE_RULES.md). These are the ones past reviews caught
most often, written as checks to do before a change is pushed, not after. `tests/test_review_standards.py` keeps
this file short and its references real.

## Before writing

- Read the code the change touches and grep every caller. Fix a root cause once, in the shared code.
- When fixing a review finding, grep for the same pattern everywhere else and fix those too.
- Make the smallest change that fully works. Mark a known limit as `shortcut: <the limit>, <when to upgrade>`.

## Rules that past reviews kept finding broken

1. **Fail closed.** Missing, malformed or unreadable input, or a check that can't run, stops with a plain
   error. Never skip, default to "passed" or continue silently.
2. **Test both sides.** Every new rule or check has a test that good input passes and a test that bad input is
   refused with a clear message and no traceback.
3. **No lockouts.** Save files with `write_text` / `write_json` from `gtm/core/util.py` (whole or not at all).
   After a crash, a retry either finishes the job or refuses with what to do next; it never needs a hand edit
   the guard blocks.
4. **Patterns end in `\Z`, not `$`** (`$` also matches before a trailing newline).
5. **Say only what is enforced.** A doc or rule that says "checked by" names a real test or CI check. Every
   result says Real or Simulated. A gap goes in the README's "Known limitations".
6. **Same pull request, same truth.** Code, tests, docs, `CHANGELOG.md` and the quality gate change together.
   A new kind of output adds a case to `quality/cases/` or an entry to `quality/gate.json`.
7. **Nothing sends** without the operator's yes. Only the learning loop and the Friday digest run on their own.
8. **No vendor names.** Use campaign, arm, sequence, company.
9. **No new tool, package, action, hook or service** without the owner's approval. Pin packages with hashes:
   edit `requirements.in`, then regenerate `requirements.txt` with `uv pip compile` (never by hand).

## Before pushing (all must pass)

```
ruff check .
mypy gtm && mypy --strict hooks/*.py
pytest --cov=gtm --cov=pull_capture --cov-fail-under=100
python3 scripts/quality_gate.py
```

Then run the AI review (llm-council) and link its transcript in the pull request. One pull request at a time;
the owner merges.
