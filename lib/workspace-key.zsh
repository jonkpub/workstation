# Legacy service credentials are held. No path probes or reads are permitted.
workspace_key() {
  emulate -L zsh
  # Avoid retaining any inherited value in the caller's scope.
  unset secret 2>/dev/null || return 1
  print -u2 'Resident transport held: legacy credential access disabled.'
  return 1
}
