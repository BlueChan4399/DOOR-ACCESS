#!/usr/bin/env bash
set -euo pipefail
cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.."

python_bin=${DOOR_PYTHON:-python3}
wheelhouse=${DOOR_WHEELHOUSE:-}
vision=true
if [[ ${1:-} == --web-only ]]; then
  vision=false
fi
reqs=(-r requirements.txt)
if "$vision"; then
  reqs+=(-r requirements-vision.txt)
fi

if [[ ! -x .venv/bin/python ]]; then
  venv_flags=()
  if [[ "$(uname -s)" == Linux ]]; then
    venv_flags+=(--system-site-packages)
  fi
  if [[ -n $wheelhouse ]]; then
    venv_flags+=(--without-pip)
  fi
  "$python_bin" -m venv "${venv_flags[@]}" .venv
fi

if [[ -n $wheelhouse ]]; then
  pip_wheel="$wheelhouse/pip-25.0.1-py3-none-any.whl"
  test -r "$pip_wheel"
  PYTHONPATH="$pip_wheel" .venv/bin/python -m pip install --disable-pip-version-check \
    --no-index --find-links "$wheelhouse" 'pip==25.0.1' "${reqs[@]}"
else
  .venv/bin/python -m pip install --disable-pip-version-check "${reqs[@]}"
fi
if "$vision"; then
  .venv/bin/python scripts/fetch-models.py
fi
