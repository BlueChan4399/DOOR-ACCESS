#!/bin/bash
set -eu
umask 077

cd /home/wyt/door-mail-service

exec .venv/bin/python sync/sync_import.py
