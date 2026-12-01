"""Aggregation queries and formatted output for lobot-metrics reports.

Billing (2026-12): a session counts, in each month, for the part of it inside the month (still-running ones up to
the month's end, or now). Before, only sessions that started and ended in the month counted, so any spanning a
month boundary was never billed. Months run midnight to midnight in the report's time zone (LOBOT_TIMEZONE,
America/Toronto), not UTC. Storage is the average of every user's home PVC over the month (15-minute snapshots,
logged in or not); months before those snapshots began fall back to the sessions' PVC sizes, and say so.
"""

import csv
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

from .billing import BillingConfig
from .config import HEATMAP_TIMEZONE
from .db import query_lab_peaks, query_pvc_average, query_sessions_overlapping


def _iso(d: datetime) -> str:
    return d.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _month_bounds(year: int, month: int) -> tuple[str, str]:
    """(start, end) of the calendar month in the report's time zone, as UTC ISO strings."""
    start = datetime(year, month, 1, tzinfo=HEATMAP_TIMEZONE)
    end = datetime(year + (month == 12), month % 12 + 1, 1, tzinfo=HEATMAP_TIMEZONE)
    return _iso(start), _iso(end)


def _parse(ts: str) -> datetime:
    return datetime.fromisoformat(ts.replace("Z", "+00:00"))


def billed_sessions(conn: sqlite3.Connection, year: int, month: int,
                    now: Optional[datetime] = None) -> list[dict]:
    """The sessions overlapping the month, each with "secs": how much of it is inside the month."""
    start_iso, end_iso = _month_bounds(year, month)
    start, end = _parse(start_iso), _parse(end_iso)
    now = now or datetime.now(timezone.utc)
    out = []
    for s in query_sessions_overlapping(conn, start_iso, end_iso):
        try:
            began = _parse(s["start_time"])
            ended = _parse(s["end_time"]) if s["end_time"] else now
        except (TypeError, ValueError):
            continue
        secs = (min(ended, end) - max(began, start)).total_seconds()
        if secs > 0:
            out.append({**s, "secs": secs, "open": s["end_time"] is None})
    return out


def _sums(sessions: list[dict]) -> dict:
    h = lambda f: round(sum(x["secs"] * (x[f] or 0) for x in sessions) / 3600, 2)  # noqa: E731
    return {
        "session_count": len(sessions),
        "total_hours": round(sum(x["secs"] for x in sessions) / 3600, 2),
        "gpu_hours": h("gpu_requested"),
        "cpu_core_hours": h("cpu_requested"),
        "ram_gb_hours": h("ram_requested_gb"),
    }


def usage_by_user(
    conn: sqlite3.Connection,
    year: int,
    month: int,
    username: Optional[str] = None,
    lab: Optional[str] = None,
    now: Optional[datetime] = None,
) -> list[dict]:
    """Per (user, lab). peak_* here is the user's largest single request in the month."""
    groups: dict[tuple, list] = {}
    for s in billed_sessions(conn, year, month, now):
        if (username and s["username"] != username) or (lab and s["lab"] != lab):
            continue
        groups.setdefault((s["username"], s["lab"]), []).append(s)
    pvc = {r["username"]: r["pvc_capacity_gb"] for r in storage_by_user(conn, year, month)}
    rows = []
    for (user, lb), ss in groups.items():
        n = len(ss)
        rows.append({
            "username": user, "lab": lb, **_sums(ss),
            "open_sessions": sum(1 for x in ss if x["open"]),
            "avg_cpu": round(sum(x["cpu_requested"] or 0 for x in ss) / n, 1),
            "avg_ram_gb": round(sum(x["ram_requested_gb"] or 0 for x in ss) / n, 1),
            "avg_gpu": round(sum(x["gpu_requested"] or 0 for x in ss) / n, 2),
            "peak_cpu": max(x["cpu_requested"] or 0 for x in ss),
            "peak_ram_gb": round(max(x["ram_requested_gb"] or 0 for x in ss), 1),
            "peak_gpu": max(x["gpu_requested"] or 0 for x in ss),
            "pvc_capacity_gb": pvc.get(user),
        })
    return sorted(rows, key=lambda r: r["total_hours"], reverse=True)


def usage_by_lab(
    conn: sqlite3.Connection,
    year: int,
    month: int,
    now: Optional[datetime] = None,
) -> list[dict]:
    """Per lab. lab_peak_* is the most in use at once on the lab's nodes (15-minute snapshots; None before those)."""
    start_iso, end_iso = _month_bounds(year, month)
    peaks = query_lab_peaks(conn, start_iso, end_iso)
    pvc = {r["username"]: r["pvc_capacity_gb"] or 0 for r in storage_by_user(conn, year, month)}
    groups: dict[str, list] = {}
    for s in billed_sessions(conn, year, month, now):
        groups.setdefault(s["lab"], []).append(s)
    rows = []
    for lb, ss in groups.items():
        users = {x["username"] for x in ss}
        p = peaks.get(lb, {})
        rows.append({
            "lab": lb, "user_count": len(users), **_sums(ss),
            "lab_peak_cpu": p.get("cpu"), "lab_peak_ram_gb": p.get("ram_gb"), "lab_peak_gpu": p.get("gpu"),
            "pvc_capacity_gb": round(sum(pvc.get(u, 0) for u in users), 2),
        })
    return sorted(rows, key=lambda r: r["total_hours"], reverse=True)


def usage_by_group(
    conn: sqlite3.Connection,
    year: int,
    month: int,
    billing: BillingConfig,
    now: Optional[datetime] = None,
) -> list[dict]:
    """Aggregate per-user rows into billing groups. (No peaks: adding up each user's own largest request made a
    "peak" nobody used at once, and a group defined by users has no snapshots of its own.)"""
    groups: dict[str, dict] = {}
    for row in usage_by_user(conn, year, month, now=now):
        key = billing.resolve_group(row["username"], row["lab"]) or "unassigned"
        g = groups.setdefault(key, {
            "group": key, "display_name": billing.get_display_name(key), "user_count": 0, "session_count": 0,
            "total_hours": 0.0, "gpu_hours": 0.0, "cpu_core_hours": 0.0, "ram_gb_hours": 0.0,
            "pvc_capacity_gb": 0.0, "_users": set()})
        if row["username"] not in g["_users"]:
            g["_users"].add(row["username"])
            g["user_count"] += 1
            g["pvc_capacity_gb"] = round(g["pvc_capacity_gb"] + (row["pvc_capacity_gb"] or 0.0), 2)
        g["session_count"] += row["session_count"]
        for f in ("total_hours", "gpu_hours", "cpu_core_hours", "ram_gb_hours"):
            g[f] = round(g[f] + (row[f] or 0.0), 2)
    for g in groups.values():
        del g["_users"]
    return sorted(groups.values(), key=lambda x: x["total_hours"], reverse=True)


# The columns the digest, `report` and `export` show (USER_COLS also for the CSV)
USER_COLS = ["username", "lab", "session_count", "open_sessions", "total_hours", "cpu_core_hours", "ram_gb_hours",
             "gpu_hours", "peak_cpu", "peak_ram_gb", "peak_gpu", "pvc_capacity_gb"]
LAB_COLS = ["lab", "user_count", "session_count", "total_hours", "cpu_core_hours", "ram_gb_hours", "gpu_hours",
            "lab_peak_cpu", "lab_peak_ram_gb", "lab_peak_gpu", "pvc_capacity_gb"]
GROUP_COLS = ["display_name", "user_count", "session_count", "total_hours", "cpu_core_hours", "ram_gb_hours",
              "gpu_hours", "pvc_capacity_gb"]
STORAGE_GROUP_COLS = ["display_name", "user_count", "total_avg_gb"]
STORAGE_USER_COLS = ["username", "pvc_name", "size_gb", "pvc_capacity_gb"]


# ── Formatting ─────────────────────────────────────────────────────────────────

_NUMERIC = {int, float}

_COLUMN_HEADERS = {
    "username": "User",
    "lab": "Lab",
    "group": "Group",
    "display_name": "Billing Group",
    "user_count": "Users",
    "session_count": "Sessions",
    "total_hours": "Hours",
    "gpu_hours": "GPU-hrs",
    "cpu_core_hours": "CPU-core-hrs",
    "ram_gb_hours": "RAM-GB-hrs",
    "avg_cpu": "Avg CPU",
    "avg_ram_gb": "Avg RAM GB",
    "avg_gpu": "Avg GPU",
    "peak_cpu": "Largest CPU req",
    "peak_ram_gb": "Largest RAM req GB",
    "peak_gpu": "Largest GPU req",
    "lab_peak_cpu": "Peak CPU in use",
    "lab_peak_ram_gb": "Peak RAM GB in use",
    "lab_peak_gpu": "Peak GPUs in use",
    "open_sessions": "Still running",
    "size_gb": "Size GB",
    "pvc_capacity_gb": "Avg PVC GB",
    "snapshot_count": "Samples",
    "total_avg_gb": "Total PVC GB",
    "pvc_name": "PVC",
}


def _fmt(val) -> str:
    if val is None:
        return "-"
    if isinstance(val, float):
        return f"{val:.2f}"
    return str(val)


def format_table(rows: list[dict], columns: list[str]) -> str:
    if not rows:
        return "(no data)\n"

    headers = {col: _COLUMN_HEADERS.get(col, col.replace("_", " ").title()) for col in columns}

    # Compute column widths
    widths = {col: len(headers[col]) for col in columns}
    for row in rows:
        for col in columns:
            widths[col] = max(widths[col], len(_fmt(row.get(col))))

    def _is_num(col: str) -> bool:
        for row in rows:
            v = row.get(col)
            if v is not None:
                return type(v) in _NUMERIC
        return False

    def _cell(val, col: str) -> str:
        s = _fmt(val)
        return s.rjust(widths[col]) if _is_num(col) else s.ljust(widths[col])

    def _header_cell(col: str) -> str:
        h = headers[col]
        return h.rjust(widths[col]) if _is_num(col) else h.ljust(widths[col])

    sep = "  ".join("-" * widths[col] for col in columns)
    header_line = "  ".join(_header_cell(col) for col in columns)
    data_lines = [
        "  ".join(_cell(row.get(col), col) for col in columns)
        for row in rows
    ]
    return "\n".join([header_line, sep] + data_lines) + "\n"


def storage_by_user(
    conn: sqlite3.Connection,
    year: int,
    month: int,
) -> list[dict]:
    """Per user's home PVC: its average size over the month (every 15-minute snapshot; 0 while it didn't exist),
    whether or not they logged in. "source" says where it came from: "snapshots", or "sessions" for months before
    the snapshots began (then: the largest PVC of their sessions in the month, the old way)."""
    start_iso, end_iso = _month_bounds(year, month)
    n, rows = query_pvc_average(conn, start_iso, end_iso)
    labs = {}
    for r in conn.execute("SELECT username, lab FROM sessions ORDER BY start_time").fetchall():
        labs[r["username"]] = r["lab"]          # their most recent lab, for the billing group
    if n:
        out = [{"username": r["username"], "pvc_name": r["pvc_name"], "lab": labs.get(r["username"], ""),
                "pvc_capacity_gb": round(r["gb_sum"] / n, 2), "size_gb": r["gb_max"], "source": "snapshots"}
               for r in rows]
    else:
        best: dict[str, float] = {}
        for s in query_sessions_overlapping(conn, start_iso, end_iso):
            if s["pvc_capacity_gb"] is not None:
                best[s["username"]] = max(best.get(s["username"], 0), s["pvc_capacity_gb"])
        out = [{"username": u, "pvc_name": f"claim-{u}", "lab": labs.get(u, ""), "pvc_capacity_gb": gb,
                "size_gb": gb, "source": "sessions"} for u, gb in sorted(best.items())]
    return out


def storage_by_group(
    conn: sqlite3.Connection,
    year: int,
    month: int,
    billing: BillingConfig,
) -> list[dict]:
    """Per billing group: the sum of its users' average PVC sizes (GB)."""
    groups: dict[str, dict] = {}
    for row in storage_by_user(conn, year, month):
        key = billing.resolve_group(row["username"], row.get("lab", "")) or "unassigned"
        g = groups.setdefault(key, {"group": key, "display_name": billing.get_display_name(key),
                                    "user_count": 0, "total_avg_gb": 0.0})
        g["user_count"] += 1
        g["total_avg_gb"] = round(g["total_avg_gb"] + (row["pvc_capacity_gb"] or 0.0), 2)
    return sorted(groups.values(), key=lambda x: x["total_avg_gb"], reverse=True)


def export_csv(rows: list[dict], columns: list[str], out_path: Path) -> None:
    with open(out_path, "w", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=columns, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)
