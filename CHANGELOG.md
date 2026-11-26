# Changelog

All notable changes to this project are documented here. The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and the project uses [Semantic Versioning](https://semver.org/).

## [Unreleased]

### Changed
- The platform is vendor-neutral. The sending tool is one MCP server named `sending`, connected with the new `gtm connect <id> <mcp-url>` (or `gtm onboard --mcp-url`) with a configurable auth header and scheme; its key is `GTM_SENDING_KEY`, stored as `gtm-sending-<id>` and referenced by `connectors.sending.secret_ref`; the skill is `/gtm:sending-tool`; reply and meeting definitions come from the shared brain's measurement standard. No vendor is named anywhere, and `tests/test_neutrality.py` keeps it that way.

### Security
- The guard no longer guesses what a sending-tool call does from its name (a tool such as `get_or_create_contact` used to run without a prompt). Only tools a workspace declares in `connectors.sending.read_tools` run unprompted; every other call asks the operator. Names may be written bare or as Claude Code shows them (`mcp__sending__<tool>`).

### Added
- Phase 6 sending connector, contract `sending/1`: a per-company adapter (`connectors/sending.json`, schema `sending-adapter`) maps any sending tool's output onto the contract's counters; `scripts/sending_import.py metrics` turns a pull into a sealed snapshot stamped with the adapter version, and `sending_import.py sequence` captures a sequence as a draft playbook with its bodies, rolled back if validation finds any new problem. The adapter is a guarded control file and is checked by `validate.py`.
- Phase 5 templates and company lifecycle: shared-brain seed (config, ten-family taxonomy, banned tactics, ICP rubric, offer and messaging matrix, measurement standard, outbound compliance guide), company workspace and personal home templates, `bootstrap.py`, `gtm/registry.py`, `gtm/release.py`, and one-command `gtm setup`, `gtm onboard`, `gtm key`, `gtm sync` and `gtm offboard` (evidence withdrawn by default, keychain key and local data deleted, removal receipt). Secret references accept `keychain:`; registry entries record `client_ref`. New docs: getting started, a data summary for employers, and the offboarding runbook.
- Phase 4 skills: `shared-brain` (with `query.py`), `client-brain`, `experiment`, `sending-tool`, `friday-review` (with the `report.json` contract and review-log template), `crystallize`, `new-client` and `offboard-client`, adapted for personal use across employers with opt-in lesson sharing; `gtm/promotion.py`, offboarding evidence removal (`scripts/offboard_evidence.py`) and `gtm offboard`.
- Phase 3 hooks and CLI: fail-closed PreToolUse guard (G1 to G13) with an audit stream, SessionStart brain loader, workflow counter with n-gram mining, weekly review nudge, full `hooks.json` registration, and `gtm start`, `gtm status` and `gtm validate`, with stdin-fixture tests for every guard rule in every mode.
- Phase 2 deterministic core: JSON schemas, the `gtm` package (`stats`, `prereg`, `provenance`, `compliance`, `anonymize`, `index`, `efficacy`), the `validate`, `new_entry`, `snapshot`, `build_index` and `scan_leaks` scripts, and unit tests (98% line coverage on `gtm/`).
- Phase 1 skeleton: `gtm` plugin and `gtm-platform` marketplace manifests, directory layout, stub skills, empty hook registration, hashed `requirements.txt`, CI (test, lint, type-check, plugin validation, release on tag), Dependabot, CODEOWNERS, `cli/gtm` stub with `cli/install.sh`, `hooks/workflows.json` in the A2 format, and documentation stubs.
