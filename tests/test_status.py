"""lobot-status: the checks on a made-up cluster, the started/cleared logic, the report, the mail and Zabbix's file.
Nothing here touches a cluster, the network, mail or socdocs."""

import datetime as dt
import json


from lobot_status import checks, report
from lobot_status import config as C
from lobot_status.probe import ProbeError
from lobot_status.state import State

NOW = dt.datetime(2026, 12, 1, 15, 5, tzinfo=dt.timezone.utc)
IMG_A = "queensschoolofcomputingdocker/gpu-jupyter-latest:13.2.1-a"
IMG_B = "queensschoolofcomputingdocker/gpu-jupyter-latest:13.0.2-b"


def iso(minutes_ago=0, days_ago=0):
    return (NOW - dt.timedelta(minutes=minutes_ago, days=days_ago)).isoformat().replace("+00:00", "Z")


def node(name, gpus=0, alloc=None, ready=True, cordoned=False, images=(), lab="", control=False, **conds):
    labels = {"lab": lab} if lab else {}
    if control:
        labels["node-role.kubernetes.io/control-plane"] = ""
    cs = [{"type": "Ready", "status": "True" if ready else "False"}]
    cs += [{"type": k, "status": "True" if v else "False"} for k, v in conds.items()]
    return {"metadata": {"name": name, "labels": labels}, "spec": {"unschedulable": cordoned},
            "status": {"conditions": cs, "capacity": {"nvidia.com/gpu": str(gpus), "cpu": "64"},
                       "allocatable": {"nvidia.com/gpu": str(gpus if alloc is None else alloc)},
                       "images": [{"names": [f"docker.io/{i}"]} for i in images]}}


def pod(name, ns="jhub", component="", node_name="", phase="Running", ready=True, gpus=0, created=30,
        waiting=None, user=None, last_end=None, unsched=None):
    p = {"metadata": {"name": name, "namespace": ns, "labels": {"component": component} if component else {},
                      "annotations": {"hub.jupyter.org/username": user} if user else {},
                      "creationTimestamp": iso(created)},
         "spec": {"nodeName": node_name,
                  "containers": [{"resources": {"limits": {"nvidia.com/gpu": str(gpus)}} if gpus else {}}]},
         "status": {"phase": phase, "startTime": iso(created),
                    "conditions": [{"type": "Ready", "status": "True" if ready else "False"}],
                    "containerStatuses": [{"state": {"waiting": {"reason": waiting}} if waiting else {"running": {}},
                                           "lastState": {"terminated": {"finishedAt": last_end}} if last_end else {}}]}}
    if unsched:
        p["status"]["conditions"].append({"type": "PodScheduled", "status": "False", "reason": "Unschedulable",
                                          "message": unsched})
    return p


def volume(name, rob="healthy", state="attached", backup=None, pvc=None):
    return {"metadata": {"name": name}, "spec": {"numberOfReplicas": 3},
            "status": {"state": state, "robustness": rob, "lastBackupAt": backup or "",
                       "kubernetesStatus": {"namespace": "jhub", "pvcName": pvc} if pvc else {}}}


def lh_node(name, used_pct=50, ready=True):
    mx = 1000 * 10**9
    return {"metadata": {"name": name}, "spec": {"allowScheduling": True},
            "status": {"conditions": [{"type": "Ready", "status": "True" if ready else "False"},
                                      {"type": "Schedulable", "status": "True"}],
                       "diskStatus": {"default-disk-1": {"storageMaximum": mx,
                                                         "storageAvailable": mx * (100 - used_pct) // 100}}}}


class FakeProbe:
    def __init__(self, **kw):
        self.nodes = kw.get("nodes", [node("lobot", control=True), node("gpu1", 4, images=(IMG_A, IMG_B), lab="lobot_a40"),
                                      node("gpu2", 2, images=(IMG_A, IMG_B))])
        self.pods = kw.get("pods", [pod("hub-1", component="hub"), pod("proxy-1", component="proxy"),
                                    pod("jupyter-alice", component="singleuser-server", node_name="gpu1", gpus=2,
                                        user="alice")])
        self.vols = kw.get("vols", [volume("pvc-1", backup=iso(60 * 5), pvc="claim-alice")])
        self.lnodes = kw.get("lnodes", [lh_node("gpu1"), lh_node("gpu2")])
        self.images = kw.get("images", [IMG_A, IMG_B])
        self.auto = kw.get("auto", "")
        self.hubfd = kw.get("hubfd", (7, 13, 4096))
        self.dockerhub = kw.get("dockerhub")          # image -> (digest, pushed); None: every tag pushed 2 h ago
        self.cache = kw.get("cache", {})
        self.metrics = kw.get("metrics", "fresh")
        self.collector = kw.get("collector", "fresh")    # dict, an exception, or "fresh"
        self.collector_written = kw.get("collector_written", "fresh")     # "fresh": 10 minutes before the (fake) now
        self.proxy = kw.get("proxy", (150, 64000))
        self.hub = kw.get("hub", "5.2.1")
        self.tls = kw.get("tls", NOW + dt.timedelta(days=60))
        self.kcerts = kw.get("kcerts", {"apiserver.crt": NOW + dt.timedelta(days=200)})
        self.fail = kw.get("fail", set())

    def now(self):
        return NOW

    def kube(self, *args):
        what = args[0]
        if what in self.fail:
            raise ProbeError("connection refused")
        return {"items": {"nodes": self.nodes, "pods": self.pods, "volumes.longhorn.io": self.vols,
                          "nodes.longhorn.io": self.lnodes, "backuptargets.longhorn.io": []}[what]}

    def has_kind(self, kind):
        return False

    def proxy_usage(self, pod_name):
        return self.proxy

    def hub_api(self):
        if isinstance(self.hub, Exception):
            raise self.hub
        return self.hub

    def tls_end(self):
        if isinstance(self.tls, Exception):
            raise self.tls
        return self.tls

    def kube_certs(self):
        return self.kcerts

    def hub_usage(self, pod_name):
        return self.hubfd

    def dockerhub_tag(self, image):
        if self.dockerhub is None:
            return {"digest": "sha256:fresh", "last_updated": NOW - dt.timedelta(hours=2)}
        if image not in self.dockerhub:
            raise ProbeError("DockerHub: 404")
        digest, pushed = self.dockerhub[image]
        return {"digest": digest, "last_updated": pushed}

    def collector_state(self):
        if isinstance(self.collector, Exception):
            raise self.collector
        if self.collector == "fresh":
            t = (self.now() - dt.timedelta(seconds=5)).astimezone().replace(tzinfo=None).isoformat()
            return {"last_pods_update": t, "last_nodes_update": t, "pods_error": None, "nodes_error": None}
        return self.collector

    def collector_file(self):
        return self.now() - dt.timedelta(seconds=5) if self.collector_written == "fresh" else self.collector_written

    def metrics_latest(self):
        if self.metrics == "fresh":
            return self.now() - dt.timedelta(minutes=10)
        if isinstance(self.metrics, Exception):
            raise self.metrics
        return self.metrics

    def pull_cache(self):
        return self.cache

    def auto_pull_conf(self):
        return self.auto

    def runtime_setting(self):
        return "".join(f'<option value="{i}">x</option>' for i in self.images)


def keys(r, sev=None):
    return {f.key for f in r.findings if sev is None or f.sev == sev}


def test_healthy_cluster_has_no_problems():
    r = checks.run(FakeProbe())
    assert not keys(r, "crit") and not keys(r, "warn"), r.findings
    assert r.facts["hub"]["users_active"] == 1 and r.facts["hub"]["version"] == "5.2.1"
    assert r.facts["gpus"] == {"used": 2, "total": 6, "nodes": 2, "nodes_out": 0}
    gpu1 = next(n for n in r.facts["nodes"] if n["name"] == "gpu1")
    assert gpu1["gpu"] == {"gpu": [2, 4]}


def test_hub_down_and_proxy_leak():
    p = FakeProbe(hub=ProbeError("timed out"), proxy=(25000, 2_000_000),
                  pods=[pod("hub-1", component="hub", ready=False, waiting="CrashLoopBackOff"),
                        pod("proxy-1", component="proxy", last_end=iso(30))])
    r = checks.run(p)
    assert {"hub:hub:down", "hub:api"} <= keys(r, "crit")
    assert {"hub:proxy:leak", "hub:proxy:restarted"} <= keys(r, "warn")
    assert "CrashLoopBackOff" in next(f.text for f in r.findings if f.key == "hub:hub:down")


def test_stuck_spawns():
    pods = [pod("hub-1", component="hub"), pod("proxy-1", component="proxy"),
            pod("jupyter-bob", component="singleuser-server", phase="Pending", ready=False, created=40, user="bob",
                unsched="0/3 nodes are available: 3 Insufficient nvidia.com/gpu."),
            pod("jupyter-carol", component="singleuser-server", ready=False, created=2, user="carol",
                waiting="ImagePullBackOff"),
            pod("jupyter-dave", component="singleuser-server", phase="Pending", ready=False, created=3, user="dave")]
    r = checks.run(FakeProbe(pods=pods))
    assert {"spawn:jupyter-bob", "spawn:jupyter-carol"} <= keys(r, "warn")
    assert "spawn:jupyter-dave" not in keys(r)          # 3 minutes in: still just starting
    assert "Insufficient nvidia.com/gpu" in next(f.text for f in r.findings if f.key == "spawn:jupyter-bob")
    assert r.facts["hub"]["users_starting"] == 3


def test_nodes_and_gpus():
    nodes = [node("gpu1", 4, ready=False), node("gpu2", 2, alloc=0, images=(IMG_A, IMG_B)),
             node("gpu3", 2, cordoned=True), node("gpu4", 2, images=(IMG_A, IMG_B), DiskPressure=True)]
    pods = [pod("hub-1", component="hub"), pod("proxy-1", component="proxy"),
            pod("jupyter-eve", component="singleuser-server", node_name="gpu4", gpus=1, created=60 * 24 * 9, user="eve")]
    r = checks.run(FakeProbe(nodes=nodes, pods=pods))
    assert "node:gpu1:notready" in keys(r, "crit")
    assert {"gpu:gpu2:none", "node:gpu4:DiskPressure"} <= keys(r, "warn")
    assert {"node:gpu3:cordoned", "gpu:longpod:jhub/jupyter-eve"} <= keys(r, "note")
    assert r.facts["gpus"]["nodes_out"] == 2


def test_longhorn():
    vols = [volume("v1", "faulted", pvc="claim-x"), volume("v2", "degraded"), volume("v3", backup=iso(days_ago=3))]
    r = checks.run(FakeProbe(vols=vols, lnodes=[lh_node("gpu1", 85), lh_node("gpu2", 95), lh_node("gpu3", 10, ready=False)]))
    assert {"lh:vol:v1:faulted", "lh:disk:gpu2:default-disk-1"} <= keys(r, "crit")
    assert {"lh:vol:v2:degraded", "lh:backup:old", "lh:disk:gpu1:default-disk-1", "lh:node:gpu3:Ready"} <= keys(r, "warn")
    assert "jhub/claim-x" in next(f.text for f in r.findings if f.key == "lh:vol:v1:faulted")
    deg = next(f for f in r.findings if f.key == "lh:vol:v2:degraded")
    assert deg.grace == C.DEGRADED_GRACE_MIN
    assert r.facts["longhorn"]["disks"][0]["used_pct"] == 95


def test_images_only_auto_pulled_ones_are_problems():
    """Images aren't meant to be everywhere (found on lobot, 2026-12-01): auto-pull-images keeps each nightly on
    the nodes its config names. Only those nodes lacking it are a problem."""
    nodes = [node("lobot", control=True), node("gpu1", 4, images=(IMG_A,)), node("gpu2", 4, images=()),
             node("gpu3", 4, images=(), cordoned=True), node("gpu4", 4, images=())]
    auto = (f"# comment\ntag={IMG_A}  exclude=gpu4,gpu9  notify=x@example.org\n"
            f"tag={IMG_B} exclude=gpu1,gpu2,gpu4\n")
    r = checks.run(FakeProbe(nodes=nodes, auto=auto))
    im = r.facts["images"]
    assert im["missing"] == {IMG_A: ["gpu2"]}                 # not gpu4 (excluded), not gpu3 (cordoned), not lobot
    assert im["on"][IMG_A] == ["gpu1"] and im["on"][IMG_B] == [] and im["nodes"] == 3
    f = next(f for f in r.findings if f.key == f"img:{IMG_A}")
    assert f.grace == C.IMAGE_GRACE_H * 60 and "gpu2" in f.text and "auto-pull" in f.text
    assert f"img:{IMG_B}" not in keys(r)                      # the only node it's meant for is gpu3, cordoned
    h = report.report_html(r, State(), False, NOW)
    assert "auto-pull: MISSING on gpu2" in h


def test_images_not_auto_pulled_are_never_problems():
    r = checks.run(FakeProbe(nodes=[node("gpu1", 4, images=())]))
    assert not [f for f in r.findings if f.key.startswith("img:")]
    assert r.facts["images"]["on"] == {IMG_A: [], IMG_B: []}


def test_image_list_cap_means_unknown_not_missing():
    full = tuple(f"x/filler:{i}" for i in range(checks.KUBELET_IMAGE_CAP))
    r = checks.run(FakeProbe(nodes=[node("gpu1", 4, images=full)], auto=f"tag={IMG_A}\n"))
    assert not r.facts["images"]["missing"]


def test_certs():
    r = checks.run(FakeProbe(tls=NOW + dt.timedelta(days=5), kcerts={"apiserver.crt": NOW + dt.timedelta(days=20),
                                                                     "admin.conf": NOW + dt.timedelta(days=300)}))
    assert "cert:tls" in keys(r, "crit") and "cert:kube" in keys(r, "warn")
    assert r.facts["certs"]["kube_first"] == "apiserver.crt"
    r = checks.run(FakeProbe(tls=ProbeError("certificate has expired"), kcerts={}))
    assert "cert:tls" in keys(r, "crit") and r.facts["certs"]["kube_days"] is None


def test_a_check_that_cant_run_is_reported():
    r = checks.run(FakeProbe(fail={"volumes.longhorn.io"}))
    assert "check:Longhorn volumes" in keys(r, "warn")
    assert "connection refused" in r.facts["errors"][0]


# ── started / cleared ──

def run_at(st, probe, minutes):
    probe_now = NOW + dt.timedelta(minutes=minutes)
    probe.now = lambda: probe_now
    r = checks.run(probe)
    return r, st.update(r.findings, probe_now)


def test_grace_then_started_then_cleared(tmp_path):
    st = State(path=tmp_path / "s.json")
    vols = [volume("v2", "degraded")]
    p = FakeProbe(vols=vols)
    _, ch = run_at(st, p, 0)
    assert ch == [] and not st.open["lh:vol:v2:degraded"]["mailed"]          # within its grace: not yet
    _, ch = run_at(st, p, 30)
    assert ch == []
    _, ch = run_at(st, p, C.DEGRADED_GRACE_MIN)
    assert [c.kind for c in ch] == ["started"] and st.active()
    _, ch = run_at(st, p, 120)
    assert ch == []                                                            # mailed once only
    p.vols = [volume("v2")]
    _, ch = run_at(st, p, 180)
    assert [c.kind for c in ch] == ["cleared"] and not st.open
    assert [e["kind"] for e in st.since(NOW + dt.timedelta(minutes=180))] == ["started", "cleared"]
    st.save()
    assert State.load(tmp_path / "s.json").events == st.events


def test_gone_within_grace_is_never_mailed(tmp_path):
    st = State(path=tmp_path / "s.json")
    p = FakeProbe(vols=[volume("v2", "degraded")])
    run_at(st, p, 0)
    p.vols = [volume("v2")]
    _, ch = run_at(st, p, 20)
    assert ch == [] and not st.open and not st.events


def test_worse_is_mailed(tmp_path):
    st = State(path=tmp_path / "s.json")
    p = FakeProbe(lnodes=[lh_node("gpu1", 85)])
    _, ch = run_at(st, p, 0)
    _, ch = run_at(st, p, 30)
    assert [c.kind for c in ch] == ["started"]
    p.lnodes = [lh_node("gpu1", 96)]
    _, ch = run_at(st, p, 90)
    assert [c.kind for c in ch] == ["worse"] and ch[0].sev == "crit"


def test_nothing_clears_while_a_check_fails(tmp_path):
    st = State(path=tmp_path / "s.json")
    p = FakeProbe(vols=[volume("v1", "faulted")])
    _, ch = run_at(st, p, 0)
    assert [c.kind for c in ch] == ["started"]
    p.fail = {"volumes.longhorn.io"}
    _, ch = run_at(st, p, 60)
    assert "lh:vol:v1:faulted" in st.open and not [c for c in ch if c.kind == "cleared"]


# ── report, mail, Zabbix ──

def test_report_and_subject(tmp_path):
    st = State(path=tmp_path / "s.json")
    p = FakeProbe(hub=ProbeError("timed out"))
    r, _ = run_at(st, p, 0)
    r, _ = run_at(st, p, 15)
    when = NOW + dt.timedelta(minutes=15)
    s = report.subject(r, st, False, when)
    assert s.startswith("[ATTN] ") and "1 problem, 1 critical" in s
    h = report.report_html(r, st, False, when)
    assert h.lower().startswith("<!doctype html")                     # report-put refuses anything else
    assert "The hub doesn&#x27;t answer" in h and "alice" in h and "gpu1" in h
    ok = checks.run(FakeProbe())
    assert report.subject(ok, State(), True, NOW).endswith("all well")


def test_mail(tmp_path):
    st = State(path=tmp_path / "s.json")
    p = FakeProbe(vols=[volume("v1", "faulted")])
    r, ch = run_at(st, p, 0)
    s, text, h = report.mail(ch, r, st, NOW)
    assert s.startswith(f"[{C.REPORT_NAME}] PROBLEM: Volume v1 is faulted")
    assert "New:" in text and "<!doctype html" in h.lower()
    p.vols = [volume("v1")]
    r, ch = run_at(st, p, 60)
    s, text, _ = report.mail(ch, r, st, NOW)
    assert "RECOVERED" in s


def test_zabbix_json(tmp_path):
    st = State(path=tmp_path / "s.json")
    p = FakeProbe(vols=[volume("v1", "faulted"), volume("v2", "degraded", backup=iso(60 * 10))],
                  lnodes=[lh_node("gpu1", 70)])
    r, _ = run_at(st, p, 0)
    z = report.zabbix_json(r, st, NOW)
    assert z["problems"]["crit"] == 1 and z["problems"]["warn"] == 0      # degraded is still within its grace
    assert z["longhorn"] == {"faulted": 1, "degraded": 1, "disk_max_pct": 70, "backup_age_h": 10.0, "target_ok": -1}
    assert z["hub"]["up"] == 1 and z["gpus"]["total"] == 6 and z["certs"]["kube_days"] == 200.0
    report.write_json(tmp_path / "z.json", z)
    assert json.loads((tmp_path / "z.json").read_text())["meta"]["generated"] == int(NOW.timestamp())


def test_main_dry_run_changes_nothing(tmp_path, monkeypatch, capsys):
    from lobot_status import __main__ as M
    monkeypatch.setattr(C, "STATE_DIR", tmp_path)
    monkeypatch.setattr(checks, "Probe", lambda: FakeProbe(vols=[volume("v1", "faulted")]))
    assert M.main(["--dry-run"]) == 0
    out = capsys.readouterr().out
    assert "would mail: started Volume v1 is faulted" in out
    assert not list(tmp_path.iterdir())


def test_main_run_writes_state_and_zabbix(tmp_path, monkeypatch):
    from lobot_status import __main__ as M
    sent, published = [], []
    monkeypatch.setattr(C, "STATE_DIR", tmp_path)
    monkeypatch.setattr(C, "MAIL_TO", ["x@example.org"])
    monkeypatch.setattr(checks, "Probe", lambda: FakeProbe(vols=[volume("v1", "faulted")]))
    monkeypatch.setattr(M.T, "send", lambda *a: sent.append(a[0]))
    monkeypatch.setattr(M.T, "publish", lambda subj, *a: published.append(subj) or "")
    assert M.main(["--hourly"]) == 0
    assert sent and sent[0].startswith(f"[{C.REPORT_NAME}] PROBLEM")
    assert published[0].startswith("--partial [ATTN]")
    assert (tmp_path / "state.json").exists() and (tmp_path / "zabbix.json").exists()
    assert M.main(["--daily"]) == 0
    assert len(sent) == 1                       # nothing new: no second mail
    assert not published[1].startswith("--partial")


def test_untagged_images_have_null_names():
    """Kubernetes lists untagged images with "names": null (found on lobot, 2026-12-01)."""
    n = node("gpu1", 4, images=(IMG_A, IMG_B))
    n["status"]["images"].append({"names": None, "sizeBytes": 123})
    r = checks.run(FakeProbe(nodes=[n], auto=f"tag={IMG_A}\n"))
    assert not r.facts["images"]["missing"] and not r.facts.get("errors")


def test_a_bug_in_one_check_doesnt_stop_the_others(monkeypatch):
    monkeypatch.setattr(checks, "check_longhorn", lambda *a: 1 / 0)
    r = checks.run(FakeProbe())
    assert "check:Longhorn" in keys(r, "warn")
    assert "ZeroDivisionError" in r.facts["errors"][0]
    assert r.facts["hub"]["users_active"] == 1 and r.facts["certs"]["tls_days"] == 60.0   # the rest still ran


def test_zero_gpu_limit_holds_no_gpus():
    """A pod with "nvidia.com/gpu: 0" holds none (found on lobot, 2026-12-01)."""
    pods = [pod("hub-1", component="hub"), pod("proxy-1", component="proxy"),
            pod("jupyter-z", component="singleuser-server", node_name="gpu1", gpus=0, created=60 * 24 * 30, user="z")]
    pods[2]["spec"]["containers"][0]["resources"] = {"limits": {"nvidia.com/gpu": "0"}}
    r = checks.run(FakeProbe(pods=pods))
    assert not [f for f in r.findings if f.key.startswith("gpu:longpod")]
    assert r.facts["gpus"]["used"] == 0


def test_leftover_image_cleanup_pod():
    """image-cleanup's DaemonSet, left behind, re-ran an old cleanup hourly for 180 days (found 2026-12-01)."""
    leftover = pod("image-cleanup-gkd9v", ns="kube-system", node_name="kickstart", created=60 * 24 * 180)
    leftover["status"]["containerStatuses"][0]["restartCount"] = 4307
    fresh = pod("image-pull-kickstart-1", ns="kube-system", node_name="kickstart", created=20)
    done = pod("image-pull-gpu1-1", ns="kube-system", node_name="gpu1", phase="Succeeded", created=60 * 24 * 30)
    r = checks.run(FakeProbe(pods=FakeProbe().pods + [leftover, fresh, done]))
    f = next(f for f in r.findings if f.key == "leftover:image-cleanup-gkd9v")
    assert f.sev == "warn" and "180 days" in f.text and "4307" in f.text and "kubectl delete ds image-cleanup" in f.text
    assert not [k for k in keys(r) if "image-pull" in k]       # a fresh one is running; a finished one is harmless


def test_publish_passes_options_to_report_put_not_ssh(monkeypatch, tmp_path):
    """ssh read "--partial …" as its own option (found on lobot, 2026-12-01): "--" must come before the host."""
    from lobot_status import qsc_theme
    key = tmp_path / "key"
    key.write_text("x")
    seen = {}

    class Done:
        returncode, stderr = 0, b""

    monkeypatch.setattr(qsc_theme.subprocess, "run", lambda argv, **kw: seen.update(argv=argv) or Done())
    assert qsc_theme.publish("--partial [ATTN] lobot status", "<!doctype html>", "reports@socdocs", str(key)) == ""
    argv = seen["argv"]
    assert argv[argv.index("reports@socdocs") - 1] == "--" and argv[-1] == "--partial [ATTN] lobot status"


def test_main_without_its_folder_says_how_to_make_it(tmp_path, monkeypatch, capsys):
    from lobot_status import __main__ as M
    locked = tmp_path / "ro"
    locked.mkdir(mode=0o555)
    monkeypatch.setattr(C, "STATE_DIR", locked / "lobot-status")
    assert M.main(["--hourly"]) == 1
    assert "sudo install -d" in capsys.readouterr().err


def test_hub_open_files():
    """proxy-fd-watchdog's hub check, now here (2026-12-01): mailed once, not every 2 hours."""
    r = checks.run(FakeProbe(hubfd=(7, 950, 1024)))
    f = next(f for f in r.findings if f.key == "hub:hub:files")
    assert f.sev == "warn" and "950" in f.text and "1024" in f.text
    assert r.facts["hub"]["hub_fd"] == 950
    assert "hub:hub:files" not in keys(checks.run(FakeProbe()))


def slug(img):
    return img.replace("/", "_").replace(":", "_")


def test_nightly_pushed_but_not_pulled():
    nodes = [node("gpu1", 4, images=(IMG_A,)), node("gpu2", 4, images=(IMG_A,))]
    pushed = NOW - dt.timedelta(hours=5)
    cache = {f"{slug(IMG_A)}___gpu1": ("sha256:new", NOW.timestamp() - 3600),
             f"{slug(IMG_A)}___gpu2": ("sha256:old", NOW.timestamp() - 86400)}
    r = checks.run(FakeProbe(nodes=nodes, auto=f"tag={IMG_A}\n", dockerhub={IMG_A: ("sha256:new", pushed)}, cache=cache))
    f = next(f for f in r.findings if f.key == f"nightly:{IMG_A}:notpulled")
    assert f.sev == "warn" and "gpu2" in f.text and "gpu1" not in f.text
    n = r.facts["images"]["nightly"][IMG_A]
    assert n["current"] == 1 and n["nodes"] == 2 and n["stale"] == ["gpu2"]
    assert "Nightlies" in report.report_html(r, State(), False, NOW)
    # pushed an hour ago: auto-pull hasn't had its turn yet
    r = checks.run(FakeProbe(nodes=nodes, auto=f"tag={IMG_A}\n",
                             dockerhub={IMG_A: ("sha256:new", NOW - dt.timedelta(hours=1))}, cache=cache))
    assert f"nightly:{IMG_A}:notpulled" not in keys(r)


def test_nightly_quiet_note_then_warn():
    nodes = [node("gpu1", 4, images=(IMG_A,))]
    cache = {f"{slug(IMG_A)}___gpu1": ("sha256:x", 0)}
    def run(hours):
        return checks.run(FakeProbe(nodes=nodes, auto=f"tag={IMG_A}\n", cache=cache,
                                    dockerhub={IMG_A: ("sha256:x", NOW - dt.timedelta(hours=hours))}))
    assert not [k for k in keys(run(20)) if k.startswith("nightly:")]
    assert f"nightly:{IMG_A}:quiet" in keys(run(36), "note")
    assert f"nightly:{IMG_A}:quiet" in keys(run(50), "warn")


def test_dockerhub_down_is_a_couldnt_check():
    r = checks.run(FakeProbe(nodes=[node("gpu1", 4, images=(IMG_A,))], auto=f"tag={IMG_A}\n", dockerhub={}))
    assert any(k.startswith("check:DockerHub") for k in keys(r, "warn"))


def test_qsc_mail_log_and_notice():
    from lobot_status import qsc_mail
    h = qsc_mail.log_mail("❌ Auto-Pull Completed With Errors", "failure", "auto-pull-images.sh",
                          "=====\n✅ giza: pull complete\n❌ kickstart: pull failed\n<script>\n")
    assert h.lower().startswith("<!doctype html") and "Had errors" in h
    assert "kickstart: pull failed" in h and "&lt;script&gt;" in h and "<script>" not in h
    n = qsc_mail.notice_mail("JupyterHub image updated", ["Ready to use."], ["repo/img:tag"])
    assert "Ready to use." in n and "repo/img:tag" in n


def test_metrics_daemon_stopped():
    assert "metrics:stale" not in keys(checks.run(FakeProbe()))
    r = checks.run(FakeProbe(metrics=NOW - dt.timedelta(hours=3)))
    f = next(f for f in r.findings if f.key == "metrics:stale")
    assert f.sev == "warn" and "billing" in f.text
    assert "metrics:stale" not in keys(checks.run(FakeProbe(metrics=None)))     # not installed: nothing to say


def test_collector_healthy_down_stale():
    assert not [k for k in keys(checks.run(FakeProbe())) if k.startswith("collector:")]
    r = checks.run(FakeProbe(collector=ProbeError("connection refused")))
    assert "collector:down" in keys(r, "warn")
    old = (NOW - dt.timedelta(minutes=20)).astimezone().replace(tzinfo=None).isoformat()
    fresh = (NOW - dt.timedelta(seconds=5)).astimezone().replace(tzinfo=None).isoformat()
    r = checks.run(FakeProbe(collector={"last_pods_update": old, "last_nodes_update": fresh,
                                        "pods_error": "Unable to connect to the server", "nodes_error": None}))
    f = next(f for f in r.findings if f.key == "collector:pods")
    assert "20 min" in f.text and "Unable to connect" in f.text and "collector:nodes" not in keys(r)
    r = checks.run(FakeProbe(collector_written=NOW - dt.timedelta(minutes=30)))
    assert "collector:file" in keys(r, "warn")


def test_a_disk_full_on_purpose_can_have_its_own_limit(monkeypatch):
    """pluto's one Longhorn replica keeps its disk at 81% and doesn't grow (2026-12-01): DISK_LIMITS="pluto=90"."""
    monkeypatch.setattr(C, "DISK_LIMITS", {"pluto": 90})
    lnodes = [lh_node("pluto", 81), lh_node("gpu1", 81)]
    r = checks.run(FakeProbe(lnodes=lnodes))
    assert "lh:disk:pluto:default-disk-1" not in keys(r) and "lh:disk:gpu1:default-disk-1" in keys(r, "warn")
    assert keys(checks.run(FakeProbe(lnodes=[lh_node("pluto", 92)])), "warn") >= {"lh:disk:pluto:default-disk-1"}
    assert "lh:disk:pluto:default-disk-1" in keys(checks.run(FakeProbe(lnodes=[lh_node("pluto", 96)])), "crit")
