#!/bin/bash
# drone_serve — local LLM inference endpoint
# Serves Gemma 4 31B Dense (Q4) via oMLX on all interfaces
#
# Usage: ./start.sh [--background]

set -euo pipefail

MODEL_DIR="${DRONE_SERVE_MODEL_DIR:-$HOME/models}"
HOST="${DRONE_SERVE_HOST:-0.0.0.0}"
PORT="${DRONE_SERVE_PORT:-8080}"
MAX_MODEL_MEMORY="${DRONE_SERVE_MAX_MEMORY:-30GB}"

echo "drone_serve starting..."
echo "  Model dir: $MODEL_DIR"
echo "  Endpoint:  http://${HOST}:${PORT}/v1"
echo "  Max memory: $MAX_MODEL_MEMORY"
echo ""

ARGS=(
    serve
    --model-dir "$MODEL_DIR"
    --host "$HOST"
    --port "$PORT"
    --max-model-memory "$MAX_MODEL_MEMORY"
)

if [ "${1:-}" = "--background" ]; then
    echo "Starting in background... (PID file: /tmp/drone_serve.pid)"
    nohup omlx "${ARGS[@]}" > /tmp/drone_serve.log 2>&1 &
    echo $! > /tmp/drone_serve.pid
    echo "PID: $(cat /tmp/drone_serve.pid)"
    echo "Log: /tmp/drone_serve.log"
else
    omlx "${ARGS[@]}"
fi
