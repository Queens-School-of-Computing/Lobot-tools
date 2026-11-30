"""Global in-process command log — captures all commands run in this session.

Every entry in the daily audit file names who ran it (lobot-tui usually runs as
the shared croot account, so the login name alone doesn't say who).
"""

import getpass
import os
from collections import deque
from datetime import datetime
from pathlib import Path

from ..config import LOG_DIR, WEB_USER

_MAX = 300
_log: deque = deque(maxlen=_MAX)


def _who() -> str:
    """The person behind this session: in the browser, the name signed in on socdocs; otherwise sudo's
    caller or the login name, and where the SSH came from."""
    if WEB_USER:
        return f"{WEB_USER} (web)"
    try:
        user = os.environ.get("SUDO_USER") or getpass.getuser()
    except Exception:
        user = "?"
    ssh = os.environ.get("SSH_CLIENT", "").split()
    return f"{user}@{ssh[0]}" if ssh else user


WHO = _who()


def _log_file() -> Path:
    """Return today's log file path, creating the directory if needed."""
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    return LOG_DIR / f"lobot-tui-{datetime.now().strftime('%Y-%m-%d')}.log"


def _append(text: str) -> None:
    """Append to the persistent daily log file (never raises — can't break the TUI)."""
    try:
        with _log_file().open("a") as f:
            f.write(text)
    except Exception:
        pass


def note(message: str) -> None:
    """A line in the audit log that isn't a command: lobot-tui started, quit, the browser went away…"""
    ts_full = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    _append(f"[{ts_full}] [note] [{WHO}] {message}\n")


def record_start(command: str, output_path: Path | None = None) -> None:
    """Log a long-running command when it starts, so it's on record even if lobot-tui exits before it ends."""
    ts_full = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    where = f"  (output: {output_path})" if output_path else ""
    _append(f"[{ts_full}] [started] [{WHO}] $ {command}{where}\n")


def record(command: str, lines: list, exit_code: int | None) -> None:
    """Record a completed command to the in-process deque and the daily log file."""
    ts_full = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    ts_short = datetime.now().strftime("%H:%M:%S")
    _log.appendleft({
        "ts": ts_short,
        "command": command,
        "lines": lines,
        "exit_code": exit_code,
    })
    code_str = f"exit {exit_code}" if exit_code is not None else "failed to launch"
    text = f"[{ts_full}] [{code_str}] [{WHO}] $ {command}\n"
    for line in lines:
        text += f"  {line}\n"
    if lines:
        text += "\n"
    _append(text)


def entries() -> list:
    return list(_log)
