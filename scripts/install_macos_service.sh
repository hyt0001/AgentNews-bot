#!/usr/bin/env bash
# 在 macOS 上把 AgentNews 安装为 launchd 常驻服务（登录后自动启动、崩溃自动重启）。
set -euo pipefail
cd "$(dirname "$0")/.."
PROJECT_DIR="$(pwd)"
PLIST_NAME="com.agentnews.bot.plist"
DEST="$HOME/Library/LaunchAgents/$PLIST_NAME"

if [ ! -d ".venv" ]; then
  echo "未找到 .venv，请先运行 ./scripts/setup.sh"
  exit 1
fi
if [ ! -f ".env" ]; then
  echo "未找到 .env，请先复制 .env.example 为 .env 并填好配置"
  exit 1
fi

mkdir -p "$HOME/Library/LaunchAgents"
cp "deploy/${PLIST_NAME}" "$DEST"

UID_NUM=$(id -u)
launchctl bootout "gui/${UID_NUM}/com.agentnews.bot" 2>/dev/null || true
launchctl bootstrap "gui/${UID_NUM}" "$DEST"
launchctl enable "gui/${UID_NUM}/com.agentnews.bot"

echo "已安装并启动服务，几秒后可以用下面的命令查看状态和日志："
echo "  launchctl print gui/${UID_NUM}/com.agentnews.bot"
echo "  tail -f ${PROJECT_DIR}/data/agentnews.out.log"
