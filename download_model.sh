#!/bin/bash
# Download Gemma 4 31B Dense Q4 (MLX format) from HuggingFace
#
# This downloads ~18GB. Make sure you have space.

set -euo pipefail

MODEL_DIR="${DRONE_SERVE_MODEL_DIR:-$HOME/models}"
MODEL_REPO="unsloth/gemma-4-31b-it-UD-MLX-4bit"

echo "Downloading $MODEL_REPO to $MODEL_DIR..."
echo "This is ~18GB and may take a while."
echo ""

mkdir -p "$MODEL_DIR"

uv run huggingface-cli download \
    "$MODEL_REPO" \
    --local-dir "$MODEL_DIR/gemma-4-31b-it-UD-MLX-4bit" \
    --local-dir-use-symlinks False

echo ""
echo "Done! Model saved to: $MODEL_DIR/gemma-4-31b-it-UD-MLX-4bit"
echo "Start serving with: ./start.sh"
