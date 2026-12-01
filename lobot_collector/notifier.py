"""Email notifications for lobot-collector: started and stopped.

(2026-12) The start mail says why it started: after a clean stop (a deploy, a reboot), or after the last run ended
without one (a crash or a kill), and which commit is running. A crash loop doesn't mail every 15 seconds: after
START_BURST starts in START_WINDOW, one "restarting repeatedly" mail, then nothing until it has stayed up
START_WINDOW, when one "running steadily again" mail says so. A mail never holds the collector up: SMTP has a
timeout, and the start mail goes out after polling has begun. Stale data while it's running (kubectl failing) is
lobot-status's to report (LOBOT-STATUS.md), not a mail from here. In the QSC report theme, with a text part.
"""

import asyncio
import json
import logging
import os
import smtplib
import subprocess
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from email.message import EmailMessage
from pathlib import Path

from .config import (
    EMAIL_ENABLED,
    FROM_EMAIL,
    OUTPUT_FILE,
    PODS_INTERVAL,
    SMTP_PASSWORD,
    SMTP_PORT,
    SMTP_SERVER,
    SMTP_USE_TLS,
    SMTP_USERNAME,
    TO_EMAIL,
)

logger = logging.getLogger(__name__)

_executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="notifier")
RUNS_FILE = OUTPUT_FILE.parent / "collector-runs.json"   # beside current.json: croot's, survives restarts
START_BURST = 3            # this many starts …
START_WINDOW = 600         # … within this many seconds is a crash loop; and up this long is steady again
SMTP_TIMEOUT = 30
TOOLS_DIR = Path(__file__).resolve().parent.parent


# ── sending ────────────────────────────────────────────────────────────────────

def _html(title: str, lines: list[str], colour: str) -> str:
    try:
        from lobot_status import qsc_theme as T
    except Exception:  # noqa: BLE001  (the plain text part still says it all)
        return ""
    rows = "".join(T.para(x) for x in lines)
    banner = {"green": T.GREEN, "gold": T.GOLD, "red": T.RED}.get(colour, T.BLUE)
    return T.page(f"lobot-collector: {title}", f"{os.uname().nodename} · {datetime.now():%A %d %B %Y, %H:%M:%S}",
                  rows, ["lobot-collector (Lobot-tools/lobot_collector): the cluster data behind /hub/status, "
                         "lobot-tui and lobot-metrics.", "journalctl -u lobot-collector"],
                  attention=title, attention_colour=banner)


def _smtp_send(subject: str, lines: list[str], colour: str = "", timeout: int = SMTP_TIMEOUT) -> None:
    """Blocking SMTP send, always in the thread executor; never raises (a mail must not stop the collector)."""
    if not EMAIL_ENABLED:
        return
    try:
        msg = EmailMessage()
        msg["From"] = FROM_EMAIL
        msg["To"] = TO_EMAIL
        msg["Subject"] = f"Lobot Collector: {subject}"
        msg.set_content("\n".join(lines) + "\n", cte="quoted-printable")
        html = _html(subject, lines, colour)
        if html:
            msg.add_alternative(html, subtype="html", cte="base64")
        with smtplib.SMTP(SMTP_SERVER, SMTP_PORT, timeout=timeout) as server:
            if SMTP_USE_TLS:
                server.starttls()
            if SMTP_USERNAME and SMTP_PASSWORD:
                server.login(SMTP_USERNAME, SMTP_PASSWORD)
            server.send_message(msg, to_addrs=[a.strip() for a in TO_EMAIL.split(",") if a.strip()])
        logger.info("Email sent to %s: %s", TO_EMAIL, subject)
    except Exception as exc:  # noqa: BLE001
        logger.error("Failed to send email (%s): %s", subject, exc)


# ── what happened before this start ────────────────────────────────────────────

def _load() -> dict:
    try:
        return json.loads(RUNS_FILE.read_text())
    except (OSError, ValueError):
        return {}


def _save(runs: dict) -> None:
    try:
        RUNS_FILE.parent.mkdir(parents=True, exist_ok=True)
        tmp = RUNS_FILE.with_suffix(".tmp")
        tmp.write_text(json.dumps(runs))
        os.replace(tmp, RUNS_FILE)
    except OSError as exc:
        logger.warning("Couldn't record this run in %s: %s", RUNS_FILE, exc)


def _commit() -> str:
    try:
        p = subprocess.run(["git", "-C", str(TOOLS_DIR), "log", "-1", "--format=%h %cd", "--date=short"],
                           capture_output=True, text=True, timeout=5)
        return p.stdout.strip() or "unknown"
    except (OSError, subprocess.TimeoutExpired):
        return "unknown"


def _when(epoch) -> str:
    return datetime.fromtimestamp(epoch).strftime("%Y-%m-%d %H:%M:%S") if epoch else "unknown"


def record_start(now: float | None = None) -> tuple[str, str, list[str]] | None:
    """Note this start, and work out its mail: (subject, colour, lines), or None in a crash loop already mailed."""
    now = now or time.time()
    runs = _load()
    first = not runs
    clean = runs.get("clean_stop", True)
    last_start, last_stop = runs.get("last_start"), runs.get("last_stop")
    starts = [t for t in runs.get("starts", []) if now - t < START_WINDOW] + [now]
    looping = len(starts) >= START_BURST
    mailed_loop = runs.get("loop_mailed", False)
    runs.update(starts=starts, last_start=now, clean_stop=False, loop_mailed=mailed_loop or looping)
    _save(runs)

    base = [f"Host: {os.uname().nodename}", f"Code: Lobot-tools {_commit()}", f"Polling every {PODS_INTERVAL}s; "
            f"writing {OUTPUT_FILE}"]
    if looping:
        if mailed_loop:
            return None
        return ("Restarting repeatedly", "red",
                [f"lobot-collector has started {len(starts)} times in {START_WINDOW // 60} minutes: it's crashing "
                 f"and systemd restarts it every 15 seconds.",
                 "No more mails until it has stayed up for 10 minutes. Why: journalctl -u lobot-collector -n 50",
                 *base])
    if first:
        why = "First start recorded here."
    elif clean:
        why = f"The last run stopped cleanly at {_when(last_stop)} (a deploy, restart or reboot)."
    else:
        why = (f"The last run (started {_when(last_start)}) ended WITHOUT a clean stop: a crash, a kill, or the "
               f"machine going down. See journalctl -u lobot-collector.")
    return ("Started", "green" if clean or first else "gold", [why, *base])


def record_steady() -> tuple[str, str, list[str]] | None:
    """Up START_WINDOW: if a crash loop was mailed, its all-clear (once)."""
    runs = _load()
    if not runs.get("loop_mailed"):
        return None
    runs.update(loop_mailed=False, starts=[runs.get("last_start", time.time())])
    _save(runs)
    return ("Running steadily again", "green",
            [f"lobot-collector has now been up for {START_WINDOW // 60} minutes after restarting repeatedly.",
             f"Host: {os.uname().nodename}", f"Code: Lobot-tools {_commit()}"])


def record_stop(reason: str) -> list[str]:
    runs = _load()
    runs.update(clean_stop=True, last_stop=time.time())
    _save(runs)
    up = time.time() - (runs.get("last_start") or time.time())
    return [f"lobot-collector stopped cleanly: {reason}.", f"It had been up {int(up // 3600)} h {int(up % 3600 // 60)} min "
            f"(since {_when(runs.get('last_start'))}).", f"Host: {os.uname().nodename}"]


# ── what __main__ calls ────────────────────────────────────────────────────────

async def _send(subject: str, lines: list[str], colour: str, timeout: int = SMTP_TIMEOUT) -> None:
    loop = asyncio.get_event_loop()
    await loop.run_in_executor(_executor, _smtp_send, subject, lines, colour, timeout)


async def send_startup_email(mail: tuple | None) -> None:
    """Send record_start()'s mail (None: a crash loop already mailed), then, after START_WINDOW up, the all-clear if
    one is due. Run it as a task once polling has begun: it never holds the collector up. (record_start() itself
    runs first thing, so a start that crashes before this is still counted.)"""
    if mail:
        subject, colour, lines = mail          # (record_start's order; _send takes lines before colour)
        await _send(subject, lines, colour)
    await asyncio.sleep(START_WINDOW)
    steady = record_steady()
    if steady:
        subject, colour, lines = steady
        await _send(subject, lines, colour)


async def send_shutdown_email(reason: str = "Normal shutdown") -> None:
    lines = record_stop(reason)
    try:     # inside systemd's 30 s TimeoutStopSec
        await asyncio.wait_for(_send("Stopped", lines, "gold", timeout=20), timeout=25)
    except asyncio.TimeoutError:
        logger.error("Stop mail not sent within 25 s; stopping anyway")
