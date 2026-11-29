#!/usr/bin/env bash
# PostToolUse (Edit|Write): this is a PUBLIC repository. Warn the model when an edited file
# contains something that looks environment-specific (private IPs, personal e-mails, key material).
set -euo pipefail

file=$(jq -r '.tool_input.file_path // empty')
[ -f "$file" ] || exit 0
case "$file" in
  *uv.lock | *package-lock.json | *.svg | *.png | *.ico | */openapi.json) exit 0 ;;
esac

hits=""
add() { hits+="$1"$'\n'; }

# RFC1918 addresses (loopback, 0.0.0.0 and documentation ranges are fine)
if m=$(grep -nE '(^|[^0-9.])(10\.[0-9]{1,3}|192\.168|172\.(1[6-9]|2[0-9]|3[01]))\.[0-9]{1,3}\.[0-9]{1,3}([^0-9]|$)' "$file" 2>/dev/null); then
  add "private IP address:"$'\n'"$m"
fi
# private key material / common token shapes
if m=$(grep -nE -- '-----BEGIN [A-Z ]*PRIVATE KEY-----|ghp_[A-Za-z0-9]{30,}|sk-[A-Za-z0-9]{32,}|AKIA[0-9A-Z]{16}' "$file" 2>/dev/null); then
  add "secret-looking token:"$'\n'"$m"
fi
# e-mail addresses other than obvious placeholders
if m=$(grep -nEi '[a-z0-9._%+-]+@[a-z0-9.-]+\.[a-z]{2,}' "$file" 2>/dev/null | grep -Eiv '@(example\.(com|org|net)|users\.noreply\.github\.com|anthropic\.com)' | grep -Eiv 'noreply|git@github\.com'); then
  add "e-mail address:"$'\n'"$m"
fi
# internal-looking hostnames
if m=$(grep -nEi '[a-z0-9-]+\.(lan|local|internal|home|corp|homelab)([^a-z]|$)' "$file" 2>/dev/null | grep -Ev '\.env\.local|settings\.local'); then
  add "internal-looking hostname:"$'\n'"$m"
fi

if [ -n "$hits" ]; then
  printf 'Public repository: %s contains environment-specific data. Replace with a BEACON_* setting or a placeholder (example.com, 127.0.0.1, <token>), or confirm it is intentional.\n%s' "$file" "$hits" >&2
  exit 2
fi
exit 0
