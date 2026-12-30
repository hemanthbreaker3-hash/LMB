#!/bin/bash
export PATH="/usr/bin:/bin:/usr/local/bin:/usr/local/sbin:/usr/sbin:/sbin:${PATH:-}"

export PATH="$HOME/.local/bin:/usr/local/bin:/usr/bin:/bin:/usr/local/sbin:/usr/sbin:/sbin:${PATH:-}"
export VARNO_RPC_SECRET="${VARNO_RPC_SECRET:-${ARIA2_RPC_SECRET:-lambu_rpc}}"

ARIA2C=""
for _cand in /usr/local/bin/varno "$HOME/.local/bin/varno" /usr/bin/varno "$(command -v "$1" 2>/dev/null || true)" "$(command -v varno 2>/dev/null || true)"; do
    if [ -n "$_cand" ] && [ -x "$_cand" ] && "$_cand" --version >/dev/null 2>&1; then
        ARIA2C="$_cand"
        break
    fi
done
if [ -z "$ARIA2C" ] && command -v curl >/dev/null 2>&1; then
    echo "setpkgs: installing latest LAMBU download engine from GitHub Releases..." >&2
    _varch="$(uname -m)"
    case "$_varch" in x86_64|amd64) _varch="amd64" ;; aarch64|arm64) _varch="arm64" ;; *) _varch="" ;; esac
    if [ -n "$_varch" ]; then
        _vdir="/usr/local/bin"
        [ -w "$_vdir" ] || _vdir="$HOME/.local/bin"
        mkdir -p "$_vdir" /tmp/varno_dl
        if curl -fsSL "https://github.com/DownloaderZone/Varno/releases/latest/download/varno-linux-${_varch}.tar.gz" -o /tmp/varno_dl/varno.tar.gz &&            tar -xzf /tmp/varno_dl/varno.tar.gz -C /tmp/varno_dl && [ -f /tmp/varno_dl/varno ]; then
            install -m 0755 /tmp/varno_dl/varno "$_vdir/varno"
            ln -sf "$_vdir/varno" "$_vdir/aria2c" 2>/dev/null || true
            ARIA2C="$_vdir/varno"
        fi
        rm -rf /tmp/varno_dl
    fi
fi
if [ -z "$ARIA2C" ]; then
    echo "setpkgs: ERROR: no working LAMBU download binary found (PATH=$PATH)" >&2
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
    ARIA2_CMD="taskset -c $SERVICE_CORES $ARIA2C"
    SAB_CMD="taskset -c $SERVICE_CORES cpulimit -l $CPU_LIMIT -- $SABNZBDPLUS"
else
    ARIA2_CMD="$ARIA2C"
    SAB_CMD="cpulimit -l $CPU_LIMIT -- $SABNZBDPLUS"
fi

# Launch Varno (DownloaderZone Rust segmented downloader) with verified RPC & high-speed flags
$ARIA2_CMD \
    --no-conf \
    --daemon=true \
    --enable-rpc=true \
    --rpc-listen-port=6800 \
    --max-concurrent-downloads=16 \
    --max-connection-per-server=16 \
    --split=16 \
    --min-split-size=4M \
    --piece-length=1M \
    --max-overall-download-limit=0 \
    --max-download-limit=0 \
    --continue=true \
    --auto-file-renaming=true \
    --allow-overwrite=true \
    --http-accept-gzip=true \
    --max-tries=30 \
    --retry-wait=3 \
    --connect-timeout=30 \
    --timeout=60 \
    --disable-ipv6=false \
    --file-allocation=none \
    --disk-cache=64M \
    --quiet=true \
    --summary-interval=0

# aria2 1.37.0 does not support --retry-on-http-error. Do not let an
# unsupported option silently leave the bot without its RPC daemon.
ARIA2_READY=0
for _ in $(seq 1 30); do
    if command -v ss >/dev/null 2>&1; then
        if ss -ltnH 'sport = :6800' 2>/dev/null | grep -q .; then
            ARIA2_READY=1
            break
        fi
    elif command -v curl >/dev/null 2>&1 && curl -fsS --max-time 1 http://127.0.0.1:6800/jsonrpc >/dev/null 2>&1; then
        ARIA2_READY=1
        break
    fi
    sleep 1
done

if [ "$ARIA2_READY" -ne 1 ]; then
    echo "setpkgs: ERROR: LAMBU RPC did not start on 127.0.0.1:6800" >&2
    pgrep -a -f '[v]arno' >&2 || true
    if command -v ss >/dev/null 2>&1; then
        ss -ltnp 2>/dev/null | grep ':6800' >&2 || true
    fi
    exit 1
fi
echo "setpkgs: LAMBU RPC is listening on 127.0.0.1:6800" >&2

if command -v "$ARIA2C" >/dev/null 2>&1; then
    echo "setpkgs: $("$ARIA2C" --version 2>/dev/null | head -n 1) (latest upstream stable: 1.37.0)" >&2
fi

if [ -n "$SABNZBDPLUS" ]; then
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
