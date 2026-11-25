# Changelog

All notable changes to this project are documented here. The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and the project uses [Semantic Versioning](https://semver.org/).

## [Unreleased]

### Added
- Phase 3 hooks and CLI: fail-closed PreToolUse guard (G1 to G13) with an audit stream, SessionStart brain loader, workflow counter with n-gram mining, weekly review nudge, full `hooks.json` registration, and `gtm start`, `gtm status` and `gtm validate`, with stdin-fixture tests for every guard rule in every mode.
- Phase 2 deterministic core: JSON schemas, the `gtm` package (`stats`, `prereg`, `provenance`, `compliance`, `anonymize`, `index`, `efficacy`), the `validate`, `new_entry`, `snapshot`, `build_index` and `scan_leaks` scripts, and unit tests (98% line coverage on `gtm/`).
- Phase 1 skeleton: `gtm` plugin and `gtm-platform` marketplace manifests, directory layout, stub skills, empty hook registration, hashed `requirements.txt`, CI (test, lint, type-check, plugin validation, release on tag), Dependabot, CODEOWNERS, `cli/gtm` stub with `cli/install.sh`, `hooks/workflows.json` in the A2 format, and documentation stubs.
