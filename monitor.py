"""drone_serve terminal monitor — Winamp-style neon dashboard."""

import asyncio
import json
import os
import select
import sys
import termios
import tty
from collections import deque
from datetime import datetime
from pathlib import Path

import httpx
from rich.console import Console
from rich.layout import Layout
from rich.live import Live
from rich.panel import Panel
from rich.text import Text
import rich.box as box


# ━━━ config ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
PORT = int(os.environ.get("DRONE_SERVE_PORT", "8080"))
BASE_URL = f"http://localhost:{PORT}"
POLL_INTERVAL = 2.0
RESTARTS_PATH = Path("logs/restarts.jsonl")
SPARK = "▁▂▃▄▅▆▇█"
tps_history: deque = deque(maxlen=60)


# ━━━ data fetching ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
async def fetch_health(client: httpx.AsyncClient) -> dict:
    try:
        r = await client.get(f"{BASE_URL}/health", timeout=2.0)
        return r.json() if r.status_code == 200 else {}
    except (httpx.ConnectError, httpx.TimeoutException, httpx.ReadError):
        return {"_down": True}


async def fetch_status(client: httpx.AsyncClient) -> dict:
    try:
        r = await client.get(f"{BASE_URL}/api/status", timeout=2.0)
        return r.json() if r.status_code == 200 else {}
    except (httpx.ConnectError, httpx.TimeoutException, httpx.ReadError):
        return {}


def load_restarts() -> list[dict]:
    if not RESTARTS_PATH.exists():
        return []
    entries = []
    try:
        for line in RESTARTS_PATH.read_text().splitlines():
            if line.strip():
                entries.append(json.loads(line))
    except (json.JSONDecodeError, OSError):
        pass
    return entries[-5:]


# ━━━ formatters ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
def fmt_uptime(seconds: float | int | None) -> str:
    if not seconds:
        return "—"
    s = int(seconds)
    d, s = divmod(s, 86400)
    h, s = divmod(s, 3600)
    m, _ = divmod(s, 60)
    return f"{d}d {h}h {m}m" if d else (f"{h}h {m}m" if h else f"{m}m")


def classify_exit(code: int) -> tuple[str, str]:
    match code:
        case 0:   return "CLEAN", "dim white"
        case 137: return "OOM KILL", "bold red"
        case 139: return "SEGFAULT", "bold bright_red"
        case _:   return f"EXIT {code}", "yellow"


def build_sparkline(history: deque) -> str:
    if not history:
        return SPARK[0] * 30
    vals = list(history)
    lo, hi = min(vals), max(vals)
    if hi == lo:
        return SPARK[0 if hi == 0 else 4] * len(vals)
    span = hi - lo
    return "".join(SPARK[min(7, int((v - lo) / span * 7.99))] for v in vals)


# ━━━ panel builders ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
def _kv(t: Text, key: str, val: str, vs: str = "bright_white") -> None:
    t.append(f"  {key:<11}", style="bright_magenta")
    t.append(val, style=vs)
    t.append("\n")


def make_header(status_data: dict) -> Panel:
    up = fmt_uptime(status_data.get("uptime_seconds"))
    t = Text(justify="center")
    t.append("░▒▓ ", style="bright_magenta")
    t.append("DRONE_SERVE", style="bold bright_cyan")
    t.append(" ▓▒░", style="bright_magenta")
    t.append("    ⏱ ", style="dim")
    t.append(up, style="bold bright_white")
    return Panel(t, box=box.HEAVY, style="bright_magenta on black", padding=(0, 1))


def make_server(health: dict, status: dict) -> Panel:
    down = not health.get("status")
    model = status.get("default_model") or health.get("default_model") or "—"
    if len(model) > 24:
        model = model[:22] + "…"
    t = Text()
    t.append("  Status     ", style="bright_magenta")
    if down:
        t.append("● DOWN", style="bold bright_red")
    else:
        t.append("● LIVE", style="bold bright_green")
    t.append("\n")
    _kv(t, "Model", model)
    _kv(t, "Port", str(PORT), "bright_cyan")
    return Panel(
        t, title="[bold bright_magenta]▸ SERVER[/]",
        box=box.HEAVY, style="bright_cyan on black", padding=(0, 0),
    )


def make_throughput(status: dict) -> Panel:
    gen = status.get("avg_generation_tps")
    pre = status.get("avg_prefill_tps")
    cache = status.get("cache_efficiency")
    act = status.get("active_requests", "?")
    wait = status.get("waiting_requests", "?")
    total = status.get("total_requests", "?")
    t = Text()
    _kv(t, "Gen tok/s", f"{gen:.1f}" if gen is not None else "?", "bold bright_cyan")
    _kv(t, "Pre tok/s", f"{pre:.1f}" if pre is not None else "?")
    _kv(t, "Requests", f"{total}  ({act}▸{wait})")
    _kv(t, "Cache", f"{cache:.1f}%" if cache is not None else "?", "bright_green")
    return Panel(
        t, title="[bold bright_magenta]▸ THROUGHPUT[/]",
        box=box.HEAVY, style="bright_cyan on black", padding=(0, 0),
    )


def make_memory(status: dict) -> Panel:
    used = status.get("model_memory_used_formatted", "?")
    cap = status.get("model_memory_max_formatted", "?")
    t = Text()
    _kv(t, "Used", used, "bold bright_white")
    _kv(t, "Capacity", cap)
    try:
        u = float(used.replace("GB", ""))
        c = float(cap.replace("GB", ""))
        pct = u / c if c else 0
        filled = int(pct * 16)
        bar = "█" * filled + "░" * (16 - filled)
        clr = "bright_green" if pct < 0.8 else ("bright_yellow" if pct < 0.95 else "bright_red")
        t.append(f"  {bar} {pct * 100:.0f}%\n", style=clr)
    except (ValueError, AttributeError, ZeroDivisionError):
        t.append("\n")
    return Panel(
        t, title="[bold bright_magenta]▸ MEMORY[/]",
        box=box.HEAVY, style="bright_cyan on black", padding=(0, 0),
    )


def make_crashes(restarts: list[dict]) -> Panel:
    if not restarts:
        t = Text("  No crashes recorded", style="dim bright_green")
    else:
        t = Text()
        for i, entry in enumerate(reversed(restarts)):
            raw_ts = entry.get("ts", "?")
            try:
                dt = datetime.fromisoformat(raw_ts.replace("Z", "+00:00"))
                ts = dt.strftime("%Y-%m-%d %H:%M")
            except (ValueError, AttributeError):
                ts = str(raw_ts)[:16]
            ec = entry.get("exit", "?")
            up = entry.get("uptime_s", "?")
            reqs = entry.get("requests")
            req_str = f"{reqs} reqs" if reqs is not None else ""
            label, color = classify_exit(ec) if isinstance(ec, int) else ("?", "dim")
            t.append(f"  {ts}  exit={str(ec):<4} up={up}s  ", style="dim white")
            if req_str:
                t.append(f"{req_str}  ", style="bright_white")
            t.append(f"[{label}]", style=color)
            if i < len(restarts) - 1:
                t.append("\n")
    return Panel(
        t, title="[bold bright_magenta]▸ CRASH HISTORY[/]",
        subtitle="[dim]last 5[/]", box=box.HEAVY,
        style="bright_cyan on black", padding=(0, 0),
    )


def make_sparkline() -> Panel:
    spark = build_sparkline(tps_history)
    cur = f"{tps_history[-1]:.1f}" if tps_history else "0.0"
    t = Text()
    t.append("  ")
    t.append(spark, style="bright_cyan")
    t.append("  ◆ ", style="bright_magenta")
    t.append(f"{cur} tok/s", style="bold bright_magenta")
    t.append(f"  ({len(tps_history)}/60)", style="dim")
    return Panel(
        t, title="[bold bright_magenta]▸ SPARKLINE[/]",
        box=box.HEAVY, style="bright_cyan on black", padding=(0, 0),
    )


# ━━━ layout assembly ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
def build_dashboard(
    health: dict, status: dict, restarts: list[dict], width: int,
) -> Layout:
    layout = Layout()
    mid = Layout(name="mid", size=7)

    if width >= 80:
        mid.split_row(
            Layout(make_server(health, status)),
            Layout(make_throughput(status)),
            Layout(make_memory(status)),
        )
    elif width >= 60:
        mid.split_row(
            Layout(make_server(health, status)),
            Layout(make_throughput(status)),
        )
    else:
        mid.split_column(
            Layout(make_server(health, status), size=6),
            Layout(make_throughput(status), size=6),
        )
        mid.size = 12

    parts = [
        Layout(make_header(status), name="hdr", size=3),
        mid,
        Layout(make_crashes(restarts), name="crash", size=8),
    ]
    if width >= 80:
        parts.append(Layout(make_sparkline(), name="spark", size=3))

    layout.split_column(*parts)
    return layout


# ━━━ keyboard ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
def check_quit() -> bool:
    if not sys.stdin.isatty():
        return False
    if select.select([sys.stdin], [], [], 0)[0]:
        return sys.stdin.read(1) in ("q", "Q")
    return False


# ━━━ main loop ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
async def _poll_once(client, console, restarts, last_check):
    now = asyncio.get_event_loop().time()
    if now - last_check[0] > 30:
        restarts.clear()
        restarts.extend(load_restarts())
        last_check[0] = now
    health, status = await asyncio.gather(
        fetch_health(client), fetch_status(client),
    )
    tps = status.get("avg_generation_tps")
    tps_history.append(float(tps) if tps is not None else 0.0)
    return build_dashboard(health, status, restarts, console.width)


async def run() -> None:
    restarts = load_restarts()
    last_check = [0.0]
    console = Console()
    interactive = sys.stdin.isatty() and sys.stdout.isatty()

    old_term = termios.tcgetattr(sys.stdin) if interactive else None
    try:
        if interactive:
            tty.setcbreak(sys.stdin.fileno())

        async with httpx.AsyncClient() as client:
            if interactive:
                with Live(console=console, refresh_per_second=2, screen=True) as live:
                    while True:
                        live.update(await _poll_once(client, console, restarts, last_check))
                        for _ in range(int(POLL_INTERVAL * 10)):
                            if check_quit():
                                return
                            await asyncio.sleep(0.1)
            else:
                while True:
                    console.print(await _poll_once(client, console, restarts, last_check))
                    await asyncio.sleep(POLL_INTERVAL)
    finally:
        if old_term is not None:
            termios.tcsetattr(sys.stdin, termios.TCSADRAIN, old_term)


if __name__ == "__main__":
    try:
        asyncio.run(run())
    except KeyboardInterrupt:
        pass
