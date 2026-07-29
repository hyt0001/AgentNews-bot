#!/usr/bin/env bash
# 一键创建虚拟环境并安装依赖。
set -euo pipefail
cd "$(dirname "$0")/.."

if [ ! -d ".venv" ]; then
  python3 -m venv .venv
fi

./.venv/bin/pip install --upgrade pip
./.venv/bin/pip install -r requirements.txt

if [ ! -f ".env" ]; then
  cp .env.example .env
  echo "已生成 .env，请编辑填入 FEISHU_APP_ID / FEISHU_APP_SECRET / DEEPSEEK_API_KEY 等配置。"
fi

echo "环境准备完成。运行方式：./.venv/bin/python -m app.main"
