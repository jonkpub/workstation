#!/bin/zsh
# Managed launcher/installation is held before reading or publishing a key.
emulate -LR zsh
setopt errexit nounset pipefail
umask 077
root=${0:A:h:h}
tmp=$(mktemp -d); tmp=${tmp:A}
trap 'rm -r -- "$tmp" </dev/null' EXIT
export HOME=$tmp PATH="$tmp:$PATH"
mkdir -p "$HOME/pack"
cat > "$HOME/switchblade" <<'SH'
#!/bin/sh
touch "$HOME/launcher-called"
exit 0
SH
chmod 700 "$HOME/switchblade"
deny() { if "$@" >/dev/null 2>&1; then exit 1; fi; }
deny "$root/bin/workspace-switchblade" --apply
deny "$root/bin/workspace-pair"
deny "$root/bin/workspace-pair" "$HOME/pack"
deny python3 -I "$root/lib/workspace-plugin.py" "$HOME/switchblade" "$HOME/pack" "$HOME/dest" "$HOME/state"
print -rn -- 'aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa' > "$HOME/fixture"
deny python3 -I "$root/lib/workspace-private-key.py" --pair "$HOME/fixture" "$HOME/pack"
[[ ! -e "$HOME/launcher-called" && ! -e "$HOME/.local" && ! -e "$HOME/pack/plugin.wasm" && ! -e "$HOME/dest" ]]
print 'Managed resident pairing and installation hold passed'
