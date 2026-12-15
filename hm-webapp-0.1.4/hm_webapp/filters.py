"""Jinja filters (kept separate so templates can be tested without FastAPI)."""
import datetime
import time


def ago(ts) -> str:
    if not ts:
        return "never"
    d = int(time.time()) - int(ts)
    if d < 5:
        return "just now"
    if d < 90:
        return f"{d}s ago"
    if d < 5400:
        return f"{d // 60}m ago"
    if d < 172800:
        return f"{d // 3600}h ago"
    return f"{d // 86400}d ago"


def dt(ts) -> str:
    if not ts:
        return "-"
    return datetime.datetime.fromtimestamp(int(ts)).strftime("%Y-%m-%d %H:%M:%S")


def human_bytes(n) -> str:
    try:
        n = float(n)
    except (TypeError, ValueError):
        return "-"
    if n <= 0:
        return "-"
    for unit in ("B", "KB", "MB", "GB", "TB", "PB"):
        if n < 1000 or unit == "PB":
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1000


def register(env) -> None:
    env.filters["ago"] = ago
    env.filters["dt"] = dt
    env.filters["human_bytes"] = human_bytes
