# AI review (llm-council) of the no-send workflow check, 4 Dec 2026

One full round: five AI advisors, five anonymous peer reviews and an AI chairman (5 of 5, 5 of 5, chairman finished). Summarized; this is an AI review, not a human approval. Copied from the owner's project files so the pull request can link evidence that lives in the repository.

Original ask (the owner, decision card): fix the two real gaps from an outside "bulletproof" review in one pull request: (a) don't count soft bounces toward the bounce guardrail, (b) enforce "no scheduled job sends email" mechanically.

## Framed question

Is this pull request correct and complete enough to merge with zero follow-up pull requests, and what would the next reviewer flag? Context given: the engine never sends; a separate sending tool does, and the engine reads per-arm counts through a declared adapter. Guardrails stop a test above 3% bounces of contacted. Only the learning loop and the Friday digest run on their own, on the operator's computer. The pilot's sending tool reports one bounce total. The only CI secret is `GTM_BANNED_DIGESTS`. The first draft mapped only hard bounces to `bounces` and checked scheduled workflows for unpinned actions, write permissions, mail programs, the engine CLI and non-localhost URLs.

## Advisors (A = Executor, B = Contrarian, C = Outsider, D = Expansionist, E = First Principles)

- **A:** mergeable after four edits: a negated push condition (`!(github.event_name == 'push')`) was treated as push-only and skipped every check; only `schedule` was checked, not `workflow_run` or `repository_dispatch`; a workflow with no `permissions:` passed although its token would get the repository default; the docs claimed "any address but localhost" while the check only reads `http(s)://` text and `sonarqube.yml` already uses a scheme-less `curl` and `docker run`. Called the bounce change sound.
- **B:** not ready. The bounce contract stops tests late: a provider deferring a sender it no longer trusts reports soft bounces, which is the damage the 3% stop exists for, and some tools never turn a soft bounce hard; counting them as delivered also inflates the denominator of the other guardrails. Checker holes: self-hosted `runs-on`, `workflow_run`, `container:`/`services:`, `vars.`, the negated push test, ways to call the CLI (`FOO=1 gtm`, `bash -c`, backticks, `env gtm`, `python -mgtm`), scheme-less hosts. The docs overclaimed.
- **C:** not ready. The same bypasses; the localhost URL branch wasn't exercised; the guide test unpacked exactly two JSON blocks; the bounce change is unrelated work with no migration note.
- **D:** mergeable; extras: test every JSON example in `docs/`, check the local launchd/crontab job, an optional soft-bounce warning counter, reuse the check as a commit hook.
- **E:** two pull requests stapled together. The bounce half changes nothing for the pilot and weakens the guardrail, and its text contradicted itself; cut it. The workflow half is the right problem; the secret allowlist carries the load. Fix the negated push test and `workflow_run`.

## Peer reviews

- Strongest: A (two reviewers: grounded in the real workflows, a fix for each hole) and B (three reviewers: defects in both halves). Biggest blind spot: D (all five).
- Missed by all advisors: `${{ github.token }}` bypassed the secret allowlist; the check can approve itself, since one pull request could widen its allowlists (the gate is a required check plus owner review); `shell: python {0}` and step `env:`/`with:` were not read; the first draft's test with 400 of 500 soft bounces encoded the failure as correct; Docker images are pulled by tag; the adapter mapping isn't frozen per test.

## Chairman

Revert the hard-only bounce rule (count every bounce) and keep the guide drift test. Keep the workflow check with these fixes, each with a negative test: strict push-only parsing; `workflow_run` and `repository_dispatch` treated as unattended; explicit read-only permissions required; refuse `container`/`services`, non-GitHub-hosted runners and `vars`; refuse the GitHub token; refuse non-bash shells and read step `env`/`with`; test `http://localhost`; make every claim match what is checked and say the hard gate needs a required check plus owner review. Record as scope: remaining CLI-regex evasions, scheme-less hosts, Docker images by tag, the local scheduled job, freezing the adapter mapping, testing every docs JSON block.

## What was done

All of the chairman's fixes were applied. One overruled: manual "Run workflow" (`workflow_dispatch`) runs are not treated as unattended, because the owner starts them; `docs/CI_CD.md` says so. `CODEOWNERS` now also names `gtm/safety/workflows.py`. The scope items are in the shortcut note at the top of the module, the README's Known limitations and `docs/CI_CD.md`.
