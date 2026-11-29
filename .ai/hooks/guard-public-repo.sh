#!/usr/bin/env bash
# PostToolUse (Edit|Write): this is a PUBLIC repository. Warn the model when the text it just wrote
# looks environment-specific (private IPs, personal e-mails, key material, internal hostnames).
# Only the written text is scanned, not the whole file: a placeholder that already sits in a test
# must not raise the alarm on every later edit of that file.
set -euo pipefail

input=$(cat)
file=$(jq -r '.tool_input.file_path // empty' <<<"$input")
[ -n "$file" ] || exit 0
case "$file" in
  *uv.lock | *package-lock.json | *.svg | *.png | *.ico | */openapi.json) exit 0 ;;
esac

# Only files that can be committed: inside the repository and not git-ignored.
root="${CLAUDE_PROJECT_DIR:-$(git rev-parse --show-toplevel)}"
case "$file" in
  "$root"/*) ;;
  *) exit 0 ;;
esac
if git -C "$root" check-ignore -q "$file" 2>/dev/null; then
  exit 0
fi

# Write sends `content`, Edit `new_string`, MultiEdit a list of edits.
text=$(jq -r '.tool_input | [.content, .new_string, ((.edits // [])[] | .new_string)]
              | map(select(. != null)) | join("\n")' <<<"$input")
[ -n "$text" ] || exit 0

hits=""
add() { hits+="$1"$'\n'; }

# RFC1918 addresses (loopback, 0.0.0.0 and documentation ranges are fine)
if m=$(grep -E '(^|[^0-9.])(10\.[0-9]{1,3}|192\.168|172\.(1[6-9]|2[0-9]|3[01]))\.[0-9]{1,3}\.[0-9]{1,3}([^0-9]|$)' <<<"$text"); then
  add "private IP address:"$'\n'"$m"
fi
# private key material / common token shapes
if m=$(grep -E -- '-----BEGIN [A-Z ]*PRIVATE KEY-----|ghp_[A-Za-z0-9]{30,}|sk-[A-Za-z0-9]{32,}|AKIA[0-9A-Z]{16}' <<<"$text"); then
  add "secret-looking token:"$'\n'"$m"
fi
# e-mail addresses, except the reserved placeholder domains (RFC 2606) and no-reply senders
if m=$(grep -Eio '[a-z0-9._%+-]+@[a-z0-9.-]+\.[a-z]{2,}' <<<"$text" |
  grep -Eiv '@([a-z0-9-]+\.)*example\.(com|org|net)$|\.(invalid|test|example)$|^git@|noreply|@anthropic\.com$'); then
  add "e-mail address:"$'\n'"$m"
fi
# internal-looking hostnames; a call or a longer identifier (Path.home(), log.local_zone) is not one
if m=$(grep -Eio '(^|[^a-z0-9_.-])[a-z0-9-]+(\.[a-z0-9-]+)*\.(lan|local|internal|home|corp|homelab)([^a-z0-9_(-]|$)' <<<"$text" |
  grep -Eiv '(^|[^a-z])(self|cls|this)\.|\.env\.local|settings\.local'); then
  add "internal-looking hostname:"$'\n'"$m"
fi

if [ -n "$hits" ]; then
  printf 'Public repository: the text just written to %s looks environment-specific. Replace it with a BEACON_* setting or a placeholder (example.com, 127.0.0.1, <token>), or confirm it is intentional.\n%s' "$file" "$hits" >&2
  exit 2
fi
exit 0
