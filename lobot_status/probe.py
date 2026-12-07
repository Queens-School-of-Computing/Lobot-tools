"""Probe: everything lobot-status reads from the cluster and the network, in one place (the tests replace it)."""

from __future__ import annotations

import base64
import datetime as dt
import json
import re
import socket
import ssl
import subprocess
import urllib.request
from pathlib import Path

from . import config as C


class ProbeError(Exception):
    pass


NV_SCRIPT = Path(__file__).with_name("nvidia-driver-probe.sh")


def _cert_end(pem: bytes) -> dt.datetime:
    p = subprocess.run(["openssl", "x509", "-noout", "-enddate"], input=pem, capture_output=True, timeout=10)
    m = re.search(rb"notAfter=(.+)", p.stdout)
    if p.returncode or not m:
        raise ProbeError(p.stderr.decode(errors="replace").strip() or "openssl couldn't read it")
    return dt.datetime.fromtimestamp(ssl.cert_time_to_seconds(m.group(1).decode().strip()), dt.timezone.utc)


class Probe:
    def now(self) -> dt.datetime:
        return dt.datetime.now(dt.timezone.utc)

    def kube(self, *args: str, timeout: int = 60) -> dict:
        """kubectl get … -o json, parsed. ProbeError says why it failed."""
        try:
            p = subprocess.run([C.KUBECTL, "get", *args, "-o", "json"], capture_output=True, text=True,
                               timeout=timeout)
        except (OSError, subprocess.TimeoutExpired) as ex:
            raise ProbeError(str(ex)) from ex
        if p.returncode:
            raise ProbeError(p.stderr.strip().splitlines()[-1] if p.stderr.strip() else f"exit {p.returncode}")
        try:
            return json.loads(p.stdout)
        except ValueError as ex:
            raise ProbeError(f"not JSON: {ex}") from ex

    def has_kind(self, kind: str) -> bool:
        """Whether the cluster knows this resource (backuptargets.longhorn.io isn't in every Longhorn)."""
        try:
            p = subprocess.run([C.KUBECTL, "api-resources", "-o", "name"], capture_output=True, text=True, timeout=30)
        except (OSError, subprocess.TimeoutExpired):
            return False
        return kind in p.stdout.split()

    def proxy_usage(self, pod: str) -> tuple[int, int]:
        """(open files, RSS in kB) of the proxy's process, as proxy-fd-watchdog reads them."""
        try:
            p = subprocess.run([C.KUBECTL, "-n", C.JHUB_NS, "exec", pod, "--", "sh", "-c",
                                "ls /proc/1/fd | wc -l; grep VmRSS /proc/1/status"],
                               capture_output=True, text=True, timeout=30)
        except (OSError, subprocess.TimeoutExpired) as ex:
            raise ProbeError(str(ex)) from ex
        nums = re.findall(r"\d+", p.stdout)
        if p.returncode or len(nums) < 2:
            raise ProbeError(p.stderr.strip()[:200] or "no answer")
        return int(nums[0]), int(nums[1])

    def hub_api(self) -> str:
        """The hub's version from https://HOST/hub/api (no sign-in needed); ProbeError if it doesn't answer."""
        url = f"https://{C.PUBLIC_HOST}/hub/api"
        try:
            with urllib.request.urlopen(url, timeout=20) as r:
                return str(json.loads(r.read(65536)).get("version", "?"))
        except Exception as ex:  # noqa: BLE001  (any failure is the answer)
            raise ProbeError(f"{url}: {ex}") from ex

    def tls_end(self) -> dt.datetime:
        """When the public certificate runs out. ProbeError (with ssl's reason) if it isn't valid now."""
        ctx = ssl.create_default_context()
        try:
            with socket.create_connection((C.PUBLIC_HOST, 443), timeout=15) as s:
                with ctx.wrap_socket(s, server_hostname=C.PUBLIC_HOST) as t:
                    after = t.getpeercert()["notAfter"]
        except (OSError, ssl.SSLError, KeyError) as ex:
            raise ProbeError(str(ex)) from ex
        return dt.datetime.fromtimestamp(ssl.cert_time_to_seconds(after), dt.timezone.utc)

    def kube_certs(self) -> dict[str, dt.datetime]:
        """The control plane's kubeadm certificates (pki/*.crt and etcd's, world-readable) and the client certificates
        in the kubeconfigs we can read (croot's ~/.kube/config, a copy of admin.conf; /etc/kubernetes/*.conf only as
        root), and when each runs out. Empty when none can be read (not a control plane)."""
        out = {}
        for f in sorted(list(C.KUBE_PKI.glob("*.crt")) + list(C.KUBE_PKI.glob("etcd/*.crt"))):
            try:
                out[str(f.relative_to(C.KUBE_PKI))] = _cert_end(f.read_bytes())
            except (OSError, ProbeError):
                continue
        confs = sorted(C.KUBE_CONFS.glob("*.conf")) + [Path.home() / ".kube" / "config"]
        for f in confs:
            try:
                m = re.search(r"client-certificate-data:\s*(\S+)", f.read_text())
                if m:
                    out["~/.kube/config" if f.name == "config" else f.name] = _cert_end(base64.b64decode(m.group(1)))
            except (OSError, ValueError, ProbeError):
                continue
        return out

    def hub_usage(self, pod: str) -> tuple[int, int, int]:
        """(pid, open files, soft open-file limit) of the jupyterhub process in the hub pod, found as proxy-fd-watchdog
        did: under tini it isn't PID 1, so by its second argument, exactly .../bin/jupyterhub (which skips tini, the
        idle culler, and this probe's own sh)."""
        probe = ('for p in /proc/[0-9]*; do [ "${p#/proc/}" = "$$" ] && continue; '
                 'arg1=$(tr "\\0" "\\n" < $p/cmdline 2>/dev/null | sed -n 2p); '
                 'case "$arg1" in */bin/jupyterhub) echo "${p#/proc/} $(ls $p/fd | wc -l) '
                 '$(grep "Max open files" $p/limits | awk "{print \\$4}")"; break ;; esac; done')
        try:
            p = subprocess.run([C.KUBECTL, "-n", C.JHUB_NS, "exec", pod, "-c", "hub", "--", "sh", "-c", probe],
                               capture_output=True, text=True, timeout=30)
        except (OSError, subprocess.TimeoutExpired) as ex:
            raise ProbeError(str(ex)) from ex
        nums = p.stdout.split()
        if p.returncode or len(nums) < 3 or not all(n.isdigit() for n in nums[:3]):
            raise ProbeError(p.stderr.strip()[:200] or f"no jupyterhub process found ({p.stdout.strip()[:80]!r})")
        return int(nums[0]), int(nums[1]), int(nums[2])

    def dockerhub_tag(self, image: str) -> dict:
        """DockerHub's record of a tag, as auto-pull-images reads it: {"digest", "last_updated" (datetime)}."""
        name, tag = image.rsplit(":", 1)
        url = f"https://hub.docker.com/v2/repositories/{name}/tags/{tag}/"
        try:
            with urllib.request.urlopen(url, timeout=20) as r:
                d = json.loads(r.read(1_000_000))
        except Exception as ex:  # noqa: BLE001
            raise ProbeError(f"DockerHub: {ex}") from ex
        when = d.get("tag_last_pushed") or d.get("last_updated") or ""
        try:
            pushed = dt.datetime.fromisoformat(when.replace("Z", "+00:00"))
        except ValueError as ex:
            raise ProbeError(f"DockerHub: no push time for {tag}") from ex
        return {"digest": d.get("digest", ""), "last_updated": pushed}

    def pull_cache(self) -> dict[str, tuple[str, float]]:
        """auto-pull-images' cache: {file name: (digest it pulled, when)}. Empty if there's none."""
        out = {}
        try:
            for f in C.AUTO_PULL_CACHE.iterdir():
                if f.is_file():
                    out[f.name] = (f.read_text().strip(), f.stat().st_mtime)
        except OSError:
            pass
        return out

    def collector_state(self) -> dict:
        """lobot-collector's own view: when it last got pods and nodes from kubectl, and its errors if failing."""
        try:
            with urllib.request.urlopen(C.COLLECTOR_URL, timeout=15) as r:
                d = json.loads(r.read(50_000_000))
        except Exception as ex:  # noqa: BLE001
            raise ProbeError(f"{C.COLLECTOR_URL}: {ex}") from ex
        return {k: d.get(k) for k in ("last_pods_update", "last_nodes_update", "pods_error", "nodes_error")}

    def collector_file(self) -> dt.datetime | None:
        """When current.json (what /hub/status shows) was last written. None if there's none."""
        try:
            return dt.datetime.fromtimestamp(C.COLLECTOR_FILE.stat().st_mtime, dt.timezone.utc)
        except OSError:
            return None

    def metrics_latest(self) -> dt.datetime | None:
        """When lobot-metrics last wrote a snapshot (its database, read-only). None if there's no database."""
        import sqlite3
        if not C.METRICS_DB.exists():
            return None
        try:
            conn = sqlite3.connect(f"file:{C.METRICS_DB}?mode=ro", uri=True, timeout=10)
            try:
                row = conn.execute("SELECT MAX(timestamp) FROM resource_snapshots").fetchone()
            finally:
                conn.close()
        except sqlite3.Error as ex:
            raise ProbeError(f"{C.METRICS_DB}: {ex}") from ex
        if not row or not row[0]:
            raise ProbeError(f"{C.METRICS_DB} has no snapshots")
        return dt.datetime.fromisoformat(row[0].replace("Z", "+00:00"))

    def nvidia_driver(self, node: str) -> str:
        """nvidia-driver-probe.sh's key=value lines from a GPU node, over ssh (sent on stdin; nothing is installed
        there). ProbeError when ssh can't reach it or it doesn't answer in time; whether the answer is whole is for
        the check to judge. BatchMode: a missing key fails instead of waiting for a password."""
        host = node if "." in node else f"{node}.{C.NODE_DOMAIN}"
        target = f"{C.NODE_SSH_USER}@{host}" if C.NODE_SSH_USER else host
        try:
            with NV_SCRIPT.open("rb") as script:
                p = subprocess.run(["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=5",
                                    "-o", "StrictHostKeyChecking=accept-new", "--", target, "bash -s"],
                                   stdin=script, capture_output=True, timeout=C.NVIDIA_TIMEOUT)
        except subprocess.TimeoutExpired as ex:
            raise ProbeError(f"no answer from {host} in {C.NVIDIA_TIMEOUT} s") from ex
        except OSError as ex:
            raise ProbeError(str(ex)) from ex
        if p.returncode == 255:      # ssh's own failure (the probe's last command, cat, exits 0)
            err = p.stderr.decode(errors="replace").strip().splitlines()
            raise ProbeError(f"ssh {target}: {err[-1] if err else 'failed'}")
        return p.stdout.decode(errors="replace")

    def auto_pull_conf(self) -> str:
        """auto-pull-images.conf: which images it keeps on which nodes. "" if there's none."""
        try:
            return C.AUTO_PULL_CONF.read_text()
        except OSError:
            return ""

    def runtime_setting(self) -> str:
        """The spawn form's settings (which images it offers): GitHub first, as the hub reads it, else the copy in
        the cluster folder."""
        try:
            with urllib.request.urlopen(C.RUNTIME_URL, timeout=20) as r:
                return r.read(5_000_000).decode("utf-8", "replace")
        except Exception:  # noqa: BLE001
            try:
                return (C.CLUSTER_DIR / "runtime_setting.yaml").read_text()
            except OSError as ex:
                raise ProbeError(f"couldn't read the spawn form's images: {ex}") from ex
