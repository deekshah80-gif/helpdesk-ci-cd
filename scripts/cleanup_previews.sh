#!/usr/bin/env bash
# Remove every PR preview container (run after a merge to main).
docker ps -aq --filter "name=helpdesk-pr-" | xargs -r docker rm -f
