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
for mode in --start --show --apply; do deny "$root/bin/workspace-switchblade" "$mode"; done
deny "$root/bin/workspace-switchblade" --open status
deny python3 -I "$root/lib/workspace-launcher.py" "$HOME/switchblade" --start
[[ ! -e "$HOME/launcher-called" && ! -e "$HOME/.local" ]]
print 'Managed resident launcher hold passed'
