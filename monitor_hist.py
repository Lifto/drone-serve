#!/usr/bin/env python3
import sys
import os
import time
import re
import json
from datetime import datetime, timezone
from collections import defaultdict

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
DEFAULT_LOG = os.path.join(SCRIPT_DIR, "logs", "drone_serve.log")
RESTARTS_LOG = os.path.join(SCRIPT_DIR, "logs", "restarts.jsonl")

BUCKET_SECONDS = 60
NUM_BUCKETS = 60
REFRESH_INTERVAL = 3
SPARKLINE = " ▁▂▃▄▅▆▇█"

# "Cache phase timings" fires exactly once per completed request — most reliable 1:1 signal.
# Aborted requests never produce a timings line, so we catch those separately.
REQUEST_PATTERNS = [
    re.compile(
        r'^(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}),\d+'
        r' - omlx\.scheduler - INFO - Cache phase timings:'
    ),
    re.compile(
        r'^(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}),\d+'
        r' - omlx\.engine\.vlm - INFO - \[vlm_stream_generate\] Aborting request'
    ),
]

STARTUP_RE = re.compile(
    r'^\[(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z)\] omlx starting'
)


def parse_log(log_path):
    """
    Returns:
        requests_by_bucket: dict[int, int]  epoch_bucket -> count
        first_start: datetime | None
        last_start: datetime | None
        total: int
        session_requests: int  (requests since last restart)
    """
    requests_by_bucket = defaultdict(int)
    total = 0
    session_requests = 0
    first_start = None
    last_start = None

    try:
        with open(log_path, "r", errors="replace") as f:
            for line in f:
                m = STARTUP_RE.match(line)
                if m:
                    try:
                        ts = datetime.strptime(m.group(1), "%Y-%m-%dT%H:%M:%SZ")
                        ts = ts.replace(tzinfo=timezone.utc)
                        if first_start is None:
                            first_start = ts
                        last_start = ts
                        session_requests = 0
                    except ValueError:
                        pass
                    continue

                for pat in REQUEST_PATTERNS:
                    m = pat.match(line)
                    if m:
                        try:
                            ts = datetime.strptime(m.group(1), "%Y-%m-%d %H:%M:%S")
                            epoch = int(ts.timestamp())
                            bucket = epoch - (epoch % BUCKET_SECONDS)
                            requests_by_bucket[bucket] += 1
                            total += 1
                            session_requests += 1
                        except ValueError:
                            pass
                        break

    except FileNotFoundError:
        return None, None, None, 0, 0
    except PermissionError:
        return None, None, None, 0, 0

    return requests_by_bucket, first_start, last_start, total, session_requests


def parse_crash_history(log_path, restarts_path):
    """Parse restarts.jsonl and correlate with log to get request counts per session.

    Returns list of dicts: [{ts, exit, uptime_s, requests}, ...]
    """
    # Parse restart entries
    restarts = []
    try:
        with open(restarts_path, "r") as f:
            for line in f:
                line = line.strip()
                if line:
                    restarts.append(json.loads(line))
    except (FileNotFoundError, PermissionError):
        return []

    if not restarts:
        return []

    # Parse all session boundaries and request counts from the log
    sessions = []  # [(start_epoch, request_count)]
    current_start = None
    current_requests = 0

    try:
        with open(log_path, "r", errors="replace") as f:
            for line in f:
                m = STARTUP_RE.match(line)
                if m:
                    if current_start is not None:
                        sessions.append((current_start, current_requests))
                    try:
                        ts = datetime.strptime(m.group(1), "%Y-%m-%dT%H:%M:%SZ")
                        current_start = int(ts.replace(tzinfo=timezone.utc).timestamp())
                        current_requests = 0
                    except ValueError:
                        pass
                    continue

                for pat in REQUEST_PATTERNS:
                    if pat.match(line):
                        current_requests += 1
                        break

        # Final open session
        if current_start is not None:
            sessions.append((current_start, current_requests))
    except (FileNotFoundError, PermissionError):
        pass

    # Match restarts to sessions by timestamp proximity
    for r in restarts:
        crash_ts = int(datetime.strptime(r["ts"], "%Y-%m-%dT%H:%M:%SZ").replace(
            tzinfo=timezone.utc).timestamp())
        start_ts = crash_ts - r["uptime_s"]
        # Find the session that started closest to start_ts
        best = None
        best_diff = float("inf")
        for s_start, s_reqs in sessions:
            diff = abs(s_start - start_ts)
            if diff < best_diff:
                best_diff = diff
                best = s_reqs
        r["requests"] = best if best is not None and best_diff < 60 else None

    return restarts


def sparkline_char(value, max_val):
    if max_val == 0 or value == 0:
        return SPARKLINE[0]
    idx = max(1, round(value / max_val * (len(SPARKLINE) - 1)))
    return SPARKLINE[min(idx, len(SPARKLINE) - 1)]


def format_duration(seconds):
    seconds = int(seconds)
    if seconds < 60:
        return f"{seconds}s"
    elif seconds < 3600:
        return f"{seconds // 60}m {seconds % 60}s"
    else:
        h = seconds // 3600
        m = (seconds % 3600) // 60
        return f"{h}h {m}m"


def clear_screen():
    sys.stdout.write("\033[2J\033[H")
    sys.stdout.flush()


def render(log_path):
    now_epoch = int(time.time())
    now_bucket = now_epoch - (now_epoch % BUCKET_SECONDS)

    result = parse_log(log_path)
    requests_by_bucket, first_start, last_start, total, session_requests = result
    crash_history = parse_crash_history(log_path, RESTARTS_LOG)

    clear_screen()

    width = 72
    print("╔" + "═" * (width - 2) + "╗")
    print("║" + "  drone_serve  ·  Usage Monitor (Log Histogram)".center(width - 2) + "║")
    print("╚" + "═" * (width - 2) + "╝")
    print()

    if requests_by_bucket is None:
        print(f"  ⚠  Log file not found:")
        print(f"     {log_path}")
        print()
        print("  Waiting for drone_serve to start...")
        print()
        print("  Tip: pass a custom log path as argument:")
        print("       ./monitor.sh /path/to/drone_serve.log")
        print()
        print(f"  Refreshing every {REFRESH_INTERVAL}s — Ctrl+C to exit")
        return

    if total == 0:
        print(f"  Log:  {log_path}")
        print()
        print("  No requests found yet.")
        print("  Waiting for first request...")
        print()
        print(f"  Refreshing every {REFRESH_INTERVAL}s — Ctrl+C to exit")
        return

    buckets = [
        now_bucket - (NUM_BUCKETS - 1 - i) * BUCKET_SECONDS
        for i in range(NUM_BUCKETS)
    ]
    counts = [requests_by_bucket.get(b, 0) for b in buckets]
    max_count = max(counts) if counts else 0

    recent_window = 5
    recent_count = sum(
        requests_by_bucket.get(now_bucket - i * BUCKET_SECONDS, 0)
        for i in range(recent_window)
    )
    rate_per_min = recent_count / recent_window

    uptime_str = "unknown"
    if last_start:
        uptime_secs = time.time() - last_start.timestamp()
        uptime_str = format_duration(uptime_secs)

    now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    print(f"  Log:     {log_path}")
    print(f"  Time:    {now_str}")
    print(f"  Uptime:  {uptime_str}   |   Session: {session_requests} requests")
    print(f"  Total:   {total} requests   |   Rate: {rate_per_min:.1f} req/min (5-min avg)")
    print(f"  Window:  last {NUM_BUCKETS} minutes   |   Peak: {max_count} req/min")
    print()

    spark = "".join(sparkline_char(c, max_count) for c in counts)
    print("  Requests/min  (oldest ──────────────────────────── newest)")
    print(f"  {spark}")
    print()

    oldest_dt = datetime.fromtimestamp(buckets[0]).strftime("%H:%M")
    mid_dt = datetime.fromtimestamp(buckets[NUM_BUCKETS // 2]).strftime("%H:%M")
    newest_dt = datetime.fromtimestamp(buckets[-1]).strftime("%H:%M")
    gap1 = NUM_BUCKETS // 2 - len(oldest_dt) - 1
    gap2 = NUM_BUCKETS - NUM_BUCKETS // 2 - len(mid_dt) - len(newest_dt) - 1
    label_line = f"  {oldest_dt}{' ' * max(0, gap1)}{mid_dt}{' ' * max(0, gap2)}{newest_dt}"
    print(label_line)
    print()

    print("  Recent activity (non-zero minutes):")
    shown = 0
    for b in reversed(buckets):
        c = requests_by_bucket.get(b, 0)
        if c > 0:
            dt_str = datetime.fromtimestamp(b).strftime("%H:%M")
            bar_len = min(c, 40)
            bar = "█" * bar_len
            overflow = f" +{c - 40}" if c > 40 else ""
            print(f"    {dt_str}  {bar}{overflow}  ({c})")
            shown += 1
            if shown >= 12:
                break

    if shown == 0:
        print("    (no requests in the displayed 60-minute window)")

    if crash_history:
        print()
        print("  Crash history (last 8):")
        for entry in crash_history[-8:]:
            ts = entry["ts"].replace("T", " ").replace("Z", "")
            exit_code = entry["exit"]
            uptime = format_duration(entry["uptime_s"])
            reqs = entry.get("requests")
            req_str = f"{reqs} reqs" if reqs is not None else "? reqs"
            reason = "OOM" if exit_code == 134 else "KILL" if exit_code == 137 else f"exit {exit_code}"
            print(f"    {ts}  {reason:<5}  up {uptime:<8}  {req_str}")

    print()
    print(f"  Refreshing every {REFRESH_INTERVAL}s — Ctrl+C to exit")


def main():
    log_path = sys.argv[1] if len(sys.argv) > 1 else DEFAULT_LOG
    log_path = os.path.expanduser(log_path)

    try:
        while True:
            render(log_path)
            time.sleep(REFRESH_INTERVAL)
    except KeyboardInterrupt:
        print("\n\nExiting monitor.")
        sys.exit(0)


if __name__ == "__main__":
    main()
