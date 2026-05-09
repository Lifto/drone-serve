# drone_serve — Bootstrap Guide

You are building **drone_serve**: a local LLM inference server that exposes an OpenAI-compatible API and auto-restarts on crash. Your job is to detect the target machine's hardware, pick the right inference engine and model, create the project files, download the model, and verify it works.

**Do not ask the user what engine or model to use. Detect the hardware and decide.**

---

## Step 1: Detect Hardware

Run these commands on the target machine. If building for a remote machine, run them over SSH or ask the user to provide the output.

### Identify Platform and Architecture

```bash
uname -s   # Darwin = macOS, Linux = Linux
uname -m   # arm64 = Apple Silicon (on macOS) or ARM Linux; x86_64 = Intel/AMD
```

### Identify GPU

**macOS (Apple Silicon check):**
```bash
sysctl -n machdep.cpu.brand_string   # "Apple M1", "Apple M2 Pro", etc.
```
If this returns an Apple chip name, the machine has Apple Silicon with unified memory. There is no discrete GPU — the GPU shares RAM with the CPU.

**Linux (NVIDIA check):**
```bash
nvidia-smi --query-gpu=name,memory.total --format=csv,noheader 2>/dev/null
```
If this succeeds, you have an NVIDIA GPU. The output shows GPU name and VRAM in MiB.

**Linux (AMD check):**
```bash
rocm-smi --showmeminfo vram 2>/dev/null
```
If this succeeds, you have an AMD GPU with ROCm support.

**No GPU:**
If all GPU checks fail, the machine is CPU-only.

### Measure Available Memory

**macOS (unified memory — GPU and CPU share this pool):**
```bash
sysctl -n hw.memsize   # Total RAM in bytes
```
Divide by 1073741824 to get GB. This is the total memory available to both the model and KV cache.

**Linux (system RAM):**
```bash
free -b | awk '/^Mem:/ {print $2}'   # Total RAM in bytes
```

**NVIDIA VRAM** (already captured above from nvidia-smi).

### Summary: What You Need

After running these commands, you should know:

| Fact | How to Get It |
|------|---------------|
| Platform | `uname -s` → Darwin or Linux |
| Architecture | `uname -m` → arm64 or x86_64 |
| GPU type | Apple Silicon / NVIDIA / AMD / None |
| Total memory | RAM (macOS) or VRAM (NVIDIA) in GB |

---

## Step 2: Select Inference Engine

Use the first matching rule:

| Hardware | Engine | Why |
|----------|--------|-----|
| Apple Silicon (macOS + arm64) | **oMLX** | Native Metal acceleration, unified memory, OpenAI-compatible API built in |
| NVIDIA GPU (nvidia-smi works) | **vLLM** | Highest throughput, tensor parallelism, native FP8 |
| AMD GPU (ROCm available) | **llama.cpp** | Best ROCm support via Vulkan/ROCm backends |
| CPU only | **llama.cpp** | Optimized C++ with AVX2/AVX-512, runs anywhere |

**Fallback:** If the primary engine fails to install, fall back to **llama.cpp** — it runs on everything.

---

## Step 3: Select Model

The model must fit in available memory with room left for KV cache and the OS.

### Memory Budget

```
Available memory for model = Total memory × 0.65
```

Reserve 35% for KV cache, OS overhead, and inference workspace. On Apple Silicon, this margin is important because the GPU, CPU, and OS all compete for the same unified memory pool.

### Model Size Tiers (at 4-bit quantization)

| Available Memory | Max Model Params | Example Models |
|-----------------|-------------------|----------------|
| 4–6 GB | 1–3B | `gemma-3-1b-it`, `phi-4-mini` |
| 6–10 GB | 7–9B | `llama-3.1-8b-instruct`, `gemma-2-9b-it` |
| 10–18 GB | 13–14B | `llama-3.1-13b-instruct`, `qwen2.5-14b-instruct` |
| 18–28 GB | 27–32B | `gemma-4-31b-it`, `qwen2.5-32b-instruct` |
| 28–50 GB | 70–72B | `llama-3.1-70b-instruct`, `qwen2.5-72b-instruct` |
| 50+ GB | 100B+ | `llama-3.1-405b` (needs multi-GPU or heavy quant) |

Pick the largest model that fits. Bigger models are smarter.

### Model Format by Engine

Each engine requires models in a specific format. Download the right one:

| Engine | Format | HuggingFace Suffix | Example Repo |
|--------|--------|--------------------|--------------|
| oMLX | MLX | `-MLX-4bit`, `-MLX-8bit` | `unsloth/gemma-4-31b-it-UD-MLX-4bit` |
| vLLM | Safetensors / AWQ / GPTQ | `-AWQ`, `-GPTQ-Int4` | `TheBloke/Llama-2-7B-Chat-AWQ` |
| llama.cpp | GGUF | `-GGUF` | `ggml-org/gemma-3-1b-it-GGUF` |

### How to Find Models on HuggingFace

Search HuggingFace for: `{model_name} {format_suffix}`

Example searches:
- oMLX: `gemma-4-31b-it MLX 4bit`
- vLLM: `llama-3.1-8b-instruct AWQ`
- llama.cpp: `gemma-3-1b-it GGUF`

Prefer models from these publishers (quality and trust):
- `meta-llama` (official Meta)
- `google` (official Google)
- `Qwen` (official Alibaba)
- `unsloth` (high-quality MLX/GGUF quants)
- `mlx-community` (MLX community conversions)
- `ggml-org` (official GGUF conversions)
- `bartowski` (reliable GGUF quants)

For instruction-following (chat) models, look for `-it`, `-instruct`, or `-chat` in the name.

---

## Step 4: Create Project Files

Create a directory for the project and initialize it as a git repo.

```bash
mkdir drone_serve && cd drone_serve
git init
```

### File: `download.sh`

Downloads the model from HuggingFace. Adapt the `MODEL_REPO` and `MODEL_NAME` for your chosen model.

```bash
#!/bin/bash
set -euo pipefail

MODEL_DIR="${DRONE_SERVE_MODEL_DIR:-$HOME/models}"
MODEL_REPO="<huggingface_org>/<model_repo_name>"
MODEL_NAME="<local_directory_name>"

echo "Downloading $MODEL_REPO to $MODEL_DIR/$MODEL_NAME..."
mkdir -p "$MODEL_DIR"

# For oMLX / vLLM models (standard HuggingFace download):
hf download "$MODEL_REPO" --local-dir "$MODEL_DIR/$MODEL_NAME"

# For GGUF models (single file — adjust filename):
# hf download "$MODEL_REPO" "<filename>.gguf" --local-dir "$MODEL_DIR/$MODEL_NAME"

echo "Done! Model saved to: $MODEL_DIR/$MODEL_NAME"
echo "Start serving with: ./start.sh"
```

If `hf` is not found, install it: `pip install huggingface-hub` (provides the `hf` CLI).

### File: `start.sh`

The start script launches the engine with appropriate flags and restarts on crash. The template below is engine-specific — use the section that matches your selected engine.

#### start.sh — oMLX (Apple Silicon)

```bash
#!/bin/bash
# drone_serve — local LLM inference via oMLX
# Ctrl+C to stop. Auto-restarts on crash.

set -euo pipefail

MODEL_DIR="${DRONE_SERVE_MODEL_DIR:-$HOME/models}"
HOST="${DRONE_SERVE_HOST:-0.0.0.0}"
PORT="${DRONE_SERVE_PORT:-8080}"
MAX_MODEL_MEMORY="${DRONE_SERVE_MAX_MEMORY:-<model_size_gb + 2>GB}"
MAX_PROCESS_MEMORY="${DRONE_SERVE_MAX_PROCESS:-disabled}"
HOT_CACHE="${DRONE_SERVE_HOT_CACHE:-<see Memory Config below>}"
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
echo "  Hot KV cache:   $HOT_CACHE"
echo ""

while true; do
    echo "[drone_serve] starting — $(date)"
    omlx "${ARGS[@]}" &
    child=$!
    wait $child || true
    echo "[drone_serve] died (exit $?), restarting in ${RESTART_DELAY}s — $(date)"
    sleep "$RESTART_DELAY"
done
```

**oMLX Memory Config:**
- `MAX_MODEL_MEMORY`: Set to model file size + 2 GB headroom
- `HOT_CACHE`: This is the KV cache — the main OOM knob. Set to: `Total RAM - model size - 4GB (OS reserve)`. Example: 36GB machine, 23GB model → `HOT_CACHE=8GB`. Be conservative. If OOM crashes occur, reduce this.
- `MAX_PROCESS_MEMORY`: Set to `disabled` unless you have a specific reason. The model alone often exceeds any reasonable cap.
- `SSD_CACHE`: Overflow KV cache to SSD. Set generously (50GB+). Slower than RAM but prevents OOM.

**oMLX Install:**
```bash
pip install omlx
```

#### start.sh — vLLM (NVIDIA)

```bash
#!/bin/bash
# drone_serve — local LLM inference via vLLM
# Ctrl+C to stop. Auto-restarts on crash.

set -euo pipefail

MODEL_DIR="${DRONE_SERVE_MODEL_DIR:-$HOME/models/<model_name>}"
HOST="${DRONE_SERVE_HOST:-0.0.0.0}"
PORT="${DRONE_SERVE_PORT:-8000}"
GPU_MEMORY_UTIL="${DRONE_SERVE_GPU_MEM:-0.85}"
MAX_MODEL_LEN="${DRONE_SERVE_MAX_CTX:-4096}"
RESTART_DELAY="${DRONE_SERVE_RESTART_DELAY:-3}"

ARGS=(
    serve "$MODEL_DIR"
    --host "$HOST"
    --port "$PORT"
    --dtype auto
    --gpu-memory-utilization "$GPU_MEMORY_UTIL"
    --max-model-len "$MAX_MODEL_LEN"
)

trap 'echo ""; echo "[drone_serve] stopping..."; kill $child 2>/dev/null; wait $child 2>/dev/null; echo "[drone_serve] stopped — $(date)"; exit 0' TERM INT

echo "drone_serve"
echo "  Model:          $MODEL_DIR"
echo "  Endpoint:       http://${HOST}:${PORT}/v1"
echo "  GPU mem util:   $GPU_MEMORY_UTIL"
echo "  Max context:    $MAX_MODEL_LEN"
echo ""

while true; do
    echo "[drone_serve] starting — $(date)"
    vllm "${ARGS[@]}" &
    child=$!
    wait $child || true
    echo "[drone_serve] died (exit $?), restarting in ${RESTART_DELAY}s — $(date)"
    sleep "$RESTART_DELAY"
done
```

**vLLM Memory Config:**
- `GPU_MEMORY_UTIL`: Fraction of VRAM to use. `0.85` is safe. Push to `0.95` if you need more context.
- `MAX_MODEL_LEN`: Context window. Start at 4096. Increase if the model supports it and you have VRAM.

**vLLM Install:**
```bash
pip install vllm
```

#### start.sh — llama.cpp (Universal)

```bash
#!/bin/bash
# drone_serve — local LLM inference via llama-server
# Ctrl+C to stop. Auto-restarts on crash.

set -euo pipefail

MODEL_PATH="${DRONE_SERVE_MODEL:-$HOME/models/<model_name>.gguf}"
HOST="${DRONE_SERVE_HOST:-0.0.0.0}"
PORT="${DRONE_SERVE_PORT:-8080}"
CTX_SIZE="${DRONE_SERVE_CTX:-4096}"
GPU_LAYERS="${DRONE_SERVE_GPU_LAYERS:-99}"
PARALLEL="${DRONE_SERVE_PARALLEL:-1}"
RESTART_DELAY="${DRONE_SERVE_RESTART_DELAY:-3}"

ARGS=(
    -m "$MODEL_PATH"
    --host "$HOST"
    --port "$PORT"
    --ctx-size "$CTX_SIZE"
    --n-gpu-layers "$GPU_LAYERS"
    --parallel "$PARALLEL"
)

trap 'echo ""; echo "[drone_serve] stopping..."; kill $child 2>/dev/null; wait $child 2>/dev/null; echo "[drone_serve] stopped — $(date)"; exit 0' TERM INT

echo "drone_serve"
echo "  Model:          $MODEL_PATH"
echo "  Endpoint:       http://${HOST}:${PORT}/v1"
echo "  Context size:   $CTX_SIZE"
echo "  GPU layers:     $GPU_LAYERS"
echo ""

while true; do
    echo "[drone_serve] starting — $(date)"
    llama-server "${ARGS[@]}" &
    child=$!
    wait $child || true
    echo "[drone_serve] died (exit $?), restarting in ${RESTART_DELAY}s — $(date)"
    sleep "$RESTART_DELAY"
done
```

**llama.cpp Memory Config:**
- `GPU_LAYERS`: Set to `99` to offload everything to GPU. If OOM, reduce until stable. Set to `0` for CPU-only.
- `CTX_SIZE`: Context window. Larger = more memory. Start at 4096.
- `PARALLEL`: Concurrent requests. Each slot uses `CTX_SIZE` tokens of memory.

**llama.cpp Install:**
```bash
# macOS
brew install llama.cpp

# Linux (build from source with CUDA)
git clone https://github.com/ggml-org/llama.cpp
cd llama.cpp && cmake -B build -DGGML_CUDA=ON && cmake --build build --config Release
# Binary at build/bin/llama-server
```

### File: `.gitignore`

```
.venv/
__pycache__/
*.egg-info/
models/
```

### File: `pyproject.toml` (optional — only if you need `hf` CLI)

```toml
[project]
name = "drone-serve"
version = "0.1.0"
description = "Local LLM inference server"
requires-python = ">=3.12"
dependencies = [
    "huggingface-hub>=1.10.2",
]
```

### Make Scripts Executable

```bash
chmod +x start.sh download.sh
```

---

## Step 5: Download Model and Verify

```bash
./download.sh
```

Then start the server:
```bash
./start.sh
```

Test the endpoint with curl:
```bash
curl http://localhost:8080/v1/chat/completions \
  -H "Content-Type: application/json" \
  -d '{
    "model": "default",
    "messages": [{"role": "user", "content": "Say hello in one sentence."}],
    "max_tokens": 50
  }'
```

Adjust the port if your engine uses a different default (vLLM uses 8000).

If you get a JSON response with a completion, drone_serve is working. Commit the project:

```bash
git add -A && git commit -m "init drone_serve"
```

---

## Advanced: Selecting Models

### Choosing a Model Family

Not all models are equal. Here is a practical ranking for general-purpose instruction-following, as of mid-2026:

**Recommended by size class:**

| Size | First Choice | Second Choice | Notes |
|------|-------------|---------------|-------|
| 1–3B | Gemma 3 1B IT | Phi-4 Mini | Gemma punches above its weight |
| 7–9B | Llama 3.1 8B Instruct | Gemma 2 9B IT | Llama 3.1 is the workhorse |
| 13–14B | Qwen 2.5 14B Instruct | Llama 3.1 13B | Qwen excels at reasoning |
| 27–32B | Gemma 4 31B IT | Qwen 2.5 32B Instruct | Gemma 4 is state of the art at this tier |
| 70–72B | Llama 3.1 70B Instruct | Qwen 2.5 72B Instruct | Both excellent |

**Do not use** models without an instruction-tuning suffix (`-it`, `-instruct`, `-chat`). Base models are not trained for conversation and will produce incoherent output.

### Choosing Quantization

Quantization trades quality for size. At 4-bit, quality loss is minimal for most tasks.

| Quantization | Quality | Size vs FP16 | When to Use |
|-------------|---------|-------------|-------------|
| 4-bit (Q4_K_M, MLX-4bit) | Good | ~25% | Default choice. Best size/quality tradeoff. |
| 5-bit (Q5_K_M) | Better | ~31% | If you have a little extra room |
| 8-bit (Q8_0, MLX-8bit) | Very good | ~50% | When quality matters and memory allows |
| 16-bit (FP16) | Best | 100% | Only if you have abundant memory |

**Rule of thumb**: Use 4-bit unless the model is small enough to afford higher quantization within your memory budget. A 31B-4bit model will almost always beat a 14B-8bit model.

### Quantization Format Names on HuggingFace

When searching HuggingFace, you will see these suffixes:

**MLX (for oMLX):**
- `-MLX-4bit` — 4-bit MLX quantization
- `-MLX-8bit` — 8-bit MLX quantization
- `-UD-MLX-4bit` — Unsloth dynamic 4-bit (slightly better quality)
- Look in repos from `unsloth/` and `mlx-community/`

**GGUF (for llama.cpp):**
- `-GGUF` — the repo contains multiple quantization files
- Inside the repo, files are named like `model-Q4_K_M.gguf`, `model-Q8_0.gguf`
- Pick the quantization file that fits your memory
- `Q4_K_M` is the standard choice; `IQ4_XS` is newer and slightly better
- Look in repos from `ggml-org/`, `bartowski/`, `unsloth/`

**Safetensors/AWQ/GPTQ (for vLLM):**
- `-AWQ` — 4-bit activation-aware quantization (recommended for vLLM)
- `-GPTQ-Int4` — 4-bit GPTQ quantization
- No suffix usually means FP16 or BF16 (full precision)
- Look in repos from the model's official publisher

### Engine ↔ Format Compatibility

Each engine only loads specific formats. Do not mix them.

| Engine | Loads | Does NOT Load |
|--------|-------|---------------|
| oMLX | MLX format only | GGUF, AWQ, GPTQ, safetensors |
| vLLM | Safetensors, AWQ, GPTQ, FP8 | GGUF, MLX |
| llama.cpp | GGUF only | MLX, safetensors, AWQ |

---

## Advanced: Engine Details

### oMLX

**What it is**: Apple Silicon-native inference server built on the MLX framework. Exposes an OpenAI-compatible API at `/v1`.

**Key flags:**
| Flag | Purpose | Guidance |
|------|---------|----------|
| `--max-model-memory` | Cap on model weight memory | Model file size + 2GB |
| `--hot-cache-max-size` | KV cache in unified memory | **Primary OOM control.** Total RAM - model - 4GB (OS). Reduce on crashes. |
| `--paged-ssd-cache-max-size` | KV cache overflow to SSD | Set high (50GB+). Slow but prevents OOM. |
| `--max-process-memory` | Total process cap | Usually `disabled`. Model alone often exceeds reasonable caps. |
| `--max-concurrent-requests` | Parallel request limit | `1` for single-user. Each request claims KV cache. |

**OOM crashes**: If the server crashes with `kIOGPUCommandBufferCallbackErrorOutOfMemory`, reduce `--hot-cache-max-size`. This error means the KV cache grew beyond available unified memory.

**Install**: `pip install omlx`

### vLLM

**What it is**: High-performance inference engine for NVIDIA GPUs. Built-in PagedAttention, continuous batching, tensor parallelism.

**Key flags:**
| Flag | Purpose | Guidance |
|------|---------|----------|
| `--gpu-memory-utilization` | Fraction of VRAM to use | `0.85` default. Push to `0.95` for more context. |
| `--max-model-len` | Context window | Start at 4096. Increase if model supports it. |
| `--tensor-parallel-size` | Multi-GPU sharding | Set to number of GPUs. |
| `--dtype` | Precision | `auto` picks the best for your GPU. |
| `--quantization` | On-the-fly quantization | `awq`, `gptq`, `fp8` if model is pre-quantized. |

**Install**: `pip install vllm`

### llama.cpp

**What it is**: C++ inference engine that runs everywhere. CPU, NVIDIA (CUDA), AMD (ROCm/Vulkan), Apple Silicon (Metal).

**Key flags:**
| Flag | Purpose | Guidance |
|------|---------|----------|
| `--n-gpu-layers` (`-ngl`) | Layers offloaded to GPU | `99` = all. Reduce if OOM. `0` = CPU only. |
| `--ctx-size` (`-c`) | Context window | Affects memory. Start at 4096. |
| `--parallel` | Concurrent request slots | Each slot uses `ctx-size` tokens of RAM. |
| `--mlock` | Pin model in RAM | Prevents swapping. Use on dedicated servers. |

**GGUF quantization selection**: Inside a GGUF repo, choose one file:
- `Q4_K_M` — standard (best size/quality at 4-bit)
- `Q5_K_M` — slightly larger, slightly better
- `Q8_0` — 8-bit, noticeably better, 2x larger than Q4
- `IQ4_XS` — newest, best quality at 4-bit (if available)

**Install**: `brew install llama.cpp` (macOS) or build from source with GPU backend.

---

## Advanced: Remote Machine Setup

If you are building drone_serve for a machine you don't have a terminal on, ask the user to provide:

1. Output of `uname -s && uname -m`
2. Output of `nvidia-smi --query-gpu=name,memory.total --format=csv,noheader` (or "no NVIDIA GPU")
3. Output of `sysctl -n hw.memsize` (macOS) or `free -b | awk '/^Mem:/ {print $2}'` (Linux)
4. Whether they have `pip` / `brew` / `apt` available

If the user can give you SSH access, run the detection commands yourself.

Then follow the same decision process: pick engine based on GPU, pick model based on memory, generate the project files, and give them to the user or push to a repo they can clone.

---

## Quick Reference Card

```
DETECT → SELECT ENGINE → SELECT MODEL → CREATE FILES → DOWNLOAD → VERIFY

Apple Silicon → oMLX → MLX-4bit model → start.sh with omlx serve
NVIDIA GPU   → vLLM  → AWQ model      → start.sh with vllm serve
AMD / CPU    → llama.cpp → GGUF Q4_K_M → start.sh with llama-server
```

All engines expose OpenAI-compatible endpoints. All start scripts include crash-restart supervisors. The API is at `http://<host>:<port>/v1/chat/completions`.
