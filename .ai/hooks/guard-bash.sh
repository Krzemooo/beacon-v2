#!/usr/bin/env bash
# PreToolUse (Bash): block a few commands that bypass the repo's gates or leak secrets.
# A guardrail against honest mistakes, not a security boundary.
set -euo pipefail

cmd=$(jq -r '.tool_input.command // empty')
[ -n "$cmd" ] || exit 0

deny() {
  echo "Blocked: $1" >&2
  exit 2
}

# Patterns live in variables: ';', '|' and '&' are special inside an unquoted [[ =~ ]].
no_verify='git[[:space:]]+(commit|push)[^|;&]*--no-verify'
force_push='git[[:space:]]+push[^|;&]*([[:space:]]--force([[:space:]]|$)|[[:space:]]-f([[:space:]]|$))'
read_env='(cat|less|more|head|tail|grep|rg|bat|source)[[:space:]]+([^|;&]*[[:space:]])?(\./|/)?([A-Za-z0-9_./-]*/)?\.env([[:space:]]|$)'
pipe_to_shell='(curl|wget)[^|;&]*\|[[:space:]]*(ba)?sh'

[[ "$cmd" =~ $no_verify ]] && deny "--no-verify skips the checks in CLAUDE.md; fix the failure instead."
[[ "$cmd" =~ $force_push ]] && deny "force push is not allowed (use --force-with-lease on your own branch, with the owner's OK)."
[[ "$cmd" =~ $read_env ]] && deny ".env holds deployment secrets; read .env.example instead."
[[ "$cmd" =~ $pipe_to_shell ]] && deny "piping a download into a shell is not allowed."
exit 0
