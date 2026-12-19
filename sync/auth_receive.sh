#!/bin/bash
set -eu
umask 077

cd /home/wyt/door-mail-service

exec .venv/bin/python sync/auth_import.py --config config/cloud-admin.toml
