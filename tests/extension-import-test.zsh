#!/bin/zsh -f
emulate -LR zsh
setopt errexit nounset pipefail
umask 077
repo=${0:A:h:h}
tmp=$(mktemp -d "$repo/.import-test.XXXXXXXX")
trap 'rm -rf -- "$tmp"' EXIT
export HOME=$tmp/home
root="$tmp/other checkout"
source="$tmp/offline build"
mkdir -p "$HOME" "$root"/{bin,lib} "$source"
cp "$repo/bin/workspace" "$root/bin/"
cp "$repo/lib"/{private_files.py,workspace_pair.py,workspace-import.py} "$root/lib/"
# The stand-in manifest is reviewed only in this disposable fixture.
print "test manifest" > "$source/switchblade.toml"
sha() { perl -MDigest::SHA -e 'print Digest::SHA->new(256)->addfile(\*STDIN)->hexdigest' < "$1"; }
MANIFEST=$(sha "$source/switchblade.toml") perl -pi -e 's/^MANIFEST = "[0-9a-f]{64}"/MANIFEST = "$ENV{MANIFEST}"/' "$root/lib/workspace-import.py"
function generate() {
  printf '\0asm\1\0\0\0%s%s' "$1" ${(r:64::~:)${:-DOTFILES_LOCAL_KEY_V1}} > "$source/switchblade-template.wasm"
  print "v1.2.3 ${(l:40::a:)${:-a}} $(sha "$source/switchblade-template.wasm")" > "$source/switchblade-sdk"
}
import_template() { "$root/bin/workspace" switchblade --import "$source" "$@"; }
reject() { if "$@" >/dev/null 2>&1; then print -u2 'Unexpected import success'; exit 1; fi; }
generate one
ln -s "$source" "$tmp/redirect"
reject "$root/bin/workspace" switchblade --import "$tmp/redirect"
print corrupt >> "$source/switchblade-template.wasm"
reject import_template
generate one
ln "$source/switchblade-sdk" "$tmp/copy"
reject import_template
rm "$tmp/copy"
[[ ! -e $root/.build ]]
import_template
import_template
active=$root/.build/switchblade
diff -r "$source" "$active"
generate two
reject import_template
print tampered >> "$source/switchblade.toml"
reject import_template --replace
cp "$active/switchblade.toml" "$source/"
import_template --replace
diff -r "$source" "$active"
generate one
diff -r "$source" "$root"/.build/switchblade.previous-*
[[ ! -e "$HOME/.config" && ! -e "$HOME/.local" ]]
print 'Unpaired extension import and recovery passed'
