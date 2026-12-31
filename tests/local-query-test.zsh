#!/bin/zsh -f
# Actual one-shot local query and panel wire format, no resident listener.
emulate -LR zsh
setopt errexit nounset pipefail
umask 077
root=${0:A:h:h}
ws=$root/.build/workstation
query=$root/bin/workspace-query
tmp=$(mktemp -d "${TMPDIR:-/tmp}/local-query.XXXXXXXX")
tmp=${tmp:A}
trap 'rm -r -- "$tmp" </dev/null' EXIT
export HOME="$tmp/home"
mkdir -m 700 "$HOME"
out="$tmp/result"

# Header is exactly two fields. Rows, when required, are six fields.
# Consume the entire output; no early-exiting grep pipeline.
panel_width() {
  awk -F '\t' -v minimum="$1" -v maximum="$2" '
    NR == 1 && NF != 2 {invalid=1}
    NR > 1 && NF != 6 {invalid=1}
    END {exit(invalid || NR < minimum || (maximum && NR > maximum))}
  ' "$out"
}
for name in summary card-files card-power status config health health-rollback health-dependencies toolchain toolchain-refresh; do
  print "Checking local query: $name"
  "$query" "$name" > "$out"
  case "$name" in
    summary) panel_width 1 1; grep -q '^0 open' "$out" ;;
    card-files) panel_width 1 1; [[ $(<"$out") == $'No catalog\tAdd a location' ]] ;;
    card-power) panel_width 1 1; [[ $(<"$out") == $'No hold\t0 sessions' ]] ;;
    config)
      panel_width 2 0
      awk -F '\t' '$1=="opencode" && $2=="opencode" && $6=="edit" {found=1} END{exit !found}' "$out" ;;
    health) panel_width 2 0; grep -q '^System Health' "$out" ;;
    health-rollback) panel_width 2 0; grep -q '^Rollback preview' "$out" ;;
    health-dependencies) panel_width 2 0; grep -q '^Desktop dependencies' "$out" ;;
    status|toolchain|toolchain-refresh) panel_width 2 0; grep -q '^0 open' "$out" ;;
  esac
done

# A genuinely empty home legitimately has no browse roots; verify that
# precise state rather than silently treating missing panel rows as success.
# Then add one approved synthetic browse root and validate real populated
# panel data as well.
"$ws" monitor "$root" files no no > "$out"
panel_width 1 1
[[ $(<"$out") == $'Files\tBrowse locations or type a filename' ]]
mkdir -p "$HOME/Projects/demo"
print -r -- 'synthetic local fixture' > "$HOME/Projects/demo/example.txt"
for page in health health-rollback files screenshots processes startup maintenance workspaces power dictation; do
  print "Checking local panel: $page"
  "$ws" monitor "$root" "$page" no no > "$out"
  panel_width 2 0
  if [[ $page == files ]]; then
    awk -F '\t' '$1~/^browse-0-/ && $2=="Projects" && $3=="Projects" && $4=="Folder" && $6=="go" {found=1} END{exit !found}' "$out"
  fi
done
[[ ! -e "$HOME/.local/share/workstation/service/key" &&
   ! -L "$HOME/.local/share/workstation/service/key" ]]
print 'Ten one-shot queries, ten populated panels, empty Files state, and no resident key passed'
