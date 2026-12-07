"""What lobot-status remembers between runs (STATE_DIR/state.json): the open problems, and what started and cleared
(the daily report's "last 24 hours").

A problem is mailed once it has lasted its grace ("started"), and again when it's gone ("cleared"). One that goes
away within its grace was never mailed and is forgotten quietly. When a check couldn't run, nothing is cleared that
run: its problems would only seem to have gone. When one node couldn't be checked (a key ending ":unknown"), only
the problems that share its prefix stay open.
"""

from __future__ import annotations

import datetime as dt
import json
import os
from dataclasses import dataclass, field
from pathlib import Path

from . import config as C
from .checks import Finding


@dataclass
class Change:
    kind: str           # started | worse | cleared
    key: str
    area: str
    sev: str
    text: str
    first: str          # when it was first seen


@dataclass
class State:
    open: dict = field(default_factory=dict)      # key -> {area, sev, text, first, mailed}
    events: list = field(default_factory=list)    # {at, kind, key, area, sev, text}
    path: Path | None = None

    @classmethod
    def load(cls, path: Path | None = None) -> "State":
        path = path or C.STATE_DIR / "state.json"
        try:
            d = json.loads(path.read_text())
            return cls(open=d.get("open", {}), events=d.get("events", []), path=path)
        except (OSError, ValueError):
            return cls(path=path)

    def save(self) -> None:
        assert self.path
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps({"open": self.open, "events": self.events}, indent=1, sort_keys=True))
        os.replace(tmp, self.path)

    def update(self, findings: list[Finding], now: dt.datetime) -> list[Change]:
        """Bring the open problems up to date with this run's findings; returns what should be mailed."""
        iso = now.isoformat(timespec="seconds")
        problems = {f.key: f for f in findings if f.sev in ("crit", "warn")}
        hold = any(k.startswith("check:") for k in problems)
        # One thing that couldn't be checked (a node ssh can't reach: "nv:giza:unknown") keeps only its own problems
        # ("nv:giza:…") open, not every problem: a node down for days mustn't stop the rest of the cluster clearing.
        held = tuple(k[: -len("unknown")] for k in problems if k.endswith(":unknown"))
        changes: list[Change] = []
        for key, f in problems.items():
            o = self.open.get(key)
            if o is None:
                self.open[key] = o = {"area": f.area, "sev": f.sev, "text": f.text, "first": iso, "mailed": False}
            else:
                worse = o["mailed"] and o["sev"] == "warn" and f.sev == "crit"
                o.update(area=f.area, sev=f.sev, text=f.text)
                if worse:
                    changes.append(Change("worse", key, f.area, f.sev, f.text, o["first"]))
            first = dt.datetime.fromisoformat(o["first"])
            if not o["mailed"] and (now - first).total_seconds() >= f.grace * 60:
                o["mailed"] = True
                changes.append(Change("started", key, f.area, f.sev, f.text, o["first"]))
        if not hold:
            for key in [k for k in self.open if k not in problems and not (held and k.startswith(held))]:
                o = self.open.pop(key)
                if o["mailed"]:
                    changes.append(Change("cleared", key, o["area"], o["sev"], o["text"], o["first"]))
        for c in changes:
            self.events.append({"at": iso, "kind": c.kind, "key": c.key, "area": c.area, "sev": c.sev,
                                "text": c.text, "first": c.first})
        cutoff = (now - dt.timedelta(days=C.EVENT_KEEP_DAYS)).isoformat(timespec="seconds")
        self.events = [e for e in self.events if e["at"] >= cutoff]
        return changes

    def active(self) -> dict:
        """The open problems that are past their grace (mailed): what Zabbix and the subject count."""
        return {k: o for k, o in self.open.items() if o["mailed"]}

    def since(self, now: dt.datetime, hours: int = 24) -> list[dict]:
        cutoff = (now - dt.timedelta(hours=hours)).isoformat(timespec="seconds")
        return [e for e in self.events if e["at"] >= cutoff]
