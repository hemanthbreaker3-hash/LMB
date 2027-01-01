#!/usr/bin/env bash
set -Eeuo pipefail

# Deploy one isolated LMB instance using the credentials already in config.py (or .env).
# Usage: ./deploy-docker.sh [container-name]
APP_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
CONTAINER="${1:-lmb-bot1}"
IMAGE="${CONTAINER}:local"

if [[ ! "$CONTAINER" =~ ^[a-zA-Z0-9][a-zA-Z0-9_.-]*$ ]]; then
  echo "ERROR: Invalid container name: $CONTAINER" >&2
  exit 2
fi

if [[ ! -f "$APP_DIR/config.py" && ! -f "$APP_DIR/.env" ]]; then
  echo "ERROR: config.py or .env is missing from $APP_DIR" >&2
  exit 1
fi
if [[ ! -f "$APP_DIR/Dockerfile" || ! -f "$APP_DIR/start.sh" ]]; then
  echo "ERROR: Dockerfile or start.sh is missing." >&2
  exit 1
fi

if ! command -v docker >/dev/null 2>&1; then
  echo "Docker is not installed. Install Docker Engine and Docker Compose plugin, then rerun." >&2
  exit 1
fi
if ! docker info >/dev/null 2>&1; then
  echo "Docker daemon is not running or this user cannot access it." >&2
  exit 1
fi

export DOCKER_BUILDKIT=1

# Keep supplied config/secrets out of the image; mount persistent directories at runtime.
[[ -f "$APP_DIR/config.py" ]] || printf '# LMB config (environment variables in .env take precedence)\n' > "$APP_DIR/config.py"
chmod 600 "$APP_DIR/config.py"
mkdir -p   "$APP_DIR/.sessions"   "$APP_DIR/accounts"   "$APP_DIR/downloads"   "$APP_DIR/thumbnails"   "$APP_DIR/tokens"   "$APP_DIR/rclone"   "$APP_DIR/cookies"   "$APP_DIR/configs/qbittorrent/qBittorrent/config"   "$APP_DIR/configs/sabnzbd"   "$APP_DIR/logs"
chmod 700 "$APP_DIR/.sessions" 2>/dev/null || true

# Build with BuildKit cache (set SKIP_BUILD=1 to reuse existing image, or REBUILD_NO_CACHE=1 for clean build).
if [[ "${REBUILD_NO_CACHE:-0}" == "1" ]]; then
  echo "Building $IMAGE (--no-cache)..."
  docker build --no-cache -t "$IMAGE" "$APP_DIR"
elif [[ "${SKIP_BUILD:-0}" == "1" ]] && docker image inspect "$IMAGE" >/dev/null 2>&1; then
  echo "SKIP_BUILD=1 set — reusing existing $IMAGE (code changes will NOT be applied)."
else
  echo "Building $IMAGE (BuildKit cached layers reused)..."
  docker build -t "$IMAGE" "$APP_DIR"
fi

# Replace only this named container. Other bots/containers are untouched.
docker rm -f "$CONTAINER" >/dev/null 2>&1 || true

ENV_FILE_ARG=()
if [[ -f "$APP_DIR/.env" ]]; then
  ENV_FILE_ARG=(--env-file "$APP_DIR/.env")
fi

echo "Starting $CONTAINER ..."
docker run -d   --name "$CONTAINER"   --restart unless-stopped   --init   --pids-limit 512   --log-driver json-file   --log-opt max-size=15m   --log-opt max-file=3   --label "app=lmb"   "${ENV_FILE_ARG[@]}"   --mount "type=bind,src=$APP_DIR/config.py,dst=/usr/src/app/config.py,readonly"   --mount "type=bind,src=$APP_DIR/.sessions,dst=/usr/src/app/.sessions"   --mount "type=bind,src=$APP_DIR/accounts,dst=/usr/src/app/accounts"   --mount "type=bind,src=$APP_DIR/downloads,dst=/usr/src/app/downloads"   --mount "type=bind,src=$APP_DIR/thumbnails,dst=/usr/src/app/thumbnails"   --mount "type=bind,src=$APP_DIR/tokens,dst=/usr/src/app/tokens"   --mount "type=bind,src=$APP_DIR/rclone,dst=/usr/src/app/rclone"   --mount "type=bind,src=$APP_DIR/cookies,dst=/usr/src/app/cookies"   --mount "type=bind,src=$APP_DIR/configs,dst=/usr/src/app/configs"   --mount "type=bind,src=$APP_DIR/logs,dst=/usr/src/app/logs"   "$IMAGE"

# Keep VPS disk lean after deploy
docker image prune -f >/dev/null 2>&1 || true
docker builder prune --keep-storage=1GB -f >/dev/null 2>&1 || true

echo
echo "Deployment started: $CONTAINER"
echo "Logs:    docker logs -f $CONTAINER"
echo "Restart: docker restart $CONTAINER"
echo "Stop:    docker stop $CONTAINER"
