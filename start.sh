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
#   DRONE_SERVE_MAX_MEMORY     Model weight memory (default: 24GB)
#   DRONE_SERVE_MAX_PROCESS    Total process memory cap (default: disabled)
#   DRONE_SERVE_HOT_CACHE      In-memory KV cache (default: 4GB)
#   DRONE_SERVE_SSD_CACHE      SSD KV cache overflow (default: 50GB)
#   DRONE_SERVE_MAX_CONCURRENT Max parallel requests (default: 1)
#   DRONE_SERVE_LOG_DIR        Log directory (default: ./logs)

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
LOG_DIR="${DRONE_SERVE_LOG_DIR:-./logs}"

# Persistent logging
mkdir -p "$LOG_DIR"
LOG_FILE="$LOG_DIR/drone_serve.log"
RESTART_LOG="$LOG_DIR/restarts.jsonl"

log() {
    local msg="[$(date -u '+%Y-%m-%dT%H:%M:%SZ')] $1"
    echo "$msg"
    echo "$msg" >> "$LOG_FILE"
}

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

trap 'echo ""; log "stopping..."; kill $child 2>/dev/null; wait $child 2>/dev/null; log "stopped"; exit 0' TERM INT

log "drone_serve starting"
log "  Model dir:      $MODEL_DIR"
log "  Endpoint:       http://${HOST}:${PORT}/v1"
log "  Model memory:   $MAX_MODEL_MEMORY"
log "  Process memory: $MAX_PROCESS_MEMORY"
log "  Hot KV cache:   $HOT_CACHE"
log "  SSD KV cache:   $SSD_CACHE"
log "  Concurrency:    $MAX_CONCURRENT"
log "  Log file:       $LOG_FILE"

while true; do
    start_time=$(date +%s)
    log "omlx starting"
    omlx "${ARGS[@]}" >> "$LOG_FILE" 2>&1 &
    child=$!
    exit_code=0
    wait $child || exit_code=$?
    end_time=$(date +%s)
    uptime=$((end_time - start_time))

    echo "{\"ts\":\"$(date -u '+%Y-%m-%dT%H:%M:%SZ')\",\"exit\":$exit_code,\"uptime_s\":$uptime}" >> "$RESTART_LOG"
    log "died (exit $exit_code, uptime ${uptime}s), restarting in ${RESTART_DELAY}s"
    sleep "$RESTART_DELAY"
done
