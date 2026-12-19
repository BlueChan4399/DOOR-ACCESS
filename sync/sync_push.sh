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
