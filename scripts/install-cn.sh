#!/usr/bin/env bash
# 使用国内 PyPI 镜像安装依赖
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT"

MIRROR="${PIP_MIRROR:-https://mirrors.aliyun.com/pypi/simple/}"
TRUSTED="${PIP_TRUSTED_HOST:-mirrors.aliyun.com}"

if [[ ! -d .venv ]]; then
  python3 -m venv .venv
fi
# shellcheck disable=SC1091
source .venv/bin/activate

pip install -U pip -i "$MIRROR" --trusted-host "$TRUSTED"
pip install -e ".[dev]" -i "$MIRROR" --trusted-host "$TRUSTED"
playwright install chromium

echo ""
echo "安装完成。下一步:"
echo "  migrate init"
echo "  migrate doctor"
