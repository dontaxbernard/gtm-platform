#!/usr/bin/env bash
# Install the gtm operator CLI on your PATH by symlinking it into a bin directory.
#
#   cli/install.sh                 # links into ~/.local/bin
#   cli/install.sh --prefix DIR    # links into DIR
#   cli/install.sh --uninstall     # removes the link
set -euo pipefail

prefix="${HOME}/.local/bin"
action=install
while [ $# -gt 0 ]; do
  case "$1" in
    --prefix) [ $# -ge 2 ] || { echo "install.sh: --prefix needs a directory" >&2; exit 2; }; prefix="$2"; shift 2 ;;
    --uninstall) action=uninstall; shift ;;
    -h|--help) sed -n '2,7p' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
    *) echo "install.sh: unknown option '$1'" >&2; exit 2 ;;
  esac
done

src_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd -P)"
src="${src_dir}/gtm"
dest="${prefix}/gtm"

if [ "$action" = uninstall ]; then
  if [ -L "$dest" ] && [ "$(readlink "$dest")" = "$src" ]; then
    rm "$dest"; echo "Removed ${dest}"
  else
    echo "Nothing to remove: ${dest} is not a link to ${src}"
  fi
  exit 0
fi

command -v python3 >/dev/null || { echo "install.sh: python3 (3.11+) is required" >&2; exit 1; }
python3 -c 'import sys; sys.exit(0 if sys.version_info >= (3, 11) else 1)' \
  || { echo "install.sh: python3 is $(python3 -V 2>&1 | cut -d' ' -f2); 3.11+ is required" >&2; exit 1; }

chmod +x "$src"
mkdir -p "$prefix"
if [ -e "$dest" ] && ! { [ -L "$dest" ] && [ "$(readlink "$dest")" = "$src" ]; }; then
  echo "install.sh: ${dest} already exists and is not this CLI; remove it or use --prefix" >&2
  exit 1
fi
ln -sfn "$src" "$dest"
echo "Linked ${dest} -> ${src}"

case ":${PATH}:" in
  *":${prefix}:"*) "$dest" version ;;
  *) echo "Note: ${prefix} is not on your PATH. Add this to your shell profile:"
     echo "  export PATH=\"${prefix}:\$PATH\"" ;;
esac
