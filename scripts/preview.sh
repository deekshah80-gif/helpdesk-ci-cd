#!/usr/bin/env bash
# Start a throwaway preview of a pull request on its own port (9000 + PR number).
# Prints the URL as the last line of output.
# Usage: scripts/preview.sh <image> <pr-number>
set -euo pipefail
. "$(dirname "$0")/lib.sh"

IMAGE="${1:?usage: preview.sh <image> <pr-number>}"
PR="${2:?usage: preview.sh <image> <pr-number>}"
NAME="helpdesk-pr-$PR"
PORT=$((9000 + PR))

docker rm -f "$NAME" >/dev/null 2>&1 || true
docker run -d --name "$NAME" -p "$PORT:8000" \
  -e BUILD_NUMBER="pr-$PR" -e GIT_COMMIT="${GIT_COMMIT:-preview}" "$IMAGE" >/dev/null
wait_healthy "$NAME" || { log "preview for PR $PR did not become healthy" >&2; exit 1; }
echo "http://${PREVIEW_HOST:-localhost}:$PORT"
