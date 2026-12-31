#!/bin/zsh
emulate -LR zsh
setopt errexit nounset pipefail
cd "${0:A:h:h}"
scratch=$(mktemp -d)
trap 'rm -r -- "$scratch" </dev/null' EXIT
export HOME=${scratch:A} PATH="$scratch:$PATH"
cat >"$scratch/uname" <<'SH'
#!/bin/sh
case "$1" in
  -s) echo Linux ;;
  -m) echo "$TEST_ARCH" ;;
  -sm) echo "Linux $TEST_ARCH" ;;
  *) exit 2 ;;
esac
SH
chmod +x "$scratch/uname"
print '#!/bin/sh\nexit 90' > "$scratch/thorn"
chmod +x "$scratch/thorn"
for arch in aarch64 arm64; do
  plan=$(TEST_ARCH=$arch bash bootstrap.sh --preview)
  [[ $plan == *'ARM64 Linux uses the terminal'* && $plan == *'systemd user service'* ]]
  plan=$(TEST_ARCH=$arch bin/workspace setup)
  [[ $plan == *'service and planner (host)'* ]]
  if TEST_ARCH=$arch bin/build-stack core; then exit 1; fi
done
[[ $(TEST_ARCH=x86_64 bash bootstrap.sh --preview) == *'Install Switchblade'* ]]
[[ ! -e "$HOME/dotfiles" ]]
[[ ! -e "$HOME/.local" ]]
if TEST_ARCH=aarch64 bash bootstrap.sh --unexpected; then exit 1; fi
if TEST_ARCH=aarch64 bash bootstrap.sh --preview --apply; then exit 1; fi
[[ ! -e "$HOME/.local" ]]
# Reject missing Python before any build or install.
mkdir -p "$scratch/checkout/bin"
cp bin/{workspace,workspace-switchblade} "$scratch/checkout/bin/"
for tool in git sqlite3 perl curl; do ln -s "$scratch/uname" "$scratch/$tool"; done
for entry in workspace workspace-switchblade; do
  args=(--apply)
  if [[ $entry == workspace ]]; then args=(setup --host --no-sync --switchblade --apply); fi
  if TEST_ARCH=x86_64 PATH="$scratch" "$scratch/checkout/bin/$entry" "${args[@]}" >"$scratch/check" 2>&1; then exit 1; fi
  grep -Fq 'Missing python3' "$scratch/check"
  [[ ! -e "$scratch/checkout/.build" && ! -e "$HOME/.local" ]]
done
print 'Desktop Python prerequisites passed'
