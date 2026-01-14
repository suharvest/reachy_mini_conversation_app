#!/bin/bash
# Reachy Mini Conversation App - Qwen Backend (MuJoCo Simulation)
# ================================================================
# 一键启动 MuJoCo 仿真 + Qwen 对话应用
# 配置请编辑 .env 文件
#
# 用法:
#   ./start_qwen_sim.sh              # 默认：直接用 Mac 麦克风对话
#   ./start_qwen_sim.sh minimal      # 带场景
#   ./start_qwen_sim.sh empty true   # 用 Gradio 浏览器麦克风

set -e

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$SCRIPT_DIR"

ENV_FILE="$SCRIPT_DIR/.env"
SCENE="${1:-empty}"
USE_GRADIO="${2:-false}"  # 默认不用 Gradio，直接用系统麦克风
DAEMON_PORT=8230

# ============================================
# 加载配置
# ============================================

if [ ! -f "$ENV_FILE" ]; then
    echo "错误: 配置文件不存在"
    echo ""
    echo "请先创建配置文件:"
    echo "  cp .env.example .env"
    echo ""
    echo "然后编辑 .env 填写你的 DASHSCOPE_API_KEY"
    exit 1
fi

set -a
source "$ENV_FILE"
set +a

# 设置默认值
QWEN_MODEL_NAME="${QWEN_MODEL_NAME:-qwen3-omni-flash-realtime}"
QWEN_VOICE="${QWEN_VOICE:-Cherry}"
DEBUG="${DEBUG:-false}"

export DASHSCOPE_API_KEY
export QWEN_MODEL_NAME
export QWEN_VOICE
export REALTIME_BACKEND="qwen"

# ============================================
# 验证配置
# ============================================

if [ -z "$DASHSCOPE_API_KEY" ] || [ "$DASHSCOPE_API_KEY" = "your-dashscope-api-key-here" ]; then
    echo "错误: 请在 .env 中配置 DASHSCOPE_API_KEY"
    echo "获取地址: https://dashscope.console.aliyun.com/"
    exit 1
fi

# ============================================
# 激活 Python 环境
# ============================================

if [ -f "/Users/harvest/project/reachy_mini/reachy_mini_env/bin/activate" ]; then
    source /Users/harvest/project/reachy_mini/reachy_mini_env/bin/activate
elif [ -f "$SCRIPT_DIR/.venv/bin/activate" ]; then
    source "$SCRIPT_DIR/.venv/bin/activate"
elif [ -f "$HOME/reachy_mini_env/bin/activate" ]; then
    source "$HOME/reachy_mini_env/bin/activate"
fi

# ============================================
# 清理函数
# ============================================

DAEMON_PID=""

cleanup() {
    echo ""
    echo "正在关闭..."
    if [ -n "$DAEMON_PID" ] && kill -0 "$DAEMON_PID" 2>/dev/null; then
        kill "$DAEMON_PID" 2>/dev/null || true
        wait "$DAEMON_PID" 2>/dev/null || true
    fi
    echo "已退出"
}

trap cleanup EXIT INT TERM

# ============================================
# 启动 MuJoCo Daemon
# ============================================

echo "============================================"
echo "Reachy Mini - Qwen (MuJoCo Simulation)"
echo "============================================"
echo "Scene:      $SCENE"
echo "Model:      $QWEN_MODEL_NAME"
echo "Voice:      $QWEN_VOICE"
echo "Daemon:     http://localhost:$DAEMON_PORT"
if [ "$USE_GRADIO" = "true" ]; then
    echo "Audio:      Gradio WebRTC (浏览器麦克风)"
    echo "Gradio:     http://localhost:7860"
else
    echo "Audio:      系统麦克风/扬声器 (直接对话)"
fi
echo "============================================"
echo ""

echo "启动 MuJoCo Daemon..."

if [[ "$(uname)" == "Darwin" ]]; then
    mjpython -m reachy_mini.daemon.app.main --sim --scene "$SCENE" --fastapi-port "$DAEMON_PORT" &
else
    reachy-mini-daemon --sim --scene "$SCENE" --fastapi-port "$DAEMON_PORT" &
fi

DAEMON_PID=$!

# 等待 daemon 启动
echo "等待 Daemon 就绪..."
sleep 3

# 检查 daemon 是否成功启动
if ! kill -0 "$DAEMON_PID" 2>/dev/null; then
    echo "错误: MuJoCo Daemon 启动失败"
    exit 1
fi

echo "Daemon 已启动 (PID: $DAEMON_PID)"
echo ""

# ============================================
# 启动 Conversation App
# ============================================

echo "启动 Conversation App..."
echo ""

CMD="reachy-mini-conversation-app"
[ "$USE_GRADIO" = "true" ] && CMD="$CMD --gradio"
[ "$DEBUG" = "true" ] && CMD="$CMD --debug"

exec $CMD
