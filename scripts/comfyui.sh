#!/bin/bash
# ComfyUI 本地服务管理脚本（MPS / Apple Silicon）
#
# 固定安装位置（含 flux3_image_klein_sd-Q4_K_M.gguf + ComfyUI-GGUF 节点）：
#   /Users/alex_wang/WorkBuddy/2026-12-05-10-40-37/ComfyUI
# 可用 COMFYUI_HOME 环境变量覆盖。
#
# 用法：
#   scripts/comfyui.sh start|stop|restart|status|logs
#
# 注意：脚本会用 nohup 在后台启动，日志写入 $COMFYUI_HOME/comfyui-server.log。
# 16GB 统一内存上 0.5MP 单张需数分钟，流水线请设置 COMFYUI_TIMEOUT 足够大。

set -euo pipefail

COMFYUI_HOME="${COMFYUI_HOME:-/Users/alex_wang/WorkBuddy/2026-12-05-10-40-37/ComfyUI}"
COMFYUI_PORT="${COMFYUI_PORT:-8188}"
COMFYUI_HOST="${COMFYUI_HOST:-127.0.0.1}"
PYTHON="$COMFYUI_HOME/.venv/bin/python"
PID_FILE="$COMFYUI_HOME/.server.pid"
LOG_FILE="$COMFYUI_HOME/comfyui-server.log"

health() { curl -s -m 3 "http://$COMFYUI_HOST:$COMFYUI_PORT/system_stats" >/dev/null 2>&1; }

pid_of() {
  if [ -f "$PID_FILE" ]; then cat "$PID_FILE";
  else lsof -ti "tcp:$COMFYUI_PORT" 2>/dev/null | head -1; fi
}

start() {
  if health; then echo "ComfyUI 已在运行: http://$COMFYUI_HOST:$COMFYUI_PORT"; return 0; fi
  [ -x "$PYTHON" ] || { echo "找不到 $PYTHON"; exit 1; }
  cd "$COMFYUI_HOME"
  PYTORCH_ENABLE_MPS_FALLBACK=1 PYTORCH_MPS_HIGH_WATERMARK_RATIO=0.0 \
    nohup "$PYTHON" main.py --listen "$COMFYUI_HOST" --port "$COMFYUI_PORT" \
      --fp32-vae --disable-auto-launch >>"$LOG_FILE" 2>&1 &
  echo $! >"$PID_FILE"
  for i in $(seq 1 60); do
    if health; then echo "ComfyUI 已启动: http://$COMFYUI_HOST:$COMFYUI_PORT (pid $(cat "$PID_FILE"))"; return 0; fi
    sleep 5
  done
  echo "启动超时，查看日志: $LOG_FILE"; tail -20 "$LOG_FILE"; exit 1
}

stop() {
  pid="$(pid_of || true)"
  if [ -z "$pid" ]; then echo "ComfyUI 未运行"; rm -f "$PID_FILE"; return 0; fi
  kill "$pid" 2>/dev/null || true
  for i in $(seq 1 20); do kill -0 "$pid" 2>/dev/null || break; sleep 1; done
  kill -9 "$pid" 2>/dev/null || true
  rm -f "$PID_FILE"
  echo "ComfyUI 已停止 (pid $pid)"
}

case "${1:-}" in
  start) start ;;
  stop) stop ;;
  restart) stop; sleep 2; start ;;
  status) health && echo "运行中: http://$COMFYUI_HOST:$COMFYUI_PORT (pid $(pid_of))" || echo "未运行" ;;
  logs) tail -f "$LOG_FILE" ;;
  *) echo "用法: $0 start|stop|restart|status|logs"; exit 1 ;;
esac
