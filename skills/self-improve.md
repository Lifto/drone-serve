# Self-Improvement — drone_serve Health & Tuning

You are maintaining a drone_serve instance. This file tells you how to check its health, detect problems, and fix them. Run this procedure when asked to check on drone_serve, or when you notice it crashed.

**You decide what to change. Do not ask the user unless you are genuinely uncertain about a destructive action (like switching to a smaller model).**

---

## Data Sources

### Live Endpoints (while server is running)

| Endpoint | Auth | What It Returns |
|----------|------|-----------------|
| `GET /health` | None | Server status, model count, loaded count, memory usage |
| `GET /api/status` | API key | Uptime, total requests, token counts (prompt/completion/cached), cache efficiency, active/waiting requests, loaded models |
| `GET /admin/api/stats` | Admin | Avg prefill tps, avg generation tps, per-model breakdown, cache stats. Supports `?scope=session` or `?scope=alltime` |

```bash
curl -s http://localhost:8080/health | python3 -m json.tool
curl -s http://localhost:8080/api/status | python3 -m json.tool
```

Key fields from `/api/status`: `uptime_seconds`, `total_requests`, `total_completion_tokens`/`total_prompt_tokens`, `cache_efficiency`, `active_requests`/`waiting_requests`.

### oMLX's Own Logs

- oMLX writes to `~/.omlx/logs/server.log` (daily rotation)
- Per-request lines look like: `Chat completion: 256 tokens in 2.34s (109.4 tok/s)`
- Persists metrics across restarts in `~/.omlx/stats.json`

### drone_serve Logs

All data lives in the `logs/` directory (git-ignored):

| File | Format | Contains |
|------|--------|----------|
| `logs/drone_serve.log` | Plain text, timestamped lines | Server stdout/stderr — startup banners, request logs, errors, crash output |
| `logs/restarts.jsonl` | One JSON object per line | Every crash: `{"ts":"...","exit":<code>,"uptime_s":<seconds>}` |
| `logs/tuning.log` | Plain text, dated entries | Audit trail of health checks and tuning decisions |

`start.sh` is the configuration — all tunable values are env-var defaults at the top of the file.

---

## Step 0: Quick Health Check

Fast path — if the server is running, check endpoints before parsing logs:

```bash
curl -sf http://localhost:8080/health > /dev/null 2>&1
```

If that succeeds, the server is up. Then check `/api/status`:

```bash
curl -s http://localhost:8080/api/status | python3 -m json.tool
```

Interpret the results:

| Finding | Meaning |
|---------|---------|
| `uptime_seconds` < 300 with high `total_requests` | Recently restarted, may be crash-looping |
| `cache_efficiency` < 10% | Prefix cache not helping — check if prompts vary wildly |
| `active_requests` at limit and `waiting_requests` > 0 | Saturated — consider increasing `MAX_CONCURRENT` |

If `curl` fails, the server is down. Go to Step 1.

---

## Step 1: Read the Crash Log

```bash
cat logs/restarts.jsonl
```

If the file doesn't exist or is empty, the server hasn't crashed. Skip to Step 3.

Count total restarts:
```bash
wc -l < logs/restarts.jsonl
```

Check the last 5 crashes:
```bash
tail -5 logs/restarts.jsonl
```

Look for patterns in the output:

| Pattern | Meaning |
|---------|---------|
| All `uptime_s` values are small (< 60) | Server crashes shortly after starting. Likely OOM or bad config. |
| `uptime_s` values are large (1000+) then suddenly small | Was stable, something changed. Check resource drift (Step 3). |
| `exit` code is 137 or 9 | Killed by OS (OOM killer). Reduce memory usage. |
| `exit` code is 139 | Segfault. Could be model corruption or engine bug. |
| `exit` code is 0 | Clean exit. Probably user-initiated, not a problem. |
| Crashes getting more frequent over time | Memory leak or resource exhaustion. Restart clears it temporarily. |

## Step 2: Read the Server Log

```bash
tail -200 logs/drone_serve.log
```

Search for known error signatures:

```bash
grep -i "out of memory\|OOM\|kIOGPU\|SIGKILL\|oom-kill" logs/drone_serve.log | tail -10
```

| Error Signature | Diagnosis | Fix |
|----------------|-----------|-----|
| `kIOGPUCommandBufferCallbackErrorOutOfMemory` | KV cache exceeded Metal GPU memory | Reduce `HOT_CACHE` in start.sh by 1-2GB |
| `oom-kill` or `Killed` | OS killed the process for using too much RAM | Reduce `HOT_CACHE`. If already low, model is too large for this machine. |
| `CUDA out of memory` | NVIDIA VRAM exhausted | Reduce `--gpu-memory-utilization` or `--max-model-len` |
| `Connection refused` on startup | Port already in use | Another instance running, or port conflict. Kill it or change `PORT`. |
| `Model not found` or `No such file` | Model directory wrong or download incomplete | Re-run `download.sh`. Check `MODEL_DIR` in start.sh. |
| No errors, just stops | Engine exited cleanly for unknown reason | Check if system went to sleep. Check disk space. |

You can also check oMLX's own log at `~/.omlx/logs/server.log` — it has per-request token throughput and latency data that drone_serve.log may not capture.

## Step 3: Detect Resource Changes

The machine's hardware may have changed since drone_serve was last configured. Check current resources and compare to what start.sh assumes.

### macOS (Apple Silicon)

```bash
# Total unified memory
sysctl -n hw.memsize | awk '{printf "%.0f GB\n", $1/1073741824}'

# Current memory pressure
memory_pressure

# Disk space for SSD cache
df -h . | tail -1 | awk '{print "Free disk:", $4}'
```

### Linux

```bash
# Total RAM
free -g | awk '/^Mem:/ {print $2, "GB"}'

# NVIDIA VRAM (if applicable)
nvidia-smi --query-gpu=memory.total,memory.used --format=csv,noheader 2>/dev/null

# Disk space
df -h . | tail -1 | awk '{print "Free disk:", $4}'
```

### Compare to Current Config

Read the current defaults from start.sh:
```bash
grep -E "^(MAX_MODEL_MEMORY|HOT_CACHE|SSD_CACHE)=" start.sh
```

**Decision rules:**

| Finding | Action |
|---------|--------|
| Total RAM increased (e.g., was 36GB, now 64GB) | Increase `HOT_CACHE` proportionally. Consider a larger model. |
| Total RAM decreased (VM resized smaller) | Decrease `HOT_CACHE`. Possibly downsize model. |
| Disk space < 60GB free | Reduce `SSD_CACHE` to available space minus 10GB buffer. |
| New GPU detected (wasn't there before) | Consider switching engine (see BOOTSTRAP.md). |
| GPU removed | Switch to CPU engine (llama.cpp). |
| Memory pressure consistently "critical" | Reduce `HOT_CACHE` by 2GB. If already at 1GB, model is too large. |

## Step 4: Apply Fixes

Edit `start.sh` to change the defaults. The values are shell variables near the top of the file.

**Tuning HOT_CACHE (the most common fix):**
- This is the primary OOM control knob on Apple Silicon
- Formula: `Total RAM - model size - 4GB (OS) = max HOT_CACHE`
- Example: 36GB RAM, 23GB model → max 9GB, set to 6-8GB for safety
- After OOM crash: reduce by 1-2GB from current value
- After 7+ days stable: consider increasing by 1GB for longer context

**Tuning MAX_MODEL_MEMORY:**
- Set to actual model file size + 2GB headroom
- Check model size: `du -sh ~/models/<model_dir>`

**When to change the model (rare, escalate to user first):**
- Repeated OOM even with HOT_CACHE at 1GB → model too large
- Machine has significantly more RAM now → could run a bigger model
- Suggest the change, explain why, let the user decide

After editing start.sh, restart the server:
```bash
# Kill current instance (Ctrl+C if in foreground, or:)
pkill -f "omlx serve"

# Start fresh
./start.sh
```

Monitor for 5 minutes. Check that no new crashes appear:
```bash
sleep 300 && tail -3 logs/restarts.jsonl
```

## Step 5: Record What You Did

Write a brief summary of what you found and changed. Append to `logs/tuning.log`:

```
[YYYY-MM-DD] Health check
- Restarts in last 7 days: N
- Diagnosis: <what you found>
- Action: <what you changed, or "no changes needed">
- Config: HOT_CACHE=XGB, MAX_MODEL_MEMORY=YGB
- Throughput: <tokens/sec from /api/status or log>
- Cache efficiency: <% from /api/status>
```

If the file doesn't exist, create it. This is the audit trail for tuning decisions.

---

## When to Run This

- **After a crash** — read the logs, diagnose, fix
- **Weekly health check** — even if no crashes, check resource drift
- **After hardware changes** — new RAM, new GPU, disk changes
- **When asked** — "how is drone_serve doing?"

## What NOT to Do

- Do not delete log files. They're the diagnostic history.
- Do not set `HOT_CACHE` higher than `Total RAM - model size - 4GB`.
- Do not change the model without telling the user.
- Do not modify the restart supervisor loop (the `while true` in start.sh). It's correct as-is.
- Do not install additional dependencies without explaining why.
