# gtm-platform

The GTM Brain Platform: a multi-tenant learning system that turns every outbound experiment, across clients and channels, into reusable, evidence-backed knowledge.

This repository holds:
- the Claude Code plugin **`gtm`** (skills invoked as `/gtm:<name>`, hooks, schemas);
- a private plugin marketplace (`.claude-plugin/marketplace.json`);
- the `gtm` Python package and scripts used by hooks and CI;
- the `cli/gtm` operator CLI (install it on your PATH with `cli/install.sh`);
- templates for `gtm-shared-brain`, `gtm-client-<id>` and `gtm-review`.

> Status: in development. The deterministic core (Phase 2), hooks and CLI (Phase 3) and skills (Phase 4) are complete; templates and onboarding come in Phase 5. See `CHANGELOG.md`.

## Install the plugin (operators)

```
/plugin marketplace add dontabernard-crypto/gtm-platform
/plugin install gtm@gtm-platform
```

## Install the operator CLI

```
cli/install.sh            # symlinks cli/gtm into ~/.local/bin
gtm version
gtm start <client-id>     # open Claude Code in ~/gtm/clients/gtm-client-<id> with that client's key
gtm status                # open experiments, shared-brain version gap, lesson warnings
gtm offboard <client-id>  # leaving a company: withdraw its evidence and clean up
gtm validate              # validate + index freshness + leak scan
```

## Develop

Python 3.11+.

```
python -m venv .venv && . .venv/bin/activate
pip install --require-hashes --no-deps -r requirements.txt
ruff check . && mypy gtm && pytest --cov=gtm
claude plugin validate .
```

To change dependencies, edit `requirements.in` and regenerate:

```
uv pip compile requirements.in --python-version 3.11 --generate-hashes -o requirements.txt
```

## Docs

[Architecture](docs/ARCHITECTURE.md) · [Security](docs/SECURITY.md) · [Operator guide](docs/OPERATOR_GUIDE.md) · [Admin guide](docs/ADMIN_GUIDE.md) · [RACI](docs/RACI.md) · [Implementation notes](docs/IMPLEMENTATION_NOTES.md) · [Runbooks](docs/runbooks/)
