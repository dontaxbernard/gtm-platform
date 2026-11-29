# Build tools (not shipped)

Tools used to build and review the engine. None of them is part of the engine, and none goes into a company workspace, a company repo, `templates/`, `skills/` or anything an operator installs. This list is kept current: edit it in place when a tool or pin changes.

Bumping a pin needs a new commit SHA, a fresh read of the tool's source at that commit and the owner's approval. The vendor-neutral rule (D24 in IMPLEMENTATION_NOTES.md) is about the email sending tool, so naming a build tool here doesn't break it.

## Pinned

### Elephant-Goldfish Model (EGM)
A Claude Code plugin for design review: reviewers read a plan or design fresh, without the earlier conversation. From Google's `elephant-goldfish-model` repo, Apache-2.0. Approved by the owner 2026-11-29.

- Pin: release `v0.1.1`, commit `dea7761de06ce5b51c177ebb9bba0469f24af5a4`.
- Read at that commit: only Markdown skills and reviewer prompts; no code, no packages, no telemetry, no MCP server, no hooks. Its skills still direct Claude to read files and start reviewer subagents.
- Scope: installed `--scope local` from the engine repo, so it loads only in sessions inside the engine repo, never in a company repo. The setting goes in `.claude/settings.local.json`, which git ignores.

Install. Clone it outside the engine repo, into a fixed folder:

```sh
git clone https://github.com/google/elephant-goldfish-model.git ~/build-tools/elephant-goldfish-model
```

```sh
git -C ~/build-tools/elephant-goldfish-model checkout dea7761de06ce5b51c177ebb9bba0469f24af5a4
```

Then, from inside the engine repo folder:

```sh
claude plugin marketplace add ~/build-tools/elephant-goldfish-model --scope local
```

```sh
claude plugin install egm@egm --scope local
```

(`egm@egm` means the plugin `egm` from the marketplace `egm`.)

Check. This must print `dea7761de06ce5b51c177ebb9bba0469f24af5a4`:

```sh
git -C ~/build-tools/elephant-goldfish-model rev-parse HEAD
```

If it prints anything else, run the checkout step again. Never `git pull` in that folder: the plugin is read from it, so a pull moves the pin. Deleting the folder breaks the install.

Remove:

```sh
claude plugin uninstall egm@egm --scope local
```

Use: `/egm:egm-review <plan.md>` on a plan or design before code is written, and `/egm:egm-drift-report docs/` to find docs that no longer match the code. The Council still reviews every code branch before its PR.

## Not pinned yet
- llm-council skill (Council reviews before every PR)
- ponytail skill guidance (smallest-change rules), read from a clone
- superpowers plugin (build environment only)
- Claude Code CLI
