<!-- claude-projects-attribution: {"github_login":"dontabernard-crypto"} -->
_Requested by **Donta** · [project thread](https://claude.ai/code/project/chan_01N6BoFLnJEezNCxrM5PTKwF?thread=cmsg_01N6BoFLnJEezNCxrM5PTKwFST3bU2mH13JCj4rV7Gd6oi)_

## Root cause

The 100% coverage gate measured `gtm/` and one hook (`hooks/pull_capture.py`), not the safety guard or the other hooks, so the code that decides what Claude may do was the least-measured code in the engine: 90% of `hooks/` on `main` (a7db049), the guard at 95%, measured on 19 Dec with hook subprocess runs counted. Many hook tests run a hook as a real process, which the gate didn't see, so the gap was never visible in CI. The owner chose to bring `hooks/` into the gate in its own pull request. Testing every remaining line found real gaps, fixed here: a built-in tool call whose command or path wasn't text, and a Monitor call watching a WebSocket address, went through the guard unchecked; a read-write redirect (`<>`) wasn't a write; a file the guard couldn't read counted as safe to replace; and a crash or a damaged file in the plugin's data could stop the anonymizing salt or the audit chain's name from working until someone edited the file by hand.

## What changed
- Areas/files touched:
  - Coverage: `pyproject.toml` measures `gtm` and `hooks` with coverage's `patch = ["subprocess"]`; `.github/workflows/ci.yml` and `.claude/CLAUDE.md` run `pytest --cov=gtm --cov=hooks --cov-fail-under=100`. The two timing tests (`tests/test_hooks.py`) run the hook without coverage inside it (`unmeasured` in `tests/hook_helpers.py`).
  - `hooks/guard.py`: G0 refuses a built-in tool call whose command, path or text field is missing or not text (fields taken from Claude Code's tool input types, 2.1.332), in every mode; Monitor is checked on its own (a command, a WebSocket address or both) and its address is held to the web allowlist in G13; `<>` and `N<>` count as writes; `>&2`, `1>&2` and `>&-` are no longer writes to a file named `2` or `-`; G4 asks (refuses in review) before replacing a file it can't read; notebook tools are named by `notebook_path` only; dead code removed (an unused exception class, an always-true mode check, an unreachable network ask, an unreachable command check).
  - `hooks/common.py`: one helper, `kept_value`, writes the anonymizing salt and the audit writer id whole (put aside, then linked into place, or moved there on a disk without hard links), re-reads before replacing, and replaces an empty, undecodable or invalid file instead of failing on every call.
  - Tests: new `tests/test_hook_edges.py`; `tests/test_company_audit.py` (a damaged writer id is replaced, never used).
  - Docs: CHANGELOG, README (gate row, check command, Known limitations), `docs/SECURITY.md` (G0 row, with how to recover if G0 wrongly refuses after a Claude Code update), `docs/BUILD_REPORT.md`, the council transcript in `docs/reviews/`.
- New flags / config / API surface (commands, options, config keys): none. Coverage config only (`patch = ["subprocess"]`).
- New dependency / tool / service (name + approving owner + link) (CI: required when `requirements.in` or a workflow's actions change): none (coverage and pytest-cov are already pinned). Built with llm-council (approved by the owner 2026-11-25).
- Linked issue (CI: a link to the issue or project thread, or "direct owner request"): https://claude.ai/code/project/chan_01N6BoFLnJEezNCxrM5PTKwF?thread=cmsg_01N6BoFLnJEezNCxrM5PTKwFST3bU2mH13JCj4rV7Gd6oi (the owner picked "Yes, add a separate PR" on 19 Dec).

## Blast radius
- Components / services / jobs touched (guard, CLI, stats, sending bridge, digest, learning loop, offboarding, docs): guard (G0, G4, G8 parsing, G13), the hooks' shared helpers (salt, audit writer id), CI's coverage command, docs.
- Downstream consumers affected (operators, company workspaces, the shared brain): operators: a malformed tool call, a Monitor WebSocket to an address not on the allowlist, or a `<>` redirect into a protected file is now refused or asked about; nothing that Claude Code sends normally changes. A damaged writer id starts a new audit chain folder instead of asking on every call.
- Stored state / config / schema changed? (migration + backfill plan if yes) (CI: "no" alone fails when schemas, migrations or templates changed): no. An empty, undecodable or invalid salt or writer-id file in the plugin's data is replaced on first use; a valid one is kept as it is.
- Backwards compatible? (breaks callers/configs/data?): yes for every input Claude Code 2.1.332 sends.

## How it was checked (human-verified)
- [x] New logic has at least one negative test — link (CI: a `tests/` file that exists and, when code changed, is in this diff): `tests/test_hook_edges.py` (25 malformed calls, each refused as G0 in client, review and platform modes with the exact reason; the hook process refuses one with no traceback; every field a rule reads is checked by G0; Monitor WebSocket asked or refused; `<>` into a company refused in review; fd redirects; G4 on an undecodable file and a folder; nesting too deep; salt and writer id: crash-left empty file, undecodable bytes, a race, no hard links, a folder that can't be written), `tests/test_company_audit.py` (a tampered writer id is replaced, never used).
- [x] AI review (llm-council) run — transcript (CI: a link, or the path of a transcript committed in this repository): docs/reviews/2026-12-19-guard-coverage-council.md
      - Dissent / concerns raised (CI): the timing test fails on Python 3.12 once coverage runs inside the hook; `<>` passed the guard; the salt race overwrote a good salt and the shortcut understated it; an undecodable salt broke every audit line; no fallback without hard links; the writer id had the same flaws; the notebook field drift; G0's fields not checked against what Claude Code sends; no recovery path if G0 wrongly refuses; stale docs and loose assertions. All fixed in this pull request.
      - Concerns overruled and why (CI): a per-rule attack table, a mutation test and property tests of the guard (new test machinery, not a defect in this change; listed in README Known limitations); adding `skills/shared-brain/query.py` to the gate (outside the owner's ask, which was the guard; listed in Known limitations at 96%); fsync before the link (a crash now leaves no file, which is replaced safely).
- [x] Shortcuts marked as `shortcut: <limit>, <when to upgrade>` — list (CI: the full text of every `shortcut:` this diff adds, or "none"): shortcut: two hooks replacing a damaged file in the same instant can each use their own value for that one call; the file keeps one of them. Revisit if a value used once must never differ.
- [x] Approved quality-gate answers changed with `--bless` and why (CI: required when `quality/cases/` changes): n/a, no case changed.

## CI (machine-verified)
Full suite with 100% coverage, lint, type checks, the quality gate, the vendor-name check and the security scan (Bandit, Semgrep secrets, pip-audit) run on this PR. Link the run here once it finishes (optional; the Checks tab shows it too).

## Safety
- [x] Outbound actions this PR enables (or "none") (CI: "none" alone fails when the sending or guard code changed; write "none, because ..."): none, because every guard change refuses or asks about more calls, never fewer, and the helper only writes two small files in the plugin's own data folder.
- [x] Every listed action requires operator approval at runtime (CI: required unless the line above is "none"): n/a, no outbound action.
- [x] No new scheduled job, or the new job only reads/reports/runs tests
- [x] No company data, contact data, keys or vendor names in the diff or this description (CI scans both)
- [x] Any result number in docs is marked real or simulated

## Observability
- How an operator would notice misbehavior (an error message, `gtm status`, `gtm validate`, the Friday digest, or "reuses existing X"): a refused call names its rule and the field ("Malformed hook input: Bash's command is not text."), the Monitor address, or the file; `docs/SECURITY.md` says what to do for each rule. The guard's audit lines record every decision, as before.

## Rollback
- Kill switch: the engine runs no live service and has no feature flags. Its stops are the operator's yes on every sending-tool write (guard G10), the launch lock against the daily send cap, and `gtm undo` for an automated run. Name which applies, or "n/a": n/a, this pull request adds no sending path.
- If data/state changed: none to undo; a replaced salt or writer id was empty, undecodable or invalid before.
- Revert plan: revert this pull request's merge commit.

## Follow-up prediction
- What the next review would flag, and what was done now: a Claude Code update that changes a tool's input shape (G0 then refuses that tool: the fields are pinned to 2.1.332's types, a test keeps the list in step with the rules, and SECURITY.md says how to recover); a new hook file outside the gate (the gate measures the whole `hooks/` folder); coverage slowing hook timings (the timing tests measure the hook alone); "100% coverage" read as "every refusal is proven" (README Known limitations says it isn't).
- Named anti-pattern check (spam re-check, pasted key, first trial run): pasted key: the salt and writer id were tested for missing, empty, undecodable, edited and racing values, and a disk without hard links, so a second fix shouldn't be needed. First trial run: the tool inputs come from Claude Code's own types, not invented shapes, which is how the Monitor gap was found.

## Hook-readiness
- Run locally before pushing (`ruff`, `mypy`, full suite, `python3 scripts/quality_gate.py`), with results: ruff clean; `mypy gtm` clean; `mypy --strict hooks/*.py` clean (8 files); the CI command `pytest --cov=gtm --cov=hooks --cov-fail-under=100` on Python 3.11, 3.12 and 3.13 (pinned requirements): all passed on 3.13 (2,355 passed, 1 skipped); on 3.11 and 3.12 one new test whose expectation was wrong failed (fixed, then re-run green on each), 100.00% line and branch on each; the two timing tests pass on all three with coverage on; quality gate 20 of 20; plugin validate (both lines) passed; Bandit and Semgrep on the changed code: 0 findings at medium or high; pip-audit: no known vulnerabilities.

## Council transcript and skipped items
Skipped/not-checked items and residual risk: gitleaks not run locally (CI runs the security scan). Not checked in a live Claude Code session: the field list comes from Claude Code's published tool input types, not recorded live calls. Residual risk: if Claude Code changes a tool's input, G0 refuses that tool until gtm is updated (fails closed; SECURITY.md G0 row).

## Review
Code owner who reviews and merges: @dontaxbernard (CODEOWNERS). The AI review is a second look, not an approval.

🤖 Generated with [Claude Code](https://claude.com/claude-code)

https://claude.ai/code/session_01TxzcWKRbmzo6kArWT9WtdG
