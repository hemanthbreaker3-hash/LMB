#!/bin/bash
export PATH="/usr/local/bin:/usr/bin:/bin:/usr/local/sbin:/usr/sbin:/sbin:${HOME:-/root}/.local/bin:${PATH:-}"

VARNO=""
for _cand in /usr/local/bin/varno /usr/bin/varno "${HOME:-/root}/.local/bin/varno" "$(command -v "$1" 2>/dev/null || true)" "$(command -v varno 2>/dev/null || true)"; do
    if [ -n "$_cand" ] && [ -x "$_cand" ] && "$_cand" --version >/dev/null 2>&1; then
        VARNO="$_cand"
        break
    fi
done

if [ -z "$VARNO" ]; then
    echo "setpkgs: varno missing or not executable; installing latest Varno release..." >&2
    _ARCH="$(uname -m)"
    case "$_ARCH" in
        x86_64)  _VARNO_ARCH="amd64" ;;
        aarch64) _VARNO_ARCH="arm64" ;;
        *)       _VARNO_ARCH="" ;;
    esac
    if [ -n "$_VARNO_ARCH" ] && command -v curl >/dev/null 2>&1; then
        _TMP_V="$(mktemp -d)"
        if curl -fsSL "https://github.com/DownloaderZone/Varno/releases/latest/download/varno-linux-${_VARNO_ARCH}.tar.gz" -o "$_TMP_V/varno.tar.gz" && \
           tar -xzf "$_TMP_V/varno.tar.gz" -C "$_TMP_V"; then
            _VSRC="$(find "$_TMP_V" -type f -name 'varno' | head -n 1)"
            if [ -n "$_VSRC" ]; then
                if [ "$(id -u)" -eq 0 ]; then
                    install -m 0755 "$_VSRC" /usr/local/bin/varno && VARNO=/usr/local/bin/varno
                else
                    mkdir -p "${HOME:-/root}/.local/bin"
                    install -m 0755 "$_VSRC" "${HOME:-/root}/.local/bin/varno" && VARNO="${HOME:-/root}/.local/bin/varno"
                fi
            fi
        fi
        rm -rf "$_TMP_V"
    fi
fi

if [ -z "$VARNO" ]; then
    echo "setpkgs: ERROR: no working varno binary found (PATH=$PATH)" >&2
    ls -la /usr/local/bin/varno* /usr/bin/varno* "${HOME:-/root}/.local/bin/varno"* >&2 2>/dev/null || true
    exit 1
fi

SERVICE_CORES=${2:-}
CPU_LIMIT=${3:-20}
SABNZBDPLUS=${4:-}
if [ -n "$SABNZBDPLUS" ]; then
    for _cand in /usr/bin/sabnzbdplus /usr/local/bin/sabnzbdplus "$(command -v "$SABNZBDPLUS" 2>/dev/null || true)"; do
        if [ -n "$_cand" ] && [ -x "$_cand" ]; then
            SABNZBDPLUS="$_cand"
            break
        fi
    done
fi

if [ -n "$SERVICE_CORES" ] && ! taskset -c "$SERVICE_CORES" true 2>/dev/null; then
    echo "setpkgs: cpus $SERVICE_CORES not usable here, pinning disabled" >&2
    SERVICE_CORES=""
fi

if [ -n "$SERVICE_CORES" ]; then
    VARNO_CMD="taskset -c $SERVICE_CORES $VARNO"
    SAB_CMD="taskset -c $SERVICE_CORES cpulimit -l $CPU_LIMIT -- $SABNZBDPLUS"
else
    VARNO_CMD="$VARNO"
    SAB_CMD="cpulimit -l $CPU_LIMIT -- $SABNZBDPLUS"
fi

# Varno requires VARNO_RPC_SECRET in environment when --enable-rpc is set.
if [ -z "${VARNO_RPC_SECRET:-}" ]; then
    if [ -f /tmp/.varno_rpc_secret ]; then
        VARNO_RPC_SECRET="$(tr -d '[:space:]' < /tmp/.varno_rpc_secret)"
    else
        VARNO_RPC_SECRET="$(head -c 24 /dev/urandom | od -An -tx1 | tr -d ' \n')"
        umask 077
        printf '%s\n' "$VARNO_RPC_SECRET" > /tmp/.varno_rpc_secret
    fi
fi
export VARNO_RPC_SECRET

_RAM_MB="$(awk '/MemTotal:/ {printf "%d", $2/1024}' /proc/meminfo 2>/dev/null || echo 2048)"
if [ "$_RAM_MB" -le 2560 ]; then
    _VARNO_CACHE="32M"
elif [ "$_RAM_MB" -le 5120 ]; then
    _VARNO_CACHE="64M"
else
    _VARNO_CACHE="128M"
fi

# Stop any stale varno instance listening on 6800 before starting cleanly
if pkill -x varno >/dev/null 2>&1; then sleep 0.3; fi

if ! $VARNO_CMD \
    --no-conf=true \
    --daemon=true \
    --enable-rpc=true \
    --rpc-listen-port=6800 \
    --max-concurrent-downloads=8 \
    --max-connection-per-server=16 \
    --split=16 \
    --min-split-size=4M \
    --piece-length=1M \
    --max-overall-download-limit=0 \
    --max-download-limit=0 \
    --continue=true \
    --auto-file-renaming=true \
    --allow-overwrite=true \
    --user-agent="Wget/1.12" \
    --http-accept-gzip=true \
    --max-tries=30 \
    --disable-ipv6=false \
    --connect-timeout=30 \
    --timeout=60 \
    --retry-wait=5 \
    --file-allocation=none \
    --disk-cache=$_VARNO_CACHE \
    --check-integrity=true \
    --quiet=true \
    --summary-interval=0; then
    echo "setpkgs: ERROR: varno daemon exited with non-zero status" >&2
    exit 1
fi

VARNO_READY=0
for _ in $(seq 1 30); do
    if command -v ss >/dev/null 2>&1; then
        if ss -ltnH 'sport = :6800' 2>/dev/null | grep -q .; then
            VARNO_READY=1
            break
        fi
    elif command -v curl >/dev/null 2>&1 && curl -sS --max-time 1 http://127.0.0.1:6800/jsonrpc >/dev/null 2>&1; then
        VARNO_READY=1
        break
    fi
    sleep 1
done

if [ "$VARNO_READY" -ne 1 ]; then
    echo "setpkgs: ERROR: varno RPC did not start on 127.0.0.1:6800" >&2
    pgrep -a -f '[v]arno' >&2 || true
    if command -v ss >/dev/null 2>&1; then
        ss -ltnp 2>/dev/null | grep ':6800' >&2 || true
    fi
    exit 1
fi
echo "setpkgs: varno RPC is listening on 127.0.0.1:6800" >&2

if command -v "$VARNO" >/dev/null 2>&1; then
    echo "setpkgs: $("$VARNO" --version 2>/dev/null | head -n 1)" >&2
fi

if [ -n "$SABNZBDPLUS" ]; then
    if pkill -f '[s]abnzbdplus' >/dev/null 2>&1; then sleep 0.3; fi
    echo "setpkgs: starting SABnzbd on 127.0.0.1:8070" >&2
    $SAB_CMD -f configs/sabnzbd/SABnzbd.ini -s :::8070 -b 0 -d -c -l 0 --console
    SAB_READY=0
    for _ in $(seq 1 30); do
        if command -v ss >/dev/null 2>&1 && ss -ltnH 'sport = :8070' 2>/dev/null | grep -q .; then
            SAB_READY=1
            break
        fi
        sleep 1
    done
    if [ "$SAB_READY" -eq 1 ]; then
        echo "setpkgs: SABnzbd is listening on port 8070" >&2
    else
        echo "setpkgs: WARNING: SABnzbd did not listen on port 8070 within 30 seconds" >&2
        pgrep -a -f '[s]abnzbd' >&2 || true
        for log in configs/sabnzbd/sabnzbd.log configs/sabnzbd/sabnzbd.log.1; do
            if [ -f "$log" ]; then
                echo "setpkgs: recent SABnzbd log ($log):" >&2
                tail -n 60 "$log" >&2 || true
            fi
        done
    fi
fi
