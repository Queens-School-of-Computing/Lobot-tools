"""HelpScreen: full key bindings reference."""

from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Vertical
from textual.screen import ModalScreen
from textual.widgets import Label, Markdown

from ..config import LOG_DIR
from .guide_screen import GuideScreen

HELP_TEXT = f"""
# LOBOT TUI — Key Bindings

## Global
| Key | Action |
|-----|--------|
| `q` | Quit (press twice to confirm). A running background job keeps going after you quit |
| `Tab` | Cycle panel focus: Resources → Nodes → Pods |
| `?` | This help screen |
| `G` | Full guide — opens `lobot-tui.md` in a scrollable viewer with table of contents |
| `T` | Cycle theme — persisted across sessions (only `lobot` is enabled at present) |
| `C` | Config viewer — live `config.yaml` / `config-env.yaml` |
| `` ` `` | Command console (history + errors) |
| `b` | Background jobs panel (live output of running tool) |
| `Escape` | Return focus to pod table (from filter input) |

## Pod Table
| Key | Action |
|-----|--------|
| `↑` / `↓` | Navigate rows |
| `f` | Focus filter input |
| `Enter` (in filter) | Apply filter, return focus to table |
| `Escape` (in filter) | Return focus to table (text unchanged) |
| `l` | View pod logs (kubectl logs -f) |
| `x` | Exec bash into pod (kubectl exec -it) |
| `d` / `Enter` | Describe pod (kubectl describe pod) |
| `D` | Diagnose pod (`jhub-pod-diag.sh`) |
| `i` | LV info for the pod's volume (`lv-manage.sh`) |
| `E` | Expand the pod's volume |
| `X` | Delete pod (press twice to confirm) |
| `N` | Cycle namespace |
| Click header | Sort by column (click again to reverse) |

## Node Table
| Key | Action |
|-----|--------|
| `↑` / `↓` | Navigate rows (including disk sub-rows) |
| `Space` / `→` | Expand disk sub-rows for selected node |
| `←` | Collapse disk sub-rows for selected node |
| Click row | Toggle disk sub-rows |
| `n` | Toggle node filter — filter pods to selected node; navigate to update |
| `c` | Cordon node (press twice to confirm) |
| `u` | Uncordon node (press twice to confirm) |
| `w` | Drain node (press twice to confirm) |
| `P` | Prune untagged images on the node (check first, then remove) |
| `R` | Generate the resource HTML (spawn-page hardware card) for the node |
| Click header | Sort by column (click again to reverse) |

> The second press must be on the same pod or node as the first: if the highlighted row changed in between (the tables refresh every few seconds), the first press is cancelled and you're asked again.

> Node operations (`c`, `u`, `w`, `n`) always apply to the parent node regardless of which disk sub-row is selected. The control plane is protected from cordon/drain.

## Resource Table
| Key | Action |
|-----|--------|
| `↑` / `↓` | Navigate rows |
| `r` | Toggle resource filter — filter pods to selected resource group; navigate to update |

> Stats show **jupyter-\\* pod requests only**. Full node accounting is in the Node Table.

## Tool Actions
| Key | Action |
|-----|--------|
| `1` | image-pull wizard |
| `2` | image-cleanup wizard |
| `3` | apply-config (confirm required) |
| `4` | sync-groups |
| `5` | hub upgrade & restart — JupyterHub |
| `6` | Announcement editor (save & push not yet enabled) |
| `7` | LV tool — PVC picker for volumes whose pod isn't running |
| `8` | Storage stewardship — PVC / Longhorn usage, delete idle volumes |

> Tool actions `1`–`5` run as background jobs. Only one job runs at a time on the cluster, across every lobot-tui session (ssh and browser). Press `b` to return to the dashboard while the job continues. A job runs on its own: it keeps going if you quit lobot-tui or lose the connection, and its output is written to `{LOG_DIR}/lobot-tui-job-<name>-<timestamp>.log`.

## Background Jobs Panel
| Key | Action |
|-----|--------|
| `b` | Background the panel — return to dashboard, job keeps running |
| `k` | Kill job (press twice within 3 seconds to confirm) |
| `s` | Save output to {LOG_DIR}/lobot-tui-\\<name\\>-\\<timestamp\\>.log |

> While a job is **running**: `Escape` and `q` have no effect. Once **finished**: `Escape` / `q` / `b` all close the panel.

## Logs / Action / Exec Screens
| Key | Action |
|-----|--------|
| `Escape` (×2) / `q` | Return to main screen (`Escape` needs two presses) |
| `Escape` / `q` while a command is running | Asks first: press again within 3 s to stop it (cordon, drain, delete…) |
| `s` | Save output to {LOG_DIR}/lobot-tui-*.log |
| `Ctrl-D` / `exit` | Exit exec shell (exec screen only) |

## Log Viewer (scroll behaviour)
| Key | Action |
|-----|--------|
| Scroll up | Pause live stream (new lines buffered, not displayed) |
| `l` | Resume stream — flush buffered lines and scroll to bottom |

## Storage Stewardship (`8`)
| Key | Action |
|-----|--------|
| `f` | Filter by username |
| `x` / `Delete` | Delete the PVC, its PV and Longhorn volume (press twice). Refused while the volume is attached |
| Click header | Sort by column |

## Announcement Editor
| Key | Action |
|-----|--------|
| `Escape` | Cancel without saving |

> Save & push is not yet enabled — edit `announcement.yaml` manually for now.

---

Press `G` to open the full documentation guide (`lobot-tui.md`).
"""


class HelpScreen(ModalScreen):
    """Displays key bindings reference."""

    BINDINGS = [
        Binding("escape", "close", "Close", priority=True),
        Binding("q", "close", "Close", priority=True),
        Binding("question_mark", "close", "Close", priority=True),
        Binding("G", "open_guide", "Full guide", priority=True),
    ]

    def compose(self) -> ComposeResult:
        with Vertical(id="help-dialog"):
            yield Label(
                "[bold cyan]LOBOT TUI — Help[/]  [dim][Esc/q/?] close[/]"
                "  [dim][[G][/] [@click='screen.open_guide'][link]full guide ↗[/link][/]",
                id="help-title",
                markup=True,
            )
            yield Markdown(HELP_TEXT)

    def action_close(self) -> None:
        self.app.pop_screen()

    def action_open_guide(self) -> None:
        self.app.pop_screen()
        self.app.push_screen(GuideScreen())
