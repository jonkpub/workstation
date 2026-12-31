#!/bin/zsh
emulate -LR zsh
setopt errexit nounset pipefail
umask 077
cd "${0:A:h:h}"
scratch=$(mktemp -d "${TMPDIR:-/tmp}/XXXXXX")
cleanup() {
  if [[ -s $scratch/pid ]]; then kill "$(<"$scratch/pid")" 2>/dev/null || :; fi
  rm -r -- "$scratch" </dev/null
}
trap cleanup EXIT
export HOME=${scratch:A}
export PATH="$HOME:$PATH"
bin/workspace dashboard >/dev/null
for view in files power health; do bin/workspace dashboard --tab "$view" >/dev/null; done
if bin/workspace switchblade --open status; then exit 1; fi
if bin/workspace switchblade --unknown; then exit 1; fi
bin/dev-stack doctor --json | grep -F '"conflicts":[]' >/dev/null
bin/dev-stack provision --json | grep -F '"applied":false' >/dev/null
if bin/dev-stack resolve --apply fake; then exit 1; fi >/dev/null 2>&1
for id in bogus-0 transfuse transfuse-0 bleed bleed-0 $'blood-0\nbogus'; do
  if bin/workspace-action queue "install/$id"; then exit 1; fi
done
for app in transfuse bleed; do
  .build/workstation monitor "$PWD" integrations no no |
    awk -F '\t' -v app="$app" '$1 == app && $3 == "workspace apps --only " app && NF == 6 && !$6 { found=1 } END {exit !found}'
done
[[ ! -e $HOME/.local/share/workstation/activity ]]
if bin/workspace-pair; then exit 1; fi
[[ ! -e "$HOME/.local/share/workstation/service/key" ]]
if (( EUID != 0 )); then
  mkdir -p "$HOME/.local/share"
  chmod 555 "$HOME/.local/share"
  if bin/workspace setup --apply --no-sync --no-switchblade > "$HOME/check" 2>&1; then exit 1; fi
  chmod 755 "$HOME/.local/share"
  grep -q 'Cannot write .*local/share' "$HOME/check"
fi
print 'Desktop local CLI and resident hold passed'
