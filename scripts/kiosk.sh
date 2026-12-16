#!/usr/bin/env bash
set -euo pipefail
cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.."
url=${1:-http://127.0.0.1:8000/door}
browser=$(command -v chromium || command -v chromium-browser || command -v google-chrome)
profile="$PWD/.local/kiosk-browser"
mkdir -p "$profile"
chmod 700 "$profile"
exec "$browser" --no-first-run --no-default-browser-check --user-data-dir="$profile" --kiosk "$url"
