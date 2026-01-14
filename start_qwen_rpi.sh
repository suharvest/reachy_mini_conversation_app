#!/bin/bash
# Reachy Mini Lite + Qwen - 树莓派 + Hailo 8 版本
# ================================================
# 适用于 Raspberry Pi 5 + Hailo 8 NPU
#
# 用法:
#   ./start_qwen_rpi.sh              # 使用设备自带麦克风
#   ./start_qwen_rpi.sh gradio       # 使用 Gradio 浏览器麦克风

set -e

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$SCRIPT_DIR"

ENV_FILE="$SCRIPT_DIR/.env"
USE_GRADIO="${1:-false}"
DAEMON_PORT=8230

# ============================================
# 加载配置
# ============================================

if [ ! -f "$ENV_FILE" ]; then
    echo "错误: 配置文件不存在"
    echo "请先: cp .env.example .env && vim .env"
    exit 1
fi

set -a
source "$ENV_FILE"
set +a

QWEN_MODEL_NAME="${QWEN_MODEL_NAME:-qwen3-omni-flash-realtime}"
QWEN_VOICE="${QWEN_VOICE:-Cherry}"
HEAD_TRACKER="${HEAD_TRACKER:-yolo}"  # 树莓派默认使用 YOLO + Hailo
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
    exit 1
fi

# ============================================
# 检查 Hailo 设备
# ============================================

if [ "$HEAD_TRACKER" = "yolo" ]; then
    if ! command -v hailortcli &> /dev/null; then
        echo "警告: Hailo CLI 未安装，切换到 mediapipe"
        HEAD_TRACKER="mediapipe"
    elif ! hailortcli fw-control identify &> /dev/null 2>&1; then
        echo "警告: Hailo 设备未检测到，切换到 mediapipe"
        HEAD_TRACKER="mediapipe"
    else
        echo "✓ Hailo 8 检测成功"
    fi
fi

# ============================================
# 激活 Python 环境
# ============================================

if [ -f "$SCRIPT_DIR/.venv/bin/activate" ]; then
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
# 启动信息
# ============================================

echo "============================================"
echo "Reachy Mini Lite + Qwen (RPi + Hailo 8)"
echo "============================================"
echo "Model:        $QWEN_MODEL_NAME"
echo "Voice:        $QWEN_VOICE"
echo "Head Tracker: $HEAD_TRACKER"
echo "Daemon:       http://localhost:$DAEMON_PORT"
if [ "$USE_GRADIO" = "gradio" ] || [ "$USE_GRADIO" = "true" ]; then
    USE_GRADIO="true"
    echo "Audio:        Gradio WebRTC (浏览器)"
    echo "Gradio:       http://localhost:7860"
else
    USE_GRADIO="false"
    echo "Audio:        设备麦克风/扬声器"
fi
echo "============================================"
echo ""

# ============================================
# 启动 Daemon (真实设备模式)
# ============================================

echo "启动 Reachy Mini Daemon..."

reachy-mini-daemon --fastapi-port "$DAEMON_PORT" &
DAEMON_PID=$!

echo "等待 Daemon 就绪..."
sleep 3

if ! kill -0 "$DAEMON_PID" 2>/dev/null; then
    echo "错误: Daemon 启动失败，请检查 USB 连接"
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
[ -n "$HEAD_TRACKER" ] && [ "$HEAD_TRACKER" != "none" ] && CMD="$CMD --head-tracker $HEAD_TRACKER"
[ "$DEBUG" = "true" ] && CMD="$CMD --debug"

exec $CMD
