#!/usr/bin/env bash
# Shared helpers for the blue-green scripts.
NETWORK="${NETWORK:-helpdesk-net}"
PROXY="${PROXY:-helpdesk-nginx}"
VOLUME="${VOLUME:-helpdesk-data}"
PUBLIC_PORT="${PUBLIC_PORT:-8080}"
ACTIVE_FILE=/etc/nginx/active/color.conf

log() { echo "[helpdesk] $*"; }

# Which colour Nginx currently sends traffic to (blue if nothing is recorded yet).
active_color() {
  local color
  color="$(docker exec "$PROXY" cat "$ACTIVE_FILE" 2>/dev/null | grep -o 'helpdesk-\(blue\|green\)' | head -1 || true)"
  echo "${color#helpdesk-}"
}

is_running() { [ "$(docker inspect -f '{{.State.Running}}' "$1" 2>/dev/null || echo false)" = "true" ]; }

# True when /health answers 200 inside the container.
healthy() {
  docker exec "$1" python -c \
    "import urllib.request; urllib.request.urlopen('http://localhost:8000/health', timeout=3)" \
    >/dev/null 2>&1
}

wait_healthy() {
  local name="$1" i
  for i in $(seq 1 30); do
    if healthy "$name"; then return 0; fi
    sleep 2
  done
  return 1
}

# Point Nginx at a colour and reload it (no restart, so no dropped connections).
switch_to() {
  docker exec "$PROXY" sh -c \
    "echo 'set \$upstream http://helpdesk-$1:8000;' > $ACTIVE_FILE && nginx -t && nginx -s reload"
}

# True when the live site (through Nginx) reports the expected build number.
live_build_is() {
  local i
  for i in 1 2 3 4 5; do
    if docker exec "$PROXY" wget -qO- http://localhost/health 2>/dev/null | grep -q "\"build\":\"$1\""; then
      return 0
    fi
    sleep 1
  done
  return 1
}

other_color() { if [ "$1" = "blue" ]; then echo green; else echo blue; fi; }
