#!/bin/zsh -f
emulate -LR zsh
setopt errexit nounset pipefail
umask 077
root=${0:A:h:h}
tmp=$(mktemp -d)
trap 'rm -rf -- "$tmp"' EXIT
export HOME=${tmp:A}
mkdir -p "$HOME/dotfiles/profiles/common/git" "$HOME/.config/dotfiles/git"
gitfile=$HOME/dotfiles/profiles/common/git/.gitconfig
print '[core]' > "$gitfile"
settings() { "$root/bin/workspace" configs --json; }
query() { "$root/.build/workstation" monitor "$root" config-file no no "$1"; }
if query git >/dev/null 2>&1; then exit 1; fi
[[ $(query hex) == "$root/config/desktop/hex.txt" ]]
ln -s "$gitfile" "$HOME/.config/dotfiles/git/portable.gitconfig"
[[ $(query git) == "$gitfile" ]]
settings | python3 -I -c 'import json,sys; assert any(c["title"]=="git" and c["badge"]=="Linked" for c in json.load(sys.stdin))'
# Old dotfiles grants must remain rooted at HOME/dotfiles, never the service checkout.
mkdir -p "$HOME/dotfiles/docs"
print hello > "$HOME/dotfiles/docs/only-in-profile.txt"
arg=$(printf 'dotfiles/docs' | od -An -tx1 | tr -d ' \n')
"$root/.build/workstation" monitor "$root" "browse-0-$arg" no no | grep -Fq 'only-in-profile.txt'
mv "$HOME/dotfiles" "$HOME/other"
ln -s "$HOME/other" "$HOME/dotfiles"
if query git >/dev/null 2>&1; then exit 1; fi
if "$root/.build/workstation" monitor "$root" "browse-0-$arg" no no >/dev/null 2>&1; then exit 1; fi
print 'Standalone configuration and dotfiles location checks passed'
