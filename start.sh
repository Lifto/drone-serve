#!/bin/bash
# drone_serve — local LLM inference endpoint
# Serves Gemma 4 31B Dense (Q4) via oMLX on all interfaces
#
# Usage: ./start.sh
#   Ctrl+C to stop. Auto-restarts on crash.
#
# Environment variables (all optional):
#   DRONE_SERVE_MODEL_DIR      Model directory (default: ~/models)
#   DRONE_SERVE_HOST           Bind address (default: 0.0.0.0)
#   DRONE_SERVE_PORT           Port (default: 8080)
#   DRONE_SERVE_MAX_MEMORY     Model weight memory (default: 22GB)
#   DRONE_SERVE_MAX_PROCESS    Total process memory cap (default: 80%)
#   DRONE_SERVE_HOT_CACHE      In-memory KV cache (default: 4GB)
#   DRONE_SERVE_SSD_CACHE      SSD KV cache overflow (default: 50GB)
#   DRONE_SERVE_MAX_CONCURRENT Max parallel requests (default: 1)

set -euo pipefail

MODEL_DIR="${DRONE_SERVE_MODEL_DIR:-$HOME/models}"
HOST="${DRONE_SERVE_HOST:-0.0.0.0}"
PORT="${DRONE_SERVE_PORT:-8080}"
MAX_MODEL_MEMORY="${DRONE_SERVE_MAX_MEMORY:-24GB}"
MAX_PROCESS_MEMORY="${DRONE_SERVE_MAX_PROCESS:-disabled}"
HOT_CACHE="${DRONE_SERVE_HOT_CACHE:-4GB}"
SSD_CACHE="${DRONE_SERVE_SSD_CACHE:-50GB}"
MAX_CONCURRENT="${DRONE_SERVE_MAX_CONCURRENT:-1}"
RESTART_DELAY="${DRONE_SERVE_RESTART_DELAY:-3}"

ARGS=(
    serve
    --model-dir "$MODEL_DIR"
    --host "$HOST"
    --port "$PORT"
    --max-model-memory "$MAX_MODEL_MEMORY"
    --max-process-memory "$MAX_PROCESS_MEMORY"
    --hot-cache-max-size "$HOT_CACHE"
    --paged-ssd-cache-max-size "$SSD_CACHE"
    --max-concurrent-requests "$MAX_CONCURRENT"
)

trap 'echo ""; echo "[drone_serve] stopping..."; kill $child 2>/dev/null; wait $child 2>/dev/null; echo "[drone_serve] stopped — $(date)"; exit 0' TERM INT

echo "drone_serve"
echo "  Model dir:      $MODEL_DIR"
echo "  Endpoint:       http://${HOST}:${PORT}/v1"
echo "  Model memory:   $MAX_MODEL_MEMORY"
echo "  Process memory: $MAX_PROCESS_MEMORY"
echo "  Hot KV cache:   $HOT_CACHE"
echo "  SSD KV cache:   $SSD_CACHE"
echo "  Concurrency:    $MAX_CONCURRENT"
echo ""

while true; do
    echo "[drone_serve] starting — $(date)"
    omlx "${ARGS[@]}" &
    child=$!
    wait $child || true
    echo "[drone_serve] died (exit $?), restarting in ${RESTART_DELAY}s — $(date)"
    sleep "$RESTART_DELAY"
done
