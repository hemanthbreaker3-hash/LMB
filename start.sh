#!/usr/bin/env bash
set -Eeuo pipefail
APP_DIR="$(cd -- "$(dirname -- "$(readlink -f "$0")")" && pwd)"
cd "$APP_DIR"

# Align web port across PaaS providers (Heroku, Koyeb, Render, Railway, Cloud Run).
if [[ -n "${PORT:-}" && -z "${BASE_URL_PORT:-}" ]]; then
  export BASE_URL_PORT="$PORT"
fi
export BASE_URL_PORT="${BASE_URL_PORT:-8080}"

# Ensure cbgram SQLite session files have a stable, writable location & Rust core is active.
export CBGRAM_SESSION_DIR="${CBGRAM_SESSION_DIR:-${WZGRAM_SESSION_DIR:-$APP_DIR/.sessions}}"
export CBGRAM_RUST_CORE="${CBGRAM_RUST_CORE:-1}"
export CBGRAM_UVLOOP="${CBGRAM_UVLOOP:-1}"
export CBGRAM_MAX_CONCURRENT="${CBGRAM_MAX_CONCURRENT:-1024}"
export CBGRAM_WORKERS="${CBGRAM_WORKERS:-256}"
export BOT_THREAD_POOL_SIZE="${BOT_THREAD_POOL_SIZE:-256}"
mkdir -p "$CBGRAM_SESSION_DIR"
chmod 700 "$CBGRAM_SESSION_DIR" 2>/dev/null || true

# Shared Cloudflare quick-tunnel URL file (read by tunnel_monitor.py).
if [[ -z "${TUNNEL_URL_FILE:-}" ]]; then
  if [[ -d /data && -w /data ]]; then
    export TUNNEL_URL_FILE="/data/tunnel_url.txt"
  else
    export TUNNEL_URL_FILE="$APP_DIR/.tunnel_url.txt"
  fi
fi

# Start cloudflared before the bot (unless disabled by a sidecar container) and capture the fresh trycloudflare URL.
CF_PID=""
CF_WATCH_PID=""
cleanup_tunnel() {
  [[ -n "$CF_WATCH_PID" ]] && kill "$CF_WATCH_PID" 2>/dev/null || true
  [[ -n "$CF_PID" ]] && kill "$CF_PID" 2>/dev/null || true
}
trap cleanup_tunnel EXIT INT TERM

if [[ "${CLOUDFLARED_AUTO:-1}" == "1" ]] && command -v cloudflared >/dev/null 2>&1; then
  CF_LOG="/tmp/lmb_cloudflared_$$.log"
  : > "$CF_LOG"
  rm -f "$TUNNEL_URL_FILE" 2>/dev/null || true
  cloudflared tunnel --no-autoupdate --protocol http2 --url "http://127.0.0.1:${BASE_URL_PORT}" >"$CF_LOG" 2>&1 &
  CF_PID=$!

  CF_URL=""
  for _ in $(seq 1 40); do
    CF_URL="$(grep -oE 'https://[a-zA-Z0-9-]+\.trycloudflare\.com' "$CF_LOG" 2>/dev/null | head -1 || true)"
    if [[ -n "$CF_URL" ]]; then
      break
    fi
    sleep 0.5
  done

  if [[ -n "$CF_URL" ]]; then
    printf '%s' "$CF_URL" > "$TUNNEL_URL_FILE"
    export BASE_URL="$CF_URL"
    printf 'Cloudflare Try URL (BASE_URL): %s\n' "$CF_URL"
  fi

  # Keep TUNNEL_URL_FILE updated if cloudflared reconnects with a new URL.
  (
    last="$CF_URL"
    while kill -0 "$CF_PID" 2>/dev/null; do
      cur="$(grep -oE 'https://[a-zA-Z0-9-]+\.trycloudflare\.com' "$CF_LOG" 2>/dev/null | tail -1 || true)"
      if [[ -n "$cur" && "$cur" != "$last" ]]; then
        printf '%s' "$cur" > "$TUNNEL_URL_FILE"
        last="$cur"
      fi
      sleep 5
    done
  ) &
  CF_WATCH_PID=$!
elif [[ -s "$TUNNEL_URL_FILE" ]]; then
  CF_URL="$(tr -d '\r\n' < "$TUNNEL_URL_FILE" 2>/dev/null || true)"
  if [[ -n "$CF_URL" ]]; then
    export BASE_URL="$CF_URL"
    printf 'Loaded Tunnel URL (BASE_URL): %s\n' "$CF_URL"
  fi
fi

# VPS installs use ./venv; container images install into /wzvenv.
PYTHON=""
for candidate in \
  "$APP_DIR/venv/bin/python" \
  "$APP_DIR/.venv/bin/python" \
  "/wzvenv/bin/python"; do
  if [[ -x "$candidate" ]]; then
    PYTHON="$candidate"
    break
  fi
done

if [[ -z "$PYTHON" ]]; then
  if [[ -f "$APP_DIR/deploy.vps" && -z "${DYNO:-}" && -z "${PORT:-}" && -z "${KOYEB_SERVICE_NAME:-}" && -z "${RENDER:-}" ]]; then
    echo "ERROR: venv/bin/python is missing. Run ./deploy.vps to prepare the VPS environment." >&2
    exit 1
  fi
  PYTHON="$(command -v python3 || command -v python || true)"
fi
if [[ -z "$PYTHON" || ! -x "$PYTHON" ]]; then
  echo "ERROR: No usable Python interpreter found. Check the build logs." >&2
  exit 1
fi

export PYTHONUNBUFFERED=1
printf 'Starting LMB with Python: %s\n' "$PYTHON"
"$PYTHON" -u -m bot "$@"
