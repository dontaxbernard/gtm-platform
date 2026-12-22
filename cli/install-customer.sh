#!/usr/bin/env bash
# Install or update the GTM engine on a customer's computer, from the package folder this file is in.
#
#   cli/install-customer.sh        # installs into ~/gtm/gtm-platform; run a newer package's copy to update
#
# It checks what the engine needs, builds the new copy completely, and only then swaps it in. The copy it replaces
# stays next to it as gtm-platform.previous. Company workspaces, keys and lessons live elsewhere and are not touched.
# It never uses sudo and never edits your shell settings.
set -euo pipefail

die() { printf 'install: %s\n' "$*" >&2; exit 1; }
say() { printf 'install: %s\n' "$*"; }

case "${1:-}" in
  "") ;;
  -h|--help) sed -n '2,8p' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
  *) die "unknown option '$1' (this command takes none)" ;;
esac

src="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd -P)"
home="${GTM_HOME:-$HOME/gtm}"
dest="$home/gtm-platform"

case "$(uname -s)" in
  Darwin|Linux) ;;
  *) die "the engine runs on macOS and Linux only" ;;
esac
[[ ! -e "$src/.git" ]] || die "this is a developer's copy, not a customer package; use cli/install.sh"
[[ ! -e "$dest/.git" ]] || die "$dest is a developer's copy; move it aside first"
[[ "$src" != "$(cd "$dest" 2>/dev/null && pwd -P)" ]] || die "this is the installed copy; run the installer from the new package's folder"

# Homebrew and python.org put python3.x here, and a new terminal may not have them on its PATH yet.
export PATH="$PATH:/opt/homebrew/bin:/usr/local/bin"
version_of() { sed -n 's/^ *"version": "\(.*\)".*$/\1/p' "$1/.claude-plugin/plugin.json" 2>/dev/null || true; }
git --version >/dev/null 2>&1 || die "git is missing. On a Mac run: xcode-select --install   On Linux install the git package. Then run this again"
[[ -n "$(git -C / config user.name)" && -n "$(git -C / config user.email)" ]] || die 'git does not know who you are. Run these two with your own details, then run this again:
  git config --global user.name "Jane Smith"
  git config --global user.email "jane@example.com"'
[[ "$(uname -s)" != Linux ]] || command -v secret-tool >/dev/null \
  || die "secret-tool, which keeps your API key safe, is missing. Install it (Debian or Ubuntu: libsecret-tools) and run this again"
python=""
# The versions CI tests come first. A Mac has Apple's old python3 first on its PATH, so newer ones are asked for by name.
# shortcut: names up to python3.15, add the next one when it is released.
for name in python3.13 python3.12 python3.11 python3.14 python3.15 python3; do
  if command -v "$name" >/dev/null && "$name" -c 'import sys; sys.exit(sys.version_info < (3, 11))' 2>/dev/null; then
    python="$name"; break
  fi
done
[[ -n "$python" ]] || die "Python 3.11 or later is missing. Install 3.13 from https://www.python.org/downloads/ and run this again"
command -v claude >/dev/null || die "Claude Code is missing. Install it, sign in once with your own account, and run this again"
found="$(claude --version 2>/dev/null | grep -oE '[0-9]+\.[0-9]+\.[0-9]+' | head -1)" || true
"$python" -c 'import sys; v = sys.argv[1]; sys.exit(not v or tuple(map(int, v.split("."))) < (2, 1, 332))' "$found" \
  || die "Claude Code 2.1.332 or later is needed (found: ${found:-unknown}). Run: claude update"

mkdir -p "$home"
staged="$(mktemp -d "$home/.gtm-platform.XXXXXX")"
trap 'rm -rf "$staged"' EXIT
say "copying the engine and its packages (needs the internet)"
cp -R "$src/." "$staged/"
"$python" -m venv "$staged/.venv" \
  || die "could not create the engine's Python folder (on Debian or Ubuntu, install python3-venv); nothing was changed"
"$staged/.venv/bin/python3" -m pip install --quiet --disable-pip-version-check --require-hashes --no-deps \
  -r "$staged/requirements-runtime.txt" || die "could not install the engine's packages; nothing was changed. Check the internet connection and run this again"
chmod 755 "$staged"

# After a stop between two moves $dest is missing and .previous is kept: running this again finishes the job.
if [[ -e "$dest" && "$(version_of "$dest")" == "$(version_of "$staged")" ]]; then
  # The same version again, such as after a failed last step: .previous must stay the version before it.
  mv "$dest" "$staged.replaced"
  mv "$staged" "$dest"
  rm -rf "$staged.replaced"
elif [[ -e "$dest" ]]; then
  rm -rf "$dest.previous"
  mv "$dest" "$dest.previous"
  mv "$staged" "$dest"
else
  mv "$staged" "$dest"
fi
trap - EXIT

# Its own Python goes first: the computer's plain python3 may be an older one than the version found above.
PATH="$dest/.venv/bin:$PATH" "$dest/cli/install.sh" || die "the engine is in $dest, but its gtm command could not be linked: see the message above, fix it, and run this again"
{ claude plugin marketplace add "$dest" && claude plugin install gtm@gtm-platform; } >/dev/null \
  || die "the engine is in $dest, but Claude Code did not accept its plugin: see the message above, then run this again"
say "done: gtm $("$dest/cli/gtm" version | cut -d' ' -f2) in $dest"
say "next, in a new terminal: gtm setup, then gtm onboard bluebird, with your own short name ($dest/docs/CUSTOMER_GUIDE.md)"
