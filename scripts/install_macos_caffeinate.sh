#!/usr/bin/env bash
# 安装一个常驻的 launchd 任务，用 caffeinate 阻止 Mac 因为空闲而自动睡眠，
# 这样只要电脑开着（不合盖、不手动睡眠），AgentNews 机器人就能一直在后台运行。
#
# 注意：这个方案无法阻止"合盖睡眠"（clamshell sleep）。
# 想要合盖也不睡，请外接显示器，或参考 README 里的 `pmset disablesleep` 说明。
set -euo pipefail
cd "$(dirname "$0")/.."
PLIST_NAME="com.agentnews.caffeinate.plist"
DEST="$HOME/Library/LaunchAgents/$PLIST_NAME"

mkdir -p "$HOME/Library/LaunchAgents"
cp "deploy/${PLIST_NAME}" "$DEST"

UID_NUM=$(id -u)
launchctl bootout "gui/${UID_NUM}/com.agentnews.caffeinate" 2>/dev/null || true
launchctl bootstrap "gui/${UID_NUM}" "$DEST"
launchctl enable "gui/${UID_NUM}/com.agentnews.caffeinate"

echo "已安装并启动 caffeinate 保活任务。"
echo "查看状态：launchctl print gui/${UID_NUM}/com.agentnews.caffeinate"
echo "确认生效：pmset -g assertions | grep -A2 caffeinate"
