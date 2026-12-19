#!/bin/bash
set -euo pipefail

cd /home/ztl/door-access

python3 sync/sync_export.py | ssh -T \
    -i /home/ztl/.ssh/id_ed25519_door_sync \
    -o IdentitiesOnly=yes \
    -o BatchMode=yes \
    -o StrictHostKeyChecking=yes \
    -o ConnectTimeout=10 \
    -o ServerAliveInterval=15 \
    -o ServerAliveCountMax=2 \
    wyt@39.96.69.121

AUTH_KEY="${DOOR_AUTH_SYNC_KEY:-/home/ztl/.ssh/id_ed25519_door_auth_sync}"
python3 sync/auth_export.py | ssh -T \
    -i "$AUTH_KEY" \
    -o IdentitiesOnly=yes \
    -o BatchMode=yes \
    -o StrictHostKeyChecking=yes \
    -o ConnectTimeout=10 \
    -o ServerAliveInterval=15 \
    -o ServerAliveCountMax=2 \
    wyt@39.96.69.121 /home/wyt/door-mail-service/sync/auth_receive.sh
