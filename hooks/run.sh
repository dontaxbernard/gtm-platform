#!/usr/bin/env bash
# Run one hook with the engine's own Python when it has one (cli/install-customer.sh makes it), else python3.
# A session opened with plain `claude` sees the computer's python3, which can be too old for the hooks: the guard
# would then fail closed and block every tool in every folder.
root="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd -P)"
python="$root/.venv/bin/python3"
[[ -x "$python" ]] || python=python3
exec "$python" "$root/hooks/$1"
