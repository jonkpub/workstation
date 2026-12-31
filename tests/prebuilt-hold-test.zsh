#!/bin/zsh -f
# The package verifier is exercised separately. An old but integrity-verified
# native executable must not gain command links via the new wrapper.
emulate -LR zsh
setopt errexit nounset pipefail
umask 077
root=${0:A:h:h}
tmp=$(mktemp -d); tmp=${tmp:A}
trap 'rm -r -- "$tmp" </dev/null' EXIT
export HOME="$tmp/home" PATH="$tmp/tools:$PATH"
fixture="$tmp/package"
mkdir -p "$HOME" "$tmp/tools" "$fixture"/{bin,lib,.build}
cp "$root/bin/workspace" "$fixture/bin/"
cp "$root/lib"/{private_files,command_links}.py "$fixture/lib/"
# Stand-in verifier only: native_package.py's own tests cover exact receipts.
print 'import sys; sys.exit(0 if sys.argv[1:]==["--verify"] else 99)' > "$fixture/lib/native_package.py"
for tool in sqlite3 clang cc blood thorn; do
  printf '#!/bin/sh\ntouch "$HOME/unexpected"\nexit 99\n' > "$tmp/tools/$tool"
  chmod 700 "$tmp/tools/$tool"
done
for name in dev-stack refresh-system-map agent-context agent-exchange new-agent-project; do
  printf '#!/bin/sh\nexit 99\n' > "$fixture/bin/$name"
  chmod 700 "$fixture/bin/$name"
done
cat > "$fixture/.build/workstation" <<'SH'
#!/bin/sh
case "$1" in
  traversal-policy) echo fixture ;;
  local-query-policy) exit 0 ;; # Legacy binary silently accepts unknown command.
  *) touch "$HOME/unexpected"; exit 99 ;;
esac
SH
chmod 700 "$fixture/.build/workstation"
"$fixture/bin/workspace" setup --prebuilt > "$tmp/preview"
[[ ! -e "$HOME/.local" ]]
if "$fixture/bin/workspace" setup --prebuilt --apply > "$tmp/out" 2>"$tmp/err"; then exit 1; fi
grep -Fq 'Prebuilt package predates resident transport hold' "$tmp/err"
[[ ! -e "$HOME/.local" && ! -e "$HOME/unexpected" ]]
print 'Old verified prebuilt cannot activate resident-era command links'
