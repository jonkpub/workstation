#!/bin/zsh
emulate -LR zsh
setopt errexit nounset pipefail
umask 077
root=${0:A:h:h}
tmp=$(mktemp -d "${TMPDIR:-/tmp}/XXXXXX")
export HOME=${tmp:A} PATH="${tmp:A}:$PATH"
unset SWITCHBLADE_CONTROL_SOCK
cleanup() {
  if [[ -s $tmp/pid ]]; then kill "$(<"$tmp/pid")" 2>/dev/null || :; fi
  chmod 700 "$HOME/Projects/sub" || :
  rm -r -- "$tmp" </dev/null
}
trap cleanup EXIT
panel() { "$root/bin/workspace" reveal --text "$@"; }
deny() { if "$@" >/dev/null 2>&1; then print -u2 'Expected denial'; exit 1; fi; }
token() { print -rn -- "$1" | od -An -tx1 | tr -d ' \n'; }
mkdir -p "$HOME/Projects/sub" "$HOME/Downloads"
name="Café 'one' [2].md"
rel=Projects/sub/$name
file=$HOME/$rel
print 'No automatic preview' > "$file"
touch "$HOME/Projects/sub/.hidden" "$HOME/Projects/key.pem" "$HOME/Downloads/ok"
ln -s "$HOME/Downloads" "$HOME/Projects/alias"
p=$(panel "$file")
[[ $p == Files$'\t'Projects/sub$'\n'"browse-0-$(token "$rel")"$'\t'"$name"$'\t'"$rel"$'\tSelected\t'* ]]
[[ $p != *'No automatic preview'* && $p != *'.hidden'* ]]
[[ $(panel --items Projects/sub) == Files$'\tProjects\n'*$'\tSelected\tBrowse this folder\tgo'* ]]
[[ $(panel --folders "$HOME/Projects/sub/") == Files$'\tProjects/sub\n'* ]]
[[ $(panel "$file" "$file" Downloads/ok) == 'Reveal'$'\t2 selected locations\n'* ]]
# Dotfiles grants refer to the profile, never the workstation sources.
deny panel "$root/core/main.blood"
mkdir -p "$HOME/dotfiles/docs"
print fixture > "$HOME/dotfiles/docs/example.md"
[[ $(panel "$HOME/dotfiles/docs/example.md") == Files$'\tdotfiles/docs\n'* ]]
rm "$HOME/dotfiles/docs/example.md"
rmdir "$HOME/dotfiles/docs" "$HOME/dotfiles"
deny panel --folders "$file"
for bad in /etc/passwd "$HOME" 'Projects/alias/ok' 'Projects/../Downloads/ok' \
  'Projects//sub' 'Projects/key.pem' 'Projects/sub/.hidden' "$HOME-x/Projects" \
  'file://elsewhere/Projects' $'Projects/\n' '' 'Projects/deleted'; do
  deny panel "$file" "$bad"
done
ln "$file" "$HOME/Downloads/hard"
deny panel "$file"
unlink "$HOME/Downloads/hard"
chmod 000 "$HOME/Projects/sub"
deny panel "$file"
chmod 700 "$HOME/Projects/sub"
many=()
repeat 17; do many+=("$file"); done
deny panel "${many[@]}"
"$root/bin/workspace" feature files off >/dev/null
deny panel "$file"
"$root/bin/workspace" feature files on >/dev/null

# A fake successful listener cannot receive the operation or cause a launch.
cat > "$HOME/curl" <<'SH'
#!/bin/sh
touch "$HOME/network-called"
echo queued
SH
cat > "$HOME/switchblade" <<'SH'
#!/bin/sh
touch "$HOME/launcher-called"
echo received
SH
chmod 700 "$HOME"/{curl,switchblade}
deny "$root/bin/workspace" reveal "$file"
deny "$root/bin/workspace" reveal --listen
[[ ! -e "$HOME/network-called" && ! -e "$HOME/launcher-called" ]]
print 'External text Reveal and resident transport hold passed'
