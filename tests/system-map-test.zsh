#!/bin/zsh -f
# Use only a synthetic, fully tracked policy and a private HOME.
emulate -LR zsh
setopt errexit nounset pipefail
umask 077
ROOT=${0:A:h:h}
tmp=$(mktemp -d)
TEMP_ROOT=${tmp:A}
trap 'rm -rf -- "$TEMP_ROOT"' EXIT
test_home="$TEMP_ROOT/home with spaces"
src=$test_home/dotfiles
fail() { print -u2 -- "FAIL: $*"; exit 1; }
assert_missing() { [[ ! -e "$1" && ! -L "$1" ]] || fail "expected missing: $1"; }
mkdir -p "$src/config/workstation" "$src/profiles/common/git" "$test_home/.config/dotfiles/git"
touch "$src/AGENTS.md" "$src/profiles/common/git/.gitconfig"
ln -s "$src/profiles/common/git/.gitconfig" "$test_home/.config/dotfiles/git/portable.gitconfig"
git -C "$src" init -q
for item in organization principles git-workflow project-lifecycle machine-roles safety agent-integrations agent-exchange; do
  print "### Sample $item" > "$src/config/workstation/$item.md"
done
git -C "$src" add -A
HOME="$test_home" "$ROOT/bin/refresh-system-map" --check >"$TEMP_ROOT/dry-run.out"
assert_missing "$test_home/.local"
HOME="$test_home" "$ROOT/bin/refresh-system-map" --apply >/dev/null
grep -Fq '### Sample organization' "$test_home/.local/share/workstation/SYSTEM_MAP.md"
grep -Fq "$src/config/workstation/git-workflow.md" "$test_home/.local/share/workstation/SYSTEM_MAP.md"
grep -Fq "MKDIR   $test_home/.local/share/workstation" "$TEMP_ROOT/dry-run.out" || fail "dry run did not plan workstation directory"
grep -Fq "CHMOD   700 $test_home/.local/share/workstation" "$TEMP_ROOT/dry-run.out" || fail "dry run did not plan workstation permissions"
grep -Fq "CREATE  $test_home/.local/share/workstation/SYSTEM_MAP.md" "$TEMP_ROOT/dry-run.out" || fail "dry run did not plan map creation"
[[ -f "$test_home/.local/share/workstation/SYSTEM_MAP.md" ]] || fail "expected refreshed system map"
grep -Fq '<!-- managed-by: dotfiles-system-map-v1 -->' "$test_home/.local/share/workstation/SYSTEM_MAP.md" || fail "missing system-map ownership marker"
grep -Fq '## Organization policy' "$test_home/.local/share/workstation/SYSTEM_MAP.md" || fail "missing organization policy section"
if SENTINEL_WORKSTATION_SECRET='do-not-render-this-value' HOME="$test_home" DOTFILES_SOURCE_DIR="$src" zsh "$ROOT/bin/refresh-system-map" --apply >/dev/null; then
  if rg -Fq 'do-not-render-this-value' "$test_home/.local/share/workstation/SYSTEM_MAP.md"; then
    fail "system map rendered an environment secret sentinel"
  fi
else
  fail "system-map refresh failed during secret-sentinel check"
fi
map_directory="$test_home/.local/share/workstation"
HOME="$test_home" DOTFILES_SOURCE_DIR="$src" zsh "$ROOT/bin/refresh-system-map" --check >"$TEMP_ROOT/refresh-existing-check.out"
grep -Fq "REFRESH $test_home/.local/share/workstation/SYSTEM_MAP.md" "$TEMP_ROOT/refresh-existing-check.out" || fail "existing map preflight did not report refresh"
if grep -Fq 'CHMOD   700' "$TEMP_ROOT/refresh-existing-check.out"; then
  fail "existing map preflight planned an unnecessary mode change"
fi
chmod 755 "$map_directory"
HOME="$test_home" DOTFILES_SOURCE_DIR="$src" zsh "$ROOT/bin/refresh-system-map" --apply >"$TEMP_ROOT/refresh-existing-dir.out"
if stat -f '%Lp' "$map_directory" >/dev/null 2>&1; then
  map_mode="$(stat -f '%Lp' "$map_directory")"
else
  map_mode="$(stat -c '%a' "$map_directory")"
fi
if [[ "$map_mode" != '755' ]]; then
  fail "refresh changed permissions on an existing map directory"
fi

foreign_map_home="$TEMP_ROOT/foreign-map-home"
mkdir -p -- "$foreign_map_home/.local/share/workstation"
print -- '# a user-owned map' >"$foreign_map_home/.local/share/workstation/SYSTEM_MAP.md"
if HOME="$foreign_map_home" DOTFILES_SOURCE_DIR="$src" zsh "$ROOT/bin/refresh-system-map" --apply >"$TEMP_ROOT/foreign-map.out" 2>&1; then
  fail "expected foreign map rejection"
fi
grep -Fq '# a user-owned map' "$foreign_map_home/.local/share/workstation/SYSTEM_MAP.md" || fail "foreign map was changed"
assert_missing "$foreign_map_home/AGENTS.md"
grep -Fq 'non-owned system map' "$TEMP_ROOT/foreign-map.out" || fail "missing foreign-map rejection"

legacy_map_home="$TEMP_ROOT/legacy-map-home"
legacy_map="$legacy_map_home/.local/share/workstation/SYSTEM_MAP.md"
mkdir -p -- "${legacy_map:h}"
{
  print '# System Map'
  print 'Map scope: local, private, and safe for ordinary agent context.'
  print '## Current workstation'
  print '## File and project placement'
  print '## Working rules'
  print '## Refresh policy'
} >"$legacy_map"
if HOME="$legacy_map_home" DOTFILES_SOURCE_DIR="$src" zsh "$ROOT/bin/refresh-system-map" --check >"$TEMP_ROOT/legacy-check.out" 2>&1; then
  fail "expected ordinary refresh to reject legacy map"
fi
HOME="$legacy_map_home" DOTFILES_SOURCE_DIR="$src" zsh "$ROOT/bin/refresh-system-map" --adopt-legacy >"$TEMP_ROOT/legacy-adopt.out"
grep -Fq '<!-- managed-by: dotfiles-system-map-v1 -->' "$legacy_map" || fail "legacy adoption did not add marker"
grep -Fq '## Refresh policy' "$legacy_map" || fail "legacy adoption did not preserve content"
grep -Fq 'ADOPT ' "$TEMP_ROOT/legacy-adopt.out" || fail "legacy adoption did not report action"
if HOME="$test_home" DOTFILES_SOURCE_DIR="$src" zsh "$ROOT/bin/refresh-system-map" --bogus >"$TEMP_ROOT/refresh-bogus.out" 2>&1; then
  fail "expected refresher argument rejection"
fi
grep -Fq 'unknown option' "$TEMP_ROOT/refresh-bogus.out" || fail "missing refresher argument rejection"
# Private map publication rejects hardlinks and untrusted writable ancestors.
shared_home="$TEMP_ROOT/shared-map-home"
mkdir -p "$shared_home/.local/share/workstation"
chmod 777 "$shared_home/.local"
if HOME="$shared_home" DOTFILES_SOURCE_DIR="$src" zsh "$ROOT/bin/refresh-system-map" --apply >"$TEMP_ROOT/shared-map.out" 2>&1; then
  fail 'expected writable ancestor refusal'
fi
assert_missing "$shared_home/.local/share/workstation/SYSTEM_MAP.md"
chmod 700 "$shared_home/.local"
map_sentinel="$TEMP_ROOT/map-sentinel.md"
print -- '<!-- managed-by: dotfiles-system-map-v1 -->' >"$map_sentinel"
print -- '# original sentinel' >>"$map_sentinel"
cp "$map_sentinel" "$TEMP_ROOT/map-original.md"
ln "$map_sentinel" "$shared_home/.local/share/workstation/SYSTEM_MAP.md"
if HOME="$shared_home" DOTFILES_SOURCE_DIR="$src" zsh "$ROOT/bin/refresh-system-map" --apply >"$TEMP_ROOT/hard-map.out" 2>&1; then
  fail 'expected hardlinked map refusal'
fi
cmp -s "$map_sentinel" "$TEMP_ROOT/map-original.md" || fail 'hardlinked map modified sentinel'

print -- 'system map checks: PASS'
