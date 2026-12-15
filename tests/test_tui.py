"""Headless UI tests for lobot-tui (Textual's run_test pilot).

Regression tests for the 2026-11 review fixes: cursor follows the pod/node by
name, double-press confirm tied to its target, background jobs that outlive
lobot-tui, Esc on a running command, raw log text, attached volumes, demo
mode, and the crash log.

They use demo data and never run kubectl: logs, audit and crash files go to a
temp directory, and the log viewer gets a fake `kubectl logs`.
"""

import asyncio
import os
import time

import pytest

pytest.importorskip("textual")

from textual.app import App  # noqa: E402
from textual.content import Content  # noqa: E402
from textual.widgets import RichLog  # noqa: E402

import lobot_tui.app as app_mod  # noqa: E402
import lobot_tui.data.command_log as command_log  # noqa: E402
import lobot_tui.data.job_manager as job_manager  # noqa: E402
import lobot_tui.screens.main_screen as main_screen  # noqa: E402
from lobot_tui.data.collector import ClusterStateUpdated  # noqa: E402
from lobot_tui.data.demo import demo_state  # noqa: E402
from lobot_tui.data.models import ClusterState, NodeInfo, PodInfo  # noqa: E402
from lobot_tui.screens.action_screen import ActionScreen  # noqa: E402
from lobot_tui.screens.logs_screen import LogsScreen  # noqa: E402
from lobot_tui.screens.main_screen import MainScreen  # noqa: E402
from lobot_tui.screens.splash_screen import SplashScreen  # noqa: E402
from lobot_tui.screens.storage_stewardship_screen import StorageStewardshipScreen  # noqa: E402
from lobot_tui.widgets.node_table import NodeTableWidget  # noqa: E402
from lobot_tui.widgets.pod_table import PodTableWidget  # noqa: E402


@pytest.fixture
def sandbox(tmp_path, monkeypatch):
    """Demo data, and every file lobot-tui writes kept under tmp_path."""
    logs = tmp_path / "logs"
    for mod in (app_mod, command_log, job_manager):
        monkeypatch.setattr(mod, "LOG_DIR", logs)
    monkeypatch.setattr(app_mod, "DEV_MODE", True)
    monkeypatch.setattr(main_screen, "DEV_MODE", True)
    monkeypatch.setattr(app_mod, "THEME_FILE", tmp_path / "theme.txt")
    monkeypatch.setattr(main_screen, "NS_FILTERS_FILE", tmp_path / "ns_filters.json")
    # never reach a real cluster from the namespace lookup
    monkeypatch.setattr(main_screen, "_fetch_namespaces", _no_namespaces)
    monkeypatch.setenv("LOBOT_TUI_NO_SPLASH", "1")  # the splash would swallow the first key
    monkeypatch.setattr(job_manager, "JOB_LOCK", tmp_path / "job.lock")  # never the real /run/lock one
    return tmp_path


async def _no_namespaces():
    return main_screen._NAMESPACES_DEFAULT


def _pod(name):
    return PodInfo(name=name, username=name, namespace="jhub", node="n1", resource="r",
                   image="i:t", image_tag="t", cpu_requested=1, ram_requested_gb=1,
                   gpu_requested=0, age="1h", phase="Running")


def _node(name, cpu):
    return NodeInfo(name=name, resource="r", status="Ready", schedulable=True, cpu_allocatable=64,
                    cpu_requested=cpu, ram_allocatable_gb=256, ram_requested_gb=1,
                    gpu_allocatable=0, gpu_requested=0)


def _alive(pid):
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False


def _main(app) -> MainScreen:
    return next(s for s in app.screen_stack if isinstance(s, MainScreen))


class _Tables(App):
    def compose(self):
        yield PodTableWidget(id="pod-table")
        yield NodeTableWidget(id="node-table")


# ── cursor ─────────────────────────────────────────────────────────────────────


async def test_pod_cursor_follows_pod_by_name():
    app = _Tables()
    async with app.run_test(size=(220, 40)) as pilot:
        w = app.query_one(PodTableWidget)
        w.namespace = "all"
        w.post_message(ClusterStateUpdated(ClusterState(pods=[_pod("jupyter-bob"), _pod("jupyter-carol")])))
        await pilot.pause()
        w.query_one("DataTable").move_cursor(row=1)
        await pilot.pause()
        pods = [_pod("jupyter-alice"), _pod("jupyter-bob"), _pod("jupyter-carol")]
        w.post_message(ClusterStateUpdated(ClusterState(pods=pods)))
        await pilot.pause()
        assert w.selected_pod.name == "jupyter-carol"


async def test_node_cursor_follows_node_when_sort_reorders():
    app = _Tables()
    async with app.run_test(size=(220, 40)) as pilot:
        nt = app.query_one(NodeTableWidget)
        nt._sort_col = 4  # CPU: order changes with usage
        nt.post_message(ClusterStateUpdated(ClusterState(nodes=[_node("gpu-a", 10), _node("gpu-b", 20)])))
        await pilot.pause()
        names = [n.name for n, _ in nt._row_entries]
        nt.query_one("DataTable").move_cursor(row=names.index("gpu-a"))
        await pilot.pause()
        nt.post_message(ClusterStateUpdated(ClusterState(nodes=[_node("gpu-a", 30), _node("gpu-b", 20)])))
        await pilot.pause()
        assert nt.selected_node.name == "gpu-a"


# ── double-press confirm ───────────────────────────────────────────────────────


async def test_confirm_is_tied_to_its_target(sandbox):
    app = app_mod.LobotApp()
    async with app.run_test(size=(220, 60)) as pilot:
        await pilot.pause()
        ms = _main(app)
        fired = []
        ms._require_confirm("X", "delete A", lambda: fired.append("A"), target="jhub/A")
        ms._require_confirm("X", "delete B", lambda: fired.append("B"), target="jhub/B")
        assert fired == []  # the selection changed between presses: re-asked, not run
        ms._require_confirm("X", "delete B", lambda: fired.append("B"), target="jhub/B")
        assert fired == ["B"]


async def test_confirm_toast_shows_the_key(sandbox):
    app = app_mod.LobotApp()
    async with app.run_test(size=(220, 60)) as pilot:
        await pilot.pause()
        _main(app)._require_confirm("q", "quit lobot-tui", lambda: None)
        await pilot.pause()
        message = list(app._notifications)[-1].message
        assert "Press [q] again" in Content.from_markup(message).plain


# ── background jobs ────────────────────────────────────────────────────────────


async def test_job_outlives_the_app(sandbox):
    marker = sandbox / "finished"
    script = f"printf 'a\\rprogress 100%%\\n'; echo line2; sleep 2; echo late; touch {marker}"
    app = app_mod.LobotApp()
    async with app.run_test(size=(220, 60)) as pilot:
        await pilot.pause()
        job = app.job_manager.start(app, "fake-pull", ["sh", "-c", script], None)
        await pilot.pause(1.0)
        assert job.output_lines[:2] == ["progress 100%", "line2"]  # \r keeps the last state
        with pytest.raises(RuntimeError):
            app.job_manager.start(app, "second", ["true"], None)
        _main(app).action_quit_app()
        await pilot.pause()
        message = str(list(app._notifications)[-1].message)
        assert "keeps running" in message and str(job.log_path) in message
    # app gone; the job carries on (with a pipe it died of SIGPIPE at "late")
    for _ in range(50):
        if marker.exists():
            break
        await asyncio.sleep(0.1)
    assert marker.exists()
    assert "late" in job.log_path.read_text()
    audit = next((sandbox / "logs").glob("lobot-tui-20*.log")).read_text()
    assert "[started] [" in audit and "(output: " in audit


async def test_kill_stops_the_whole_job_tree(sandbox):
    app = app_mod.LobotApp()
    async with app.run_test(size=(220, 60)) as pilot:
        await pilot.pause()
        job = app.job_manager.start(app, "tree", ["sh", "-c", "sleep 60 & echo child $!; wait"], None)
        await pilot.pause(1.0)
        child = int(job.output_lines[0].split()[1])
        app.job_manager.terminate()
        await pilot.pause(1.0)
        time.sleep(0.3)
        assert not _alive(job._proc.pid) and not _alive(child)


# ── action screen ──────────────────────────────────────────────────────────────


async def test_escape_on_running_command_asks_first_then_stops_tree(sandbox):
    app = app_mod.LobotApp()
    async with app.run_test(size=(220, 60)) as pilot:
        await pilot.pause()
        scr = ActionScreen("drain", ["sh", "-c", "sleep 60 & echo child $!; wait"])
        await app.push_screen(scr)
        await pilot.pause(1.0)
        child = int(scr._output_lines[0].split()[1])
        await pilot.press("escape")
        await pilot.pause(0.3)
        assert app.screen is scr and _alive(scr._proc.pid)
        await pilot.press("escape")
        await pilot.pause(1.0)
        time.sleep(0.3)
        assert app.screen is not scr
        assert not _alive(scr._proc.pid) and not _alive(child)


# ── log viewer ─────────────────────────────────────────────────────────────────


async def test_log_viewer_shows_raw_text(sandbox, monkeypatch):
    real_exec = asyncio.create_subprocess_exec

    async def fake_kubectl(*argv, **kw):
        assert argv[0] == "kubectl"
        lines = "[notice] A new release of pip is available\\nmounted [/opt/conda] ok\\n"
        return await real_exec("printf", lines, **kw)

    monkeypatch.setattr(asyncio, "create_subprocess_exec", fake_kubectl)
    app = app_mod.LobotApp()
    async with app.run_test(size=(220, 60)) as pilot:
        await pilot.pause()
        scr = LogsScreen(demo_state().pods[0])
        await app.push_screen(scr)
        await pilot.pause(1.0)
        text = "\n".join(line.text for line in scr.query_one(RichLog).lines)
        assert "[notice] A new release of pip" in text
        assert "mounted [/opt/conda] ok" in text
        assert scr._stream_done


# ── storage stewardship ───────────────────────────────────────────────────────


async def test_stewardship_refuses_attached_volume(sandbox, monkeypatch):
    app = app_mod.LobotApp()
    async with app.run_test(size=(220, 60)) as pilot:
        await pilot.pause()
        scr = StorageStewardshipScreen()
        monkeypatch.setattr(scr, "_load", _nothing)
        await app.push_screen(scr)
        await pilot.pause()
        row = {"username": "alice", "lab": "-", "pvc": "claim-alice", "namespace": "jhub",
               "pv": "pvc-1", "size": "10GB", "size_bytes": 1, "used": "1GB", "used_bytes": 1,
               "state": "attached", "robustness": "healthy", "last_used": "",
               "idle_label": "active", "sort_key": -1}
        scr._rows = [row]
        scr._rebuild_table()
        await pilot.pause()
        deleted = []
        scr._run_delete = deleted.append
        scr.action_delete_pvc()
        scr.action_delete_pvc()
        assert deleted == []
        row["state"] = "detached"
        scr.action_delete_pvc()
        scr.action_delete_pvc()
        assert deleted == [row]


async def _nothing():
    return None


# ── demo mode and crash log ───────────────────────────────────────────────────


async def test_demo_mode_and_crash_log(sandbox):
    app = app_mod.LobotApp()
    async with app.run_test(size=(220, 60)) as pilot:
        await pilot.pause(0.5)
        ms = _main(app)
        assert len(ms.query_one("#pod-table", PodTableWidget)._all_pods) >= 5
        assert "DEMO DATA" in str(ms.query_one("#top-bar-main").render())

        async def boom():
            raise ValueError("test crash in a worker")

        ms.run_worker(boom())
        await pilot.pause(0.5)
        crash = next((sandbox / "logs").glob("lobot-tui-crash-*.log"))
        assert "test crash in a worker" in crash.read_text()
        assert app.is_running  # a worker error is reported, not fatal


# ── splash ─────────────────────────────────────────────────────────────────────


async def test_splash_shows_then_any_key_skips_to_live_dashboard(sandbox, monkeypatch):
    monkeypatch.delenv("LOBOT_TUI_NO_SPLASH")
    app = app_mod.LobotApp()
    async with app.run_test(size=(220, 60)) as pilot:
        await pilot.pause(0.3)
        assert isinstance(app.screen, SplashScreen)
        await pilot.pause(0.5)
        # the dashboard underneath is already getting data
        assert _main(app).query_one("#pod-table", PodTableWidget)._all_pods
        await pilot.press("q")  # skips the splash; must not count as the first q of quit
        await pilot.pause()
        assert isinstance(app.screen, MainScreen)
        assert _main(app)._pending_key is None
        assert app.is_running


async def test_splash_closes_by_itself(sandbox, monkeypatch):
    monkeypatch.delenv("LOBOT_TUI_NO_SPLASH")
    monkeypatch.setattr(SplashScreen, "PRINT_SECONDS", 0.2)
    monkeypatch.setattr(SplashScreen, "HOLD_SECONDS", 0.2)
    app = app_mod.LobotApp()
    async with app.run_test(size=(220, 60)) as pilot:
        await pilot.pause(0.2)
        assert isinstance(app.screen, SplashScreen)
        for _ in range(60):
            await pilot.pause(0.1)
            if isinstance(app.screen, MainScreen):
                break
        assert isinstance(app.screen, MainScreen)


async def test_no_splash_when_the_terminal_is_too_small(sandbox, monkeypatch):
    monkeypatch.delenv("LOBOT_TUI_NO_SPLASH")
    app = app_mod.LobotApp()
    async with app.run_test(size=(80, 12)) as pilot:
        await pilot.pause(0.3)
        assert isinstance(app.screen, MainScreen)


# ── one background job at a time, across sessions ────────────────────────────


async def test_job_lock_spans_sessions_and_outlives_the_starter(sandbox):
    """Session 1 starts a job and quits; session 2 can't start one until that job ends."""
    app1 = app_mod.LobotApp()
    async with app1.run_test(size=(220, 60)) as pilot:
        await pilot.pause()
        job = app1.job_manager.start(app1, "image-pull", ["sh", "-c", "sleep 2"], None)
        await pilot.pause(0.5)
    # session 1 has quit; its job still runs and still holds the lock
    app2 = app_mod.LobotApp()
    async with app2.run_test(size=(220, 60)) as pilot:
        await pilot.pause()
        holder = app2.job_manager.busy_elsewhere()
        assert holder and holder["title"] == "image-pull" and holder["log"] == str(job.log_path)
        with pytest.raises(job_manager.JobBusy):
            app2.job_manager.start(app2, "image-cleanup", ["true"], None)
        assert not _main(app2)._start_job("image-cleanup", ["true"], None)
        await pilot.pause()
        message = str(list(app2._notifications)[-1].message)
        assert "image-pull is running" in message and "across every lobot-tui session" in message
        for _ in range(40):  # the job ends: the lock is free
            if app2.job_manager.busy_elsewhere() is None:
                break
            await asyncio.sleep(0.1)
        assert app2.job_manager.busy_elsewhere() is None
        app2.job_manager.start(app2, "image-cleanup", ["true"], None)


async def test_own_running_job_is_not_another_sessions(sandbox):
    app = app_mod.LobotApp()
    async with app.run_test(size=(220, 60)) as pilot:
        await pilot.pause()
        app.job_manager.start(app, "apply-config", ["sh", "-c", "sleep 1"], None)
        await pilot.pause(0.3)
        assert app.job_manager.busy_elsewhere() is None
        assert job_manager.other_job()["title"] == "apply-config"  # but it does hold the cluster lock


# ── the browser (web driver: no terminal) ──────────────────────────────────────


async def test_web_mode_refuses_terminal_handoff(sandbox, monkeypatch):
    monkeypatch.setattr(app_mod, "VIA_WEB", True)
    app = app_mod.LobotApp()
    monkeypatch.setattr(app, "open_url", lambda *a, **k: None)
    async with app.run_test(size=(220, 60)) as pilot:
        await pilot.pause(0.5)
        ms = _main(app)
        ms.query_one("#pod-datatable").focus()
        await pilot.pause()
        await pilot.press("x")  # exec into a pod would suspend Textual
        await pilot.pause()
        assert isinstance(app.screen, MainScreen)
        message = str(list(app._notifications)[-1].message)
        assert "isn't available in the browser" in message


def test_audit_names_the_web_user(monkeypatch):
    monkeypatch.setattr(command_log, "WEB_USER", "jsmith")
    assert command_log._who() == "jsmith (web)"


async def test_jobs_are_told_who_started_them(sandbox):
    """The image scripts' mails say "Run by": lobot-tui passes its WHO (as the audit log has it) as LOBOT_RUN_BY."""
    from lobot_tui.data import command_log
    app = app_mod.LobotApp()
    async with app.run_test(size=(220, 60)) as pilot:
        await pilot.pause()
        job = app.job_manager.start(app, "who", ["sh", "-c", "echo \"by=$LOBOT_RUN_BY\""], None)
        await pilot.pause(1.0)
        assert f"by={command_log.WHO}" in job.output_lines


# ── Status bar: Lobot main on GitHub (lobot_github_live) ─────────────────────

def test_status_bar_github_text():
    from lobot_github_live import Commit, FileState, Status
    from lobot_tui.widgets.status_bar import StatusBarWidget

    sha = "a" * 40
    live = Status("o/r", Commit(sha), [FileState("x.yaml", True)], local_head=sha)
    assert "aaaaaaa" in StatusBarWidget._github_text(live)
    assert "✓" in StatusBarWidget._github_text(live)

    stale = Status("o/r", Commit(sha), [FileState("x.yaml", False), FileState("y.yaml", False)], local_head="b" * 40)
    text = StatusBarWidget._github_text(stale)
    assert "catching up (2)" in text and "checkout bbbbbbb" in text
