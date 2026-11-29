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
# `git commit -n` is the short form, alone or bundled (-an). For `git push`, -n is --dry-run.
no_verify_short='git[[:space:]]+commit[^|;&]*[[:space:]]-[aeipqsv]*n[aeimpqsv]*([[:space:]]|$)'
# --force, -f, or a "+branch" refspec. --force-with-lease does not match.
force_push='git[[:space:]]+push[^|;&]*[[:space:]](--force|-f|\+[A-Za-z0-9_./:-]+)([[:space:]]|$)'
# A command that prints or loads a file, then a path ending in .env or .env.local, with or without
# quotes. `.env.example` does not match, and neither do commands that only name the file
# (cp .env.example .env, docker compose --env-file .env).
readers='cat|less|more|head|tail|grep|rg|bat|sed|awk|cut|sort|nl|tac|diff|strings|xxd|od|base64|source|\.'
quote="[\"']?"
env_path='(\./|/)?([A-Za-z0-9_./-]*/)?\.env(\.local)?'
read_env='(^|[;&|(`[:space:]])('"$readers"')[[:space:]]+([^|;&]*[[:space:]])?'"$quote$env_path$quote"'([[:space:];&|)]|$)'
# The shell name must end there: `curl ... | sha256sum` (checking a download) is fine.
pipe_to_shell='(curl|wget)[^|;&]*\|[[:space:]]*(sudo[[:space:]]+)?(ba|z|da|k)?sh([[:space:]]|$)'

[[ "$cmd" =~ $no_verify || "$cmd" =~ $no_verify_short ]] && deny "--no-verify skips commit hooks; fix the failure instead."
[[ "$cmd" =~ $force_push ]] && deny "force push is not allowed (use --force-with-lease on your own branch, with the owner's OK)."
[[ "$cmd" =~ $read_env ]] && deny ".env holds deployment secrets; read .env.example instead."
[[ "$cmd" =~ $pipe_to_shell ]] && deny "piping a download into a shell is not allowed."
exit 0
