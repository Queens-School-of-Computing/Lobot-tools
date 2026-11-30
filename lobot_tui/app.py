"""LobotApp: root Textual application."""

import os
import socket
import tempfile
import traceback
from datetime import datetime
from pathlib import Path

from textual.app import App
from textual.widgets import Label

from .config import APP_TITLE, DEV_MODE, LOG_DIR, THEME_FILE, VIA_WEB, WEB_SIGNOUT
from .data import command_log
from .data.collector import ServiceCollector
from .data.demo import DemoCollector
from .data.job_manager import BackgroundJobManager, JobCompleted
from .screens.main_screen import MainScreen
from .screens.splash_screen import SplashScreen, splash_art
from .themes import STRIPE_GOLD, THEME_NAMES, THEMES

CSS_PATH = Path(__file__).parent / "styles" / "app.tcss"


class LobotApp(App):
    """btop-style cluster management TUI for the Lobot JupyterHub cluster."""

    CSS_PATH = str(CSS_PATH)
    TITLE = APP_TITLE

    async def on_mount(self) -> None:
        for theme in THEMES:
            self.register_theme(theme)
        self.theme = self._load_theme()

        self._collector = DemoCollector(poster=self) if DEV_MODE else ServiceCollector(poster=self)
        self.job_manager = BackgroundJobManager()
        self._cat_frame_idx = 0
        self._cat_last_key = ""
        self._cat_reset_timer = None
        command_log.note(f"lobot-tui started ({'web' if VIA_WEB else 'ssh'})")
        if VIA_WEB:
            # Textual's web driver starts the app unfocused and waits for the page to say otherwise; over ssh
            # that message can arrive before the initial blur is handled, leaving keys asleep until a click
            for delay in (1.0, 2.5, 5.0):
                self.set_timer(delay, self._web_focus)
            # a screen closing takes its text box with it, without a blur: check now and then too
            self.set_interval(0.5, self._keyboard_sync)
        main = MainScreen(self._collector)
        self.push_screen(main)
        self._collector.start()
        # The QSC logo splash (as kea-tui / dns-tui) on top while the dashboard loads underneath
        if not os.environ.get("LOBOT_TUI_NO_SPLASH"):
            art = splash_art(self.size.width, self.size.height)
            if art:
                host = socket.gethostname().split(".")[0]
                tagline = [
                    ("LOBOT", f"bold {STRIPE_GOLD}"),
                    (f" · JupyterHub GPU cluster · {host}", "#b4aea8"),
                ]
                self.push_screen(SplashScreen(art, tagline))

    # ── the web console (lobot-tui in a browser: LOBOT-TUI-WEB.md) ────────────

    def needs_terminal(self, what: str) -> bool:
        """True, and says so, if `what` can't work here: in the browser there's no terminal to hand over."""
        if not VIA_WEB:
            return False
        self.notify(
            f"{what} needs a terminal, so it isn't available in the browser. "
            "ssh to the control plane and run lobot-tui there.",
            severity="warning",
            timeout=6,
        )
        return True

    def _web_focus(self) -> None:
        if not self.app_focus:
            from textual import events

            self.post_message(events.AppFocus())

    def on_descendant_focus(self, event) -> None:
        self._keyboard_sync()

    def on_descendant_blur(self, event) -> None:
        self._keyboard_sync()

    def _keyboard_sync(self) -> None:
        """Tell the page (web/templates/app_index.html) whether a text box is selected, so a phone's
        keyboard only comes up for those: an OSC sequence the terminal ignores, which the page watches for."""
        if not VIA_WEB or self._driver is None:
            return
        from textual.widgets import Input, TextArea

        w = self.focused if self.app_focus else getattr(self, "_last_focused_on_app_blur", None)
        on = isinstance(w, (Input, TextArea)) and not getattr(w, "read_only", False)
        if getattr(self, "_keyboard_on", None) == on:
            return
        self._keyboard_on = on
        try:
            self._driver.write(f"\x1b]7766;lobot-tui-keyboard={'on' if on else 'off'}\x07")
        except Exception:
            pass

    def exit(self, *args, **kwargs) -> None:
        """In the browser, quitting also signs out: the page goes to the sign-out address (back to the
        sign-in page), in the same tab."""
        if VIA_WEB:
            command_log.note("lobot-tui quit (web: signed out)")
            try:
                self.open_url(WEB_SIGNOUT, new_tab=False)
            except Exception:
                pass
        super().exit(*args, **kwargs)

    @staticmethod
    def _browser_gone(error: BaseException) -> bool:
        """The browser's connection is gone (tab closed mid-write, network lost): writing to it fails."""
        seen = set()
        while error is not None and id(error) not in seen:
            seen.add(id(error))
            if isinstance(error, (BrokenPipeError, ConnectionResetError)):
                return True
            error = getattr(error, "error", None) or error.__cause__ or error.__context__
        return False

    # ── crashes ───────────────────────────────────────────────────────────────

    crash_path: Path | None = None
    _worker_errors = 0

    def _write_crash_log(self, error: BaseException) -> Path | None:
        """Save the traceback to LOG_DIR (or a temp dir) so it survives the screen being cleared."""
        parts = ["".join(traceback.format_exception(error))]
        inner = getattr(error, "error", None)  # WorkerFailed: the exception the worker raised
        if isinstance(inner, BaseException):
            parts.append("\nThe worker's own exception:\n" + "".join(traceback.format_exception(inner)))
        parts.append(f"\nScreen stack: {[type(s).__name__ for s in self.screen_stack]}\n")
        name = f"lobot-tui-crash-{datetime.now().strftime('%Y%m%d-%H%M%S')}.log"
        for directory in (LOG_DIR, Path(tempfile.gettempdir()) / "lobot-tui"):
            try:
                directory.mkdir(parents=True, exist_ok=True)
                path = directory / name
                path.write_text("".join(parts))
                return path
            except OSError:
                continue
        return None

    def _handle_exception(self, error: Exception) -> None:
        """An unexpected error: write a crash log first. A failed background worker
        (a bug in one screen) is reported and lobot-tui carries on; anything else
        stops the app as usual, and __main__ says where the log is."""
        if VIA_WEB and self._browser_gone(error):
            # not a crash: the tab was closed. Stop quietly; anything else would write to the closed
            # connection again. (A running background job carries on: it doesn't depend on lobot-tui.)
            try:
                command_log.note("web console: the browser disconnected")
            except Exception:
                pass
            os._exit(0)
        try:
            path = self._write_crash_log(error)
        except Exception:
            path = None
        from textual.worker import WorkerFailed

        if isinstance(error, WorkerFailed) and self._worker_errors < 5:
            self._worker_errors += 1
            inner = getattr(error, "error", error)
            self.notify(
                f"Something went wrong ({type(inner).__name__}: {str(inner)[:120]}). "
                f"lobot-tui carries on; details in {path or 'the crash log'}.",
                severity="error",
                timeout=20,
            )
            return
        self.crash_path = path
        super()._handle_exception(error)

    def get_theme_variable_defaults(self) -> dict[str, str]:
        # Default values (lobot dark); individual themes override via Theme.variables.
        return {
            "panel-border": "#30363d",
            "accent-focus": "#e3b341",
            "bg-cursor": "#0a1e35",
            "bg-hover": "#2d333b",
            "chrome-bg": "#002452",
            "stripe-gold": "#fabd0f",
            "stripe-red": "#b90e31",
        }

    def cycle_theme(self) -> str:
        """Advance to the next theme and persist the choice. Returns the new theme name."""
        try:
            idx = THEME_NAMES.index(self.theme)
        except ValueError:
            idx = 0
        next_name = THEME_NAMES[(idx + 1) % len(THEME_NAMES)]
        self.theme = next_name
        self._save_theme(next_name)
        return next_name

    # ── persistence ──────────────────────────────────────────────────────────

    def _load_theme(self) -> str:
        # Env var takes priority — useful on shared accounts (e.g. croot) where
        # the saved file is shared but individuals may want their own theme:
        #   LOBOT_TUI_THEME=tricolour lobot-tui
        import os

        env = os.environ.get("LOBOT_TUI_THEME", "").strip()
        if env in THEME_NAMES:
            return env
        try:
            name = THEME_FILE.read_text().strip()
            if name in THEME_NAMES:
                return name
        except OSError:
            pass
        return THEME_NAMES[0]

    def _save_theme(self, name: str) -> None:
        # Don't overwrite the shared file when running with an env var override.
        import os

        if os.environ.get("LOBOT_TUI_THEME", "").strip() in THEME_NAMES:
            return
        try:
            THEME_FILE.parent.mkdir(parents=True, exist_ok=True)
            THEME_FILE.write_text(name)
        except OSError:
            pass

    # ── bongo cat ─────────────────────────────────────────────────────────────

    def _cat_text(self) -> str:
        from .widgets.actions_panel import _CAT_FRAMES, _fmt_key
        idx = getattr(self, "_cat_frame_idx", 0)
        key = getattr(self, "_cat_last_key", "")
        template = _CAT_FRAMES[idx]
        k = _fmt_key(key) if key else "   "
        return template.replace("{k}", k)

    def _refresh_cat(self) -> None:
        try:
            self.screen.query_one("#top-bar-cat", Label).update(self._cat_text())
        except Exception:
            pass

    def _bongo_hit(self, key: str = "") -> None:
        try:
            self._cat_frame_idx = (getattr(self, "_cat_frame_idx", 0) % 3) + 1
            self._cat_last_key = key
            self._refresh_cat()
            timer = getattr(self, "_cat_reset_timer", None)
            if timer is not None:
                timer.stop()
            self._cat_reset_timer = self.set_timer(3.0, self._cat_reset)
        except Exception:
            pass

    def _cat_reset(self) -> None:
        self._cat_frame_idx = 0
        self._cat_last_key = ""
        self._cat_reset_timer = None
        self._refresh_cat()

    # ── message routing ───────────────────────────────────────────────────────

    def on_key(self, event) -> None:
        self._bongo_hit(event.key)

    def on_cluster_state_updated(self, event) -> None:
        # The dashboard always gets it, even under the splash or a sub-screen (it used to
        # go only to the top screen, so the dashboard was stale on return); and the top
        # screen too, if that's something else.
        targets = [s for s in self.screen_stack if isinstance(s, MainScreen)]
        if self.screen not in targets:
            targets.append(self.screen)
        for screen in targets:
            try:
                screen.post_message(event)
            except Exception:
                pass

    def on_job_completed(self, event: JobCompleted) -> None:
        for screen in self.screen_stack:
            try:
                screen.post_message(event)
            except Exception:
                pass
