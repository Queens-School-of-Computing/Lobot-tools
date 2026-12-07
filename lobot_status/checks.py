"""The checks: what the cluster says, turned into findings (problems and notes) and the facts the report shows.

Severity: "crit" and "warn" are problems, mailed when they start (once past their grace) and when they clear;
"note" is shown in the report only. Zabbix already alerts on nodes Not Ready, node pressure and crash-looping pods
(template "Kubernetes nodes by HTTP"); they're here too so the report is the whole picture.
"""

from __future__ import annotations

import datetime as dt
import re
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field

from . import config as C
from .probe import Probe, ProbeError

AREAS = ("JupyterHub", "GPUs", "Longhorn", "Images & certs", "Cluster")
SEV_ORDER = {"crit": 0, "warn": 1, "note": 2}
WAITING_BAD = {"CrashLoopBackOff", "ImagePullBackOff", "ErrImagePull", "CreateContainerConfigError",
               "CreateContainerError", "InvalidImageName", "RunContainerError"}


@dataclass
class Finding:
    key: str            # stable across runs: how a problem is recognised as the same one
    area: str
    sev: str            # crit | warn | note
    text: str
    grace: int = 0      # minutes it must last before it's mailed


@dataclass
class Result:
    findings: list = field(default_factory=list)
    facts: dict = field(default_factory=dict)

    def add(self, key, area, sev, text, grace=0):
        self.findings.append(Finding(key, area, sev, text, grace))

    def couldnt(self, what: str, ex: Exception):
        self.facts.setdefault("errors", []).append(f"{what}: {ex}")
        self.add(f"check:{what}", "Cluster", "warn", f"Couldn't check {what}: {ex}", grace=60)


def ts(s: str | None) -> dt.datetime | None:
    if not s:
        return None
    try:
        return dt.datetime.fromisoformat(s.replace("Z", "+00:00"))
    except ValueError:
        return None


def ago(now: dt.datetime, then: dt.datetime | None) -> str:
    if not then:
        return "?"
    m = int((now - then).total_seconds() // 60)
    return f"{m} min" if m < 120 else f"{m // 60} h" if m < 2880 else f"{m // 1440} days"


def gpu_requests(pod: dict) -> dict[str, int]:
    out: dict[str, int] = {}
    for c in pod.get("spec", {}).get("containers", []):
        res = c.get("resources", {})
        for k, v in {**res.get("requests", {}), **res.get("limits", {})}.items():
            if k.startswith("nvidia.com/"):
                try:
                    out[k] = out.get(k, 0) + int(v)   # the limit if set (GPUs: request = limit), per container
                except ValueError:
                    pass
    return out


def _cond(obj: dict, kind: str) -> str | None:
    for c in obj.get("status", {}).get("conditions", []) or []:
        if c.get("type") == kind:
            return str(c.get("status"))
    return None


def _is_gpu_node(n: dict) -> bool:
    cap = n.get("status", {}).get("capacity", {})
    return any(v.isdigit() and int(v) for k, v in cap.items() if k.startswith("nvidia.com/")) \
        or (n["metadata"].get("labels") or {}).get("nvidia.com/gpu.present") == "true"


def _norm_image(name: str) -> str:
    for p in ("docker.io/library/", "docker.io/"):
        if name.startswith(p):
            return name[len(p):]
    return name


# ── the checks ──────────────────────────────────────────────────────────────────

def run(probe: Probe | None = None) -> Result:
    probe = probe or Probe()
    r = Result()
    now = probe.now()
    r.facts.update(generated=now.isoformat(timespec="seconds"), cluster=C.REPORT_NAME, host=C.PUBLIC_HOST)
    nodes = pods = None
    try:
        nodes = probe.kube("nodes")["items"]
    except ProbeError as ex:
        r.couldnt("nodes", ex)
    try:
        pods = probe.kube("pods", "--all-namespaces")["items"]
    except ProbeError as ex:
        r.couldnt("pods", ex)
    # Each group on its own: a surprise in what one reads (a field the cluster sends as null, say) shows in the
    # report as "couldn't check", and the rest still runs.
    groups = []
    if nodes is not None:
        groups.append(("nodes and GPUs", lambda: check_nodes(r, now, nodes, pods or [])))
    if pods is not None:
        groups += [("JupyterHub", lambda: check_hub(r, now, pods, probe)), ("pods", lambda: check_pods(r, now, pods))]
    groups.append(("Longhorn", lambda: check_longhorn(r, now, probe)))
    if nodes is not None:
        groups.append(("NVIDIA drivers", lambda: check_nvidia(r, now, nodes, pods or [], probe)))
        groups.append(("images", lambda: check_images(r, now, nodes, probe)))
    groups.append(("certificates", lambda: check_certs(r, now, probe)))
    groups.append(("lobot-collector", lambda: check_collector(r, now, probe)))
    groups.append(("lobot-metrics", lambda: check_metrics(r, now, probe)))
    for what, fn in groups:
        try:
            fn()
        except Exception as ex:  # noqa: BLE001
            r.couldnt(what, RuntimeError(f"lobot-status bug: {type(ex).__name__}: {ex}"))
    r.findings.sort(key=lambda f: (SEV_ORDER[f.sev], AREAS.index(f.area), f.key))
    return r


def check_nodes(r: Result, now, nodes: list, pods: list) -> None:
    used: dict[str, dict[str, int]] = {}
    holders: dict[str, list] = {}
    for p in pods:
        node = p.get("spec", {}).get("nodeName")
        if not node or p.get("status", {}).get("phase") not in ("Pending", "Running"):
            continue
        g = {k: v for k, v in gpu_requests(p).items() if v}   # "nvidia.com/gpu: 0" holds none
        if g:
            for k, v in g.items():
                used.setdefault(node, {})[k] = used.get(node, {}).get(k, 0) + v
            holders.setdefault(node, []).append(p)
    rows = []
    for n in nodes:
        name = n["metadata"]["name"]
        labels = n["metadata"].get("labels", {})
        st = n.get("status", {})
        alloc = {k: int(v) for k, v in st.get("allocatable", {}).items() if k.startswith("nvidia.com/") and v.isdigit()}
        cap = {k: int(v) for k, v in st.get("capacity", {}).items() if k.startswith("nvidia.com/") and v.isdigit()}
        is_gpu = any(cap.values()) or _is_gpu_node(n)
        ready = _cond(n, "Ready") == "True"
        cordoned = bool(n.get("spec", {}).get("unschedulable"))
        control = "node-role.kubernetes.io/control-plane" in labels
        lab = labels.get("lab", "")
        u = used.get(name, {})
        detail = {k.split("/", 1)[1]: [u.get(k, 0), alloc.get(k, 0)] for k in sorted(set(alloc) | set(u)) if alloc.get(k) or u.get(k)}
        rows.append({"name": name, "lab": C.LAB_NAMES.get(lab, lab), "ready": ready, "cordoned": cordoned,
                     "control_plane": control, "gpu_node": is_gpu, "gpu": detail,
                     "gpu_used": sum(u.values()), "gpu_total": sum(alloc.values()),
                     "images": len(st.get("images", []) or [])})
        if not ready:
            r.add(f"node:{name}:notready", "Cluster", "crit", f"Node {name} is Not Ready", grace=10)
        for cond in ("MemoryPressure", "DiskPressure", "PIDPressure"):
            if _cond(n, cond) == "True":
                r.add(f"node:{name}:{cond}", "Cluster", "warn", f"Node {name} has {cond}", grace=10)
        if cordoned:
            r.add(f"node:{name}:cordoned", "Cluster", "note", f"Node {name} is cordoned (no new servers)")
        if is_gpu and ready and not any(alloc.values()):
            r.add(f"gpu:{name}:none", "GPUs", "warn",
                  f"{name} has GPUs but offers none to pods (NVIDIA device plugin / GPU operator?)", grace=30)
        for p in holders.get(name, []):
            start = ts(p.get("status", {}).get("startTime"))
            if start and (now - start).days >= C.GPU_POD_LONG_DAYS:
                pn = p["metadata"]["name"]
                r.add(f"gpu:longpod:{p['metadata'].get('namespace')}/{pn}", "GPUs", "note",
                      f"{pn} on {name} has held {sum(gpu_requests(p).values())} GPU(s) for {ago(now, start)}")
    gpu_rows = [x for x in rows if x["gpu_node"]]
    r.facts["nodes"] = rows
    r.facts["gpus"] = {"used": sum(x["gpu_used"] for x in gpu_rows), "total": sum(x["gpu_total"] for x in gpu_rows),
                       "nodes": len(gpu_rows),
                       "nodes_out": sum(1 for x in gpu_rows if not x["ready"] or x["cordoned"])}


# ── NVIDIA drivers ──────────────────────────────────────────────────────────────
# On 2026-12-07 giza's servers wouldn't start ("nvml error: driver/library version mismatch"): unattended-upgrade had
# put a new driver on disk three days earlier, under the old loaded module, and the node kept taking pods. The
# package wasn't held. nvidia-driver-probe.sh reports the facts from each GPU node; nvidia_rules() judges them.
# Alert only: nothing here cordons, drains, reboots or touches apt.

NV_RUNTIME_RE = re.compile(r"nvidia-container-cli|nvml error|nvidia-container-runtime", re.I)
NV_FIELDS = ("loaded", "installed", "driver_pkgs", "unheld", "smi_rc", "smi_error", "gpus_driver", "gpus_pci",
             "running_kernel", "next_kernel", "next_source", "next_module", "newest_kernel", "newest_module", "stuck",
             "blacklist")


def parse_kv(text: str) -> dict[str, str]:
    """The probe's key=value lines, split on the first "=" (never eval'd)."""
    out = {}
    for line in text.splitlines():
        k, sep, v = line.partition("=")
        if sep and k.strip():
            out[k.strip()] = v.strip()
    return out


def _int(s) -> int | None:
    try:
        return int(s)
    except (TypeError, ValueError):
        return None


def nvidia_rules(f: dict, expected: int | None) -> list[tuple[str, str]]:
    """(severity, what) for every rule the probe's facts match, the mismatch first. Versions are compared only within
    a node: different drivers on different nodes are expected."""
    out = []
    loaded, installed = f.get("loaded", ""), f.get("installed", "")
    rc, gd, gp = _int(f.get("smi_rc")), _int(f.get("gpus_driver")), _int(f.get("gpus_pci"))
    nk, nm = f.get("next_kernel", ""), f.get("next_module", "")
    newest, newest_m = f.get("newest_kernel", ""), f.get("newest_module", "")
    which = (f"the newest kernel, {nk}," if f.get("next_source") == "newest"      # GRUB couldn't be read
             else f"GRUB will boot {nk}, which")
    if loaded and installed and loaded != installed:
        out.append(("crit", f"driver/library mismatch: {loaded} loaded, {installed} installed. "
                            f"New GPU containers will fail"))
    if rc != 0:
        why = "timed out" if rc in (124, 137) else f.get("smi_error") or f"exit {f.get('smi_rc') or '?'}"
        out.append(("crit", f"nvidia-smi failed ({why})"))
    if gp is not None and gd is not None and gd < gp:
        out.append(("crit", f"the driver sees {gd} of the {gp} GPUs on the PCI bus"))
    if f.get("unheld"):
        out.append(("warn", f"{f['unheld']} isn't held, so unattended-upgrades can replace it under the loaded module"))
    if not installed:
        out.append(("warn", "no nvidia-driver-* package is installed, so no hold can protect the driver"))
    if nk and (not nm or (installed and nm != installed)):
        out.append(("warn", f"don't reboot yet: {which} has "
                            + (f"NVIDIA module {nm}, not {installed}" if nm else "no NVIDIA module")))
    if expected is not None and gp is not None and gp < expected:
        out.append(("warn", f"{gp} GPUs on the PCI bus, {expected} expected: one has gone"))
    # A newer kernel GRUB doesn't boot (yet), with no NVIDIA module: usually its install stopped because the module
    # wouldn't build (bootstrap, 2026-12-07: 580.95.05 doesn't build against 6.8.0-151), which leaves it stuck below.
    no_mod = newest and newest != nk and not newest_m
    gap = (f"{newest} has no NVIDIA module: if {installed or 'the driver'} won't build for it, a newer driver "
           f"is needed before that kernel can boot") if no_mod else ""
    stuck = f.get("stuck", "").split()
    if stuck:
        names = ", ".join(stuck[:5]) + (f" and {len(stuck) - 5} more" if len(stuck) > 5 else "")
        out.append(("warn", f"apt is stuck: {names} half-installed, so unattended-upgrades can't finish here "
                            f"(sudo dpkg --audit)" + (f". {gap}" if gap else "")))
    elif gap:
        out.append(("note", gap))
    return out


def _nv_fix(name: str, f: dict, items: list) -> str:
    """What to do, for the mail."""
    loaded, installed, nk, nm = (f.get(k, "") for k in ("loaded", "installed", "next_kernel", "next_module"))
    if loaded and installed and loaded != installed:
        boot = ("the kernel GRUB boots has the matching module, so a reboot will fix it" if nk and nm == installed
                else "give the kernel GRUB boots a matching NVIDIA module first")
        return (f"kubectl cordon {name}; {boot}; warn its users (and anyone whose only Longhorn replica is there), "
                f"drain and reboot; check nvidia-smi and the hold; kubectl uncordon {name}")
    if items[0][0] == "warn" and f.get("unheld"):
        return f"on {name}: sudo apt-mark hold {f['unheld']}" + (" (no reboot needed)" if loaded == installed else "")
    return ""


def _nv_ask(probe: Probe, name: str) -> tuple[str | None, str | None]:
    try:
        return probe.nvidia_driver(name), None
    except ProbeError as ex:
        return None, str(ex)
    except Exception as ex:  # noqa: BLE001  (one node's surprise mustn't stop the others)
        return None, f"{type(ex).__name__}: {ex}"


def check_nvidia(r: Result, now, nodes: list, pods: list, probe: Probe) -> None:
    """The NVIDIA driver on every GPU node (nvidia-driver-probe.sh over ssh, in parallel), and pods that failed in
    the NVIDIA runtime. One problem per node, keyed nv:<node>:driver, as bad as its worst rule. A node that couldn't be
    checked is nv:<node>:unknown, never OK, and keeps that node's other problems open (state.py)."""
    rows: list = []
    r.facts["nvidia"] = rows
    if not C.NVIDIA:
        return
    names = {n["metadata"]["name"] for n in nodes}
    labelled = {n["metadata"]["name"] for n in nodes if _is_gpu_node(n)}
    targets = sorted(labelled | (set(C.GPU_COUNTS) & names))
    for name in sorted(set(C.GPU_COUNTS) - names):
        r.add(f"nv:{name}:gone", "GPUs", "warn",
              f"{name} has an expected GPU count (GPU_COUNTS) but isn't a node in the cluster any more. "
              f"If it's retired, take it out of GPU_COUNTS in /etc/lobot-status.conf")
    for name in sorted((set(C.GPU_COUNTS) & names) - labelled):
        r.add(f"nv:{name}:unlabelled", "GPUs", "warn",
              f"{name} should have {C.GPU_COUNTS[name]} GPUs but Kubernetes doesn't show it as a GPU node "
              f"(no nvidia.com/gpu.present label, no GPUs offered): NVIDIA GPU feature discovery / device plugin?",
              grace=30)

    runtime: dict[str, list] = {}       # node -> "ns/pod: message"; JupyterHub may delete these before we look
    for p in pods:
        st, md = p.get("status", {}), p["metadata"]
        for cs in (st.get("initContainerStatuses") or []) + (st.get("containerStatuses") or []):
            # Only a container failing now. lastState is kept until the container next ends, so a running one can
            # carry a failure from days ago (lobot-a16-1's longhorn-manager, 2026-12-07: once, at boot, before the
            # GPU operator had installed the runtime).
            state = cs.get("state") or {}
            if "running" in state or (state.get("terminated") or {}).get("reason") == "Completed":
                continue
            msgs = ((state.get("waiting") or {}).get("message"), (state.get("terminated") or {}).get("message"),
                    ((cs.get("lastState") or {}).get("terminated") or {}).get("message"))
            msg = next((m for m in msgs if m and NV_RUNTIME_RE.search(m)), None)
            if msg:
                runtime.setdefault(p.get("spec", {}).get("nodeName") or "?", []).append(
                    f"{md.get('namespace')}/{md['name']}: {msg.strip()[:200]}")
                break

    answers: dict = {}
    if targets:
        with ThreadPoolExecutor(max_workers=max(1, C.NVIDIA_PARALLEL)) as pool:
            answers = dict(zip(targets, pool.map(lambda n: _nv_ask(probe, n), targets)))

    no_blacklist, no_count = [], []
    for name in sorted(set(targets) | set(runtime)):
        expected = C.GPU_COUNTS.get(name)
        row = {"node": name, "expected": expected, "state": "ok", "error": "", **{k: "" for k in NV_FIELDS}}
        rows.append(row)
        items: list = []
        f: dict = {}
        if name in answers:
            text, err = answers[name]
            f = parse_kv(text or "")
            if err is None and f.get("probe_complete") != "1":
                err = f"its answer was cut short ({len(f)} of {len(NV_FIELDS) + 2} lines)"
            if err:
                row.update(state="unknown", error=err)
                r.add(f"nv:{name}:unknown", "GPUs", "warn", f"Couldn't check the NVIDIA driver on {name}: {err[:200]}",
                      grace=60)
            else:
                row.update({k: f.get(k, "") for k in NV_FIELDS})
                items = nvidia_rules(f, expected)
                if f.get("blacklist") == "0":
                    no_blacklist.append(name)
                if expected is None:
                    no_count.append(name)
        items += [("crit", f"a pod failed in the NVIDIA runtime ({m})") for m in runtime.get(name, [])]
        if not items:
            continue
        items.sort(key=lambda i: SEV_ORDER[i[0]])           # stable: the mismatch stays the headline
        sev = items[0][0]
        row["state"] = sev if row["state"] == "ok" else row["state"]
        row["problems"] = [t for _, t in items]
        text = f"{name}: NVIDIA {items[0][1]}"
        if len(items) > 1:
            text += ". Also: " + "; ".join(t for _, t in items[1:])
        fix = _nv_fix(name, f, items)
        r.add(f"nv:{name}:driver", "GPUs", sev, text + (f". Fix: {fix}" if fix else ""))
    if no_blacklist:
        r.add("nv:blacklist", "GPUs", "note", "No unattended-upgrades Package-Blacklist for NVIDIA on "
              + ", ".join(no_blacklist) + " (the hold is what protects them)")
    if no_count:
        r.add("nv:nocount", "GPUs", "note", "No expected GPU count for " + ", ".join(no_count)
              + ": add it to GPU_COUNTS in /etc/lobot-status.conf to notice a GPU going missing")


def _waiting(p: dict) -> str:
    for cs in (p.get("status", {}).get("initContainerStatuses") or []) + (p.get("status", {}).get("containerStatuses") or []):
        w = (cs.get("state") or {}).get("waiting") or {}
        if w.get("reason"):
            return w["reason"] + (f": {w['message']}" if w.get("message") else "")
    return ""


def _pending_reason(p: dict) -> str:
    for c in p.get("status", {}).get("conditions", []) or []:
        if c.get("type") == "PodScheduled" and c.get("status") == "False":
            return (c.get("reason") or "Unschedulable") + (f": {c['message']}" if c.get("message") else "")
    return _waiting(p) or "Pending"


def check_hub(r: Result, now, pods: list, probe: Probe) -> None:
    jh = [p for p in pods if p["metadata"].get("namespace") == C.JHUB_NS]
    comp = lambda p: p["metadata"].get("labels", {}).get("component", "")  # noqa: E731
    hub = {"hub_ready": False, "proxy_ready": False, "proxy_fd": None, "proxy_rss_kb": None, "version": None,
           "hub_fd": None, "hub_nofile": None}
    for role in ("hub", "proxy"):
        ps = [p for p in jh if comp(p) == role and p.get("status", {}).get("phase") != "Succeeded"]
        ok = any(_cond(p, "Ready") == "True" for p in ps)
        hub[f"{role}_ready"] = ok
        if not ok:
            why = (_waiting(ps[0]) or ps[0].get("status", {}).get("phase", "?")) if ps else "no pod"
            r.add(f"hub:{role}:down", "JupyterHub", "crit", f"The {role} pod isn't ready ({why})", grace=10)
        for p in ps:
            for cs in p.get("status", {}).get("containerStatuses") or []:
                end = ts(((cs.get("lastState") or {}).get("terminated") or {}).get("finishedAt"))
                if end and (now - end).total_seconds() < 86400:
                    hub[f"{role}_restarted"] = end.isoformat(timespec="minutes")
                    extra = " (its open-file limit patch is gone: see PROXY-FD-WATCHDOG)" if role == "hub" else ""
                    r.add(f"hub:{role}:restarted", "JupyterHub", "warn",
                          f"The {role} pod restarted {ago(now, end)} ago{extra}")
            if role == "proxy" and _cond(p, "Ready") == "True":
                try:
                    fd, rss = probe.proxy_usage(p["metadata"]["name"])
                    hub["proxy_fd"], hub["proxy_rss_kb"] = fd, rss
                    if fd >= C.PROXY_FD or rss >= C.PROXY_RSS_KB:
                        r.add("hub:proxy:leak", "JupyterHub", "warn",
                              f"The proxy is leaking: {fd} open files, {rss // 1024} MB (restart the proxy pod: "
                              f"kubectl -n {C.JHUB_NS} delete pod {p['metadata']['name']})")
                except ProbeError as ex:
                    r.couldnt("the proxy's open files", ex)
            if role == "hub" and _cond(p, "Ready") == "True":
                try:
                    _, fd, soft = probe.hub_usage(p["metadata"]["name"])
                    hub["hub_fd"], hub["hub_nofile"] = fd, soft
                    if fd >= C.HUB_FD:
                        r.add("hub:hub:files", "JupyterHub", "warn",
                              f"The hub holds {fd} open files (limit {soft}): near \"Too many open files\", which breaks "
                              f"spawns. Raise the limit (PROXY-FD-WATCHDOG, Hub FD check) or restart the hub")
                except ProbeError as ex:
                    r.couldnt("the hub's open files", ex)
    try:
        hub["version"] = probe.hub_api()
    except ProbeError as ex:
        r.add("hub:api", "JupyterHub", "crit", f"The hub doesn't answer: {ex}", grace=10)

    users, starting = [], 0
    for p in jh:
        if comp(p) != "singleuser-server":
            continue
        md, st = p["metadata"], p.get("status", {})
        user = md.get("annotations", {}).get("hub.jupyter.org/username") or md["name"].removeprefix("jupyter-")
        start = ts(md.get("creationTimestamp"))
        ready = _cond(p, "Ready") == "True"
        users.append({"user": user, "node": p.get("spec", {}).get("nodeName") or "", "ready": ready,
                      "gpus": sum(gpu_requests(p).values()), "since": md.get("creationTimestamp")})
        if ready:
            continue
        starting += 1
        mins = (now - start).total_seconds() / 60 if start else 0
        why = _pending_reason(p) if st.get("phase") == "Pending" else _waiting(p) or st.get("phase", "?")
        bad = any(b in why for b in WAITING_BAD)
        if bad or mins >= C.SPAWN_STUCK_MIN:
            r.add(f"spawn:{md['name']}", "JupyterHub", "warn",
                  f"{user}'s server hasn't started after {ago(now, start)}: {why[:240]}")
    hub["users_active"] = sum(1 for u in users if u["ready"])
    hub["users_starting"] = starting
    r.facts["hub"] = hub
    r.facts["users"] = sorted(users, key=lambda u: u["user"])


LEFTOVER_PREFIXES = ("image-cleanup-", "image-pull-")
LEFTOVER_AFTER_H = 2


def check_pods(r: Result, now, pods: list) -> None:
    """Pods other than users' servers that are stuck: crash-looping, can't pull, Pending or not ready too long.
    And image-cleanup.sh / image-pull.sh pods still going hours later: a DaemonSet left behind by image-cleanup
    repeats its old cleanup every time its pod restarts (one did, hourly, for 180 days on kickstart)."""
    for p in pods:
        md, st = p["metadata"], p.get("status", {})
        if md.get("namespace") == "kube-system" and md["name"].startswith(LEFTOVER_PREFIXES) \
                and st.get("phase") in ("Running", "Pending"):
            start = ts(md.get("creationTimestamp"))
            if start and (now - start).total_seconds() > LEFTOVER_AFTER_H * 3600:
                restarts = sum(cs.get("restartCount", 0) for cs in st.get("containerStatuses") or [])
                tool = "image-cleanup" if md["name"].startswith("image-cleanup-") else "image-pull"
                fix = ("kubectl delete ds image-cleanup -n kube-system; kubectl delete cm image-cleanup-inuse -n kube-system"
                       if tool == "image-cleanup" else f"kubectl delete pod {md['name']} -n kube-system")
                r.add(f"leftover:{md['name']}", "Images & certs", "warn",
                      f"Leftover {tool} pod {md['name']} on {p.get('spec', {}).get('nodeName') or '?'}, "
                      f"{ago(now, start)} old" + (f", restarted {restarts} times" if restarts else "")
                      + f" (it can repeat an old run). Remove it: {fix}")
            continue
        if md.get("labels", {}).get("component") == "singleuser-server" or st.get("phase") in ("Succeeded", "Failed"):
            continue
        name = f"{md.get('namespace')}/{md['name']}"
        start = ts(md.get("creationTimestamp"))
        old = start and (now - start).total_seconds() / 60 >= C.POD_STUCK_MIN
        w = _waiting(p)
        if any(b in w for b in WAITING_BAD):
            r.add(f"pod:{name}", "Cluster", "warn", f"Pod {name}: {w[:240]}", grace=10)
        elif st.get("phase") == "Pending" and old:
            r.add(f"pod:{name}", "Cluster", "warn", f"Pod {name} Pending for {ago(now, start)}: {_pending_reason(p)[:200]}")
        elif st.get("phase") == "Running" and old and _cond(p, "Ready") == "False":
            r.add(f"pod:{name}", "Cluster", "warn", f"Pod {name} running but not ready", grace=C.POD_STUCK_MIN)


def _gb(x) -> float:
    try:
        return int(x) / 1e9
    except (TypeError, ValueError):
        return 0.0


def check_longhorn(r: Result, now, probe: Probe) -> None:
    lh = {"volumes": 0, "attached": 0, "healthy": 0, "degraded": [], "faulted": [], "disks": [],
          "last_backup": None, "backup_target": None}
    r.facts["longhorn"] = lh
    try:
        vols = probe.kube("volumes.longhorn.io", "-n", C.LONGHORN_NS)["items"]
    except ProbeError as ex:
        r.couldnt("Longhorn volumes", ex)
        vols = []
    newest = None
    for v in vols:
        name, st = v["metadata"]["name"], v.get("status", {})
        ks = st.get("kubernetesStatus") or {}
        label = f"{ks.get('namespace')}/{ks.get('pvcName')}" if ks.get("pvcName") else name
        lh["volumes"] += 1
        state, rob = st.get("state", ""), st.get("robustness", "")
        lh["attached"] += state == "attached"
        lh["healthy"] += rob == "healthy"
        if rob == "faulted":
            lh["faulted"].append(label)
            r.add(f"lh:vol:{name}:faulted", "Longhorn", "crit", f"Volume {label} is faulted (no healthy replica)")
        elif rob == "degraded":
            lh["degraded"].append(label)
            r.add(f"lh:vol:{name}:degraded", "Longhorn", "warn",
                  f"Volume {label} is degraded ({v.get('spec', {}).get('numberOfReplicas', '?')} replicas wanted)",
                  grace=C.DEGRADED_GRACE_MIN)
        elif state == "attached" and rob not in ("healthy", ""):
            r.add(f"lh:vol:{name}:{rob}", "Longhorn", "warn", f"Volume {label} is attached but {rob}", grace=30)
        b = ts(st.get("lastBackupAt"))
        if b and (newest is None or b > newest):
            newest = b
    if newest:
        lh["last_backup"] = newest.isoformat(timespec="minutes")
        if (now - newest).total_seconds() / 3600 > C.BACKUP_MAX_AGE_H:
            r.add("lh:backup:old", "Longhorn", "warn", f"No Longhorn backup for {ago(now, newest)} "
                  f"(newest {newest:%Y-%m-%d %H:%M} UTC; expected within {C.BACKUP_MAX_AGE_H} h)")
    elif vols:
        r.add("lh:backup:none", "Longhorn", "note", "No volume has a Longhorn backup recorded")

    try:
        lnodes = probe.kube("nodes.longhorn.io", "-n", C.LONGHORN_NS)["items"]
    except ProbeError as ex:
        r.couldnt("Longhorn nodes", ex)
        lnodes = []
    for n in lnodes:
        node = n["metadata"]["name"]
        for cond in ("Ready", "Schedulable"):
            if _cond(n, cond) == "False" and n.get("spec", {}).get("allowScheduling", True):
                r.add(f"lh:node:{node}:{cond}", "Longhorn", "warn", f"Longhorn node {node} isn't {cond}", grace=10)
        for disk, ds in (n.get("status", {}).get("diskStatus") or {}).items():
            mx, av = _gb(ds.get("storageMaximum")), _gb(ds.get("storageAvailable"))
            if not mx:
                continue
            pct = round(100 * (1 - av / mx))
            lh["disks"].append({"node": node, "disk": disk, "used_pct": pct, "free_gb": round(av), "size_gb": round(mx)})
            warn = C.DISK_LIMITS.get(f"{node}:{disk}", C.DISK_LIMITS.get(node))
            crit = (warn + (100 - warn) // 2) if warn is not None else C.DISK_CRIT_PCT
            warn = warn if warn is not None else C.DISK_WARN_PCT
            sev = "crit" if pct >= crit else "warn" if pct >= warn else ""
            if sev:
                r.add(f"lh:disk:{node}:{disk}", "Longhorn", sev,
                      f"Longhorn disk on {node} is {pct}% full ({round(av)} GB free of {round(mx)})", grace=30)
    lh["disks"].sort(key=lambda d: -d["used_pct"])

    if probe.has_kind("backuptargets.longhorn.io"):
        try:
            for t in probe.kube("backuptargets.longhorn.io", "-n", C.LONGHORN_NS)["items"]:
                if not t.get("spec", {}).get("backupTargetURL"):
                    continue
                ok = bool(t.get("status", {}).get("available"))
                lh["backup_target"] = "available" if ok else "unavailable"
                if not ok:
                    r.add(f"lh:target:{t['metadata']['name']}", "Longhorn", "warn",
                          f"Longhorn's backup target {t['spec']['backupTargetURL']} is unavailable", grace=60)
        except ProbeError as ex:
            r.couldnt("Longhorn's backup target", ex)


IMAGE_RE = re.compile(r'<option value="([a-z0-9][a-z0-9._/-]*/[a-z0-9._-]+:[A-Za-z0-9._-]+)"')
KUBELET_IMAGE_CAP = 50   # kubelet lists at most this many images per node (nodeStatusMaxImages)


def parse_auto_pull(text: str) -> dict[str, set]:
    """auto-pull-images.conf -> {image: nodes excluded}. It pulls each onto every worker node but those."""
    out = {}
    for line in text.splitlines():
        if line.strip().startswith("#"):
            continue
        tok = dict(t.split("=", 1) for t in line.split() if "=" in t)
        if tok.get("tag"):
            out[tok["tag"]] = {x for x in tok.get("exclude", "").split(",") if x}
    return out


def check_images(r: Result, now, nodes: list, probe: Probe) -> None:
    """Which node has which image. Images aren't meant to be everywhere: auto-pull-images keeps each nightly on the
    nodes its config names, and anything else is pulled by the first server that needs it (slower, but it works).
    So the problem is only a node auto-pull-images should have kept it on, without it: its pull failed."""
    info = {"offered": [], "auto_pull": {}, "nodes": 0, "on": {}, "missing": {}, "nightly": {}}
    r.facts["images"] = info
    try:
        info["offered"] = list(dict.fromkeys(IMAGE_RE.findall(probe.runtime_setting())))
    except ProbeError as ex:
        r.couldnt("the spawn form's images", ex)
    auto = parse_auto_pull(probe.auto_pull_conf())
    info["auto_pull"] = {img: sorted(ex) for img, ex in auto.items()}
    images = list(dict.fromkeys(info["offered"] + list(auto)))
    workers = []
    for n in nodes:
        labels, st = n["metadata"].get("labels") or {}, n.get("status", {})
        if n.get("spec", {}).get("unschedulable") or _cond(n, "Ready") != "True" \
                or "node-role.kubernetes.io/control-plane" in labels:
            continue          # Not Ready / cordoned are reported as such; the control plane runs no servers
        imgs = st.get("images") or []
        have = {_norm_image(x) for i in imgs for x in (i.get("names") or [])}   # untagged images: names is null
        workers.append((n["metadata"]["name"], have, len(imgs) >= KUBELET_IMAGE_CAP))
    info["nodes"] = len(workers)
    for img in images:
        info["on"][img] = sorted(name for name, have, _ in workers if img in have)
        if img in auto:
            gone = sorted(name for name, have, full in workers
                          if name not in auto[img] and img not in have and not full)
            if gone:
                info["missing"][img] = gone
    check_nightlies(r, now, auto, [w[0] for w in workers], probe)
    for img, where in info["missing"].items():
        r.add(f"img:{img}", "Images & certs", "warn",
              f"{img.split('/')[-1]} isn't on {', '.join(where)}, though auto-pull-images keeps it there "
              f"(its pull failed? see {C.CLUSTER_DIR}/logs/auto-pull-*.log)", grace=C.IMAGE_GRACE_H * 60)


def check_nightlies(r: Result, now, auto: dict, workers: list, probe: Probe) -> None:
    """Is each auto-pulled nightly the one DockerHub has now, on every node auto-pull-images keeps it on? Its cache
    holds the DockerHub digest it pulled per node, so this compares exactly. And has the build pushed lately?
    It skips nights with no changes (and mails saying so), so one quiet night is only a note; two are a warning."""
    cache = probe.pull_cache()
    for img, excluded in auto.items():
        try:
            hub = probe.dockerhub_tag(img)
        except ProbeError as ex:
            r.couldnt(f"DockerHub for {img.split(':')[-1]}", ex)
            continue
        slug = img.replace("/", "_").replace(":", "_").replace(" ", "_")
        expected = [n for n in workers if n not in excluded]
        have = {n: cache.get(f"{slug}___{n}") for n in expected}
        current = [n for n, c in have.items() if c and c[0] == hub["digest"]]
        stale = sorted(n for n in expected if n not in current)
        pulled_at = max((have[n][1] for n in current), default=None)
        pushed = hub["last_updated"]
        age_h = (now - pushed).total_seconds() / 3600
        short = img.split(":")[-1]
        r.facts["images"]["nightly"][img] = {
            "pushed": pushed.isoformat(timespec="minutes"), "nodes": len(expected), "current": len(current),
            "stale": stale,
            "pulled": dt.datetime.fromtimestamp(pulled_at, dt.timezone.utc).isoformat(timespec="minutes")
            if pulled_at else None}
        if stale and age_h > C.NIGHTLY_PULL_GRACE_H:
            r.add(f"nightly:{img}:notpulled", "Images & certs", "warn",
                  f"{short}, pushed {ago(now, pushed)} ago, isn't pulled yet on {', '.join(stale)} "
                  f"(auto-pull-images runs hourly at :45; see {C.CLUSTER_DIR}/logs/auto-pull-*.log)")
        if age_h > C.NIGHTLY_WARN_H:
            r.add(f"nightly:{img}:quiet", "Images & certs", "warn",
                  f"No new {short} on DockerHub for {ago(now, pushed)}: the nightly build hasn't pushed for two nights. "
                  f"Is it running? (Its own mail says \"no changes\" on a quiet night)")
        elif age_h > C.NIGHTLY_NOTE_H:
            r.add(f"nightly:{img}:quiet", "Images & certs", "note",
                  f"No new {short} on DockerHub for {ago(now, pushed)} (the build skips nights with no changes)")


def _local_ts(s: str | None) -> dt.datetime | None:
    """lobot-collector's times: local, without a zone."""
    if not s:
        return None
    try:
        d = dt.datetime.fromisoformat(s)
    except ValueError:
        return None
    return d.astimezone(dt.timezone.utc) if d.tzinfo is None else d


def check_collector(r: Result, now, probe: Probe) -> None:
    """lobot-collector polls kubectl every 5 s for /hub/status, lobot-tui and lobot-metrics. It mails when it starts
    and stops, but not when it's up and its data is stale (kubectl failing: it keeps writing the last good data, with a
    fresh time), nor when it's down without a stop (a crash before it can mail): those are here."""
    stale = C.COLLECTOR_STALE_MIN * 60
    try:
        st = probe.collector_state()
    except ProbeError as ex:
        r.add("collector:down", "Cluster", "warn", f"lobot-collector isn't answering ({ex}): /hub/status, lobot-tui "
              f"and lobot-metrics get no new data. systemctl status lobot-collector", grace=10)
        return
    for what, key, err in (("pods", "last_pods_update", "pods_error"), ("nodes", "last_nodes_update", "nodes_error")):
        last = _local_ts(st.get(key))
        if last is None or (now - last).total_seconds() > stale:
            why = st.get(err) or "no error given"
            r.add(f"collector:{what}", "Cluster", "warn",
                  f"lobot-collector hasn't got {what} from kubectl for {ago(now, last) if last else 'ever'}: "
                  f"{str(why)[:200]} (/hub/status shows old data)", grace=5)
    r.facts["collector_last"] = st.get("last_pods_update")
    written = probe.collector_file()
    if written and (now - written).total_seconds() > stale:
        r.add("collector:file", "Cluster", "warn",
              f"lobot-collector hasn't written {C.COLLECTOR_FILE} for {ago(now, written)}, though it's answering "
              f"(/hub/status shows old data)", grace=5)


def check_metrics(r: Result, now, probe: Probe) -> None:
    """lobot-metrics (usage and billing) snapshots every 15 minutes. If it stops (its daemon, or lobot-collector it
    reads from), sessions go unrecorded and the month's bill comes up short, silently."""
    try:
        last = probe.metrics_latest()
    except ProbeError as ex:
        r.couldnt("lobot-metrics", ex)
        return
    r.facts["metrics_last"] = last.isoformat(timespec="minutes") if last else None
    if last and (now - last).total_seconds() / 60 > C.METRICS_STALE_MIN:
        r.add("metrics:stale", "Cluster", "warn",
              f"lobot-metrics hasn't recorded for {ago(now, last)}: usage isn't being counted for billing. "
              f"Check lobot-metrics.service and lobot-collector.service (systemctl status)")


def check_certs(r: Result, now, probe: Probe) -> None:
    certs = {"tls_end": None, "tls_days": None, "kube_first": None, "kube_end": None, "kube_days": None}
    r.facts["certs"] = certs
    try:
        end = probe.tls_end()
        days = (end - now).total_seconds() / 86400
        certs.update(tls_end=end.isoformat(timespec="minutes"), tls_days=round(days, 1))
        sev = "crit" if days < C.TLS_CRIT_DAYS else "warn" if days < C.TLS_WARN_DAYS else ""
        if sev:
            r.add("cert:tls", "Images & certs", sev, f"{C.PUBLIC_HOST}'s certificate runs out in {days:.0f} days "
                  f"({end:%Y-%m-%d}): Certbot renewal isn't working")
    except ProbeError as ex:
        r.add("cert:tls", "Images & certs", "crit", f"{C.PUBLIC_HOST}'s certificate isn't valid: {ex}")
    kc = probe.kube_certs()
    if kc:
        name, end = min(kc.items(), key=lambda x: x[1])
        days = (end - now).total_seconds() / 86400
        certs.update(kube_first=name, kube_end=end.isoformat(timespec="minutes"), kube_days=round(days, 1))
        sev = "crit" if days < C.KUBE_CERT_CRIT_DAYS else "warn" if days < C.KUBE_CERT_WARN_DAYS else ""
        if sev:
            r.add("cert:kube", "Images & certs", sev, f"Kubernetes certificate {name} runs out in {days:.0f} days "
                  f"({end:%Y-%m-%d}): kubeadm certs renew all, then restart the control-plane pods")
