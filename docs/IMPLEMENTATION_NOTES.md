# Implementation notes

Confirmed mechanics, deviations from the build spec, and open TODOs. Where the Claude Code or Sending docs disagree with the spec, the docs win and the deviation is logged here (spec §0.2).

## Phase 0: confirmed mechanics

TODO: plugin hooks and env vars, skill namespacing, managed settings, headless invocation of plugin skills, the Stop interactive signal, `.mcp.json` env expansion, Sending header auth.

## Phase 1: skeleton

Checked against code.claude.com/docs/en/plugins, /plugin-marketplaces and the plugin manifest reference on 2026-11-25, and validated with `claude plugin validate` (Claude Code 2.1.332).

- `.claude-plugin/plugin.json`: only `name` is required. We set `name: gtm`, so skills are invoked as `/gtm:<skill>`. Component paths are left to the default layout (`skills/<name>/SKILL.md`, `hooks/hooks.json`, `bin/`), so the manifest lists none.
- `.claude-plugin/marketplace.json`: requires `name`, `owner` (object with `name`) and `plugins`. The plugin lives at the repo root, so its entry uses `"source": "./"`. The marketplace is named `gtm-platform`, which is not reserved. Install id: `gtm@gtm-platform`.
- Version is kept in two places (`plugin.json` and the marketplace entry). CI fails if they differ, or if a `v*` tag doesn't match.
- `hooks/hooks.json` ships with an empty `hooks` object until Phase 3; skills ship as stubs until Phase 4.
- `requirements.txt` is compiled from `requirements.in` with `uv pip compile --python-version 3.11 --generate-hashes`, and verified with `pip install --require-hashes --no-deps` on Python 3.11. Hooks stay stdlib-only; the pins serve scripts, tests and CI.
- CI pins every third-party action to a full commit SHA (tag in a trailing comment) and uses `contents: read` except for the release job.

### Deviations
- None so far.

### Open TODOs
- Replace `@dontabernard-crypto` in `CODEOWNERS` with org teams once they exist (ADMIN_GUIDE).
- Acceptance test 15 evidence (plugin install from the marketplace, `/gtm:*` skills and 4 hooks in debug output) goes here.
