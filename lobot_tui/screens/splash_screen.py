"""SplashScreen: the Queen's Computing logo, printed like an old dot-matrix printer.

The same splash as kea-tui and dns-tui (qsc-kea-dhcp tui/kea_tui.py). It sits on
top of the dashboard, which starts loading underneath, and closes itself after
about 3 seconds, or at once on any key or click. LOBOT_TUI_NO_SPLASH=1 skips it.
"""

from rich.text import Text
from textual.app import ComposeResult
from textual.containers import Vertical
from textual.screen import Screen
from textual.widget import Widget
from textual.widgets import Static

from ..themes import STRIPE_GOLD

QUADRANTS = " ▘▝▀▖▌▞▛▗▚▐▜▄▙▟█"


def _rgb(hex_colour: str):
    return tuple(int(hex_colour[i:i + 2], 16) for i in (1, 3, 5))


def quadrant_cells(rows: list, palette: list) -> list:
    """2×2 pixels per character (quadrant glyphs): twice the detail of half blocks."""
    bands = []
    for b in range(len(rows) // 2):
        top, bottom = rows[2 * b], rows[2 * b + 1]
        band = []
        for x in range(0, len(top) - 1, 2):
            pixels = [top[x], top[x + 1], bottom[x], bottom[x + 1]]
            ranked = sorted(set(pixels), key=lambda k: -pixels.count(k))
            fg, bg = ranked[0], ranked[1] if len(ranked) > 1 else ranked[0]

            def nearer(k, fg=fg, bg=bg):
                if k in (fg, bg):
                    return k
                return min((fg, bg), key=lambda c: sum(
                    (p - q) ** 2 for p, q in zip(_rgb(palette[int(k)]), _rgb(palette[int(c)]))))

            bits = sum(1 << i for i, k in enumerate(pixels) if nearer(k) == fg)
            band.append((QUADRANTS[bits], f"{palette[int(fg)]} on {palette[int(bg)]}"))
        bands.append(band)
    return bands


def halfblock_cells(rows: list, palette: list) -> list:
    return [[("▀", f"{palette[int(rows[2 * b][x])]} on {palette[int(rows[2 * b + 1][x])]}")
             for x in range(len(rows[0]))] for b in range(len(rows) // 2)]


def splash_art(columns: int, lines: int) -> list | None:
    """The largest logo that fits the terminal (sized as kea-tui does), or None if none fits."""
    try:
        from .. import qsc_splash_art as art
    except ImportError:
        return None
    hires = getattr(art, "ART_HIRES", None)
    sizes = hires or art.ART
    # width as kea-tui picks it, so the logo looks the same; height leaves room for the tagline
    fitting = [w for w in sorted(sizes) if w + 4 <= columns and len(sizes[w]) // 2 + 6 <= lines]
    if not fitting:
        return None
    rows = sizes[fitting[-1]]
    return quadrant_cells(rows, art.PALETTE) if hires else halfblock_cells(rows, art.PALETTE)


class LogoPrinter(Widget):
    """Draws the logo cell by cell, left to right, top to bottom, with a gold print head."""

    def __init__(self, cells: list, **kwargs):
        super().__init__(**kwargs)
        self.cells = cells
        self.width_px, self.bands = len(cells[0]), len(cells)
        self.total = self.width_px * self.bands
        self.printed = 0

    def on_mount(self) -> None:
        self.styles.width, self.styles.height = self.width_px, self.bands

    def render(self) -> Text:
        text = Text(no_wrap=True)
        for band in range(self.bands):
            start = band * self.width_px
            run_style, run = None, ""
            for x, (glyph, cell_style) in enumerate(self.cells[band]):
                i = start + x
                if i < self.printed:
                    char, style = glyph, cell_style
                elif i == self.printed:
                    char, style = "█", STRIPE_GOLD
                else:
                    char, style = " ", ""
                if style != run_style and run:
                    text.append(run, style=run_style or None)
                    run = ""
                run_style = style
                run += char
            text.append(run, style=run_style or None)
            if band < self.bands - 1:
                text.append("\n")
        return text


class SplashScreen(Screen):
    """Print the logo, type the tagline, hold, then pop back to the dashboard underneath."""

    DEFAULT_CSS = """
    SplashScreen { align: center middle; background: $background; }
    SplashScreen #splash { width: auto; height: auto; align: center middle; }
    SplashScreen #tagline { width: 100%; height: 1; margin-top: 1; content-align: center middle; }
    SplashScreen #skip {
        width: 100%; height: 1; margin-top: 1; content-align: center middle;
        color: $text-muted; text-style: dim;
    }
    """

    FPS = 40
    PRINT_SECONDS = 1.5
    HOLD_SECONDS = 1.5

    def __init__(self, cells: list, tagline: list) -> None:
        super().__init__()
        self.cells, self.tagline = cells, tagline
        self.typed, self.hold, self.done = 0, 0, False
        self.tagline_length = sum(len(t) for t, _ in tagline)

    def compose(self) -> ComposeResult:
        with Vertical(id="splash"):
            yield LogoPrinter(self.cells, id="logo")
            yield Static("", id="tagline")
            yield Static("Press any key to skip", id="skip")

    def on_mount(self) -> None:
        logo = self.query_one(LogoPrinter)
        self.step = max(1, round(logo.total / (self.PRINT_SECONDS * self.FPS)))
        self.set_interval(1 / self.FPS, self.tick)

    def tick(self) -> None:
        if self.done:
            return
        logo = self.query_one(LogoPrinter)
        if logo.printed < logo.total:
            logo.printed = min(logo.total, logo.printed + self.step)
            logo.refresh()
        elif self.typed < self.tagline_length:
            self.typed += 1
            self.show_tagline(cursor=True)
        else:
            self.show_tagline(cursor=False)
            self.hold += 1
            if self.hold >= self.HOLD_SECONDS * self.FPS:
                self.finish()

    def show_tagline(self, cursor: bool) -> None:
        text, left = Text(), self.typed
        for part, style in self.tagline:
            text.append(part[:max(0, left)], style=style)
            left -= len(part)
        if cursor:
            text.append("▌", style=STRIPE_GOLD)
        self.query_one("#tagline", Static).update(text)

    def finish(self) -> None:
        if not self.done:
            self.done = True
            self.dismiss()

    def on_key(self, event) -> None:
        # any key skips; don't let it reach the dashboard's bindings
        event.stop()
        event.prevent_default()
        self.finish()

    def on_click(self) -> None:
        self.finish()
