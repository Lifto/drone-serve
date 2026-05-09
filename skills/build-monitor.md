# Build: drone_serve Terminal Monitor

**Input**: this file  
**Output**: `monitor.py` in the drone_serve root  
**Goal**: A live terminal dashboard that feels like a Winamp skin from 1999, not a corporate status page.

---

## Context

`drone_serve` wraps a local LLM inference engine (oMLX) with crash recovery and structured logging. The monitor gives you a live view of server health, throughput, and crash history without leaving the terminal.

One file. No web UI. No database. Just Rich and httpx.

---

## Endpoints

### `GET http://localhost:8080/health`
No auth required. Returns server status and memory info.

```json
{
  "status": "ok",
  "model_count": 3,
  "loaded_model_count": 1,
  "memory_usage_gb": 25.8
}
```

### `GET http://localhost:8080/api/status`
Requires `Authorization: Bearer <api_key>` header (or `X-API-Key`). Returns runtime stats.

```json
{
  "uptime_seconds": 86400,
  "total_requests": 1204,
  "total_prompt_tokens": 2400000,
  "total_completion_tokens": 800000,
  "cache_efficiency": 87.3,
  "active_requests": 1,
  "waiting_requests": 0,
  "loaded_model": "gemma-4-27b"
}
```

### `GET http://localhost:8080/admin/api/stats`
Requires admin key. Supports `?scope=session` or `?scope=alltime`. Returns throughput breakdown.

```json
{
  "avg_prefill_tps": 450.2,
  "avg_generation_tps": 109.4,
  "models": [
    { "name": "gemma-4-27b", "requests": 1204, "tokens": 3200000 }
  ],
  "cache_hits": 8730,
  "cache_misses": 1270
}
```

**Auth handling**: In local dev, keys are often absent. Start every request unauthenticated. If you get 401 or 403, check for `DRONE_API_KEY` and `DRONE_ADMIN_KEY` env vars and retry once. If still failing, show `?` for that field and move on. Never crash on auth failure.

---

## Local Data Sources

### `logs/restarts.jsonl`
One JSON object per line, one line per crash/restart event.

```jsonl
{"ts":"2026-05-09T12:34:56Z","exit":137,"uptime_s":3421}
{"ts":"2026-05-08T03:12:00Z","exit":0,"uptime_s":86400}
```

Read this on startup and refresh every 30 seconds. Show the last 5 entries in the crash panel. Classify exit codes: `137` = OOM kill, `0` = clean shutdown, anything else = crash.

### `logs/drone_serve.log`
Timestamped server output. Grep for lines containing `tok/s` to extract throughput history. Parse the float before `tok/s`. Use these to seed the sparkline on startup (last 60 values).

---

## Layout

This is a guide. Adapt proportions to terminal width. The three-column middle section is the core — don't drop it.

```
╔══════════════════════════════════════════════════════════╗
║  ▄▀▄ DRONE_SERVE ▄▀▄           ⏱ uptime: 2d 14h 32m   ║
╠══════════════════════════════════════════════════════════╣
║ SERVER          │ THROUGHPUT        │ MEMORY            ║
║ Status: ● LIVE  │ Req/min: 12.4     │ Model: 22.7 GB   ║
║ Model: gemma-4  │ Tok/s:   109.4    │ Cache:  3.1 GB   ║
║ Port:  8080     │ Cache:   87.3%    │ Total: 25.8 GB   ║
║                 │ Active: 1/1       │                   ║
╠══════════════════════════════════════════════════════════╣
║ RECENT CRASHES                           last 5 shown   ║
║ 2026-05-09 12:34  exit=137  uptime=3421s  [OOM KILL]   ║
║ 2026-05-08 03:12  exit=0    uptime=86400s [CLEAN]      ║
║                                                         ║
╠══════════════════════════════════════════════════════════╣
║ ▁▂▃▄▅▆▇█▇▆▅▄▃▂▁▂▃▅▇ tok/s (last 60s)                 ║
╚══════════════════════════════════════════════════════════╝
```

---

## Aesthetic: Winamp Skin

This is the most important section. The dashboard should feel like a late-90s Winamp skin. Not a Grafana panel. Not a corporate status page. Neon. Dense. Slightly aggressive.

**Color palette** (Rich color names or hex):
- Background: `black` or `grey7`
- Primary text: `bright_cyan`
- Labels/keys: `bright_magenta`
- Values: `bright_white`
- Status LIVE: `bright_green` dot `●`
- Status DOWN: `bright_red` dot `●`
- Status DEGRADED: `bright_yellow` dot `●`
- Crash rows: `red` for OOM, `dim white` for clean, `yellow` for unknown
- Sparkline bars: gradient from `cyan` (low) to `magenta` (high) if Rich supports it, otherwise `bright_cyan`

**Borders**: Use `box.HEAVY` or `box.DOUBLE` from `rich.box`. Not the default thin lines.

**Header**: Stylized. Use decorative Unicode characters around the title. `▄▀▄` or similar. Include the uptime right-aligned in the same header row.

**Density**: Pack it tight. Labels are short. Values are right-aligned where possible. No blank lines between data rows unless separating sections.

**Sparkline**: Unicode block characters `▁▂▃▄▅▆▇█`. Map the rolling window min/max to the 8 levels. If all values are 0, show a flat `▁▁▁▁▁▁▁▁` line. Label it with current tok/s on the right.

---

## Behavior

**Poll interval**: 2 seconds default. `--interval N` flag overrides.

**Server down**: Show `● DOWN` in red. Keep polling. Don't exit. Show last known values as dim/greyed out.

**HTTP errors**: Any non-200 response means show `?` for fields from that endpoint. Log nothing. Just display `?`.

**Connection refused**: Treat as DOWN. Don't stack-trace. Catch `httpx.ConnectError` and `httpx.TimeoutException`.

**Crash history**: Read `logs/restarts.jsonl` at startup. Re-read every 30 seconds (not every poll). If the file doesn't exist, show "no crash history" in dim text.

**Sparkline buffer**: Rolling deque of 60 values (one per second, or one per poll if interval > 1s). Push `0.0` when no tok/s data is available. Seed from log file on startup.

**Keyboard**: `q` quits cleanly. Ctrl+C also quits cleanly. Use Rich's `Live` context manager so the terminal is restored properly on exit.

**Port**: Default `8080`. `--port N` flag overrides. Construct `BASE_URL` from port.

**Narrow terminal handling**:
- Below 80 columns: hide the sparkline panel
- Below 60 columns: stack SERVER / THROUGHPUT / MEMORY vertically instead of side by side
- Always show the header and crash panel

---

## Technical Requirements

**File**: `monitor.py` in the drone_serve root directory.

**Dependencies** (add to `pyproject.toml`):
```toml
[project.dependencies]
rich = ">=13.0"
httpx = ">=0.27"
```

**Runtime**: `uv run python monitor.py`. Optionally wire up a CLI entry point `maton monitor` if the project already has a CLI group.

**Python**: 3.10+. `match`/`case` is fine. `X | Y` union types are fine.

**No classes required**. Functions + Rich `Live` loop is the right shape. Keep it flat and readable.

---

## Implementation Sketch

This is a starting point, not a contract. Adapt freely.

```python
import asyncio
import json
import os
from collections import deque
from datetime import datetime, timezone
from pathlib import Path

import httpx
from rich.console import Console
from rich.layout import Layout
from rich.live import Live
from rich.panel import Panel
from rich.table import Table
from rich.text import Text
import rich.box as box

POLL_INTERVAL = 2.0
BASE_URL = "http://localhost:8080"
SPARKLINE_CHARS = "▁▂▃▄▅▆▇█"
RESTARTS_PATH = Path("logs/restarts.jsonl")
LOG_PATH = Path("logs/drone_serve.log")

tok_history: deque[float] = deque(maxlen=60)


async def poll_health(client: httpx.AsyncClient) -> dict:
    try:
        r = await client.get(f"{BASE_URL}/health", timeout=2.0)
        return r.json() if r.status_code == 200 else {}
    except (httpx.ConnectError, httpx.TimeoutException):
        return {"_down": True}


async def poll_status(client: httpx.AsyncClient) -> dict:
    headers = {}
    if key := os.getenv("DRONE_API_KEY"):
        headers["Authorization"] = f"Bearer {key}"
    try:
        r = await client.get(f"{BASE_URL}/api/status", headers=headers, timeout=2.0)
        if r.status_code in (401, 403):
            return {}
        return r.json() if r.status_code == 200 else {}
    except (httpx.ConnectError, httpx.TimeoutException):
        return {}


async def poll_admin_stats(client: httpx.AsyncClient) -> dict:
    headers = {}
    if key := os.getenv("DRONE_ADMIN_KEY"):
        headers["Authorization"] = f"Bearer {key}"
    try:
        r = await client.get(
            f"{BASE_URL}/admin/api/stats",
            headers=headers,
            params={"scope": "session"},
            timeout=2.0,
        )
        if r.status_code in (401, 403):
            return {}
        return r.json() if r.status_code == 200 else {}
    except (httpx.ConnectError, httpx.TimeoutException):
        return {}


def read_restarts() -> list[dict]:
    if not RESTARTS_PATH.exists():
        return []
    lines = []
    try:
        for line in RESTARTS_PATH.read_text().splitlines():
            line = line.strip()
            if line:
                lines.append(json.loads(line))
    except Exception:
        pass
    return lines[-5:]


def classify_exit(code: int) -> tuple[str, str]:
    match code:
        case 0:
            return "[CLEAN]", "dim white"
        case 137:
            return "[OOM KILL]", "red"
        case _:
            return f"[EXIT {code}]", "yellow"


def format_uptime(seconds: int) -> str:
    d, rem = divmod(seconds, 86400)
    h, rem = divmod(rem, 3600)
    m, _ = divmod(rem, 60)
    if d:
        return f"{d}d {h}h {m}m"
    if h:
        return f"{h}h {m}m"
    return f"{m}m"


def build_sparkline(history: deque[float]) -> str:
    if not history:
        return SPARKLINE_CHARS[0] * 20
    lo, hi = min(history), max(history)
    span = hi - lo or 1.0
    chars = []
    for v in history:
        idx = int((v - lo) / span * 7)
        chars.append(SPARKLINE_CHARS[idx])
    return "".join(chars)


def build_layout(
    health: dict,
    status: dict,
    admin: dict,
    restarts: list[dict],
    console_width: int,
) -> Layout:
    is_down = health.get("_down", False)
    status_dot = Text("● DOWN", style="bold bright_red") if is_down else Text("● LIVE", style="bold bright_green")

    # SERVER panel
    server_text = Text()
    server_text.append("Status  ", style="bright_magenta")
    server_text.append_text(status_dot)
    server_text.append("\n")
    server_text.append("Model   ", style="bright_magenta")
    server_text.append(status.get("loaded_model", "?"), style="bright_white")
    server_text.append("\n")
    server_text.append("Port    ", style="bright_magenta")
    server_text.append(str(BASE_URL.split(":")[-1]), style="bright_white")

    # THROUGHPUT panel
    tps = admin.get("avg_generation_tps", None)
    tps_str = f"{tps:.1f}" if tps is not None else "?"
    active = status.get("active_requests", "?")
    waiting = status.get("waiting_requests", "?")
    cache_eff = status.get("cache_efficiency", None)
    cache_str = f"{cache_eff:.1f}%" if cache_eff is not None else "?"

    # Rough req/min from total_requests + uptime
    req_min = "?"
    if (tr := status.get("total_requests")) and (up := status.get("uptime_seconds")):
        req_min = f"{tr / (up / 60):.1f}" if up > 0 else "?"

    throughput_text = Text()
    throughput_text.append("Req/min  ", style="bright_magenta")
    throughput_text.append(str(req_min), style="bright_white")
    throughput_text.append("\n")
    throughput_text.append("Tok/s    ", style="bright_magenta")
    throughput_text.append(tps_str, style="bright_cyan")
    throughput_text.append("\n")
    throughput_text.append("Cache    ", style="bright_magenta")
    throughput_text.append(cache_str, style="bright_white")
    throughput_text.append("\n")
    throughput_text.append("Active   ", style="bright_magenta")
    throughput_text.append(f"{active}/{waiting}", style="bright_white")

    # MEMORY panel
    mem_total = health.get("memory_usage_gb", None)
    mem_str = f"{mem_total:.1f} GB" if mem_total is not None else "?"
    memory_text = Text()
    memory_text.append("Total  ", style="bright_magenta")
    memory_text.append(mem_str, style="bright_white")

    # Uptime header
    uptime_s = status.get("uptime_seconds", 0)
    uptime_str = format_uptime(uptime_s) if uptime_s else "?"

    header = Text()
    header.append("▄▀▄ DRONE_SERVE ▄▀▄", style="bold bright_magenta")
    header.append("  " + "⏱ uptime: ", style="bright_cyan")
    header.append(uptime_str, style="bright_white")

    # Crash rows
    crash_text = Text()
    if not restarts:
        crash_text.append("no crash history", style="dim")
    else:
        for r in reversed(restarts):
            ts = r.get("ts", "?")
            try:
                dt = datetime.fromisoformat(ts.replace("Z", "+00:00"))
                ts_fmt = dt.strftime("%Y-%m-%d %H:%M")
            except Exception:
                ts_fmt = ts
            exit_code = r.get("exit", "?")
            uptime_s_crash = r.get("uptime_s", "?")
            label, color = classify_exit(exit_code) if isinstance(exit_code, int) else ("?", "dim")
            crash_text.append(f"{ts_fmt}  exit={exit_code}  uptime={uptime_s_crash}s  ", style="dim white")
            crash_text.append(label, style=color)
            crash_text.append("\n")

    # Sparkline
    sparkline_str = build_sparkline(tok_history)
    current_tps = f"{tok_history[-1]:.1f}" if tok_history else "0.0"
    sparkline_text = Text()
    sparkline_text.append(sparkline_str, style="bright_cyan")
    sparkline_text.append(f"  tok/s (last {len(tok_history)}s)  current: ", style="dim")
    sparkline_text.append(current_tps, style="bright_magenta")

    # Assemble layout
    layout = Layout()
    layout.split_column(
        Layout(Panel(header, box=box.HEAVY, style="on black"), name="header", size=3),
        Layout(name="middle", size=7),
        Layout(Panel(crash_text, title="[bright_magenta]RECENT CRASHES[/]", box=box.HEAVY, style="on black"), name="crashes", size=7),
        Layout(Panel(sparkline_text, box=box.HEAVY, style="on black"), name="sparkline", size=3),
    )

    if console_width >= 60:
        layout["middle"].split_row(
            Layout(Panel(server_text, title="[bright_magenta]SERVER[/]", box=box.HEAVY, style="on black"), name="server"),
            Layout(Panel(throughput_text, title="[bright_magenta]THROUGHPUT[/]", box=box.HEAVY, style="on black"), name="throughput"),
            Layout(Panel(memory_text, title="[bright_magenta]MEMORY[/]", box=box.HEAVY, style="on black"), name="memory"),
        )
    else:
        layout["middle"].split_column(
            Layout(Panel(server_text, title="[bright_magenta]SERVER[/]", box=box.HEAVY, style="on black")),
            Layout(Panel(throughput_text, title="[bright_magenta]THROUGHPUT[/]", box=box.HEAVY, style="on black")),
        )

    if console_width < 80:
        layout["sparkline"].visible = False

    return layout


async def main(port: int = 8080, interval: float = POLL_INTERVAL):
    global BASE_URL
    BASE_URL = f"http://localhost:{port}"

    restarts = read_restarts()
    last_restart_read = asyncio.get_event_loop().time()

    console = Console()

    async with httpx.AsyncClient() as client:
        with Live(console=console, refresh_per_second=int(1 / interval) + 1, screen=True) as live:
            while True:
                now = asyncio.get_event_loop().time()
                if now - last_restart_read > 30:
                    restarts = read_restarts()
                    last_restart_read = now

                health, status, admin = await asyncio.gather(
                    poll_health(client),
                    poll_status(client),
                    poll_admin_stats(client),
                )

                tps = admin.get("avg_generation_tps")
                tok_history.append(float(tps) if tps is not None else 0.0)

                layout = build_layout(health, status, admin, restarts, console.width)
                live.update(layout)

                await asyncio.sleep(interval)


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description="drone_serve terminal monitor")
    parser.add_argument("--port", type=int, default=8080)
    parser.add_argument("--interval", type=float, default=POLL_INTERVAL)
    args = parser.parse_args()

    try:
        asyncio.run(main(port=args.port, interval=args.interval))
    except KeyboardInterrupt:
        pass
```

---

## What NOT to Build

- No web UI. Terminal only.
- No database. The deque is the buffer.
- No config file. CLI flags and env vars only.
- No tests. Manual QA is fine for a monitoring tool.
- No logging from the monitor itself. It displays; it doesn't write.
- No classes. Keep it flat.

---

## Checklist Before Shipping

- [ ] `rich` and `httpx` added to `pyproject.toml`
- [ ] Server down doesn't crash the monitor
- [ ] 401/403 shows `?` not a traceback
- [ ] Sparkline renders with block chars, not ASCII
- [ ] `q` and Ctrl+C both exit cleanly
- [ ] Narrow terminal (< 60 cols) doesn't break layout
- [ ] `logs/restarts.jsonl` missing is handled gracefully
- [ ] Colors are neon, not pastel. Check on a dark terminal.
