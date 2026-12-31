#!/usr/bin/env bash
# Exercise fallback downloads without using a real compiler or network.
set -euo pipefail
umask 077
cd "$(dirname "$0")/.."
tmp=$(mktemp -d "${TMPDIR:-/tmp}/compiler.XXXXXXXX")
tmp=$(cd "$tmp" && pwd -P)
trap 'rm -rf -- "$tmp"' EXIT
mkdir -p "$tmp"/{bin,core,fixture,home}
cp bin/with-blood "$tmp/bin"
cp core/SHA256SUMS "$tmp/core"
cd "$tmp"
export HOME="$tmp/home" XDG_CACHE_HOME="$tmp/cache" PATH="$tmp/bin:$PATH"
archive=$(awk '$2 ~ /-linux-arm64[.]tar[.]gz$/ {print $2}' core/SHA256SUMS)
printf '#!/bin/sh\necho Linux aarch64\n' >bin/uname
printf '#!/bin/sh\nexit 1\n' >bin/blood
cat >bin/curl <<'SHIM'
#!/bin/sh
set -eu
echo request >>"$HOME/count"
for output do :; done
cp "$HOME/archive" "$output"
SHIM
printf '#!/bin/sh\ntouch "$HOME/executed"\n' >fixture/blood
chmod 700 bin/* fixture/blood
tar czf "$HOME/archive" -C fixture blood
if command -v sha256sum >/dev/null; then hash=sha256sum; else hash='shasum -a 256'; fi
if bin/with-blood blood; then exit 1; fi
test ! -e "$HOME/executed"
test ! -e "$XDG_CACHE_HOME/jonkpub/blood/$archive"
printf '%s  %s\n' "$($hash "$HOME/archive" | cut -c1-64)" "$archive" >core/SHA256SUMS
bin/with-blood blood
test -f "$HOME/executed"
rm "$HOME/executed"
bin/with-blood blood
test -f "$HOME/executed"
test "$(wc -l < "$HOME/count")" -eq 2
rm "$HOME/executed"
cached="$XDG_CACHE_HOME/jonkpub/blood/$archive"
printf invalid > "$cached"
if bin/with-blood blood; then exit 1; fi
test ! -e "$HOME/executed"
bin/with-blood --fetch blood
test -f "$HOME/executed"
test "$(cat "$cached")" = invalid
rm "$HOME/executed" "$cached"
ln -s "$HOME/archive" "$cached"
if bin/with-blood blood; then exit 1; fi
test ! -e "$HOME/executed"
test "$(wc -l < "$HOME/count")" -eq 3
test -z "$(ls -A .build)"
echo 'Blood release archive reuse and checksum checks passed.'
