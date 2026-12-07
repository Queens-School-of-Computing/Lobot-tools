"""The report (socdocs' Reports page), the mail (problems started / cleared) and Zabbix's JSON, from one run."""

from __future__ import annotations

import datetime as dt
import json
import os
from pathlib import Path

from . import config as C
from . import qsc_theme as T
from .checks import AREAS, SEV_ORDER, Result
from .state import Change, State

VERSION = "1.0"
SEV_COLOUR = {"crit": T.RED, "warn": "#9a6700", "note": T.MUTED}
SEV_WORD = {"crit": "critical", "warn": "warning", "note": "note"}
KIND_WORD = {"started": ("started", T.RED), "worse": ("worse", T.RED), "cleared": ("cleared", T.GREEN)}


def _local(iso: str | None, fmt: str = "%a %H:%M") -> str:
    if not iso:
        return "—"
    try:
        return dt.datetime.fromisoformat(iso).astimezone().strftime(fmt)
    except ValueError:
        return iso


def title() -> str:
    return f"{C.REPORT_NAME} GPU cluster status"


def subject(r: Result, st: State, daily: bool, now: dt.datetime) -> str:
    active = st.active()
    crit = sum(1 for o in active.values() if o["sev"] == "crit")
    n = len(active)
    when = now.astimezone().strftime("%a %d %b") if daily else now.astimezone().strftime("%a %d %b %H:%M")
    head = f"{C.REPORT_NAME} {'daily status' if daily else 'status'}, {when}"
    if not n:
        return f"{head}: all well"
    what = f"{n} problem{'s' if n != 1 else ''}" + (f", {crit} critical" if crit else "")
    return f"[ATTN] {head}: {what}"


def _tiles(r: Result, st: State) -> str:
    f = r.facts
    hub, gpus, lh = f.get("hub", {}), f.get("gpus", {}), f.get("longhorn", {})
    active = st.active()
    worst = min((SEV_ORDER[o["sev"]] for o in active.values()), default=None)
    return T.tiles([
        ("Problems", len(active), T.RED if worst == 0 else T.GOLD if worst == 1 else T.GREEN),
        ("Servers running", hub.get("users_active", "?"), T.BLUE),
        ("GPUs in use", f"{gpus.get('used', '?')} / {gpus.get('total', '?')}", T.SKY),
        ("Hub", "up" if hub.get("version") else "DOWN", T.GREEN if hub.get("version") else T.RED),
        ("Volumes healthy", f"{lh.get('healthy', '?')} / {lh.get('volumes', '?')}",
         T.RED if lh.get("faulted") else T.GOLD if lh.get("degraded") else T.GREEN),
        ("GPU nodes out", gpus.get("nodes_out", "?"), T.GOLD if gpus.get("nodes_out") else T.GREEN),
    ])


def _problems(r: Result, st: State) -> str:
    active = st.active()
    groups = []
    for area in AREAS:
        items = sorted((o for o in active.values() if o["area"] == area), key=lambda o: SEV_ORDER[o["sev"]])
        if items:
            groups.append((area, [f"{'!! ' if o['sev'] == 'crit' else ''}{o['text']}  (since {_local(o['first'])})"
                                  for o in items]))
    rows = T.worth_a_look(groups)
    waiting = [o for o in st.open.values() if not o["mailed"]]
    notes = [f for f in r.findings if f.sev == "note"]
    if waiting:
        rows += T.note("Seen, not yet past their grace (not mailed): " + "; ".join(o["text"] for o in waiting))
    if notes:
        rows += T.h2("Notes") + T.table(["Area", "Note"], [[n.area, n.text] for n in notes], widths=("120", ""))
    return rows


def _events(st: State, now: dt.datetime, hours: int) -> str:
    ev = st.since(now, hours)
    if not ev:
        return T.para(f"Nothing started or cleared in the last {hours} hours.")
    rows = [[_local(e["at"]), (KIND_WORD[e["kind"]][0], KIND_WORD[e["kind"]][1]), e["area"], e["text"]] for e in ev]
    return T.table(["When", "", "Area", "What"], rows, widths=("90", "70", "110", ""), nowrap_cols=(0, 1))


def _hub(r: Result) -> str:
    hub, users = r.facts.get("hub", {}), r.facts.get("users", [])
    fd = hub.get("proxy_fd")
    bits = [f"JupyterHub {hub['version']}" if hub.get("version") else "The hub didn't answer",
            f"hub pod {'ready' if hub.get('hub_ready') else 'NOT ready'}",
            f"proxy pod {'ready' if hub.get('proxy_ready') else 'NOT ready'}"]
    if fd is not None:
        bits.append(f"proxy: {fd} open files, {hub['proxy_rss_kb'] // 1024} MB (alert at {C.PROXY_FD}, "
                    f"{C.PROXY_RSS_KB // 1024} MB)")
    if hub.get("hub_fd") is not None:
        bits.append(f"hub: {hub['hub_fd']} open files of {hub['hub_nofile']} (alert at {C.HUB_FD})")
    out = T.h2("JupyterHub") + T.para(" · ".join(bits))
    if users:
        rows = [[u["user"], u["node"] or "(not placed)", u["gpus"] or "", _local(u["since"], "%a %d %b %H:%M"),
                 "running" if u["ready"] else ("starting", "#9a6700")] for u in users]
        out += T.table(["User", "Node", "GPUs", "Started", ""], rows, widths=("", "", "50", "130", "80"),
                       nowrap_cols=(3,))
    else:
        out += T.note("No one has a server running.")
    return out


def _gpus(r: Result) -> str:
    nodes = [n for n in r.facts.get("nodes", []) if n["gpu_node"]]
    if not nodes:
        return ""
    items = []
    for n in sorted(nodes, key=lambda n: (n["lab"], n["name"])):
        state = "Not Ready" if not n["ready"] else "cordoned" if n["cordoned"] else ""
        # the breakdown only when there's more than plain GPUs (MIG slices, time-sliced shares)
        detail = " · ".join(f"{k} {u}/{t}" for k, (u, t) in n["gpu"].items()) if set(n["gpu"]) - {"gpu"} else ""
        colour = T.RED if not n["ready"] else T.GREY if n["cordoned"] else T.SKY
        items.append((f"{n['name']}" + (f"  ({n['lab']})" if n["lab"] else ""), n["gpu_used"], n["gpu_total"],
                      colour, " · ".join(x for x in (state, detail) if x)))
    return T.h2("GPUs") + T.bar_rows(items) + _nvidia(r)


def _nvidia(r: Result) -> str:
    rows = r.facts.get("nvidia", [])
    if not rows:
        return ""
    out = []
    for x in rows:
        if x["state"] == "unknown":
            out.append([x["node"], "", "", "", "", ("couldn't check", "#9a6700")])
            continue
        held = ("not held: " + x["unheld"], "#9a6700") if x["unheld"] else ("held", T.GREEN) if x["installed"] else "—"
        gpus = f"{x['gpus_driver'] or '?'} / {x['gpus_pci'] or '?'}" + (f" / {x['expected']}" if x["expected"] else "")
        nxt = f"{x['next_kernel'] or '?'} → {x['next_module'] or 'NO MODULE'}" + (
            " (newest in /boot)" if x["next_source"] == "newest" else "")
        word = {"ok": ("OK", T.GREEN), "note": ("OK, note", T.GREEN), "warn": ("warning", "#9a6700"), "crit": ("CRITICAL", T.RED)}[x["state"]]
        out.append([x["node"], x["driver_pkgs"] or "—",
                    x["loaded"] if x["loaded"] == x["installed"] else f"{x['loaded'] or '—'} → {x['installed'] or '—'}",
                    held, gpus + f" · next boot: {nxt}" + (" · apt stuck" if x["stuck"] else ""), word])
    return (T.h2("NVIDIA drivers") + T.table(["Node", "Package", "Driver (loaded → installed)", "Hold",
                                               "GPUs (driver / PCI / expected)", ""], out, mono_cols=(1, 2),
                                              widths=("", "", "", "", "", "80"), nowrap_cols=(5,))
            + T.note("Checked on each node over ssh (nvidia-driver-probe.sh). Different drivers on different nodes are "
                     "expected; a loaded module older than the installed driver is not."))


def _longhorn(r: Result, now: dt.datetime) -> str:
    lh = r.facts.get("longhorn", {})
    b = lh.get("last_backup")
    bits = [f"{lh.get('volumes', 0)} volumes, {lh.get('attached', 0)} attached, {lh.get('healthy', 0)} healthy",
            f"newest backup {_local(b, '%a %d %b %H:%M')}" if b else "no backups recorded"]
    if lh.get("backup_target"):
        bits.append(f"backup target {lh['backup_target']}")
    out = T.h2("Longhorn") + T.para(" · ".join(bits))
    for what in ("faulted", "degraded"):
        if lh.get(what):
            out += T.para(f"{what.capitalize()}: " + ", ".join(lh[what]))
    disks = lh.get("disks", [])
    if disks:
        out += T.bar_rows([(f"{d['node']}", d["size_gb"] - d["free_gb"], d["size_gb"],
                            T.RED if d["used_pct"] >= C.DISK_CRIT_PCT else T.GOLD if d["used_pct"] >= C.DISK_WARN_PCT
                            else T.SKY, f"GB · {d['used_pct']}% full, {d['free_gb']} GB free") for d in disks[:12]])
        if len(disks) > 12:
            out += T.note(f"…and {len(disks) - 12} more disks, all fuller ones shown first.")
    return out


def _images_certs(r: Result) -> str:
    im, ce = r.facts.get("images", {}), r.facts.get("certs", {})
    out = T.h2("Images & certificates")
    rows = []
    for img in dict.fromkeys(im.get("offered", []) + list(im.get("auto_pull", {}))):
        on = im.get("on", {}).get(img, [])
        where = f"on {len(on)} of {im.get('nodes', 0)} nodes" + (f": {', '.join(on)}" if 0 < len(on) <= 6 else "")
        if img in im.get("missing", {}):
            auto = (f"auto-pull: MISSING on {', '.join(im['missing'][img])}", T.RED)
        elif img in im.get("auto_pull", {}):
            auto = ("auto-pull: all there", T.GREEN)
        else:
            auto = ("not auto-pulled", T.MUTED)
        rows.append([img.split("/")[-1] + ("" if img in im.get("offered", []) else "  (not on the spawn form)"),
                     where, auto])
    if rows:
        out += T.table(["Image", "Nodes that have it", ""], rows, mono_cols=(0,), widths=("", "", "200"))
    nightly = im.get("nightly", {})
    if nightly:
        nrows = []
        for img, n in nightly.items():
            state = ((f"behind on {', '.join(n['stale'])}", "#9a6700") if n["stale"]
                     else ("current everywhere", T.GREEN))
            nrows.append([img.split(":")[-1], _local(n["pushed"], "%a %d %b %H:%M"),
                          _local(n["pulled"], "%a %d %b %H:%M") if n["pulled"] else "—",
                          f"{n['current']} of {n['nodes']}", state])
        out += T.h2("Nightlies (auto-pull-images)") + T.table(
            ["Tag", "Pushed to DockerHub", "Last pulled", "Nodes", ""], nrows, mono_cols=(0,),
            widths=("", "120", "120", "60", "170"), nowrap_cols=(1, 2))
        out += T.note("An image a node doesn't have is pulled by the first server that needs it there (slower, but it "
                      "works). Only a node auto-pull-images.conf says should have it, without it, is a problem.")
    bits = []
    if ce.get("tls_days") is not None:
        bits.append(f"{C.PUBLIC_HOST}'s certificate: {ce['tls_days']:.0f} days left ({_local(ce['tls_end'], '%Y-%m-%d')})")
    if ce.get("kube_days") is not None:
        bits.append(f"Kubernetes certificates: the first runs out in {ce['kube_days']:.0f} days "
                    f"({ce['kube_first']}, {_local(ce['kube_end'], '%Y-%m-%d')})")
    else:
        bits.append("Kubernetes certificates: none readable here (lobot-status runs on the control plane)")
    return out + T.para(" · ".join(bits))


def report_html(r: Result, st: State, daily: bool, now: dt.datetime) -> str:
    rows = _tiles(r, st) + _problems(r, st)
    rows += T.h2("Last 24 hours" if daily else "Since this time yesterday") + _events(st, now, 24)
    rows += _hub(r) + _gpus(r) + _longhorn(r, now) + _images_certs(r)
    if r.facts.get("errors"):
        rows += T.h2("Couldn't check") + "".join(T.mono(e) for e in r.facts["errors"])
    sub = (f"{C.PUBLIC_HOST} · " + ("the day's report" if daily else "so far today") + " · "
           + now.astimezone().strftime("%A %d %B %Y, %H:%M"))
    n = len(st.active())
    att = f"{n} problem{'s' if n != 1 else ''} need{'s' if n == 1 else ''} a look" if n else ""
    return T.page(title(), sub, rows, [f"lobot-status {VERSION} on {C.SHORT} (Lobot-tools/lobot_status), every hour; "
                                       f"mails {', '.join(C.MAIL_TO)} when a problem starts or clears.",
                                       f"All reports: {C.REPORTS_URL}"], attention=att)


def mail(changes: list[Change], r: Result, st: State, now: dt.datetime) -> tuple[str, str, str]:
    """(subject, text, html) for the problems that started, got worse, or cleared this run."""
    new = [c for c in changes if c.kind in ("started", "worse")]
    gone = [c for c in changes if c.kind == "cleared"]
    if len(changes) == 1:
        c = changes[0]
        word = {"started": "PROBLEM" if c.sev == "crit" else "WARNING", "worse": "PROBLEM", "cleared": "RECOVERED"}[c.kind]
        subj = f"[{C.REPORT_NAME}] {word}: {c.text}"[:180]
    else:
        parts = [f"{len(new)} new problem{'s' if len(new) != 1 else ''}" if new else "",
                 f"{len(gone)} cleared" if gone else ""]
        subj = f"[{C.REPORT_NAME}] " + ", ".join(p for p in parts if p)
    text, rows = [], ""
    for label, cs in (("New", new), ("Cleared", gone)):
        if cs:
            text.append(f"{label}:")
            text += [f"  [{c.area}] {c.text}" + (f" (since {_local(c.first)})" if c.kind == "cleared" else "")
                     for c in cs]
            rows += T.h2(label) + T.table(["", "Area", "What"], [[
                (KIND_WORD[c.kind][0] if c.kind != "started" else SEV_WORD[c.sev],
                 KIND_WORD["cleared"][1] if c.kind == "cleared" else SEV_COLOUR[c.sev]),
                c.area, c.text + (f"  (since {_local(c.first)})" if c.kind == "cleared" else "")] for c in cs],
                widths=("80", "110", ""), nowrap_cols=(0,))
    still = [o for k, o in st.active().items() if k not in {c.key for c in new}]
    if still:
        text.append("Still open:")
        text += [f"  [{o['area']}] {o['text']} (since {_local(o['first'])})" for o in still]
        rows += T.h2("Still open") + T.table(["Area", "What"], [[o["area"], f"{o['text']}  (since {_local(o['first'])})"]
                                                               for o in still], widths=("110", ""))
    text.append(f"\nThe whole picture: {C.REPORTS_URL} ({C.REPORT_NAME})")
    rows += T.para(f'The whole picture, every hour: <a href="{T.e(C.REPORTS_URL)}">socdocs\' Reports page</a> '
                   f'({T.e(C.REPORT_NAME)}).', raw=True)
    bad = any(c.sev == "crit" for c in new)
    att = (f"{len(new)} new on {C.REPORT_NAME}" if new else f"All clear on {C.REPORT_NAME}" if not st.active() else "")
    html_out = T.page(title(), f"{C.PUBLIC_HOST} · {now.astimezone():%A %d %B %Y, %H:%M}", rows,
                      [f"lobot-status {VERSION} on {C.SHORT}: mailed when a problem starts or clears, not every hour."],
                      attention=att, attention_colour=T.RED if bad else T.GOLD if new else T.GREEN)
    return subj, "\n".join(text), html_out


def zabbix_json(r: Result, st: State, now: dt.datetime) -> dict:
    """What Zabbix's template "QSC Lobot status" (qsc-zabbix changes/020) reads: numbers, -1 when unknown."""
    f = r.facts
    hub, gpus, lh, ce = f.get("hub", {}), f.get("gpus", {}), f.get("longhorn", {}), f.get("certs", {})
    active = st.active()
    b = lh.get("last_backup")
    num = lambda v: -1 if v is None else v  # noqa: E731
    return {
        "meta": {"generated": int(now.timestamp()), "version": VERSION, "cluster": C.REPORT_NAME,
                 "errors": len(f.get("errors", [])), "error_detail": f.get("errors", [])},
        "problems": {"crit": sum(1 for o in active.values() if o["sev"] == "crit"),
                     "warn": sum(1 for o in active.values() if o["sev"] == "warn"),
                     "list": [f"[{o['sev']}] {o['area']}: {o['text']}" for o in
                              sorted(active.values(), key=lambda o: SEV_ORDER[o["sev"]])][:40]},
        "hub": {"up": 1 if hub.get("version") else 0, "hub_ready": int(bool(hub.get("hub_ready"))),
                "proxy_ready": int(bool(hub.get("proxy_ready"))), "proxy_fd": num(hub.get("proxy_fd")),
                "proxy_rss_mb": -1 if hub.get("proxy_rss_kb") is None else hub["proxy_rss_kb"] // 1024,
                "users_active": num(hub.get("users_active")),
                "users_stuck": sum(1 for k in active if k.startswith("spawn:"))},
        "gpus": {k: num(gpus.get(k)) for k in ("used", "total", "nodes", "nodes_out")},
        "longhorn": {"faulted": len(lh.get("faulted", [])), "degraded": len(lh.get("degraded", [])),
                     "disk_max_pct": max((d["used_pct"] for d in lh.get("disks", [])), default=-1),
                     "backup_age_h": -1 if not b else round((now - dt.datetime.fromisoformat(b)).total_seconds() / 3600, 1),
                     "target_ok": {"available": 1, "unavailable": 0}.get(lh.get("backup_target"), -1)},
        "images": {"missing": sum(1 for k in active if k.startswith("img:"))},
        "certs": {"tls_days": num(ce.get("tls_days")), "kube_days": num(ce.get("kube_days"))},
    }


def write_json(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=1))
    os.chmod(tmp, 0o644)      # the Zabbix agent (in its pod, through /hostfs/root) reads it
    os.replace(tmp, path)
