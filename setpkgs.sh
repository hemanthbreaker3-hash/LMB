#!/bin/bash
export PATH="/usr/bin:/bin:/usr/local/bin:/usr/local/sbin:/usr/sbin:/sbin:${PATH:-}"

ARIA2C=""
for _cand in /usr/bin/aria2c /usr/local/bin/aria2c "$(command -v "$1" 2>/dev/null || true)"; do
    if [ -n "$_cand" ] && [ -x "$_cand" ] && "$_cand" --version >/dev/null 2>&1; then
        ARIA2C="$_cand"
        break
    fi
done
if [ -z "$ARIA2C" ] && [ "$(id -u)" -eq 0 ] && command -v apt-get >/dev/null 2>&1; then
    echo "setpkgs: aria2c missing or not executable; installing aria2..." >&2
    apt-get update && DEBIAN_FRONTEND=noninteractive apt-get install -y --reinstall --no-install-recommends aria2 >&2 || true
    [ -x /usr/bin/aria2c ] && ARIA2C=/usr/bin/aria2c
fi
if [ -z "$ARIA2C" ]; then
    echo "setpkgs: ERROR: no working aria2c found (PATH=$PATH)" >&2
    ls -la /usr/bin/aria2* /usr/local/bin/aria2* >&2 2>/dev/null || true
    find / -maxdepth 4 -name 'aria2c' 2>/dev/null >&2 || true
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

_RAM_MB="$(awk '/MemTotal:/ {printf "%d", $2/1024}' /proc/meminfo 2>/dev/null || echo 2048)"
if [ "$_RAM_MB" -le 2560 ]; then
    _ARIA_CACHE="64M"
    _ARIA_OPEN_FILES="256"
elif [ "$_RAM_MB" -le 5120 ]; then
    _ARIA_CACHE="128M"
    _ARIA_OPEN_FILES="512"
else
    _ARIA_CACHE="256M"
    _ARIA_OPEN_FILES="1000"
fi
tracker_list=$(curl -fsSL --max-time 10 https://cdn.jsdelivr.net/gh/ngosang/trackerslist@master/trackers_all.txt 2>/dev/null | awk '$0' | tr '\n\n' ',' || true)
$ARIA2_CMD \
    --daemon=true \
    --rpc-listen-all=true \
    --enable-rpc=true \
    --rpc-max-request-size=1024M \
    --max-concurrent-downloads=16 \
    --max-connection-per-server=16 \
    --split=16 \
    --min-split-size=8M \
    --optimize-concurrent-downloads=true \
    --max-overall-download-limit=0 \
    --max-download-limit=0 \
    --continue=true \
    --auto-file-renaming=true \
    --allow-overwrite=true \
    --force-save=false \
    --content-disposition-default-utf8=true \
    --user-agent="Wget/1.12" \
    --http-accept-gzip=true \
    --max-tries=30 \
    --max-file-not-found=0 \
    --check-certificate=false \
    --bt-enable-lpd=true \
    --bt-detach-seed-only=true \
    --bt-remove-unselected-file=true \
    --bt-max-peers=0 \
    --bt-max-open-files=$_ARIA_OPEN_FILES \
    --bt-request-peer-speed-limit=1M \
    --seed-ratio=0 \
    --peer-id-prefix="-qB5220-" \
    --peer-agent="qBittorrent/5.2.2" \
    --follow-torrent=mem \
    --reuse-uri=true \
    --socket-recv-buffer-size=16M \
    --disable-ipv6=false \
    --connect-timeout=30 \
    --timeout=60 \
    --retry-wait=5 \
    --file-allocation=falloc \
    --disk-cache=$_ARIA_CACHE \
    --check-integrity=true \
    --max-upload-limit=1K \
    --quiet=true \
    --summary-interval=0 \
    --save-session= \
    --save-session-interval=0 \
    --bt-tracker="[$tracker_list]"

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
    echo "setpkgs: ERROR: aria2 RPC did not start on 127.0.0.1:6800" >&2
    pgrep -a -f '[a]ria2c' >&2 || true
    if command -v ss >/dev/null 2>&1; then
        ss -ltnp 2>/dev/null | grep ':6800' >&2 || true
    fi
    exit 1
fi
echo "setpkgs: aria2 RPC is listening on 127.0.0.1:6800" >&2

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
