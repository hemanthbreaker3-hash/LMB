#!/bin/sh
set -u

URL_FILE="${TUNNEL_URL_FILE:-/data/tunnel_url.txt}"
TARGET="${1:-http://lmb:8080}"
mkdir -p "$(dirname "$URL_FILE")"
: > "$URL_FILE"

cleanup() {
  exit 0
}
trap cleanup INT TERM HUP

while true; do
  cloudflared tunnel --no-autoupdate --protocol http2 --url "$TARGET" 2>&1 | while IFS= read -r line; do
    printf '%s\n' "$line" >&2
    url=$(printf '%s' "$line" | grep -oE 'https://[a-zA-Z0-9-]+\.trycloudflare\.com' | head -1 || true)
    if [ -n "$url" ]; then
      current=$(cat "$URL_FILE" 2>/dev/null || true)
      if [ "$url" != "$current" ]; then
        printf '%s' "$url" > "${URL_FILE}.tmp" && mv -f "${URL_FILE}.tmp" "$URL_FILE"
        printf 'tunnel_url: %s\n' "$url" >&2
      fi
    fi
  done
  sleep 2
done
