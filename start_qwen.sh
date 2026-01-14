#!/bin/bash
# Reachy Mini Conversation App - Qwen Backend Startup Script
# ============================================================
# 配置请编辑 .env 文件

set -e

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$SCRIPT_DIR"

ENV_FILE="$SCRIPT_DIR/.env"

# ============================================
# 加载配置
# ============================================

if [ ! -f "$ENV_FILE" ]; then
    echo "错误: 配置文件不存在"
    echo ""
    echo "请先创建配置文件:"
    echo "  cp .env.example .env"
    echo ""
    echo "然后编辑 .env 填写你的 API Key"
    exit 1
fi

# 读取配置文件 (导出为环境变量)
set -a
source "$ENV_FILE"
set +a

# 设置默认值
QWEN_MODEL_NAME="${QWEN_MODEL_NAME:-qwen3-omni-flash-realtime}"
QWEN_VOICE="${QWEN_VOICE:-Cherry}"
HEAD_TRACKER="${HEAD_TRACKER:-mediapipe}"
USE_GRADIO="${USE_GRADIO:-true}"
DEBUG="${DEBUG:-false}"

# 导出环境变量
export DASHSCOPE_API_KEY
export QWEN_MODEL_NAME
export QWEN_VOICE
export REALTIME_BACKEND="qwen"

# ============================================
# 验证配置
# ============================================

if [ -z "$DASHSCOPE_API_KEY" ] || [ "$DASHSCOPE_API_KEY" = "your-dashscope-api-key-here" ]; then
    echo "错误: 请在 config.local 中配置 DASHSCOPE_API_KEY"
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
# 构建启动命令
# ============================================

CMD="reachy-mini-conversation-app"

if [ "$USE_GRADIO" = "true" ]; then
    CMD="$CMD --gradio"
fi

if [ -n "$HEAD_TRACKER" ] && [ "$HEAD_TRACKER" != "none" ]; then
    CMD="$CMD --head-tracker $HEAD_TRACKER"
fi

if [ "$DEBUG" = "true" ]; then
    CMD="$CMD --debug"
fi

# ============================================
# 启动
# ============================================

echo "============================================"
echo "Reachy Mini Conversation App - Qwen Backend"
echo "============================================"
echo "Backend:      qwen"
echo "Model:        $QWEN_MODEL_NAME"
echo "Voice:        $QWEN_VOICE"
echo "Head Tracker: $HEAD_TRACKER"
echo "Gradio UI:    $USE_GRADIO"
echo "Debug:        $DEBUG"
echo "============================================"
echo ""
echo "Command: $CMD"
echo ""

exec $CMD
