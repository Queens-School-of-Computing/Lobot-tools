"""Settings for lobot-status. Each can be set in /etc/lobot-status.conf (KEY=value lines) or the environment
(LOBOT_STATUS_<KEY>, which wins); the defaults suit lobot as it is."""

import os
import shlex
import socket
from pathlib import Path

CONF_FILE = Path(os.environ.get("LOBOT_STATUS_CONF", "/etc/lobot-status.conf"))


def _conf() -> dict:
    out = {}
    try:
        for line in CONF_FILE.read_text().splitlines():
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, v = line.split("=", 1)
                out[k.strip()] = " ".join(shlex.split(v)) if v.strip() else ""
    except OSError:
        pass
    return out


_FILE = _conf()


def setting(key: str, default):
    raw = os.environ.get(f"LOBOT_STATUS_{key}", _FILE.get(key))
    if raw is None:
        return default
    if isinstance(default, bool):
        return raw.strip().lower() in ("1", "true", "yes", "on")
    if isinstance(default, int):
        try:
            return int(raw)
        except ValueError:
            return default
    return raw


SHORT = socket.gethostname().split(".")[0]

# ── which cluster ──────────────────────────────────────────────────────────────
# The report's name on socdocs (report-put NAME; the key there decides it, this is only for the subject and title)
REPORT_NAME = setting("REPORT_NAME", SHORT)                     # lobot
PUBLIC_HOST = setting("PUBLIC_HOST", f"{SHORT}.cs.queensu.ca")  # where the hub and its certificate are
CLUSTER_DIR = Path(os.environ.get("LOBOT_CLUSTER_DIR", "/opt/Lobot"))
JHUB_NS = setting("JHUB_NAMESPACE", "jhub")
LONGHORN_NS = setting("LONGHORN_NAMESPACE", "longhorn-system")
KUBECTL = setting("KUBECTL", "kubectl")
KUBE_PKI = Path(setting("KUBE_PKI", "/etc/kubernetes/pki"))
KUBE_CONFS = Path(setting("KUBE_CONFS", "/etc/kubernetes"))     # admin.conf etc. carry certificates too
AUTO_PULL_CONF = Path(setting("AUTO_PULL_CONF", "/opt/Lobot/tools/auto-pull-images.conf"))  # which node keeps which image
COLLECTOR_URL = setting("COLLECTOR_URL", "http://127.0.0.1:9095/api/state")   # lobot-collector
COLLECTOR_FILE = Path(setting("COLLECTOR_FILE", str(CLUSTER_DIR / "resource_collector_data" / "current.json")))
METRICS_DB = Path(setting("METRICS_DB", str(CLUSTER_DIR / "metrics_data" / "lobot_metrics.db")))  # lobot-metrics
AUTO_PULL_CACHE = Path(setting("AUTO_PULL_CACHE", "/opt/Lobot/tools/pull-digests"))  # what it pulled where (digests)
RUNTIME_URL = setting("RUNTIME_URL",
                      "https://raw.githubusercontent.com/Queens-School-of-Computing/Lobot/main/runtime_setting.yaml")

# ── where things go ────────────────────────────────────────────────────────────
STATE_DIR = Path(setting("STATE_DIR", "/var/lib/lobot-status"))
PUBLISH = setting("PUBLISH", "reports@newsocdocs.cs.queensu.ca")    # "none": don't
PUBLISH_KEY = setting("PUBLISH_KEY", str(Path.home() / ".ssh" / "socdocs-reports"))   # croot's
REPORTS_URL = setting("REPORTS_URL", "https://newsocdocs.cs.queensu.ca/inventory/reports/")
DAILY_HOUR = setting("DAILY_HOUR", 7)          # the run in this hour sends the whole day's report; others "so far"

# ── mail (same server and people as proxy-fd-watchdog and image-pull) ──────────
MAIL = setting("MAIL", True)
SMTP = setting("SMTP", "smtp://innovate.cs.queensu.ca:25")
MAIL_FROM = setting("MAIL_FROM", f"{SHORT}+status@cs.queensu.ca")
MAIL_TO = [a for a in setting("MAIL_TO", "aaron.visser+lobot@queensu.ca,whb1+lobot@queensu.ca")
           .replace(",", " ").split() if a]

# ── thresholds ─────────────────────────────────────────────────────────────────
PROXY_FD = setting("PROXY_FD", 20000)              # as proxy-fd-watchdog: healthy ~150
PROXY_RSS_KB = setting("PROXY_RSS_KB", 1500000)    # healthy ~64 MB
HUB_FD = setting("HUB_FD", 900)                    # jupyterhub's open files (from proxy-fd-watchdog): healthy ~13,
                                                   # its soft limit is 1024 after a hub restart
SPAWN_STUCK_MIN = setting("SPAWN_STUCK_MIN", 15)   # a user's server still starting after this long
POD_STUCK_MIN = setting("POD_STUCK_MIN", 15)       # a system pod Pending / not ready this long
DISK_WARN_PCT = setting("DISK_WARN_PCT", 80)       # Longhorn disk use
DISK_CRIT_PCT = setting("DISK_CRIT_PCT", 90)
# Per-disk warning levels for disks that are full on purpose and not growing: "pluto=90 fz1:disk-2=85" (a node,
# or node:disk). Critical is then halfway from there to 100 (pluto=90: warns at 90, critical at 95).
DISK_LIMITS = {k: int(v) for k, _, v in (x.partition("=") for x in setting("DISK_LIMITS", "").split())
               if v.isdigit()}
BACKUP_MAX_AGE_H = setting("BACKUP_MAX_AGE_H", 48)  # newest Longhorn backup older than this
DEGRADED_GRACE_MIN = setting("DEGRADED_GRACE_MIN", 60)  # a degraded volume is normal while it rebuilds
TLS_WARN_DAYS = setting("TLS_WARN_DAYS", 20)       # Certbot renews at 30 days left: under 20, renewal is failing
TLS_CRIT_DAYS = setting("TLS_CRIT_DAYS", 7)
KUBE_CERT_WARN_DAYS = setting("KUBE_CERT_WARN_DAYS", 30)  # kubeadm's certificates last a year
KUBE_CERT_CRIT_DAYS = setting("KUBE_CERT_CRIT_DAYS", 7)
IMAGE_GRACE_H = setting("IMAGE_GRACE_H", 6)        # a new nightly, not yet pulled by auto-pull-images
GPU_POD_LONG_DAYS = setting("GPU_POD_LONG_DAYS", 7)  # a note, never mailed
COLLECTOR_STALE_MIN = setting("COLLECTOR_STALE_MIN", 5)  # it polls every 5 s; /hub/status shows its data
METRICS_STALE_MIN = setting("METRICS_STALE_MIN", 45)  # lobot-metrics snapshots every 15 min: three missed
NIGHTLY_PULL_GRACE_H = setting("NIGHTLY_PULL_GRACE_H", 3)  # a nightly pushed this long ago and not pulled: warn
NIGHTLY_NOTE_H = setting("NIGHTLY_NOTE_H", 30)     # no new nightly on DockerHub for this long: a note (the build
NIGHTLY_WARN_H = setting("NIGHTLY_WARN_H", 48)     # skips nights with no changes); this long (two nights): warn
EVENT_KEEP_DAYS = 8

# ── NVIDIA drivers (nvidia-driver-probe.sh over ssh, on every GPU node) ─────────
NVIDIA = setting("NVIDIA", True)                   # false: skip the check
NODE_DOMAIN = setting("NODE_DOMAIN", os.environ.get("LOBOT_NODE_DOMAIN", "cs.queensu.ca"))  # short names don't resolve
NODE_SSH_USER = setting("NODE_SSH_USER", "croot")  # as auto-pull-images; "" for ssh's default
NVIDIA_TIMEOUT = setting("NVIDIA_TIMEOUT", 60)     # seconds per node, ssh and all
NVIDIA_PARALLEL = setting("NVIDIA_PARALLEL", 8)    # nodes at once
# The physical GPUs each node should have on its PCI bus (fewer: one has gone). Not nvidia.com/gpu in Kubernetes:
# MIG and time-slicing change that. Baseline of 2026-12-07; change it with the hardware. A node not listed skips
# only this rule; a node listed but gone from the cluster is reported.
GPU_COUNTS = {k: int(v) for k, _, v in (x.partition("=") for x in setting("GPU_COUNTS", (
    "bootstrap=4 debwewin=8 duotronic=2 floppy=24 fz2=4 giza=8 kickstart=4 lobot-a16-1=2 makemake=4 "
    "metroidblackwelltest=6 netfusion=2 newtek=4 pluto=6 titan=7")).split()) if v.isdigit()}

try:  # the lab names the dashboard uses, when lobot_collector is beside us
    from lobot_collector.config import RESOURCE_DISPLAY_NAMES as LAB_NAMES
except Exception:  # noqa: BLE001
    LAB_NAMES = {}
