FROM mysterysd/wzmlx:wzadv
COPY --from=mysterysd/wzmlx:m-tools /usr/local /usr/local
COPY --from=node:20-bookworm-slim /usr/local/bin/node /usr/local/bin/node
COPY --from=denoland/deno:bin /deno /usr/local/bin/deno
COPY --from=cloudflare/cloudflared:latest /usr/local/bin/cloudflared /usr/local/bin/cloudflared

WORKDIR /usr/src/app
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 PATH="/root/.cargo/bin:${PATH}"
RUN test -x /wzvenv/bin/python || (echo "ERROR: base image does not provide /wzvenv/bin/python" >&2; exit 1)

COPY requirements.txt .
RUN apt-get update -qq && apt-get install -y --reinstall \
    build-essential gcc libc6-dev pkg-config \
    libmagic1 libmagic-dev libffi-dev libssl-dev \
    ffmpeg p7zip-full par2 rclone qbittorrent-nox sabnzbdplus \
    cpulimit mediainfo curl procps lsof iproute2 git wget && \
    (apt-cache show p7zip-rar >/dev/null 2>&1 && apt-get install -y p7zip-rar || true) && \
    rm -rf /var/lib/apt/lists/* && \
    rm -f /usr/local/bin/aria2c /usr/local/bin/varno /usr/bin/aria2c && \
    VARNO_ARCH="$(dpkg --print-architecture 2>/dev/null || uname -m)" && \
    case "$VARNO_ARCH" in x86_64|amd64) VARNO_ARCH="amd64" ;; aarch64|arm64) VARNO_ARCH="arm64" ;; esac && \
    curl -fsSL "https://github.com/DownloaderZone/Varno/releases/latest/download/varno-linux-${VARNO_ARCH}.tar.gz" -o /tmp/varno.tar.gz && \
    mkdir -p /tmp/varno_extract && tar -xzf /tmp/varno.tar.gz -C /tmp/varno_extract && \
    install -m 0755 /tmp/varno_extract/varno /usr/local/bin/varno && \
    ln -sf /usr/local/bin/varno /usr/local/bin/aria2c && \
    rm -rf /tmp/varno.tar.gz /tmp/varno_extract && \
    for bin in ffmpeg 7z rclone qbittorrent-nox; do \
      if [ -e "/usr/local/bin/$bin" ] && ! "/usr/local/bin/$bin" --version >/dev/null 2>&1 && [ -x "/usr/bin/$bin" ]; then \
        rm -f "/usr/local/bin/$bin"; \
      fi; \
    done && \
    test -x /usr/local/bin/varno && /usr/local/bin/varno --version >/dev/null && ffmpeg -version >/dev/null && 7z --help >/dev/null && rclone --version >/dev/null && qbittorrent-nox --version >/dev/null && \
    true

ARG CACHE_BUST=1
RUN set -e && \
    (command -v cargo >/dev/null 2>&1 || (curl -fsSL https://sh.rustup.rs | sh -s -- -y --profile minimal)) && \
    (PYO3_USE_ABI3_FORWARD_COMPATIBILITY=1 uv pip uninstall --python /wzvenv/bin/python pyrogram kurigram pyrofork wzgram wzxpyro || true) && \
    grep -vE '^[[:space:]]*(cbcrypto|cbgram)([[:space:]]*@|==|>=)' requirements.txt > /tmp/req-base.txt && \
    uv pip install --python /wzvenv/bin/python --no-cache-dir -U -r /tmp/req-base.txt && \
    uv pip install --python /wzvenv/bin/python --no-cache-dir -U "cbcrypto>=0.8.4" "cbgram>=3.1.11" && \
    rm -f /tmp/req-base.txt && \
    (uv pip install --python /wzvenv/bin/python --no-cache-dir -U --pre "yt-dlp[default,curl-cffi]" yt-dlp-ejs || true) && \
    (/wzvenv/bin/python -c "from mega import MegaApi" 2>/dev/null || uv pip uninstall --python /wzvenv/bin/python mega mega.py || true) && \
    (/wzvenv/bin/playwright install --with-deps chromium || true) && \
    /wzvenv/bin/python -c "import apscheduler, cbgram, cbcrypto, fastapi, uvicorn, websockets, playwright, aiohttp, uvloop, pymongo, yt_dlp; from cbgram import Client; print('LMB_DEPS_OK', 'cbgram=' + cbgram.__version__, 'cbcrypto=' + cbcrypto.__version__, cbcrypto.backend())" && \
    (command -v mp4decrypt >/dev/null 2>&1 || ( \
      ARCH="$(uname -m)" && \
      if [ "$ARCH" = "x86_64" ]; then BENTO_URL="https://www.bok.net/Bento4/binaries/Bento4-SDK-1-6-0-641.x86_64-unknown-linux.zip"; \
      elif [ "$ARCH" = "aarch64" ]; then BENTO_URL="https://www.bok.net/Bento4/binaries/Bento4-SDK-1-6-0-641.arm64-unknown-linux.zip"; fi && \
      if [ -n "${BENTO_URL:-}" ]; then \
        curl -fsSL "$BENTO_URL" -o /tmp/bento4.zip && \
        /wzvenv/bin/python -c "import zipfile,shutil; z=zipfile.ZipFile('/tmp/bento4.zip'); m=[n for n in z.namelist() if n.endswith('/bin/mp4decrypt')][0]; open('/usr/local/bin/mp4decrypt','wb').write(z.read(m))" && \
        chmod +x /usr/local/bin/mp4decrypt && rm -f /tmp/bento4.zip || true; \
      fi))

COPY . .

EXPOSE 8080
CMD ["bash", "start.sh"]
