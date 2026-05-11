"""drone_serve terminal monitor — Rich TUI dashboard with request log, histograms, and system metrics."""

import asyncio
import json
import os
import re
import select
import subprocess
import sys
import termios
import time
import tty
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


# ━━━ config ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
PORT = int(os.environ.get("DRONE_SERVE_PORT", "8080"))
BASE_URL = f"http://localhost:{PORT}"
POLL_INTERVAL = 0.25
RESTARTS_PATH = Path("logs/restarts.jsonl")
LOG_PATH = Path("logs/drone_serve.log")
SPARK = "▁▂▃▄▅▆▇█"


# ━━━ log patterns (reused from monitor_hist.py) ━━━━━━━━━━━━━━━━━━━
REQUEST_RE = re.compile(
    r"^(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}),\d+"
    r" - omlx\.scheduler - INFO - Cache phase timings:"
)
COMPLETION_RE = re.compile(
    r"^(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}),\d+"
    r" - omlx\.server - INFO - Chat completion: (\d+) tokens in ([\d.]+)s \(([\d.]+) tok/s\)"
    r"(?:, prompt: (\d+))?"
)
ABORT_RE = re.compile(
    r" - omlx\.engine\.batched - INFO - \[stream_generate\] Aborting request"
)
STARTUP_RE = re.compile(
    r"^\[(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z)\] omlx starting"
)


# ━━━ data state (in-memory, reset on restart marker) ━━━━━━━━━━━━━━
req_bins: dict[int, int] = {}       # epoch minute -> request count
tok_bins: dict[int, int] = {}       # epoch minute -> token count
req_log: deque[dict] = deque(maxlen=15)

session_reqs: int = 0
session_aborts: int = 0

log_pos: int = 0
_req_counter: int = 0
_pending_completion: dict = {}
_prev_active: int = 0
_request_start: float | None = None
_prev_session_reqs: int = 0
_prev_completion_tokens: int = 0
_prompt_at_start: int = 0
_completion_at_start: int = 0
_current_status: str = ""
_status_changed_at: float = time.monotonic()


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


# ━━━ log tailing ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
def _reset_session() -> None:
    global session_reqs, session_aborts, _req_counter
    session_reqs = 0
    session_aborts = 0
    _req_counter = 0
    req_log.clear()
    req_bins.clear()
    tok_bins.clear()
    _pending_completion.clear()


def _process_log_line(line: str) -> None:
    global session_reqs, session_aborts, _req_counter

    # Startup marker — reset session counters
    if STARTUP_RE.match(line):
        _reset_session()
        return

    # Abort
    if ABORT_RE.search(line):
        session_aborts += 1
        return

    # Completion summary (non-streaming always, streaming with omlx patch)
    m = COMPLETION_RE.match(line)
    if m:
        ts_str = m.group(1)
        tokens = int(m.group(2))
        dur = float(m.group(3))
        tps = float(m.group(4))
        p_tok = int(m.group(5)) if m.group(5) else None
        try:
            ts = datetime.strptime(ts_str, "%Y-%m-%d %H:%M:%S")
            epoch = int(ts.timestamp())
            minute = epoch - (epoch % 60)
            tok_bins[minute] = tok_bins.get(minute, 0) + tokens
        except ValueError:
            pass
        # Attach to last request entry if it lacks token data
        if req_log and req_log[-1]["c_tok"] is None:
            req_log[-1]["c_tok"] = tokens
            req_log[-1]["dur"] = dur
            req_log[-1]["tps"] = tps
            if p_tok is not None:
                req_log[-1]["p_tok"] = p_tok
        else:
            _pending_completion.update({"tokens": tokens, "dur": dur, "tps": tps, "p_tok": p_tok})
        return

    # Completed request (Cache phase timings — fires once per request)
    m = REQUEST_RE.match(line)
    if m:
        ts_str = m.group(1)
        ts = None
        try:
            ts = datetime.strptime(ts_str, "%Y-%m-%d %H:%M:%S")
            epoch = int(ts.timestamp())
            minute = epoch - (epoch % 60)
            req_bins[minute] = req_bins.get(minute, 0) + 1
        except ValueError:
            pass
        session_reqs += 1
        _req_counter += 1
        entry: dict = {
            "num": _req_counter, "ts": ts,
            "c_tok": None, "p_tok": None, "dur": None, "tps": None,
        }
        if _pending_completion:
            entry["c_tok"] = _pending_completion.get("tokens")
            entry["dur"] = _pending_completion.get("dur")
            entry["tps"] = _pending_completion.get("tps")
            entry["p_tok"] = _pending_completion.get("p_tok")
            _pending_completion.clear()
        req_log.append(entry)


def init_log_state() -> None:
    """Parse entire log on startup to populate historical state."""
    global log_pos
    if not LOG_PATH.exists():
        return
    try:
        raw = LOG_PATH.read_bytes()
        log_pos = len(raw)
        for line in raw.decode("utf-8", errors="replace").splitlines():
            _process_log_line(line)
    except OSError:
        pass


def tail_log() -> None:
    """Read new lines since last poll (inotify-style byte tracking)."""
    global log_pos
    if not LOG_PATH.exists():
        return
    try:
        size = LOG_PATH.stat().st_size
        if size < log_pos:
            # File was truncated (server restart) — re-parse from scratch
            _reset_session()
            log_pos = 0
        if size == log_pos:
            return
        with open(LOG_PATH, "rb") as f:
            f.seek(log_pos)
            new_data = f.read()
            log_pos = f.tell()
        for line in new_data.decode("utf-8", errors="replace").splitlines():
            _process_log_line(line)
    except OSError:
        pass


# ━━━ system info ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
def get_system_free_gb() -> str:
    try:
        out = subprocess.run(
            ["vm_stat"], capture_output=True, text=True, timeout=1,
        ).stdout
        page_match = re.search(r"page size of (\d+) bytes", out)
        page_size = int(page_match.group(1)) if page_match else 16384
        free_match = re.search(r"Pages free:\s+(\d+)", out)
        inactive_match = re.search(r"Pages inactive:\s+(\d+)", out)
        free_pages = int(free_match.group(1)) if free_match else 0
        inactive_pages = int(inactive_match.group(1)) if inactive_match else 0
        total_out = subprocess.run(
            ["sysctl", "-n", "hw.memsize"],
            capture_output=True, text=True, timeout=1,
        ).stdout
        total_bytes = int(total_out.strip())
        free_bytes = (free_pages + inactive_pages) * page_size
        free_gb = free_bytes / 1024**3
        total_gb = total_bytes / 1024**3
        return f"{free_gb:.1f}/{total_gb:.0f} GB free"
    except Exception:
        return "?"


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


def build_sparkline_from_bins(
    bins: dict[int, int], num_bins: int = 60,
) -> tuple[str, int, int]:
    """Build sparkline string from epoch-minute bins."""
    now = int(time.time())
    now_min = now - (now % 60)
    values = [bins.get(now_min - (num_bins - 1 - i) * 60, 0) for i in range(num_bins)]
    mx = max(values) if values else 0
    if mx == 0:
        return SPARK[0] * num_bins, now_min - (num_bins - 1) * 60, now_min
    spark = "".join(
        SPARK[min(7, int(v / mx * 7.99))] if v > 0 else SPARK[0]
        for v in values
    )
    return spark, now_min - (num_bins - 1) * 60, now_min


# ━━━ panel builders ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
def _kv(t: Text, key: str, val: str, vs: str = "bright_white") -> None:
    t.append(f"  {key:<12}", style="bright_magenta")
    t.append(val, style=vs)
    t.append("\n")


# Panel 1 — Header (model, uptime, request count, req/min, active indicator)
def make_header(status_data: dict) -> Panel:
    up = fmt_uptime(status_data.get("uptime_seconds"))
    model = status_data.get("default_model") or "—"
    if len(model) > 28:
        model = model[:26] + "…"
    active = status_data.get("active_requests", 0)
    down = status_data.get("_down", False)

    now = int(time.time())
    now_min = now - (now % 60)
    recent_5 = sum(req_bins.get(now_min - i * 60, 0) for i in range(5))
    rpm = recent_5 / 5

    t = Text(justify="center")
    t.append("░▒▓ ", style="bright_magenta")
    t.append(model, style="bold bright_cyan")
    t.append(" ▓▒░", style="bright_magenta")
    t.append("    ⏱ ", style="dim")
    t.append(up, style="bold bright_white")
    t.append(f"    ▸ {session_reqs} reqs", style="bright_white")
    t.append(f"    ◆ {rpm:.1f}/min", style="dim bright_cyan")
    t.append("    ")
    elapsed = time.monotonic() - _status_changed_at
    age = f"{int(elapsed)}s" if elapsed < 120 else f"{int(elapsed // 60)}m{int(elapsed % 60):02d}s"
    if down:
        t.append("● DOWN", style="bold bright_red")
    elif active:
        t.append("● GEN ", style="bold bright_green")
    else:
        t.append("● IDLE", style="dim")
    t.append(f"  {age}", style="dim")

    return Panel(t, box=box.HEAVY, style="bright_magenta on black", padding=(0, 1))


# Panel 2 — Event Log (requests + crashes, scrolling, last 15)
def make_request_log(restarts: list[dict]) -> Panel:
    table = Table(
        box=box.SIMPLE_HEAVY, style="bright_cyan",
        padding=(0, 1), expand=True,
    )
    table.add_column("#", style="dim", width=4, justify="right")
    table.add_column("Time", style="bright_white", width=5)
    table.add_column("Ctx", style="bright_white", justify="right", width=7)
    table.add_column("Out", style="bright_cyan", justify="right", width=7)
    table.add_column("Dur", style="bright_white", justify="right", width=5)
    table.add_column("tok/s", style="bold bright_magenta", justify="right", width=5)

    # Build crash entries from restarts.jsonl
    crash_events: list[dict] = []
    for entry in restarts:
        raw_ts = entry.get("ts", "")
        try:
            dt = datetime.fromisoformat(raw_ts.replace("Z", "+00:00")).astimezone()
        except (ValueError, AttributeError):
            dt = None
        crash_events.append({
            "_crash": True, "ts": dt,
            "exit": entry.get("exit", "?"),
            "uptime_s": entry.get("uptime_s", "?"),
            "requests": entry.get("requests"),
        })

    # Combine: crashes (older) + current session requests (newer), take last 15
    all_events = crash_events + list(req_log)
    display = list(reversed(all_events[-15:]))

    if not display:
        table.add_row("—", "—", "—", "—", "—", "—")
    else:
        for e in display:
            if e.get("_crash"):
                ec = e.get("exit", "?")
                label, color = classify_exit(ec) if isinstance(ec, int) else ("?", "dim")
                ts = e["ts"].strftime("%H:%M") if e.get("ts") else "—"
                up = e.get("uptime_s", "?")
                reqs = e.get("requests")
                req_str = f"{reqs}rq" if reqs is not None else ""
                table.add_row(
                    Text("✕", style=f"bold {color}"),
                    ts, "", req_str,
                    f"{up}s",
                    Text(f"[{label}]", style=color),
                )
            else:
                num = str(e["num"])
                ts = e["ts"].strftime("%H:%M") if e.get("ts") else "—"
                ctx = f"{e['p_tok']:,}" if e.get("p_tok") is not None else "—"
                out = f"{e['c_tok']:,}" if e.get("c_tok") is not None else "—"
                dur = f"{e['dur']:.0f}s" if e.get("dur") is not None else "—"
                tps = f"{e['tps']:.1f}" if e.get("tps") is not None else "—"
                table.add_row(num, ts, ctx, out, dur, tps)

    return Panel(
        table, title="[bold bright_magenta]▸ EVENT LOG[/]",
        box=box.HEAVY, style="bright_cyan on black", padding=(0, 0),
    )


# Panel 3 — Histogram: Requests/min (last 60 minutes, sparkline)
def _make_histogram(
    bins: dict[int, int], title: str, color: str, inner_w: int,
    no_data_msg: str | None = None,
) -> Panel:
    num_bins = max(10, inner_w - 4)
    spark, oldest, newest = build_sparkline_from_bins(bins, num_bins)
    oldest_str = datetime.fromtimestamp(oldest).strftime("%H:%M")
    newest_str = datetime.fromtimestamp(newest).strftime("%H:%M")
    t = Text()
    t.append(" ")
    t.append(spark, style=color)
    if no_data_msg and not any(bins.values()):
        t.append(f"\n {no_data_msg}", style="dim")
    gap = max(1, num_bins - len(oldest_str) - len(newest_str))
    t.append(f"\n {oldest_str}", style="dim")
    t.append(" " * gap, style="dim")
    t.append(newest_str, style="dim")
    return Panel(
        t, title=f"[bold bright_magenta]▸ {title}[/]",
        box=box.HEAVY, style="bright_cyan on black", padding=(0, 0),
    )


# Panel 5 — Stats (gen tok/s, cache, avg ctx, aborts, model mem, system mem)
# NOTE: All primary clients (OpenCode/Wolf) use streaming — token counts
# come from /api/status cumulative counters, not log-line parsing.
def make_stats(status: dict) -> Panel:
    cache = status.get("cache_efficiency")
    used = status.get("model_memory_used_formatted", "?")
    cap = status.get("model_memory_max_formatted", "?")
    offline = status.get("_down", False) or not status

    t = Text()
    if offline:
        _kv(t, "Sys tok/s", "— (offline)")
        _kv(t, "Req tok/s", "— (offline)")
    else:
        # System throughput: total completion tokens / uptime (drops when idle)
        total_c = status.get("total_completion_tokens", 0)
        uptime = status.get("uptime_seconds", 0)
        sys_tps = total_c / uptime if uptime > 0 else 0
        _kv(t, "Sys tok/s", f"{sys_tps:.1f}", "bold bright_cyan")
        # Per-request average generation speed (when actively generating)
        req_tps = status.get("avg_generation_tps")
        _kv(t, "Req tok/s", f"{req_tps:.1f}" if req_tps else "—", "bright_white")
    _kv(
        t, "Cache hit",
        f"{cache:.1f}%" if cache is not None else "— (offline)",
        "bright_green",
    )
    total_p = status.get("total_prompt_tokens", 0)
    total_r = status.get("total_requests", 0)
    avg_ctx = total_p // total_r if total_r else 0
    _kv(t, "Avg ctx", f"{avg_ctx:,} tok" if avg_ctx else "—")
    _kv(t, "Aborts", str(session_aborts))

    # Model memory with bar
    if used != "?" and cap != "?" and not offline:
        try:
            u = float(used.replace("GB", "").strip())
            c = float(cap.replace("GB", "").strip())
            pct = u / c if c else 0
            filled = int(pct * 8)
            bar = "█" * filled + "░" * (8 - filled)
            clr = "bright_green" if pct < 0.8 else ("bright_yellow" if pct < 0.95 else "bright_red")
            t.append(f"  {'Model mem':<12}", style="bright_magenta")
            t.append(f"{used} / {cap}\n", style="bright_white")
            t.append(f"  {'':12}{bar} {pct * 100:.0f}%\n", style=clr)
        except (ValueError, AttributeError):
            _kv(t, "Model mem", f"{used} / {cap}")
    else:
        _kv(t, "Model mem", "— (offline)")

    _kv(t, "System mem", get_system_free_gb())

    return Panel(
        t, title="[bold bright_magenta]▸ STATS[/]",
        box=box.HEAVY, style="bright_cyan on black", padding=(0, 0),
    )


# ━━━ layout assembly ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
def build_dashboard(
    health: dict, status: dict, restarts: list[dict], width: int,
) -> Layout:
    down = health.get("_down") or not health.get("status")
    if down:
        status.setdefault("_down", True)

    hdr = make_header(status)
    log_panel = make_request_log(restarts)
    stats = make_stats(status)
    hist_w = (width - 30 if width >= 80 else width) - 2
    hist_r = _make_histogram(req_bins, "REQUESTS/MIN", "bright_cyan", hist_w)
    hist_t = _make_histogram(
        tok_bins, "TOKENS/MIN", "bright_magenta", hist_w,
        no_data_msg="(streaming — no per-request token data)",
    )

    layout = Layout()

    if width >= 120:
        mid = Layout(name="mid")
        left = Layout(name="left", ratio=2)
        left.split_column(
            Layout(log_panel),
            Layout(hist_r, size=4),
            Layout(hist_t, size=4),
        )
        mid.split_row(left, Layout(stats))
        layout.split_column(
            Layout(hdr, size=3),
            mid,
        )
    elif width >= 80:
        mid = Layout(name="mid")
        left = Layout(name="left", ratio=2)
        left.split_column(
            Layout(log_panel),
            Layout(hist_r, size=4),
            Layout(hist_t, size=4),
        )
        mid.split_row(left, Layout(stats, minimum_size=28))
        layout.split_column(
            Layout(hdr, size=3),
            mid,
        )
    else:
        layout.split_column(
            Layout(hdr, size=3),
            Layout(log_panel, size=12),
            Layout(hist_r, size=4),
            Layout(hist_t, size=4),
            Layout(stats, size=10),
        )

    return layout


# ━━━ keyboard ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
def check_quit() -> bool:
    if not sys.stdin.isatty():
        return False
    if select.select([sys.stdin], [], [], 0)[0]:
        return sys.stdin.read(1) in ("q", "Q")
    return False


def _update_streaming_timing(
    active: int, total_prompt: int, total_completion: int,
) -> None:
    global _prev_active, _request_start, _prev_session_reqs
    global _prompt_at_start, _completion_at_start
    wall = time.monotonic()

    if _prev_active == 0 and active >= 1:
        _request_start = wall
        _prompt_at_start = total_prompt
        _completion_at_start = total_completion

    if _prev_active >= 1 and active == 0 and _request_start is not None:
        dur = wall - _request_start
        p_tok = total_prompt - _prompt_at_start if _prompt_at_start else None
        c_tok = total_completion - _completion_at_start if _completion_at_start else None
        tps = c_tok / dur if c_tok and dur > 0 else None
        new_reqs = session_reqs - _prev_session_reqs
        if new_reqs >= 1 and req_log:
            entry = req_log[-1]
            if entry.get("dur") is None:
                entry["dur"] = dur
                entry["tps"] = tps
                entry["c_tok"] = c_tok
                entry["p_tok"] = p_tok
        _request_start = None
        _prev_session_reqs = session_reqs

    _prev_active = active


# ━━━ main loop ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
async def _poll_once(client, console, restarts, last_check):
    now = asyncio.get_event_loop().time()
    if now - last_check[0] > 30:
        restarts.clear()
        restarts.extend(load_restarts())
        last_check[0] = now

    tail_log()

    health, status = await asyncio.gather(
        fetch_health(client), fetch_status(client),
    )

    active = status.get("active_requests", 0)
    down_flag = health.get("_down", False)
    new_status = "DOWN" if down_flag else ("GEN" if active else "IDLE")
    global _current_status, _status_changed_at
    if new_status != _current_status:
        _current_status = new_status
        _status_changed_at = time.monotonic()
    _update_streaming_timing(
        active,
        status.get("total_prompt_tokens", 0),
        status.get("total_completion_tokens", 0),
    )

    global _prev_completion_tokens
    cur_tokens = status.get("total_completion_tokens", 0)
    if _prev_completion_tokens and cur_tokens > _prev_completion_tokens:
        delta = cur_tokens - _prev_completion_tokens
        now_epoch = int(time.time())
        minute = now_epoch - (now_epoch % 60)
        tok_bins[minute] = tok_bins.get(minute, 0) + delta
    _prev_completion_tokens = cur_tokens

    return build_dashboard(health, status, restarts, console.width)


async def run() -> None:
    global _prev_session_reqs, _prev_completion_tokens
    init_log_state()
    _prev_session_reqs = session_reqs
    _prev_completion_tokens = 0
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
                with Live(console=console, refresh_per_second=4, screen=True) as live:
                    while True:
                        live.update(await _poll_once(client, console, restarts, last_check))
                        for _ in range(5):
                            if check_quit():
                                return
                            await asyncio.sleep(0.05)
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
