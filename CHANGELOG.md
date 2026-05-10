# drone_serve changelog

## Model History

| Date | Model | Size (Q4) | Active Params | Why |
|------|-------|-----------|---------------|-----|
| 2026-05-08 | Gemma 4 31B Dense (`unsloth/gemma-4-31b-it-UD-MLX-4bit`) | 22.76 GB | 31B | Initial setup. Best quality at the time. |
| 2026-05-09 | Gemma 4 26B MoE A4B (`FakeRockert543/gemma-4-26b-a4b-it-MLX-4bit`) | 16.4 GB | 3.8B | OOM fix. Smaller footprint, but only 3.8B params active per token. |
| 2026-05-10 | **Qwen3 14B Dense DWQ** (`mlx-community/Qwen3-14B-4bit-DWQ-053125`) | 7.8 GB | 14.8B | Best of both worlds: small footprint, 4x more active intelligence than MoE. |

Models stored in `~/models/`. Retired models moved to `~/models/.<name>-retired/`.

## OOM Saga (Gemma 4 31B)

The 31B dense model needed ~28.5 GB just for weights + KV cache. On a 36 GB M3 MacBook Pro, that left almost nothing for macOS, WindowServer, and other processes.

### Symptoms

- **Exit 134** (SIGABRT): `kIOGPUCommandBufferCallbackErrorOutOfMemory` — Metal GPU ran out of unified memory during KV cache store operations.
- **Exit 139** (SIGKILL): Process memory enforcer killed omlx after it exceeded the auto-calculated limit.
- Crash frequency accelerated: 2h23m → 45m → 4m uptime. Each crash left orphaned SSD cache files (index entries for files never finished writing).
- Magenta rectangles behind macOS menubar — WindowServer GPU buffer corruption from memory pressure.

### Fixes Attempted (in order)

1. **Memory limit 24→30 GB** (`DRONE_SERVE_MAX_MEMORY`). Gave the model enough room for weights but didn't address KV cache pressure.

2. **`max-process-memory auto`** (28.8 GB = 36 GB - 8 GB). Enabled omlx's built-in memory enforcer. **Did not help** — the enforcer monitors Python process RSS, not Metal GPU allocations. The OOM happens in GPU memory, which the enforcer can't see.

3. **hot_cache 4 GB → 1 GB** (`DRONE_SERVE_HOT_CACHE`). Reduced in-memory KV cache that competes with model weights for unified memory. Helped but not enough — 0-request crashes continued (OOM during model load + system prompt prefill).

4. **Switched to smaller model** (see Model History). The only real fix.

### Lessons

- On Apple Silicon, `max-process-memory` is ineffective for GPU OOM. The Metal allocator and Python RSS are separate memory domains.
- `hot_cache` is the primary OOM tuning knob for omlx on unified memory machines.
- A model that fits in 65% of total RAM is the safe threshold. The 31B at 22.76 GB = 63% of 36 GB — right at the edge.
- Orphaned SSD cache files from crashes are harmless (warnings on startup) but accumulate. Clear with `rm -rf ~/.omlx/cache/` when restarting.

## Why Qwen3 14B Over Gemma 4 26B MoE

The 26B MoE (Mixture of Experts) model routes each token to a small subset of its parameters — only 3.8B out of 26B are active per token. This makes it fast and memory-efficient but dumb for agentic tasks:

- **Looping**: Model completes a step, can't confidently recall it, does it again.
- **Duplicate writes**: Journal entries written multiple times.
- **Stalling**: Plans created but never executed — model loses track of multi-step state.

Qwen3 14B Dense uses all 14.8B parameters on every token. At half the memory cost of the MoE, it delivers 4x the active intelligence per token. Native thinking mode (`<think>...</think>`) helps with multi-step reasoning. Native tool calling support.

**Memory comparison on 36 GB M3:**

| | 31B Dense | 26B MoE | 14B Dense |
|---|---|---|---|
| Model weights | 22.76 GB | 16.4 GB | 7.8 GB |
| KV cache (32K ctx) | ~1.5 GB | ~1.3 GB | ~1.3 GB |
| Headroom | ~12 GB | ~18 GB | ~27 GB |
| OOM risk | High | Low | None |

## Configuration Evolution

### start.sh changes

| Commit | Change | Why |
|--------|--------|-----|
| `a3e749d` | Auto-restart loop, crash logging | Server dies on OOM, needs to come back |
| `7a3ebfd` | Persistent logging to `logs/drone_serve.log`, `restarts.jsonl` | Need crash forensics |
| `fbe755c` | `DRONE_SERVE_MAX_MEMORY` 24→30 GB | Model needs more than 24 GB |
| `e3a1e3b` | `DRONE_SERVE_MAX_PROCESS` disabled→auto | Attempt to catch OOM (ineffective, see above) |
| `feefd6c` | `DRONE_SERVE_HOT_CACHE` 4→1 GB | Reduce Metal GPU memory pressure |
| `8a635f7` | Per-session request count in `restarts.jsonl` | Know how many requests completed before crash |
| `3589ae9` | Model comment updated, hot_cache restored to 4 GB | Smaller model = safe to use full cache again |

### Monitoring

Two monitors exist:

- **`monitor.sh` / `monitor_hist.py`** — Terminal sparkline histogram. Shows 60-minute scrolling request activity, uptime, session request count, crash history. Stdlib Python only.
- **`monitor.py`** — Rich TUI dashboard with panels for server status, throughput, memory, crash history, sparkline. Requires `rich` and `httpx`. Polls omlx's `/health` and `/api/status` endpoints.

### Client Configuration (Wolf → elow-mac)

Wolf (separate Mac) connects to drone_serve via `http://elow-mac.local:8080/v1` (Bonjour/mDNS).

OpenCode config on Wolf (`~/.config/opencode/opencode.json`):
```json
{
  "provider": {
    "drone": {
      "name": "Qwen3 14B Dense (DWQ Q4)",
      "api": "openai",
      "baseURL": "http://elow-mac.local:8080/v1",
      "models": {
        "Qwen3-14B-4bit-DWQ-053125": {
          "name": "Qwen3 14B Dense (DWQ Q4)",
          "limit": { "context": 32768, "output": 8192 }
        }
      }
    }
  }
}
```

Context limit of 32768 matches Qwen3-14B's native `max_position_embeddings` (40960 total = 32K context + 8K output buffer). KV cache at 32K is ~1.3 GB — trivial on this hardware.

### Thinking Mode

Qwen3 activates `<think>...</think>` reasoning automatically. OpenCode renders thinking in grey, response in white. Thinking tokens count against output budget. For agentic tasks (Maton dispatch), thinking improves multi-step reliability. For casual use, it's slow but harmless.

## SSD Cache

omlx's paged SSD cache at `~/.omlx/cache/` stores KV cache blocks to disk for reuse across requests. Current settings: 50 GB max, 256-token block size.

**Known issue**: Crashes during cache-store create orphaned index entries (file referenced but never written). These produce `WARNING` lines on startup but are harmless. They accumulate over time. Clear with `rm -rf ~/.omlx/cache/` — cache rebuilds from scratch on next session.

## Hardware

- **elow-mac**: MacBook Pro, Apple M3, 36 GB unified memory. Runs drone_serve.
- **Wolf**: Separate Mac. Runs OpenCode, connects to elow-mac as LLM backend.
