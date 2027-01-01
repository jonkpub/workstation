#!/usr/bin/env bash
# Smoke-test the exact archive in a clean account before making it available.
set -euo pipefail
umask 077
out=$(cd "$1" && pwd -P)
work=$(mktemp -d "$(cd "${TMPDIR:-/tmp}" && pwd -P)/native.XXXXXXXX")
trap 'rm -rf -- "$work"' EXIT
export HOME="$work/home" XDG_CONFIG_HOME="$work/home/.config" XDG_CACHE_HOME="$work/home/.cache"
export XDG_DATA_HOME="$work/home/.local/share" XDG_STATE_HOME="$work/home/.local/state"
mkdir "$HOME" "$work/guard"
# Fail the test even if a compiler or download attempt was caught and ignored.
for name in clang cc blood thorn curl; do
  printf '#!/bin/sh\ntouch "$HOME/unexpected"\nexit 93\n' > "$work/guard/$name"
  chmod 700 "$work/guard/$name"
done
export PATH="$HOME/.local/bin:$work/guard:$PATH"
cd "$out"
set -- *.tar.gz
[[ $# == 1 && -f $1 ]]
if command -v sha256sum >/dev/null; then sha256sum -c "$1.sha256"; else shasum -a 256 -c "$1.sha256"; fi
tar xzf "$1" -C "$work"
cd "$work/${1%.tar.gz}"
bin/workspace setup --prebuilt
test ! -e "$HOME/.local"
bin/workspace setup --prebuilt --apply
if [[ $(uname -sm) == 'Darwin arm64' ]]; then
  # Exercise the packaged observation library without launching a workload
  # or needing any particular amount of free space on the runner.
  [[ $(workspace run --reap) == '{"live": 0, "retained_bytes": 0}' ]]
  test ! -e "$HOME/Library/Caches/org.jonkpub.workstation"
  test ! -e "$HOME/.local/state/workstation-scratch-admission-v1"
fi
workspace configs --json >/dev/null
bin/workspace-query summary >/dev/null
python3 -I tests/reveal-service.py
workspace setup --unlink --apply
test ! -L "$HOME/.local/bin/workspace"
[[ ! -e $HOME/unexpected && ! -e $HOME/.local/share/workstation/service ]]
echo 'Prebuilt installation and command rollback passed.'
