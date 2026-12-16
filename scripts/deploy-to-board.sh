#!/usr/bin/env bash
set -euo pipefail
cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.."
if [[ $# != 1 || ! $1 =~ ^[A-Za-z0-9_-]+@[A-Za-z0-9_.-]+$ ]]; then
  printf '%s\n' '用法 bash scripts/deploy-to-board.sh 用户名@板子IP' >&2
  exit 2
fi
target=$1
tar_flags=()
if [[ "$(uname -s)" == Darwin ]]; then
  tar_flags+=(--no-xattrs --disable-copyfile)
fi

tar "${tar_flags[@]}" --exclude='__pycache__' --exclude='.DS_Store' -czf - \
  access_control config/board.toml config/demo.toml deploy docs firmware models scripts tests \
  requirements.txt requirements-vision.txt README.md | ssh "$target" '
  set -eu
  umask 077
  dest="$HOME/door-access"
  if test -e "$dest" && ! test -f "$dest/.door-access-project"; then
    printf "%s\n" "已有同名目录，部署已停止。" >&2
    exit 1
  fi
  mkdir -p "$dest"
  touch "$dest/.door-access-project"
  tar -xzf - -C "$dest"
  cd "$dest"
  if ! test -e config/local.toml; then
    cp config/board.toml config/local.toml
  fi
  if test -r wheelhouse/pip-25.0.1-py3-none-any.whl; then
    DOOR_WHEELHOUSE="$dest/wheelhouse" bash scripts/install.sh
  else
    bash scripts/install.sh
  fi
  install -d "$HOME/.config/systemd/user"
  install -m 644 deploy/door-access.service "$HOME/.config/systemd/user/door-access.service"
  systemctl --user daemon-reload
  .venv/bin/python -m access_control --config config/local.toml model-check
  if systemctl --user is-active --quiet door-access; then
    systemctl --user restart door-access
  else
    printf "%s\n" "首次启动前，按 README 设置管理密码和板上设备路径。"
  fi'
