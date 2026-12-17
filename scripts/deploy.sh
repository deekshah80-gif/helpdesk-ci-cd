#!/usr/bin/env bash
# Blue-green deploy.
#   1. start the new version next to the live one (the idle colour)
#   2. wait until its /health answers
#   3. switch Nginx to it, then verify the live site reports the new build
#   4. if anything fails, traffic goes back to the old version and the new container is removed
# Usage: scripts/deploy.sh <image> <build-number> <git-commit>
set -euo pipefail
. "$(dirname "$0")/lib.sh"

IMAGE="${1:?usage: deploy.sh <image> <build-number> <git-commit>}"
BUILD_NUMBER="${2:-dev}"
GIT_COMMIT="${3:-local}"
HERE="$(cd "$(dirname "$0")/.." && pwd)"

docker network inspect "$NETWORK" >/dev/null 2>&1 || docker network create "$NETWORK" >/dev/null
docker volume inspect "$VOLUME" >/dev/null 2>&1 || docker volume create "$VOLUME" >/dev/null

if ! docker ps -a --format '{{.Names}}' | grep -qx "$PROXY"; then
  log "first deploy: starting the Nginx proxy on port $PUBLIC_PORT"
  docker build -q -t helpdesk-nginx "$HERE/nginx" >/dev/null
  docker run -d --name "$PROXY" --network "$NETWORK" -p "$PUBLIC_PORT:80" \
    --restart unless-stopped helpdesk-nginx >/dev/null
fi
is_running "$PROXY" || docker start "$PROXY" >/dev/null

OLD="$(active_color)"; OLD="${OLD:-blue}"
if is_running "helpdesk-$OLD"; then
  NEW="$(other_color "$OLD")"
else
  OLD=""          # nothing is live yet, so there is nothing to roll back to
  NEW="blue"
fi

log "live colour: ${OLD:-none}; deploying build $BUILD_NUMBER to $NEW"
docker rm -f "helpdesk-$NEW" >/dev/null 2>&1 || true
docker run -d --name "helpdesk-$NEW" --network "$NETWORK" -v "$VOLUME:/data" \
  -e BUILD_NUMBER="$BUILD_NUMBER" -e GIT_COMMIT="$GIT_COMMIT" \
  -e DEPLOY_TIME="$(date -u '+%d %b %Y, %H:%M UTC')" \
  -e SLACK_WEBHOOK_URL="${SLACK_WEBHOOK_URL:-}" \
  --restart unless-stopped "$IMAGE" >/dev/null

if ! wait_healthy "helpdesk-$NEW"; then
  log "FAILED: $NEW never became healthy. Traffic stays on ${OLD:-nothing}."
  docker logs --tail 30 "helpdesk-$NEW" || true
  docker rm -f "helpdesk-$NEW" >/dev/null 2>&1 || true
  exit 1
fi

log "$NEW is healthy; switching traffic"
switch_to "$NEW"

if ! live_build_is "$BUILD_NUMBER"; then
  log "FAILED: live site does not report build $BUILD_NUMBER. Rolling back."
  if [ -n "$OLD" ]; then switch_to "$OLD"; fi
  docker rm -f "helpdesk-$NEW" >/dev/null 2>&1 || true
  exit 1
fi

# Keep the previous container stopped (not deleted) so /rollback is instant.
if [ -n "$OLD" ]; then docker stop "helpdesk-$OLD" >/dev/null; fi
log "SUCCESS: build $BUILD_NUMBER is live on $NEW at http://localhost:$PUBLIC_PORT"
