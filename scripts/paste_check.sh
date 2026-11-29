#!/bin/bash
# Manual smoke check for the hidden key question (run by hand on a Mac; CI covers the logic on Linux).
# Loads read_secret (and its helpers) straight from cli/gtm, so it always checks the shipped code. Uses no real key, saves nothing.
#   /bin/bash scripts/paste_check.sh
set -u
warn() { printf 'gtm: warning: %s\n' "$*" >&2; }
gtm="$(dirname "$0")/../cli/gtm"
eval "$(sed -n '/^drop_pasted_ahead() {/,/^}/p; /^plural_lines() {/p; /^read_secret() {/,/^}/p' "$gtm")"
echo "bash version: $BASH_VERSION (the Mac's built-in one is 3.2)"
echo "Step 1: within 8 seconds, paste these two lines together, then wait:"
echo "    hello"
echo "    world"
sleep 8
answer=""
read_secret "Step 2: type test-key-123 and press Enter (input hidden): " answer
if [[ "$answer" == test-key-123 ]]; then echo "PASS: it used what you typed, not the pasted lines."
else echo "FAIL: it read something else (${#answer} characters)."; exit 1; fi
