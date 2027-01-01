# syntax=docker/dockerfile:1.6
FROM mysterysd/wzmlx:wzadv
COPY --from=mysterysd/wzmlx:m-tools /usr/local /usr/local
COPY --from=node:20-bookworm-slim /usr/local/bin/node /usr/local/bin/node
COPY --from=denoland/deno:bin /deno /usr/local/bin/deno
COPY --from=cloudflare/cloudflared:latest /usr/local/bin/cloudflared /usr/local/bin/cloudflared

WORKDIR /usr/src/app
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 PATH="/root/.cargo/bin:${PATH}"
RUN test -x /wzvenv/bin/python || (echo "ERROR: base image does not provide /wzvenv/bin/python" >&2; exit 1)

# 1. Install ONLY missing system packages (never --reinstall already-installed packages)
# Placed BEFORE COPY requirements.txt so Python dependency edits never re-run apt!
RUN --mount=type=cache,target=/var/cache/apt,sharing=locked \
    --mount=type=cache,target=/var/lib/apt/lists,sharing=locked \
    <<'APT_EOF'
set -e
NEEDED="build-essential gcc libc6-dev pkg-config libmagic1 libmagic-dev libffi-dev libssl-dev ffmpeg p7zip-full par2 rclone qbittorrent-nox sabnzbdplus cpulimit mediainfo curl procps lsof iproute2 git wget"
MISSING=""
for pkg in $NEEDED; do
  if ! dpkg -s "$pkg" >/dev/null 2>&1; then
    MISSING="$MISSING $pkg"
  fi
done
APT_UPDATED=0
if [ -n "$MISSING" ]; then
  echo "Installing missing apt packages:$MISSING"
  apt-get update -qq
  APT_UPDATED=1
  DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends $MISSING
else
  echo "All required apt packages are already installed — skipping bulk apt install."
fi
# Repair ONLY the specific missing/broken binary (never reinstall all packages).
REPAIR=""
if [ ! -x /usr/bin/ffmpeg ] && ! command -v ffmpeg >/dev/null 2>&1; then REPAIR="$REPAIR ffmpeg"; fi
if [ ! -x /usr/bin/7z ] && ! command -v 7z >/dev/null 2>&1; then REPAIR="$REPAIR p7zip-full"; fi
if [ ! -x /usr/bin/rclone ] && ! command -v rclone >/dev/null 2>&1; then REPAIR="$REPAIR rclone"; fi
if [ ! -x /usr/bin/qbittorrent-nox ] && ! command -v qbittorrent-nox >/dev/null 2>&1; then REPAIR="$REPAIR qbittorrent-nox"; fi
if [ -n "$REPAIR" ]; then
  echo "Repairing missing binary package(s):$REPAIR"
  [ "$APT_UPDATED" -eq 1 ] || apt-get update -qq
  APT_UPDATED=1
  DEBIAN_FRONTEND=noninteractive apt-get install -y --reinstall --no-install-recommends $REPAIR
fi
if ! dpkg -s p7zip-rar >/dev/null 2>&1; then
  (apt-cache show p7zip-rar >/dev/null 2>&1 && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends p7zip-rar || true)
fi
# Completely remove legacy aria2 binaries (replaced by Varno)
rm -f /usr/bin/aria2c /usr/local/bin/aria2c /usr/local/bin/xaria2c
for bin in ffmpeg 7z rclone qbittorrent-nox; do
  if [ -e "/usr/local/bin/$bin" ] && ! "/usr/local/bin/$bin" --version >/dev/null 2>&1 && [ -x "/usr/bin/$bin" ]; then
    rm -f "/usr/local/bin/$bin"
  fi
done
# Install Varno (Rust replacement for aria2) from latest GitHub release if missing
if [ ! -x /usr/local/bin/varno ] || ! /usr/local/bin/varno --version >/dev/null 2>&1; then
  ARCH="$(uname -m)"
  case "$ARCH" in
    x86_64)  VARNO_ARCH="amd64" ;;
    aarch64) VARNO_ARCH="arm64" ;;
    *) echo "ERROR: unsupported arch for Varno: $ARCH" >&2; exit 1 ;;
  esac
  echo "Installing Varno (${VARNO_ARCH}) from DownloaderZone/Varno releases/latest..."
  mkdir -p /tmp/varno-install
  curl -fsSL "https://github.com/DownloaderZone/Varno/releases/latest/download/varno-linux-${VARNO_ARCH}.tar.gz" -o /tmp/varno-install/varno.tar.gz
  tar -xzf /tmp/varno-install/varno.tar.gz -C /tmp/varno-install
  VARNO_SRC="$(find /tmp/varno-install -type f -name 'varno' | head -n 1)"
  test -n "$VARNO_SRC"
  install -m 0755 "$VARNO_SRC" /usr/local/bin/varno
  rm -rf /tmp/varno-install
else
  echo "Varno is already installed — skipping download."
fi
/usr/local/bin/varno --version
ffmpeg -version >/dev/null
7z --help >/dev/null
rclone --version >/dev/null
qbittorrent-nox --version >/dev/null
APT_EOF

# 1b. Install minimal Rust toolchain once (cached independently of requirements.txt)
RUN command -v cargo >/dev/null 2>&1 || (curl -fsSL https://sh.rustup.rs | sh -s -- -y --profile minimal)

# 2. Install ONLY missing or out-of-spec Python packages (never reinstall already-installed ones)
COPY requirements.txt .
RUN --mount=type=cache,target=/root/.cache/uv \
    --mount=type=cache,target=/root/.cache/pip \
    <<'PIP_EOF'
set -e
PYO3_USE_ABI3_FORWARD_COMPATIBILITY=1 uv pip uninstall --python /wzvenv/bin/python pyrogram kurigram pyrofork wzgram wzxpyro >/dev/null 2>&1 || true

/wzvenv/bin/python -c "import packaging" 2>/dev/null || uv pip install --python /wzvenv/bin/python packaging >/dev/null 2>&1 || true
/wzvenv/bin/python - <<'PYCHECK' > /tmp/req-missing.txt
import importlib.metadata as im, re, pathlib
try:
    from packaging.requirements import Requirement
    from packaging.version import Version
except Exception:
    Requirement = Version = None

installed = {}
for dist in im.distributions():
    name = dist.metadata.get("Name")
    if name:
        installed[re.sub(r"[-_.]+", "-", name).lower()] = dist.version

missing = []
for raw in pathlib.Path("requirements.txt").read_text(encoding="utf-8", errors="ignore").splitlines():
    line = raw.strip()
    if not line or line.startswith("#"):
        continue
    if line.startswith(("git+", "http://", "https://", "-e ", "--")):
        missing.append(line)
        continue
    if Requirement is None:
        pkg_name = re.split(r"[<>=!~;\[@\s]", line, maxsplit=1)[0].strip()
        norm = re.sub(r"[-_.]+", "-", pkg_name).lower()
        if norm and norm not in installed:
            missing.append(line)
        continue
    try:
        req = Requirement(line)
    except Exception:
        missing.append(line)
        continue
    if req.marker and not req.marker.evaluate():
        continue
    norm = re.sub(r"[-_.]+", "-", req.name).lower()
    cur_ver = installed.get(norm)
    if cur_ver is None:
        missing.append(line)
    elif req.specifier:
        try:
            if not req.specifier.contains(Version(cur_ver), prereleases=True):
                missing.append(line)
        except Exception:
            missing.append(line)

for m in missing:
    print(m)
PYCHECK

if [ -s /tmp/req-missing.txt ]; then
  echo "Installing ONLY missing/outdated Python packages ($(wc -l < /tmp/req-missing.txt) pkg(s))..."
  PYO3_USE_ABI3_FORWARD_COMPATIBILITY=1 uv pip install --python /wzvenv/bin/python -r /tmp/req-missing.txt
else
  echo "All requirements.txt packages are already installed — skipping pip install."
fi
rm -f /tmp/req-missing.txt

/wzvenv/bin/python -c "import yt_dlp" 2>/dev/null || uv pip install --python /wzvenv/bin/python --prerelease=allow "yt-dlp[default,curl-cffi]" yt-dlp-ejs || true
/wzvenv/bin/python -c "from mega import MegaApi" 2>/dev/null || uv pip uninstall --python /wzvenv/bin/python mega mega.py >/dev/null 2>&1 || true
ls /root/.cache/ms-playwright/chromium-* >/dev/null 2>&1 || /wzvenv/bin/playwright install --with-deps chromium || true
/wzvenv/bin/python -c "import apscheduler, cbgram, cbcrypto, fastapi, uvicorn, websockets, playwright, aiohttp, uvloop, pymongo, yt_dlp; from cbgram import Client; print('LMB_DEPS_OK', 'cbgram=' + cbgram.__version__, 'cbcrypto=' + cbcrypto.__version__, cbcrypto.backend())"

if ! command -v mp4decrypt >/dev/null 2>&1; then
  ARCH="$(uname -m)"
  BENTO_URL=""
  if [ "$ARCH" = "x86_64" ]; then
    BENTO_URL="https://www.bok.net/Bento4/binaries/Bento4-SDK-1-6-0-641.x86_64-unknown-linux.zip"
  elif [ "$ARCH" = "aarch64" ]; then
    BENTO_URL="https://www.bok.net/Bento4/binaries/Bento4-SDK-1-6-0-641.arm64-unknown-linux.zip"
  fi
  if [ -n "$BENTO_URL" ]; then
    curl -fsSL "$BENTO_URL" -o /tmp/bento4.zip && \
    /wzvenv/bin/python -c "import zipfile; z=zipfile.ZipFile('/tmp/bento4.zip'); m=[n for n in z.namelist() if n.endswith('/bin/mp4decrypt')][0]; open('/usr/local/bin/mp4decrypt','wb').write(z.read(m))" && \
    chmod +x /usr/local/bin/mp4decrypt && rm -f /tmp/bento4.zip || true
  fi
fi
PIP_EOF

ARG LMB_BUILD_HASH=dev
LABEL com.lmb.build_hash="${LMB_BUILD_HASH}"

COPY . .

EXPOSE 8080
CMD ["bash", "start.sh"]
