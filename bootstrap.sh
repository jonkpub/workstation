#!/usr/bin/env bash
# The CLI can also be built directly with bin/build-core --fetch.
set -euo pipefail
root=$(cd "$(dirname "$0")" && pwd -P)
cd "$root"
case ${1:---preview} in
  --preview) install=no ;;
  --apply) install=yes ;;
  *) echo 'Usage: bash bootstrap.sh [--preview|--apply]' >&2; exit 2 ;;
esac
(( $# <= 1 )) || exit 2
case "$(uname -sm)" in
  'Linux aarch64'|'Linux arm64') echo 'ARM64 Linux uses the terminal; the systemd user service is optional.' ;;
  'Linux x86_64'|'Darwin arm64') echo 'The terminal is the default. Install Switchblade separately if wanted.' ;;
  *) echo 'Unsupported Blood build platform' >&2; exit 1 ;;
esac
echo 'Requires Git, Zsh, SQLite, Perl, Python 3, curl and Clang 16+. Missing Blood is fetched for this build only.'
if [[ $install == yes ]]; then
  exec bin/workspace setup --host --apply
fi
echo 'Preview only. Use bash bootstrap.sh --apply to build and link the commands in ~/.local/bin.'
