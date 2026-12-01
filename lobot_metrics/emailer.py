"""Monthly HTML digest email for lobot-metrics."""

import asyncio
import logging
import os
import smtplib
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from email.message import EmailMessage
from pathlib import Path
from typing import Optional

from lobot_status import qsc_theme as T

from .billing import load_billing_config
from .config import (
    BILLING_CONFIG_PATH,
    DB_PATH,
    EMAIL_ENABLED,
    FROM_EMAIL,
    HEATMAP_TIMEZONE_NAME,
    PUBLISH,
    PUBLISH_KEY,
    SMTP_PASSWORD,
    SMTP_PORT,
    SMTP_SERVER,
    SMTP_USE_TLS,
    SMTP_USERNAME,
    TO_EMAIL,
    heatmap_tz_offset_minutes,
)
from .db import open_db, query_heatmap
from .reporter import (
    _COLUMN_HEADERS,
    GROUP_COLS,
    LAB_COLS,
    STORAGE_GROUP_COLS,
    STORAGE_USER_COLS,
    USER_COLS,
    _month_bounds,
    format_table,
    storage_by_group,
    storage_by_user,
    usage_by_group,
    usage_by_lab,
    usage_by_user,
)

logger = logging.getLogger(__name__)
_executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="emailer")


# ── SMTP send ──────────────────────────────────────────────────────────────────

class DigestNotSent(RuntimeError):
    """The mail, or the copy for socdocs, didn't go out (the message says which)."""


def _smtp_send(subject: str, body_html: str, body_text: str = "", to: Optional[str] = None) -> None:
    """Send it, or raise DigestNotSent: the 1st-of-the-month run then fails, so systemd shows it, instead of
    looking fine while nothing arrived."""
    if not EMAIL_ENABLED:
        logger.info("Email disabled — would have sent: %s", subject)
        return
    recipient = to or TO_EMAIL
    msg = EmailMessage()
    msg["From"] = FROM_EMAIL
    msg["To"] = recipient
    msg["Subject"] = f"Lobot Metrics: {subject}"
    msg.set_content(body_text or "This message is HTML; your mail program should show it.", cte="quoted-printable")
    msg.add_alternative(body_html, subtype="html", cte="base64")   # short lines: SMTP splits long ones
    try:
        with smtplib.SMTP(SMTP_SERVER, SMTP_PORT, timeout=60) as server:
            if SMTP_USE_TLS:
                server.starttls()
            if SMTP_USERNAME and SMTP_PASSWORD:
                server.login(SMTP_USERNAME, SMTP_PASSWORD)
            server.send_message(msg, to_addrs=[a.strip() for a in recipient.split(",") if a.strip()])
    except Exception as exc:  # noqa: BLE001
        logger.error("Failed to send digest email (%s): %s", subject, exc)
        raise DigestNotSent(f"couldn't send '{subject}' to {recipient}: {exc}") from exc
    logger.info("Digest sent to %s: %s", recipient, subject)


# ── HTML builder ───────────────────────────────────────────────────────────────

def _cell(val):
    if val is None:
        return "-"
    if isinstance(val, float):          # 8.0 -> 8; 1151.25 -> 1,151.3 (the CSV export keeps every digit)
        return f"{val:,.0f}" if val.is_integer() else f"{val:,.1f}"
    if isinstance(val, int):
        return f"{val:,}"
    return str(val)


def _build_table(rows: list[dict], columns: list[str], title: str) -> str:
    out = T.h2(title)
    if not rows:
        return out + T.note("No data for this period.")
    headers = [_COLUMN_HEADERS.get(c, c.replace("_", " ").title()) for c in columns]
    keep = tuple(i for i, c in enumerate(columns) if c in ("username", "lab", "display_name", "pvc_name"))
    return out + T.table(headers, [[_cell(r.get(c)) for c in columns] for r in rows], nowrap_cols=keep)


# ── Heatmap ────────────────────────────────────────────────────────────────────

_HM_DOW_ORDER = [1, 2, 3, 4, 5, 6, 0]
_HM_DOW_NAMES = {0: "Sun", 1: "Mon", 2: "Tue", 3: "Wed", 4: "Thu", 5: "Fri", 6: "Sat"}

# Light mode: empty=light gray, heavy=dark green (GitHub light)
_HM_ANCHORS_LIGHT = [
    (0.00, (235, 237, 240)),  # #ebedf0
    (0.25, (155, 233, 168)),  # #9be9a8
    (0.50, ( 64, 196,  99)),  # #40c463
    (0.75, ( 48, 161,  78)),  # #30a14e
    (1.00, ( 33, 110,  57)),  # #216e39
]
def _hm_interp(util: float, anchors: list) -> str:
    util = max(0.0, min(1.0, util))
    for i in range(len(anchors) - 1):
        t0, c0 = anchors[i]
        t1, c1 = anchors[i + 1]
        if util <= t1:
            t = (util - t0) / (t1 - t0)
            r = round(c0[0] + t * (c1[0] - c0[0]))
            g = round(c0[1] + t * (c1[1] - c0[1]))
            b = round(c0[2] + t * (c1[2] - c0[2]))
            return f"#{r:02x}{g:02x}{b:02x}"
    r, g, b = anchors[-1][1]
    return f"#{r:02x}{g:02x}{b:02x}"


def _hm_color(util: float) -> str:
    return _hm_interp(util, _HM_ANCHORS_LIGHT)


def _build_heatmap_html(rows: list[dict], metric: str, title: str) -> str:
    if not rows:
        return f"<h3>{title}</h3><p><em>No snapshot data for this period.</em></p>"

    grid = {(r["dow"], r["hour"]): r for r in rows}

    if metric == "pods":
        max_val = max(r["avg_util"] or 0 for r in rows) or 1
        def util_frac(d, h):
            r = grid.get((d, h))
            return (r["avg_util"] or 0) / max_val if r else 0
    else:
        def util_frac(d, h):
            r = grid.get((d, h))
            return r["avg_util"] or 0 if r else 0

    peak_row = max(rows, key=lambda r: r["peak_util"] or 0)
    dow_name = _HM_DOW_NAMES[peak_row["dow"]]
    capacity = peak_row.get("capacity")
    if metric == "pods":
        peak_note = f"Peak: {int(peak_row['peak_util'])} pods — {dow_name} {peak_row['hour']:02d}:00 {HEATMAP_TIMEZONE_NAME}"
    else:
        peak_pct = (peak_row["peak_util"] or 0) * 100
        if capacity:
            peak_abs = (peak_row["peak_util"] or 0) * capacity
            units = {"gpu": "GPUs", "cpu": "cores", "ram": "GB"}[metric]
            peak_note = f"Peak: {peak_pct:.0f}% ({peak_abs:.0f}/{capacity:.0f} {units}) — {dow_name} {peak_row['hour']:02d}:00 {HEATMAP_TIMEZONE_NAME}"
        else:
            peak_note = f"Peak: {peak_pct:.0f}% — {dow_name} {peak_row['hour']:02d}:00 {HEATMAP_TIMEZONE_NAME}"

    cell_style = "width:16px;height:16px;border-radius:2px"
    lbl_style  = "font-size:10px;color:#666666;padding-right:6px;text-align:right;white-space:nowrap;vertical-align:middle"

    header = '<td style="width:38px"></td>' + "".join(
        f'<td style="font-size:10px;color:#666666;text-align:center;padding-bottom:3px">{_HM_DOW_NAMES[d]}</td>'
        for d in _HM_DOW_ORDER
    )
    data_rows = ""
    for hour in range(24):
        cells = f'<td style="{lbl_style}">{hour:02d}:00</td>'
        for d in _HM_DOW_ORDER:
            u = util_frac(d, hour)
            cells += f'<td style="{cell_style};background:{_hm_color(u)}"></td>'
        data_rows += f"<tr>{cells}</tr>"

    legend = "".join(
        f'<span style="display:inline-block;width:12px;height:12px;background:{_hm_color(i/9)};border-radius:2px;margin:0 1px;vertical-align:middle"></span>'
        for i in range(10)
    )

    return (
        f'<div style="display:inline-block;margin-bottom:4px;font-family:Segoe UI,Helvetica,Arial,sans-serif">'
        f'<div style="font-weight:700;color:#002452;margin-bottom:6px">{title}</div>'
        f'<table style="border-collapse:separate;border-spacing:2px;font-family:monospace">'
        f"<tr>{header}</tr>{data_rows}"
        f"</table>"
        f'<p style="font-size:11px;color:#555555;margin-top:4px">'
        f"Less {legend} More &nbsp;|&nbsp; {peak_note}"
        f"</p>"
        f"</div>"
    )


HOW = ("Compute is what was requested × how long: CPU-core-hrs = requested cores × hours, RAM-GB-hrs = requested GB "
       "× hours, GPU-hrs = requested GPUs × hours. Each session counts for the part of it inside the month: one still "
       "running at the month's end counts up to then, and the rest next month. Storage is each home volume's average "
       "size over the month (sampled every 15 minutes, used or not). Months run midnight to midnight, "
       f"{HEATMAP_TIMEZONE_NAME}.")


def build_monthly_html(
    year: int,
    month: int,
    by_lab: list[dict],
    by_group: list[dict],
    by_user: list[dict],
    storage_group: list[dict],
    storage_user: list[dict],
    month_label: str,
    heatmap_sections: Optional[list[tuple[str, dict]]] = None,
) -> str:
    tot = lambda f: sum((r.get(f) or 0) for r in by_user)  # noqa: E731
    rows = T.tiles([
        ("GPU-hours", f"{tot('gpu_hours'):,.0f}", T.SKY),
        ("CPU-core-hours", f"{tot('cpu_core_hours'):,.0f}", T.BLUE),
        ("Users", len({r["username"] for r in by_user}), T.GOLD),
        ("Sessions", f"{tot('session_count'):,}", T.BLUE),
        ("Still running at month end", f"{tot('open_sessions'):,}", T.GREY),
        ("Storage, avg GB", f"{sum((r.get('pvc_capacity_gb') or 0) for r in storage_user):,.0f}", T.SKY),
    ])
    rows += T.note(HOW)
    rows += _build_table(by_group, GROUP_COLS, "Compute by billing group")
    rows += _build_table(storage_group, STORAGE_GROUP_COLS, "Storage by billing group")
    rows += _build_table(by_lab, LAB_COLS, "Compute by lab")
    rows += T.note("Peak … in use: the most requested at one time on the lab's nodes (15-minute samples).")
    rows += _build_table(by_user, USER_COLS, "Compute by user")
    rows += T.note("Largest … req: the user's largest single server request this month.")
    rows += _build_table(storage_user, STORAGE_USER_COLS, "Storage by user")
    if storage_user and storage_user[0].get("source") == "sessions":
        rows += T.note("This month is from before storage was sampled: each user's largest home volume among the "
                       "servers they ran (users who ran none aren't listed).")
    for section_label, hm in heatmap_sections or []:
        rows += T.h2(f"Utilization patterns: {section_label}")
        rows += T.note(f"Average by hour of day and day of week, {HEATMAP_TIMEZONE_NAME}.")
        pairs = [(_build_heatmap_html(hm.get("gpu", []), "gpu", "GPU utilization"),
                  _build_heatmap_html(hm.get("pods", []), "pods", "Active pods")),
                 (_build_heatmap_html(hm.get("cpu", []), "cpu", "CPU utilization"),
                  _build_heatmap_html(hm.get("ram", []), "ram", "RAM utilization"))]
        for left, right in pairs:
            rows += (f'<tr><td style="padding:10px 24px 0"><table role="presentation" cellpadding="0" '
                     f'cellspacing="0" width="100%"><tr><td width="50%" valign="top">{left}</td>'
                     f'<td width="50%" valign="top">{right}</td></tr></table></td></tr>')
    return T.page(f"Lobot cluster usage, {month_label}",
                  f"Monthly usage report · made {datetime.now():%Y-%m-%d %H:%M} on {os.uname().nodename}", rows,
                  ["lobot-metrics (Lobot-tools/lobot_metrics): sent on the 1st of each month for the month before.",
                   "Re-send a month: lobot-metrics.sh send-digest --month YYYY-MM"])


def build_monthly_text(month_label, by_lab, by_group, by_user, storage_group, storage_user) -> str:
    """The plain-text part: the same tables, as `lobot-metrics report` prints them."""
    parts = [f"Lobot cluster usage, {month_label}", "", HOW, ""]
    for title, rows, cols in (("By billing group", by_group, GROUP_COLS), ("Storage by billing group", storage_group,
                              STORAGE_GROUP_COLS), ("By lab", by_lab, LAB_COLS), ("By user", by_user, USER_COLS),
                              ("Storage by user", storage_user, STORAGE_USER_COLS)):
        parts += [f"── {title} ──", format_table(rows, cols)]
    return "\n".join(parts)


# ── Public entry point ─────────────────────────────────────────────────────────

def send_monthly_digest(
    year: int,
    month: int,
    to: Optional[str] = None,
    lab: Optional[str] = None,
    group: Optional[str] = None,
    all_heatmap: bool = False,
    db_path: Path = DB_PATH,
    billing_path: Path = BILLING_CONFIG_PATH,
    mail: bool = True,
    publish: bool = True,
) -> None:
    """Build and send the monthly digest email (synchronous; call from CLI or cron), and put the standard one (no
    lab/group filter) on socdocs' Reports page. Raises DigestNotSent if either failed, after trying both.

    lab/group: filter heatmaps to a specific lab or billing group.
    all_heatmap: when combined with lab/group, also include the all-labs aggregate section.
    Default (no filter): shows the all-labs aggregate.
    """
    month_label = f"{year:04d}-{month:02d}"
    logger.info("Building monthly digest for %s", month_label)

    billing = load_billing_config(billing_path)
    conn = open_db(db_path)
    try:
        rows_user = usage_by_user(conn, year, month)
        rows_lab = usage_by_lab(conn, year, month)
        rows_group = usage_by_group(conn, year, month, billing)
        rows_storage_user = storage_by_user(conn, year, month)
        rows_storage_group = storage_by_group(conn, year, month, billing)
        start, end = _month_bounds(year, month)
        tz_offset = heatmap_tz_offset_minutes(year, month)

        def _query_metrics(labs_filter):
            return {
                m: query_heatmap(conn, start, end, metric=m,
                                 labs=labs_filter, tz_offset_minutes=tz_offset)
                for m in ("gpu", "cpu", "ram", "pods")
            }

        heatmap_sections: list[tuple[str, dict]] = []

        if lab:
            heatmap_sections.append((f"Lab: {lab}", _query_metrics([lab])))
        elif group:
            gobj = billing.groups.get(group)
            if gobj and gobj.labs:
                section_label = gobj.display_name
                heatmap_sections.append((section_label, _query_metrics(gobj.labs)))
            else:
                label = gobj.display_name if gobj else group
                logger.warning("Group %r has no labs — falling back to all-labs heatmap", group)
                heatmap_sections.append((f"{label} (all labs)", _query_metrics(None)))

        if not (lab or group) or all_heatmap:
            heatmap_sections.append(("All Labs", _query_metrics(None)))

    finally:
        conn.close()

    html = build_monthly_html(
        year, month,
        rows_lab, rows_group, rows_user,
        rows_storage_group, rows_storage_user,
        month_label,
        heatmap_sections=heatmap_sections,
    )
    text = build_monthly_text(month_label, rows_lab, rows_group, rows_user, rows_storage_group, rows_storage_user)
    subject = f"Monthly Usage Report — {month_label}"
    problems = []
    if mail:
        try:
            _smtp_send(subject, html, text, to=to)
        except DigestNotSent as exc:
            problems.append(str(exc))
    if publish and not (lab or group) and PUBLISH.lower() != "none":
        why = T.publish(f"Lobot usage, {datetime(year, month, 1):%B %Y}", html, PUBLISH, PUBLISH_KEY)
        if why:
            logger.error("Digest not put on socdocs: %s", why)
            problems.append(f"socdocs: {why}")
        else:
            logger.info("Digest put on socdocs' Reports page (metrics)")
    if problems:
        raise DigestNotSent("; ".join(problems))


async def send_monthly_digest_async(
    year: int,
    month: int,
    to: Optional[str] = None,
    lab: Optional[str] = None,
    group: Optional[str] = None,
    all_heatmap: bool = False,
    db_path: Path = DB_PATH,
    billing_path: Path = BILLING_CONFIG_PATH,
) -> None:
    import functools
    loop = asyncio.get_event_loop()
    fn = functools.partial(
        send_monthly_digest,
        year, month,
        to=to, lab=lab, group=group, all_heatmap=all_heatmap,
        db_path=db_path, billing_path=billing_path,
    )
    await loop.run_in_executor(_executor, fn)
