<!-- claude-projects-attribution: {"github_login":"dontabernard-crypto"} -->
_Requested by **Donta** · [project thread](https://claude.ai/code/project/chan_01N6BoFLnJEezNCxrM5PTKwF?thread=cmsg_01N6BoFLnJEezNCxrM5PTKwFSwGt4zj7bBtVGssoT7EpLb)_

## Root cause

PR 2 of 4 from the 17 Dec engine audit (security). (1) H4: `gtm start` put the sending-tool key in the environment of the Claude Code session, so any command that could print the environment could print the key; the audit found 16 such commands the guard let through. Blocking commands one by one could never close that, so the root fix is that the key never enters the session. (2) H3: a tool listed under `read_tools` in `client.json` ran without a prompt, so renaming a write (`start_campaign`) into that list made it run unasked; and on a Mac, `Client.json` (different case) is the same file but escaped the protected-file check. (3) M1/M2: shell routes that change files or reach the network without naming them the way the guard looked for (`perl -pi`, `sed --in-place=`, wildcards, archives, `git apply`, `find -delete`, package installs, DNS tools, gist uploads).

## What changed
- Areas/files touched:
  - Key out of the session: `cli/gtm` (`gtm mcp-headers`, run by Claude Code's `headersHelper` for a remote sending tool; `gtm sending-server`, which starts only the local sending tool `.mcp.json` names, outside the workspace and the engine, with the key in that program's environment only; `gtm start` passes only the key's fingerprint, rewrites an old `.mcp.json` and warns on a Claude Code older than 2.1.332; `env:` key references refused; `gtm key` says to restart an open session), `gtm/setup/bootstrap.py` (`.mcp.json` written the new way, `upgrade-mcp` that commits only `.mcp.json`), `hooks/common.py` and `gtm/safety/anonymize.py` (fingerprint and `find_key`, same code, a test keeps them equal).
  - Output watch: new `hooks/key_watch.py`, registered after every tool in `hooks/hooks.json`: if the key is in a tool's output it is replaced before Claude sees it and Claude stops; output too large to check is withheld; a failed check stops Claude.
  - Guard: `hooks/guard.py` (G14 finds the key by fingerprint in any input, denies commands and written files that name the helpers, `env -i`/`-u`; G9 refuses the sending tool when the key is in the environment; G4/G5 compare paths without case and protect `.githooks/`, `.claude/`, `.github/`, `.git/` and any `CLAUDE.md`; G8 asks or denies the shell routes listed above).
  - Write-named tools: `hooks/common.py` and `gtm/sending/connector.py` (`named_like_write`, same code), `gtm/setup/bootstrap.py` (`--read-tool` refuses one), `gtm/safety/validation.py` (reported).
  - Docs: CHANGELOG, README Known limitations, `docs/SECURITY.md`, `docs/YOUR_DATA.md`, `docs/IMPLEMENTATION_NOTES.md`, `docs/GETTING_STARTED.md`, `docs/OPERATOR_GUIDE.md`, `docs/ADMIN_GUIDE.md`, `docs/BUILD_REPORT.md`, `docs/runbooks/key-leak.md`, `skills/sending-tool/SKILL.md`, the council transcript in `docs/reviews/`.
- New flags / config / API surface (commands, options, config keys): `gtm mcp-headers <header> <scheme>` and `gtm sending-server <program>` (run by Claude Code, not by hand); `bootstrap.py upgrade-mcp`; session variable `GTM_SENDING_KEY_FP` replaces `GTM_SENDING_KEY`; a new PostToolUse hook `key_watch`. No config keys.
- New dependency / tool / service (name + approving owner + link) (CI: required when `requirements.in` or a workflow's actions change): none; Claude Code's own `headersHelper` and PostToolUse `updatedToolOutput` (documented at code.claude.com/docs/en/mcp and /hooks, read 18 Dec 2026). Built with llm-council (approved by the owner 2026-11-25).
- Linked issue (CI: a link to the issue or project thread, or "direct owner request"): https://claude.ai/code/project/chan_01N6BoFLnJEezNCxrM5PTKwF?thread=cmsg_01N6BoFLnJEezNCxrM5PTKwFSwGt4zj7bBtVGssoT7EpLb (the owner picked all 8 audit fixes, as 4 pull requests).

## Blast radius
- Components / services / jobs touched (guard, CLI, stats, sending bridge, digest, learning loop, offboarding, docs): guard (G4, G5, G8, G9, G10, G14), a new output hook, CLI (`start`, `key`, `connect`, two new helpers), bootstrap, validation, docs.
- Downstream consumers affected (operators, company workspaces, the shared brain): operators need Claude Code 2.1.332 or later (`gtm start` warns otherwise). A 1Password service-account token or `VAULT_TOKEN` in the environment no longer reaches the connection (Claude Code removes variables named like a credential from the helper): sign `op` in through the 1Password app, keep Vault's token in its token file. A key referenced as `env:` must move to the keychain (`gtm key <id>`). A workspace that lists a write-named tool under `read_tools` now fails validation until it is removed; the tool still works, with a prompt. Some shell commands that used to pass now ask. The shared brain is untouched.
- Stored state / config / schema changed? (migration + backfill plan if yes) (CI: "no" alone fails when schemas, migrations or templates changed): yes, each workspace's `.mcp.json`. `gtm start` rewrites the old form and commits only that file (other uncommitted work is left alone); one it can't rewrite (extra arguments or settings) is left as it was, with a warning to run `gtm connect` again. No schema change, no backfill.
- Backwards compatible? (breaks callers/configs/data?): no for three cases, each refused with a message that says what to run: `env:` key references, write-named `read_tools`, a non-standard old `.mcp.json`. Everything else upgrades on the next `gtm start`.

## How it was checked (human-verified)
- [x] New logic has at least one negative test — link (CI: a `tests/` file that exists and, when code changed, is in this diff): `tests/test_guard_hardening.py` (the audit's relabel chain; write-named and compound names; hidden edits of protected files denied; wildcards, archives, `eval` of a substitution and package installs ask; network routes and helper calls denied, also quoted, escaped, under `env -i` or in a sourced script; key found in any tool input; key in output removed and Claude stopped; oversize and failing checks; non-string `read_tools` skipped), `tests/test_cli.py` (helper refused from a session, wrong company, bad calls, `env:` refused, missing key; launcher refuses a program `.mcp.json` doesn't name, one inside the workspace, missing or broken `.mcp.json`; old Claude Code warned), `tests/test_bootstrap.py` (upgrade forms, refusals with arguments or extra settings, broken JSON, inside-workspace program, a commit that fails says how to finish, a dirty tree stays uncommitted), `tests/test_hooks.py` (G9 with the key in the environment or a malformed fingerprint).
- [x] AI review (llm-council) run — transcript (CI: a link, or the path of a transcript committed in this repository): docs/reviews/2026-12-18-audit-pr2-council.md
      - Dissent / concerns raised (CI): a written script plus `source` called the helper past the guard; `gtm start` committed the operator's unfinished work; no Claude Code version check; 1Password and Vault tokens stripped; old local servers with arguments rewritten wrongly; read tools such as `get_reply_stats` dropped; stale "key loaded" docs; `env -i` route; output not watched; a huge input could time out the hook; the local launcher started any program; "the session stops" was false (`continue: false` ends Claude's turn); a non-string `read_tools` value raised. All fixed in this pull request.
      - Concerns overruled and why (CI): moving the key behind a separate OS user or a broker (a different project; the guard is marked as a shortcut and the limit is in the README); recognizing re-encoded keys (documented limit).
- [x] Shortcuts marked as `shortcut: <limit>, <when to upgrade>` — list (CI: the full text of every `shortcut:` this diff adds, or "none"):
  - one hash per byte of text (about 0.3 s per MB); fine for tool inputs and commits, revisit if the
  - matched on the name's words only; a write tool with a neutral name ("campaign_state") still needs
  - a list of known commands and patterns, a guard against mistakes and common tricks rather than a boundary
  - output bigger than this is withheld and Claude stops, instead of being searched (about 0.3 s per MB,
- [x] Approved quality-gate answers changed with `--bless` and why (CI: required when `quality/cases/` changes): none changed.

## CI (machine-verified)
Full suite with 100% coverage, lint, type checks, the quality gate, the vendor-name check and the security scan (Bandit, Semgrep secrets, pip-audit) run on this PR. Link the run here once it finishes (optional; the Checks tab shows it too).

## Safety
- [x] Outbound actions this PR enables (or "none") (CI: "none" alone fails when the sending or guard code changed; write "none, because ..."): none, because the sending tool's actions are unchanged and every write still asks (G10); the guard change only adds asks and denies, and write-named tools now always ask. The key now reaches the sending tool through Claude Code's connection instead of the session.
- [x] Every listed action requires operator approval at runtime (CI: required unless the line above is "none"): n/a, no new outbound action.
- [x] No new scheduled job, or the new job only reads/reports/runs tests
- [x] No company data, contact data, keys or vendor names in the diff or this description (CI scans both)
- [x] Any result number in docs is marked real or simulated

## Observability
- How an operator would notice misbehavior (an error message, `gtm status`, `gtm validate`, the Friday digest, or "reuses existing X"): a key in a tool's output stops Claude with a message to close the session and rotate the key, and writes a `G14-output` audit line; `gtm start` warns on an old Claude Code or an `.mcp.json` it can't rewrite; `gtm validate` reports write-named `read_tools`; a failed connection is diagnosed with the line in `docs/runbooks/key-leak.md`.

## Rollback
- Kill switch: the engine runs no live service and has no feature flags. Its stops are the operator's yes on every sending-tool write (guard G10), the launch lock against the daily send cap, and `gtm undo` for an automated run. Name which applies, or "n/a": G10 (unchanged); this pull request adds no sending path.
- If data/state changed: after a revert, `gtm start` would no longer write the key into the session, and workspaces already rewritten would not connect the sending tool until `gtm connect` is run again for each.
- Revert plan: revert this pull request's merge commit, then run `gtm connect <id> <address or program>` for each workspace.

## Follow-up prediction
- What the next review would flag, and what was done now: a way to still read the key (helper calls, quoted names, `env -i`, sourced scripts and the output watch are tested; what's left is in Known limitations); an upgrade that breaks a workspace (each old form tested, refusals say what to run, the start goes on); real read tools lost to the verb rule (read-verb names stay reads, tested); docs claiming more than the code does (wording checked by the review, "Claude stops", not "the session stops").
- Named anti-pattern check (spam re-check, pasted key, first trial run): pasted key: this is that kind of change, and missing, malformed, rotated and leaked keys are each tested (missing key, `env:` refused, malformed fingerprint, stale fingerprint after `gtm key` documented with a restart note, key in input denied, key in output removed). First trial run: Claude Code's helper and output hook are not yet checked against a live session (said in `hooks/key_watch.py` and Known limitations).

## Hook-readiness
- Run locally before pushing (`ruff`, `mypy`, full suite, `python3 scripts/quality_gate.py`), with results: ruff clean; `mypy gtm` clean (43 files); `mypy --strict hooks/*.py` clean; full suite 2,062 collected, all passed except the vendor-name check, which needs the CI secret; 100.00% line and branch coverage; quality gate 19 of 19; plugin validate (both lines) passed; Bandit on the changed source: 0 medium or high (7 low, all in code this change didn't add).

## Council transcript and skipped items
Skipped/not-checked items and residual risk: Semgrep and gitleaks not run locally (CI runs the security scan). The coverage gate covers `gtm/` and `pull_capture/` only; `hooks/*.py` and `cli/gtm` are tested (`tests/test_guard_hardening.py`, `tests/test_hooks.py`, `tests/test_cli.py`) but not measured. Not yet checked against a live Claude Code session: the `headersHelper` connection and the output hook. Residual risk: the session runs as the operator's own user, so a command the guard doesn't recognize can still reach the keychain; the operator's yes on asked commands is a real check (README Known limitations).

## Review
Code owner who reviews and merges: @dontaxbernard (CODEOWNERS). The AI review is a second look, not an approval.

🤖 Generated with [Claude Code](https://claude.com/claude-code)

https://claude.ai/code/session_01TxzcWKfBbKhB8kv6CjTaLh
