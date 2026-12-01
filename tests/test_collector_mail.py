"""lobot-collector's start/stop mails: why it started (clean stop or crash), the crash-loop guard, the all-clear,
and that a mail never holds it up or breaks it. Nothing is sent: SMTP is replaced."""

import asyncio

import pytest

from lobot_collector import notifier as N


@pytest.fixture(autouse=True)
def runs(tmp_path, monkeypatch):
    monkeypatch.setattr(N, "RUNS_FILE", tmp_path / "collector-runs.json")
    monkeypatch.setattr(N, "_commit", lambda: "abc1234 2026-12-01")
    return tmp_path / "collector-runs.json"


def test_first_then_clean_then_crash():
    subj, colour, lines = N.record_start(now=1000)
    assert subj == "Started" and "First start" in lines[0]
    N.record_stop("Signal received")
    subj, colour, lines = N.record_start(now=5000)
    assert colour == "green" and "stopped cleanly" in lines[0] and any("abc1234" in x for x in lines)
    subj, colour, lines = N.record_start(now=9000)                 # no stop since the last start: it crashed
    assert colour == "gold" and "WITHOUT a clean stop" in lines[0]


def test_a_crash_loop_mails_once_then_all_clear():
    mails = [N.record_start(now=t) for t in (100, 115, 130, 145, 160)]   # systemd's 15 s restarts
    assert [m[0] if m else None for m in mails] == ["Started", "Started", "Restarting repeatedly", None, None]
    assert "3 times" in mails[2][2][0]
    steady = N.record_steady()
    assert steady and steady[0] == "Running steadily again"
    assert N.record_steady() is None                              # once
    assert N.record_start(now=5000)[0] == "Started"               # a later restart mails as usual


def test_steady_without_a_loop_says_nothing():
    N.record_start(now=100)
    assert N.record_steady() is None


def test_mail_has_text_and_theme_and_never_raises(monkeypatch):
    sent = []

    class FakeSMTP:
        def __init__(self, host, port, timeout=None):
            assert timeout == N.SMTP_TIMEOUT
        def __enter__(self):
            return self
        def __exit__(self, *a):
            return False
        def send_message(self, msg, to_addrs=None):
            sent.append(msg)

    monkeypatch.setattr(N.smtplib, "SMTP", FakeSMTP)
    monkeypatch.setattr(N, "EMAIL_ENABLED", True)
    N._smtp_send("Started", ["The last run stopped cleanly."], "green")
    msg = sent[0]
    assert msg["Subject"] == "Lobot Collector: Started"
    assert "stopped cleanly" in msg.get_body(("plain",)).get_content()
    assert msg.get_body(("html",)).get_content().lower().startswith("<!doctype html")

    def down(*a, **k):
        raise OSError("SMTP down")

    monkeypatch.setattr(N.smtplib, "SMTP", down)
    N._smtp_send("Started", ["x"], "green")                       # logged, not raised


def test_startup_mail_runs_in_the_background(monkeypatch):
    """The start mail is a task after polling has begun; a slow SMTP doesn't delay anything."""
    gate = asyncio.Event()
    order = []

    async def slow_send(*a, **k):
        order.append("mail started")
        await gate.wait()

    async def go():
        monkeypatch.setattr(N, "_send", slow_send)
        monkeypatch.setattr(N, "START_WINDOW", 0)
        task = asyncio.ensure_future(N.send_startup_email(("Started", "green", ["x"])))
        order.append("polling")
        await asyncio.sleep(0)
        gate.set()
        await task
    asyncio.run(go())
    assert order == ["polling", "mail started"]


def test_the_real_start_mail_goes_out(monkeypatch):
    """The whole path, record_start() to SMTP: the start mail once failed with "unhashable type: 'list'" (its parts
    passed in the wrong order), which a stubbed _send didn't catch (found on lobot, 2026-12-01)."""
    sent = []

    class FakeSMTP:
        def __init__(self, *a, **k):
            pass
        def __enter__(self):
            return self
        def __exit__(self, *a):
            return False
        def send_message(self, msg, to_addrs=None):
            sent.append(msg)

    monkeypatch.setattr(N.smtplib, "SMTP", FakeSMTP)
    monkeypatch.setattr(N, "EMAIL_ENABLED", True)
    errors = []

    def run_mail(mail):           # the all-clear's wait (START_WINDOW) cut to nothing, only while sending
        monkeypatch.setattr(N, "START_WINDOW", 0)
        asyncio.run(N.send_startup_email(mail))
        monkeypatch.setattr(N, "START_WINDOW", 600)

    monkeypatch.setattr(N.logger, "error", lambda *a: errors.append(a))
    run_mail(N.record_start(now=100))
    assert not errors and len(sent) == 1
    assert sent[0]["Subject"] == "Lobot Collector: Started"
    assert "First start" in sent[0].get_body(("plain",)).get_content()
    N.record_start(now=110)
    loop = N.record_start(now=120)                              # a crash loop: its mail, then the all-clear
    sent.clear()
    run_mail(loop)
    assert [m["Subject"] for m in sent] == ["Lobot Collector: Restarting repeatedly",
                                            "Lobot Collector: Running steadily again"]
    asyncio.run(N.send_shutdown_email("Signal received"))
    assert sent[-1]["Subject"] == "Lobot Collector: Stopped" and not errors
