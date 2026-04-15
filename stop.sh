#!/bin/bash
# Stop drone_serve

PID_FILE="/tmp/drone_serve.pid"

if [ -f "$PID_FILE" ]; then
    PID=$(cat "$PID_FILE")
    if kill -0 "$PID" 2>/dev/null; then
        echo "Stopping drone_serve (PID: $PID)..."
        kill "$PID"
        rm -f "$PID_FILE"
        echo "Stopped."
    else
        echo "Process $PID not running. Cleaning up PID file."
        rm -f "$PID_FILE"
    fi
else
    echo "No PID file found. Checking for running omlx..."
    pkill -f "omlx serve" && echo "Killed." || echo "Not running."
fi
