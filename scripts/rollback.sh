#!/usr/bin/env bash
# Switch traffic back to the previous colour (the stopped container left behind by deploy.sh).
set -euo pipefail
. "$(dirname "$0")/lib.sh"

CURRENT="$(active_color)"
[ -n "$CURRENT" ] || { log "no live version recorded; nothing to roll back"; exit 1; }
PREVIOUS="$(other_color "$CURRENT")"

if ! docker inspect "helpdesk-$PREVIOUS" >/dev/null 2>&1; then
  log "there is no previous version to roll back to"
  exit 1
fi

log "rolling back from $CURRENT to $PREVIOUS"
is_running "helpdesk-$PREVIOUS" || docker start "helpdesk-$PREVIOUS" >/dev/null
wait_healthy "helpdesk-$PREVIOUS" || { log "FAILED: $PREVIOUS is not healthy"; exit 1; }
switch_to "$PREVIOUS"
docker stop "helpdesk-$CURRENT" >/dev/null
log "SUCCESS: $PREVIOUS is live again"
