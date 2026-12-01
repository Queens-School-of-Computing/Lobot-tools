"""lobot-metrics: billing by overlap with the month, Toronto month boundaries, real lab peaks, storage averaged
from PVC snapshots, and the digest (theme, text part, failing loudly). On a throwaway SQLite database; nothing
touches the cluster or sends mail."""

import asyncio
import json
from datetime import datetime, timezone

import pytest

from lobot_metrics import db, reporter
from lobot_metrics.billing import BillingConfig, BillingGroup

UTC = timezone.utc
DEC1 = datetime(2026, 12, 1, 13, 0, tzinfo=UTC)     # when November's digest goes out


@pytest.fixture
def conn(tmp_path):
    path = tmp_path / "m.db"
    db.init_db(path)
    c = db.open_db(path)
    yield c
    c.close()


def session(conn, sid, user, start, end=None, lab="lobot_a40", cpu=4, ram=16, gpu=1, pvc=None):
    dur = (datetime.fromisoformat(end.replace("Z", "+00:00"))
           - datetime.fromisoformat(start.replace("Z", "+00:00"))).total_seconds() if end else None
    conn.execute(
        "INSERT INTO sessions (session_id, username, lab, node, start_time, end_time, duration_seconds, "
        "cpu_requested, ram_requested_gb, gpu_requested, pvc_capacity_gb) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
        (sid, user, lab, "gpu1", start, end, dur, cpu, ram, gpu, pvc))
    conn.commit()


def test_months_run_midnight_to_midnight_toronto():
    assert reporter._month_bounds(2026, 11) == ("2026-11-01T04:00:00Z", "2026-12-01T05:00:00Z")   # EDT, then EST
    assert reporter._month_bounds(2026, 12) == ("2026-12-01T05:00:00Z", "2027-01-01T05:00:00Z")


def test_sessions_spanning_months_are_billed_by_overlap(conn):
    # the old rule (started AND ended in the month) billed none of these three in November
    session(conn, "a", "alice", "2026-10-25T04:00:00Z", "2026-11-05T04:00:00Z", gpu=2)   # Oct -> Nov
    session(conn, "b", "bob", "2026-11-25T05:00:00Z", None, gpu=1)                         # still running
    session(conn, "c", "carol", "2026-09-01T04:00:00Z", None, gpu=4)                       # 3 months and counting
    session(conn, "d", "dave", "2026-11-10T05:00:00Z", "2026-11-10T07:00:00Z", gpu=1)     # inside: as before
    rows = {r["username"]: r for r in reporter.usage_by_user(conn, 2026, 11, now=DEC1)}
    assert rows["alice"]["total_hours"] == 4 * 24 and rows["alice"]["gpu_hours"] == 2 * 4 * 24
    assert rows["bob"]["total_hours"] == 6 * 24 and rows["bob"]["open_sessions"] == 1   # to the month's end
    assert rows["carol"]["total_hours"] == 30 * 24 + 1   # all of November (30 days + the hour clocks went back)
    assert rows["dave"]["total_hours"] == 2


def test_no_hour_is_billed_twice(conn):
    session(conn, "a", "alice", "2026-10-20T04:00:00Z", "2026-12-03T05:00:00Z", gpu=1)
    total = sum(r["total_hours"] for m in ((2026, 10), (2026, 11), (2026, 12))
                for r in reporter.usage_by_user(conn, *m, now=datetime(2026, 12, 20, tzinfo=UTC)))
    assert total == pytest.approx((datetime(2026, 12, 3, 5, tzinfo=UTC)
                                   - datetime(2026, 10, 20, 4, tzinfo=UTC)).total_seconds() / 3600, abs=0.02)


def test_a_running_session_counts_up_to_now_mid_month(conn):
    session(conn, "b", "bob", "2026-12-01T05:00:00Z", None)
    rows = reporter.usage_by_user(conn, 2026, 12, now=datetime(2026, 12, 2, 5, tzinfo=UTC))
    assert rows[0]["total_hours"] == 24


def test_lab_peaks_are_what_was_in_use_at_once(conn):
    session(conn, "a", "alice", "2026-11-02T05:00:00Z", "2026-11-03T05:00:00Z", gpu=2)
    session(conn, "b", "bob", "2026-11-20T05:00:00Z", "2026-11-21T05:00:00Z", gpu=2)
    for ts, used in (("2026-11-02T12:00:00Z", 2), ("2026-11-20T12:00:00Z", 3), ("2026-12-02T12:00:00Z", 8)):
        db.insert_resource_snapshot(conn, ts, "lobot_a40", 64, 10, 256.0, 40.0, 8, used, 2)
    conn.commit()
    lab = reporter.usage_by_lab(conn, 2026, 11, now=DEC1)[0]
    assert lab["lab_peak_gpu"] == 3          # not 2 + 2 = 4 (each user's own peak added up), not December's 8
    billing = BillingConfig(groups={"a40": BillingGroup("a40", "A40 lab", None, labs=["lobot_a40"])})
    g = reporter.usage_by_group(conn, 2026, 11, billing, now=DEC1)[0]
    assert g["user_count"] == 2 and "peak_gpu" not in g


def test_storage_is_averaged_from_snapshots_used_or_not(conn):
    session(conn, "a", "alice", "2026-11-02T05:00:00Z", "2026-11-02T06:00:00Z", pvc=100.0)
    for i, ts in enumerate(("2026-11-05T00:00:00Z", "2026-11-12T00:00:00Z", "2026-11-19T00:00:00Z",
                            "2026-11-26T00:00:00Z")):
        db.insert_pvc_snapshot(conn, ts, "alice", "claim-alice", 100.0)
        if i >= 2:                                           # erin's volume only for the second half
            db.insert_pvc_snapshot(conn, ts, "erin", "claim-erin", 200.0)
    conn.commit()
    rows = {r["username"]: r for r in reporter.storage_by_user(conn, 2026, 11)}
    assert rows["alice"]["pvc_capacity_gb"] == 100 and rows["alice"]["source"] == "snapshots"
    assert rows["erin"]["pvc_capacity_gb"] == 100            # 200 GB for half the month; never logged in
    billing = BillingConfig(groups={"a40": BillingGroup("a40", "A40 lab", None, labs=["lobot_a40"])})
    groups = {g["group"]: g for g in reporter.storage_by_group(conn, 2026, 11, billing)}
    assert groups["a40"]["total_avg_gb"] == 100 and groups["unassigned"]["total_avg_gb"] == 100


def test_storage_before_snapshots_falls_back_to_sessions(conn):
    session(conn, "a", "alice", "2026-10-28T04:00:00Z", "2026-11-02T05:00:00Z", pvc=50.0)
    rows = reporter.storage_by_user(conn, 2026, 11)
    assert rows == [{"username": "alice", "pvc_name": "claim-alice", "lab": "lobot_a40", "pvc_capacity_gb": 50.0,
                     "size_gb": 50.0, "source": "sessions"}]


# ── the digest ──

def test_digest_html_and_text(conn, tmp_path, monkeypatch):
    from lobot_metrics import emailer
    session(conn, "c", "carol", "2026-09-01T04:00:00Z", None, gpu=4)
    sent = {}

    class FakeSMTP:
        def __init__(self, *a, **k):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def send_message(self, msg, to_addrs=None):
            sent["msg"], sent["to"] = msg, to_addrs

    monkeypatch.setattr(emailer.smtplib, "SMTP", FakeSMTP)
    monkeypatch.setattr(emailer.T, "publish", lambda *a: "")
    path = conn.execute("PRAGMA database_list").fetchone()[2]
    emailer.send_monthly_digest(2026, 11, to="x@example.org", db_path=type(tmp_path)(path),
                                billing_path=tmp_path / "none.yaml")
    msg = sent["msg"]
    html = msg.get_body(("html",)).get_content()
    text = msg.get_body(("plain",)).get_content()
    assert html.lower().startswith("<!doctype html") and "carol" in html and "Still running" in html
    assert "carol" in text and "By user" in text and sent["to"] == ["x@example.org"]


def test_a_failed_send_fails_the_run(conn, tmp_path, monkeypatch, capsys):
    from lobot_metrics import cli, emailer

    def boom(*a, **k):
        raise OSError("connection refused")

    monkeypatch.setattr(emailer.smtplib, "SMTP", boom)
    with pytest.raises(emailer.DigestNotSent):
        emailer._smtp_send("x", "<!doctype html>", "x", to="x@example.org")
    monkeypatch.setattr(emailer, "send_monthly_digest",
                        lambda *a, **k: (_ for _ in ()).throw(emailer.DigestNotSent("couldn't send")))
    with pytest.raises(SystemExit) as e:
        cli.main(["send-digest", "--month", "2026-11"])
    assert e.value.code == 1 and "couldn't send" in capsys.readouterr().err


def test_snapshotter_reads_users_pvcs(monkeypatch):
    from lobot_metrics import snapshotter
    pvcs = {"items": [
        {"metadata": {"name": "claim-x-20aanm---d712ab43", "labels": {"hub.jupyter.org/username": "20aanm"}},
         "spec": {"storageClassName": "longhorn"}, "status": {"capacity": {"storage": "100Gi"}}},
        {"metadata": {"name": "claim-bob"}, "spec": {"resources": {"requests": {"storage": "1Ti"}}}},
        {"metadata": {"name": "hub-db-dir"}, "spec": {}, "status": {"capacity": {"storage": "1Gi"}}},
    ]}

    async def fake_kubectl(*args):
        return json.dumps(pvcs), "", 0

    monkeypatch.setattr(snapshotter, "_run_kubectl", fake_kubectl)
    got = asyncio.run(snapshotter.PeriodicSnapshotter(None, None)._fetch_pvcs())
    assert got == [("20aanm", "claim-x-20aanm---d712ab43", 100.0, "longhorn"), ("bob", "claim-bob", 1024.0, None)]


@pytest.fixture
def digest(conn, tmp_path, monkeypatch):
    """send_monthly_digest on the test database, with the mail and socdocs recorded instead of sent."""
    from lobot_metrics import emailer
    calls = {"mail": [], "publish": []}
    monkeypatch.setattr(emailer, "_smtp_send", lambda subj, html, text, to=None: calls["mail"].append(subj))
    monkeypatch.setattr(emailer.T, "publish", lambda subj, html, target, key: calls["publish"].append(subj) or
                        calls.get("why", ""))
    path = type(tmp_path)(conn.execute("PRAGMA database_list").fetchone()[2])

    def run(**kw):
        emailer.send_monthly_digest(2026, 11, db_path=path, billing_path=tmp_path / "none.yaml", **kw)
    run.calls = calls
    return run


def test_the_standard_digest_goes_to_socdocs(digest):
    digest()
    assert digest.calls["mail"] == ["Monthly Usage Report — 2026-11"]
    assert digest.calls["publish"] == ["Lobot usage, November 2026"]


def test_a_lab_or_group_digest_stays_mail_only(digest):
    digest(lab="quarrglab", to="prof@example.org")
    digest(group="bamlab")
    assert len(digest.calls["mail"]) == 2 and digest.calls["publish"] == []


def test_publish_only_and_no_publish(digest):
    digest(mail=False)
    assert digest.calls["mail"] == [] and len(digest.calls["publish"]) == 1
    digest(publish=False)
    assert len(digest.calls["mail"]) == 1 and len(digest.calls["publish"]) == 1


def test_a_failed_publish_still_mails_but_fails_the_run(digest):
    from lobot_metrics import emailer
    digest.calls["why"] = "not published: no key /home/croot/.ssh/socdocs-reports-metrics"
    with pytest.raises(emailer.DigestNotSent, match="socdocs: not published: no key"):
        digest()
    assert len(digest.calls["mail"]) == 1
