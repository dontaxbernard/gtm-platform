# gtm-platform

The GTM Brain Platform: a personal, portable learning system for a GTM engineer. It turns every outbound experiment, at every company you work for, into reusable, evidence-backed knowledge, while each company's data stays with that company.

This repository holds:
- the Claude Code plugin **`gtm`** (skills invoked as `/gtm:<name>`, hooks, schemas);
- a private plugin marketplace (`.claude-plugin/marketplace.json`);
- the `gtm` Python package and scripts used by hooks and CI;
- the `cli/gtm` operator CLI (install it on your PATH with `cli/install.sh`);
- templates for your shared brain, your personal `gtm-review` home and each company's `gtm-client-<id>` workspace.

New here? Read [docs/GETTING_STARTED.md](docs/GETTING_STARTED.md), then [docs/OPERATOR_GUIDE.md](docs/OPERATOR_GUIDE.md) for day-to-day use. For employers: [docs/YOUR_DATA.md](docs/YOUR_DATA.md). How a company's campaign numbers are read: [docs/SENDING_ADAPTER.md](docs/SENDING_ADAPTER.md).

> Status: beta. Every build phase (0 to 9) is complete: the deterministic core, hooks and CLI, skills, templates with one-command onboarding and offboarding, the vendor-neutral sending-tool connector, the weekly loop (`gtm review`, the automated learning loop and Friday digest), the guides and runbooks, and end-to-end acceptance tests. It has not yet been used with a live sending tool, so check the first real import against the tool's own report. What was built and how to set it up: [docs/BUILD_REPORT.md](docs/BUILD_REPORT.md). Changes: `CHANGELOG.md`.

## Install the plugin (operators)

```
/plugin marketplace add dontaxbernard/gtm-platform
/plugin install gtm@gtm-platform
```

## Install the operator CLI

```
python3 -m venv ~/.gtm-venv && ~/.gtm-venv/bin/pip install --require-hashes --no-deps -r requirements-runtime.txt
export PATH="$HOME/.gtm-venv/bin:$PATH"   # in your shell profile: the engine's pinned packages come first
cli/install.sh                 # symlinks cli/gtm into ~/.local/bin
gtm setup                      # once: your personal home and shared brain under ~/gtm
gtm onboard <company-id>       # new company: key into your keychain, workspace, registry entry
gtm start <company-id>         # work in that company's workspace with its key loaded
gtm key <company-id>           # replace (or --remove) the company's sending-tool key
gtm connect <company-id> <url> # connect its sending tool (https address or local server path); --read-tool / --metrics-tool name report tools
gtm sync <company-id>          # update the workspace's copy of your shared brain
gtm status                     # open experiments, shared-brain version gap, lesson warnings
gtm offboard <company-id>      # leaving: withdraw its lessons, delete its key and local data, print a receipt
gtm leads check <list.csv>     # before an upload: valid/risky/invalid counts and rows to fix, nothing saved
gtm validate                   # validate + index freshness + leak scan
gtm review                     # weekly: turn shared evidence into lessons on a branch; --accept, then gtm release
gtm loop / gtm schedule        # the two automated jobs (learning loop, Friday digest); gtm undo takes a run back
```

## Develop

Python 3.11+.

```
python -m venv .venv && . .venv/bin/activate
pip install --require-hashes --no-deps -r requirements.txt
ruff check . && mypy gtm && pytest --cov=gtm
HYPOTHESIS_PROFILE=deep pytest tests/test_prop_*.py   # slower, much wider bug hunt
claude plugin validate .
```

To change dependencies, edit `requirements.in` (and `pyproject.toml` for an engine dependency) and regenerate both files. `requirements-runtime.txt` holds only what the engine needs, at the same pins:

```
uv pip compile requirements.in --python-version 3.11 --generate-hashes -o requirements.txt
uv pip compile pyproject.toml --python-version 3.11 --generate-hashes -c requirements.txt -o requirements-runtime.txt
```

## Docs

[Architecture](docs/ARCHITECTURE.md) · [Security](docs/SECURITY.md) · [Operator guide](docs/OPERATOR_GUIDE.md) · [Admin guide](docs/ADMIN_GUIDE.md) · [RACI](docs/RACI.md) · [Implementation notes](docs/IMPLEMENTATION_NOTES.md) · [Runbooks](docs/runbooks/)
