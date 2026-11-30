"""ActionScreen: full-screen streaming output for running tools."""

import asyncio
import os
import signal
from datetime import datetime

from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal
from textual.screen import Screen
from textual.widgets import Label, RichLog

from ..config import LOG_DIR
from ..data import command_log
from ..widgets.tricolour_stripe import TricolourStripe


class ActionScreen(Screen):
    """Streams live output of a shell command."""

    BINDINGS = [
        Binding("escape", "go_back", "Back", priority=True),
        Binding("q", "go_back", "Back", priority=True),
        ("s", "save_output", "Save"),
    ]

    def __init__(self, title: str, argv: list, cwd: str = None, auto_close: bool = False) -> None:
        super().__init__()
        self._title = title
        self._argv = argv
        self._cwd = cwd
        self._auto_close = auto_close
        self._output_lines: list[str] = []
        self._proc = None
        self._stop_armed = False
        self._stop_timer = None

    def compose(self) -> ComposeResult:
        cmd_display = " ".join(self._argv[:6])
        if len(self._argv) > 6:
            cmd_display += " …"
        with Horizontal(id="screen-header"):
            yield Label(
                f" [bold cyan]{self._title}[/]  [dim]{cmd_display}[/]  [dim][Esc/q] back  [s] save[/]",
                id="screen-header-main",
                markup=True,
            )
            yield Label("", id="top-bar-cat", markup=False)
        yield TricolourStripe("▄")
        yield RichLog(id="screen-log", highlight=True, markup=False, wrap=True)
        yield Label("[dim]Running…[/]", id="screen-footer", markup=True)

    def on_mount(self) -> None:
        self.run_worker(self._stream_output(), exclusive=True)

    async def _stream_output(self) -> None:
        log = self.query_one(RichLog)
        footer = self.query_one("#screen-footer", Label)

        log.write(f"$ {' '.join(self._argv)}")
        log.write("")

        try:
            self._proc = await asyncio.create_subprocess_exec(
                *self._argv,
                cwd=self._cwd,
                stdin=asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.STDOUT,
                start_new_session=True,  # own process group, so stopping it stops what it started
                limit=1024 * 1024,  # allow long output lines (default 64 KiB raises)
            )
            async for raw_line in self._proc.stdout:
                line = raw_line.decode(errors="replace").rstrip()
                self._output_lines.append(line)
                log.write(line)
            await self._proc.wait()
            rc = self._proc.returncode
            command_log.record(" ".join(self._argv), [], rc)
            log.write("")
            log.write(f"[exit {rc}]")
            if self._auto_close:
                await asyncio.sleep(0.8)
                self.app.pop_screen()
            elif rc == 0:
                footer.update("[green]Completed successfully[/]  [dim][Esc/q] back  [s] save[/]")
            else:
                footer.update(f"[red]Exited with code {rc}[/]  [dim][Esc/q] back  [s] save[/]")
        except Exception as e:
            command_log.record(" ".join(self._argv), [], None)
            log.write(f"Error: {e}")
            if not self._auto_close:
                footer.update("[red]Command failed to launch[/]")
            else:
                await asyncio.sleep(1.5)
                self.app.pop_screen()

    def action_go_back(self) -> None:
        if self._proc and self._proc.returncode is None:
            # Still running (a drain, say): leaving stops it, which can leave things
            # half-done, so ask for a second press first.
            if not self._stop_armed:
                self._stop_armed = True
                if self._stop_timer is not None:
                    self._stop_timer.stop()
                self._stop_timer = self.set_timer(3.0, self._disarm_stop)
                self.query_one("#screen-footer", Label).update(
                    rf"[bold red]{self._title} is still running. Press Esc/q again within 3 s to stop it "
                    r"and go back (it may be left half-done).[/]"
                )
                return
            self._stop_process()
        self.app.pop_screen()

    def _disarm_stop(self) -> None:
        self._stop_armed = False
        self._stop_timer = None
        if self._proc and self._proc.returncode is None:
            self.query_one("#screen-footer", Label).update("[dim]Running…[/]")

    def _stop_process(self) -> None:
        """Stop the command and everything it started (its process group)."""
        try:
            os.killpg(self._proc.pid, signal.SIGTERM)
        except ProcessLookupError:
            pass
        except Exception:
            try:
                self._proc.terminate()
            except Exception:
                pass

    def action_save_output(self) -> None:
        if not self._output_lines:
            return
        ts = datetime.now().strftime("%Y%m%d-%H%M%S")
        safe_title = self._title.replace(" ", "-").replace("/", "-")
        LOG_DIR.mkdir(parents=True, exist_ok=True)
        path = LOG_DIR / f"lobot-tui-{safe_title}-{ts}.log"
        path.write_text(f"$ {' '.join(self._argv)}\n\n" + "\n".join(self._output_lines))
        footer = self.query_one("#screen-footer", Label)
        footer.update(f"[green]Saved to {path}[/]")
