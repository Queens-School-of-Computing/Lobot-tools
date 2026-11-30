"""BackgroundJobManager: runs a single long-lived tool command in the background.

A job runs in its own session (process group) and writes its output to a log
file, which the TUI tails. So the job is not tied to lobot-tui: quitting the
TUI or losing the SSH connection leaves it running to the end, and its full
output stays in the log file. (With a pipe, the job died with SIGPIPE at its
next output line once lobot-tui had gone.)
"""

import asyncio
import os
import signal
import tempfile
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

from textual.message import Message

from ..config import LOG_DIR
from . import command_log

POLL_SECONDS = 0.2


@dataclass
class BackgroundJob:
    title: str
    argv: list
    cwd: str | None
    start_time: datetime = field(default_factory=datetime.now)
    output_lines: list = field(default_factory=list)
    status: str = "running"  # running | done | failed
    returncode: int | None = None
    log_path: Path | None = None  # where the job's output is written
    _proc: object = field(default=None, repr=False)


class JobCompleted(Message):
    """Posted to the app when a background job finishes."""

    def __init__(self, job: BackgroundJob) -> None:
        super().__init__()
        self.job = job


def _job_log_path(title: str) -> Path:
    """A new log file for a job's output: LOG_DIR, or a temp dir if that isn't writable."""
    ts = datetime.now().strftime("%Y%m%d-%H%M%S")
    safe = "".join(c if c.isalnum() or c in "-_." else "-" for c in title)
    name = f"lobot-tui-job-{safe}-{ts}.log"
    for directory in (LOG_DIR, Path(tempfile.gettempdir()) / "lobot-tui"):
        try:
            directory.mkdir(parents=True, exist_ok=True)
            path = directory / name
            path.touch()
            return path
        except OSError:
            continue
    raise OSError(f"no writable directory for the job log ({LOG_DIR})")


def _clean(raw: bytes) -> str:
    """One output line as a terminal would show it: progress redraws (\\r) keep their last state."""
    line = raw.decode(errors="replace").rstrip()
    if "\r" in line:
        line = line.rsplit("\r", 1)[-1]
    return line


class BackgroundJobManager:
    """Holds at most one background job at a time."""

    def __init__(self) -> None:
        self._job: BackgroundJob | None = None
        self._task: asyncio.Task | None = None  # keep a reference so the task isn't garbage-collected

    @property
    def current_job(self) -> BackgroundJob | None:
        return self._job

    @property
    def is_running(self) -> bool:
        return self._job is not None and self._job.status == "running"

    def start(self, app, title: str, argv: list, cwd: str | None) -> BackgroundJob:
        """Launch argv as a background subprocess. Returns the new job."""
        if self.is_running:
            raise RuntimeError(f"{self._job.title} is still running")
        self._job = BackgroundJob(title=title, argv=argv, cwd=cwd)
        self._task = asyncio.ensure_future(self._run(app, self._job))
        return self._job

    async def _run(self, app, job: BackgroundJob) -> None:
        command = " ".join(job.argv)
        try:
            job.log_path = _job_log_path(job.title)
            with open(job.log_path, "wb") as out:
                job._proc = await asyncio.create_subprocess_exec(
                    *job.argv,
                    cwd=job.cwd,
                    stdin=asyncio.subprocess.DEVNULL,
                    stdout=out,
                    stderr=asyncio.subprocess.STDOUT,
                    start_new_session=True,  # own process group: survives quit / SSH hangup
                )
            command_log.record_start(command, job.log_path)
            await self._follow(job)
            job.returncode = job._proc.returncode
            job.status = "done" if job.returncode == 0 else "failed"
            command_log.record(command, [], job.returncode)
        except Exception as e:
            job.status = "failed"
            job.output_lines.append(f"Error launching job: {e}")
            command_log.record(command, [], None)
        app.post_message(JobCompleted(job))

    async def _follow(self, job: BackgroundJob) -> None:
        """Tail the job's log file into job.output_lines until the process exits."""
        pending = b""
        with open(job.log_path, "rb") as log:
            while True:
                chunk = log.read(65536)
                if chunk:
                    pending += chunk
                    *lines, pending = pending.split(b"\n")
                    job.output_lines.extend(_clean(line) for line in lines)
                    continue
                if job._proc.returncode is not None:
                    break
                try:
                    await asyncio.wait_for(job._proc.wait(), timeout=POLL_SECONDS)
                except asyncio.TimeoutError:
                    pass
        if pending:
            job.output_lines.append(_clean(pending))

    def terminate(self) -> None:
        """Stop the running background job and everything it started (its process group)."""
        job = self._job
        if not (job and job._proc and job.status == "running"):
            return
        try:
            os.killpg(job._proc.pid, signal.SIGTERM)
        except ProcessLookupError:
            pass
        except Exception:
            try:
                job._proc.terminate()
            except Exception:
                pass
