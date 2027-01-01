#!/usr/bin/env bash
set -Eeuo pipefail
APP_DIR="$(cd -- "$(dirname -- "$(readlink -f "$0")")" && pwd)"
cd "$APP_DIR"
export PATH="$HOME/.local/bin:$APP_DIR/bin:$PATH"

# Align web port across PaaS providers and shell `export port=...` / `export PORT=...`.
if [[ -z "${PORT:-}" && -n "${port:-}" ]]; then
  export PORT="$port"
fi
if [[ -n "${PORT:-}" && -z "${BASE_URL_PORT:-}" ]]; then
  export BASE_URL_PORT="$PORT"
fi
if [[ -z "${BASE_URL_PORT:-}" && -n "${base_url_port:-}" ]]; then
  export BASE_URL_PORT="$base_url_port"
fi
export BASE_URL_PORT="${BASE_URL_PORT:-8080}"
export PORT="${PORT:-$BASE_URL_PORT}"
export port="${port:-$PORT}"

# Ensure cbgram SQLite session files have a stable, writable location & Rust core is active.
export CBGRAM_SESSION_DIR="${CBGRAM_SESSION_DIR:-${WZGRAM_SESSION_DIR:-$APP_DIR/.sessions}}"
export CBGRAM_RUST_CORE="${CBGRAM_RUST_CORE:-1}"
export CBGRAM_RUST_AUTH="${CBGRAM_RUST_AUTH:-1}"
export CBGRAM_UVLOOP="${CBGRAM_UVLOOP:-1}"
export CBGRAM_NATIVE_TL="${CBGRAM_NATIVE_TL:-1}"
export CBGRAM_PIPELINE="${CBGRAM_PIPELINE:-1}"
export CBGRAM_PIPELINE_CONNS="${CBGRAM_PIPELINE_CONNS:-8}"
export CBGRAM_PIPELINE_SOCKETS="${CBGRAM_PIPELINE_SOCKETS:-8}"
export CBGRAM_PIPELINE_PREFETCH="${CBGRAM_PIPELINE_PREFETCH:-16}"
export CBGRAM_PIPELINE_BLOCK_MIB="${CBGRAM_PIPELINE_BLOCK_MIB:-4}"
export CBGRAM_DL_PARALLEL="${CBGRAM_DL_PARALLEL:-1}"
export CBGRAM_DL_ADAPTIVE="${CBGRAM_DL_ADAPTIVE:-1}"
export CBGRAM_WARM_DCS="${CBGRAM_WARM_DCS:-1}"
export CBGRAM_SLOW_START="${CBGRAM_SLOW_START:-1}"
export CBGRAM_SOCKET_BUFFER="${CBGRAM_SOCKET_BUFFER:-4194304}"
export CBCRYPTO_MAX_SOCKETS="${CBCRYPTO_MAX_SOCKETS:-16}"
export CBCRYPTO_MIN_CONNS="${CBCRYPTO_MIN_CONNS:-4}"
# Adaptive VPS resource tuning: full MTProto speed without overloading CPU/RAM
_VPS_CPUS="$(nproc 2>/dev/null || echo 2)"
_VPS_RAM_MB="$(awk '/MemTotal:/ {printf "%d", $2/1024}' /proc/meminfo 2>/dev/null || echo 2048)"
if (( _VPS_CPUS <= 2 || _VPS_RAM_MB <= 2560 )); then
  _DEF_CONC=12; _DEF_WORKERS=24; _DEF_THREADS=64; _DEF_PIPE_T=4
elif (( _VPS_CPUS <= 4 || _VPS_RAM_MB <= 5120 )); then
  _DEF_CONC=20; _DEF_WORKERS=40; _DEF_THREADS=96; _DEF_PIPE_T=6
else
  _DEF_CONC=32; _DEF_WORKERS=64; _DEF_THREADS=128; _DEF_PIPE_T=8
fi
export CBGRAM_PIPELINE_THREADS="${CBGRAM_PIPELINE_THREADS:-$_DEF_PIPE_T}"
export CBGRAM_MAX_CONCURRENT="${CBGRAM_MAX_CONCURRENT:-$_DEF_CONC}"
export CBGRAM_WORKERS="${CBGRAM_WORKERS:-$_DEF_WORKERS}"
export CBGRAM_UPLOAD_WORKERS_BOT="${CBGRAM_UPLOAD_WORKERS_BOT:-8}"
export CBGRAM_UPLOAD_WORKERS_USER="${CBGRAM_UPLOAD_WORKERS_USER:-12}"
export CBGRAM_UPLOAD_WORKERS_PREMIUM="${CBGRAM_UPLOAD_WORKERS_PREMIUM:-16}"
export CBGRAM_UPLOAD_POOL_BOT="${CBGRAM_UPLOAD_POOL_BOT:-4}"
export CBGRAM_UPLOAD_POOL_USER="${CBGRAM_UPLOAD_POOL_USER:-8}"
export CBGRAM_UPLOAD_POOL_PREMIUM="${CBGRAM_UPLOAD_POOL_PREMIUM:-12}"
export CBGRAM_DL_WORKERS_BOT="${CBGRAM_DL_WORKERS_BOT:-8}"
export CBGRAM_DL_WORKERS_USER="${CBGRAM_DL_WORKERS_USER:-16}"
export CBGRAM_DL_WORKERS_PREMIUM="${CBGRAM_DL_WORKERS_PREMIUM:-24}"
export CBGRAM_DL_POOL_BOT="${CBGRAM_DL_POOL_BOT:-4}"
export CBGRAM_DL_POOL_USER="${CBGRAM_DL_POOL_USER:-8}"
export CBGRAM_DL_POOL_PREMIUM="${CBGRAM_DL_POOL_PREMIUM:-12}"
export BOT_THREAD_POOL_SIZE="${BOT_THREAD_POOL_SIZE:-$_DEF_THREADS}"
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
  [[ -n "${CF_LOG:-}" ]] && rm -f "$CF_LOG" 2>/dev/null || true
}
trap cleanup_tunnel EXIT INT TERM

if [[ "${CLOUDFLARED_AUTO:-1}" == "1" ]] && ! command -v cloudflared >/dev/null 2>&1 && command -v curl >/dev/null 2>&1; then
  CF_ARCH=""
  case "$(uname -m || true)" in
    x86_64|amd64) CF_ARCH="amd64" ;;
    aarch64|arm64) CF_ARCH="arm64" ;;
  esac
  if [[ -n "$CF_ARCH" ]]; then
    mkdir -p "$HOME/.local/bin"
    curl -fsSL "https://github.com/cloudflare/cloudflared/releases/latest/download/cloudflared-linux-${CF_ARCH}" -o "$HOME/.local/bin/cloudflared" && \
      chmod +x "$HOME/.local/bin/cloudflared" || rm -f "$HOME/.local/bin/cloudflared"
  fi
fi

if [[ "${CLOUDFLARED_AUTO:-1}" == "1" ]] && command -v cloudflared >/dev/null 2>&1; then
  CF_LOG="/tmp/lmb_cloudflared_$$.log"
  : > "$CF_LOG"
  rm -f "$TUNNEL_URL_FILE" 2>/dev/null || true
  cloudflared tunnel --no-autoupdate --protocol http2 --url "http://127.0.0.1:${BASE_URL_PORT}" >"$CF_LOG" 2>&1 &
  CF_PID=$!

  CF_URL=""
  for _ in $(seq 1 60); do
    CF_URL="$(grep -oE 'https://[a-zA-Z0-9-]+\.trycloudflare\.com' "$CF_LOG" 2>/dev/null | head -1 || true)"
    if [[ -n "$CF_URL" ]]; then
      break
    fi
    sleep 0.5
  done

  if [[ -n "$CF_URL" ]]; then
    printf '%s' "$CF_URL" > "$TUNNEL_URL_FILE"
    if [[ -z "${BASE_URL:-}" || "${BASE_URL:-}" == *"trycloudflare.com"* ]]; then
      export BASE_URL="$CF_URL"
      printf 'Cloudflare Try URL (BASE_URL): %s\n' "$CF_URL"
    else
      printf 'Cloudflare Try URL ready (%s); keeping custom BASE_URL: %s\n' "$CF_URL" "$BASE_URL"
    fi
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
  if [[ -n "$CF_URL" && ( -z "${BASE_URL:-}" || "${BASE_URL:-}" == *"trycloudflare.com"* ) ]]; then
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
if [[ "${AUTO_UPDATE:-0}" =~ ^(1|true|True|TRUE|yes|YES)$ ]] && [[ -f "$APP_DIR/update.py" ]]; then
  printf 'Running auto-update (update.py)...\n'
  "$PYTHON" "$APP_DIR/update.py" || printf 'WARN: update.py failed; continuing startup.\n' >&2
fi
printf 'Starting LMB with Python: %s\n' "$PYTHON"
"$PYTHON" -u -m bot "$@"
