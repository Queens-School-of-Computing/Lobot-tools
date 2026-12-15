"""StatusBar: bottom status line with timestamps and live indicator."""

from datetime import datetime

from textual.app import ComposeResult
from textual.widget import Widget
from textual.widgets import Label

from ..config import DEV_MODE
from ..data.collector import ClusterStateUpdated
from ..themes import COLOR_CRIT, COLOR_OK, COLOR_WARN

try:  # lives next to lobot_tui in the tools dir (GITHUB-LIVE.md)
    import lobot_github_live as _github_live
except ImportError:  # pragma: no cover
    _github_live = None

GITHUB_CHECK_INTERVAL_S = 300  # git ls-remote + raw fetches; no GitHub API quota used

_SPINNER = ["⠋", "⠙", "⠹", "⠸", "⠼", "⠴", "⠦", "⠧", "⠇", "⠏"]


def _fmt_time(dt: "datetime | None") -> str:
    if dt is None:
        return "[dim]–[/]"
    return dt.strftime("%H:%M:%S")


def _is_stale(dt: "datetime | None", threshold_s: int = 30) -> bool:
    if dt is None:
        return True
    return (datetime.now() - dt).total_seconds() > threshold_s


class StatusBarWidget(Widget):
    """One-line status bar at the bottom of the main screen."""

    DEFAULT_CSS = """
    StatusBarWidget {
        height: 1;
        background: $chrome-bg;
        layout: horizontal;
        padding: 0 1;
    }
    """

    _spinner_idx: int = 0
    _live: bool = False
    _last_longhorn_update: "datetime | None" = None
    _last_pods_update: "datetime | None" = None
    _last_nodes_update: "datetime | None" = None

    def compose(self) -> ComposeResult:
        yield Label("", id="status-live")
        yield Label("", id="status-timestamps")
        yield Label("", id="status-github", markup=True)
        yield Label(
            r" [dim]\[q] quit  \[?] help  \[Tab] focus[/]",  # \[ : "[q]" alone is read as a markup tag
            id="status-hint",
            markup=True,
        )

    def on_mount(self) -> None:
        self.set_interval(0.15, self._tick_spinner)
        if _github_live is not None and not DEV_MODE:
            self._start_github_check()
            self.set_interval(GITHUB_CHECK_INTERVAL_S, self._start_github_check)

    # ── Lobot main on GitHub: which commit, and is GitHub serving it yet ──────
    def _start_github_check(self) -> None:
        self.run_worker(self._github_check, thread=True, exclusive=True, group="github-live")

    def _github_check(self) -> None:
        try:
            st = _github_live.check(details=False)
            text = self._github_text(st)
        except Exception:
            text = "[dim]Lobot main ?[/]  "
        try:
            self.app.call_from_thread(self.query_one("#status-github", Label).update, text)
        except Exception:
            pass

    @staticmethod
    def _github_text(st) -> str:
        short = st.commit.short
        if st.all_live:
            text = f"[dim]Lobot[/] {short} [{COLOR_OK}]✓[/]"
        else:
            text = f"[dim]Lobot[/] {short} [{COLOR_WARN}]⏳ GitHub catching up ({len(st.stale)})[/]"
        if st.local_differs:
            text += f" [{COLOR_WARN}]checkout {st.local_head[:7]}[/]"
        return text + "  "

    def _tick_spinner(self) -> None:
        if not self._live:
            return
        self._spinner_idx = (self._spinner_idx + 1) % len(_SPINNER)
        try:
            spin = _SPINNER[self._spinner_idx]
            self.query_one("#status-live", Label).update(
                f"[{COLOR_OK}]{spin} Live[/] [cyan]svc[/]  "
            )
        except Exception:
            pass

    def on_cluster_state_updated(self, event: ClusterStateUpdated) -> None:
        state = event.state
        live_label = self.query_one("#status-live", Label)

        if state.service_error:
            self._live = False
            live_label.update(f"[{COLOR_CRIT}]✗ {state.service_error}[/]  ")
            if "not running" in state.service_error:
                self.query_one("#status-timestamps", Label).update(
                    "[dim]→  sudo systemctl start lobot-collector[/]"
                )
            else:
                self.query_one("#status-timestamps", Label).update(
                    "[dim]→  sudo journalctl -u lobot-collector -n 20[/]"
                )
            return

        has_error = bool(state.pods_error or state.nodes_error)
        pods_stale = _is_stale(state.last_pods_update)

        if has_error:
            self._live = False
            err = state.pods_error or state.nodes_error
            live_label.update(f"[{COLOR_CRIT}]✗ {err[:60]}[/]  ")
        elif pods_stale:
            self._live = False
            live_label.update(f"[{COLOR_WARN}]⚠ Stale[/] [cyan]svc[/]  ")
        else:
            self._live = True
            spin = _SPINNER[self._spinner_idx]
            live_label.update(f"[{COLOR_OK}]{spin} Live[/] [cyan]svc[/]  ")

        self._last_pods_update = state.last_pods_update
        self._last_nodes_update = state.last_nodes_update
        self._last_longhorn_update = state.last_longhorn_update
        self._update_timestamps()

    def _update_timestamps(self) -> None:
        pods_ts = _fmt_time(self._last_pods_update)
        nodes_ts = _fmt_time(self._last_nodes_update)
        disk_ts = _fmt_time(self._last_longhorn_update)
        try:
            self.query_one("#status-timestamps", Label).update(
                f"[dim]Pods:{pods_ts}  Nodes:{nodes_ts}  Disk:{disk_ts}[/]"
            )
        except Exception:
            pass
