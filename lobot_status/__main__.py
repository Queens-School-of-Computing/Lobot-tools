"""lobot-status: the GPU cluster's hourly status. See LOBOT-STATUS.md.

    python3 -m lobot_status              what the timer runs: the checks, mail if a problem started or cleared,
                                         Zabbix's file, and the report to socdocs (the whole day's in DAILY_HOUR,
                                         "so far today" otherwise)
    python3 -m lobot_status --dry-run    the checks and what would be mailed; changes nothing, sends nothing
    python3 -m lobot_status --html       print the report's HTML (also changes nothing)
    python3 -m lobot_status --daily      send the whole day's report now (--hourly: a "so far today" one)
    python3 -m lobot_status --test-mail  mail the open problems now, to check the mail gets through
"""

from __future__ import annotations

import argparse
import copy
import fcntl
import sys

from . import checks
from . import config as C
from . import qsc_theme as T
from . import report as R
from .state import Change, State


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="lobot-status", description="The GPU cluster's hourly status.")
    g = ap.add_mutually_exclusive_group()
    g.add_argument("--daily", action="store_true", help="send the whole day's report, whatever the hour")
    g.add_argument("--hourly", action="store_true", help="send a 'so far today' report, whatever the hour")
    ap.add_argument("--dry-run", action="store_true", help="check and show; change nothing, send nothing")
    ap.add_argument("--html", action="store_true", help="print the report's HTML; change nothing, send nothing")
    ap.add_argument("--no-mail", action="store_true", help="don't mail")
    ap.add_argument("--no-publish", action="store_true", help="don't send the report to socdocs")
    ap.add_argument("--test-mail", action="store_true", help="mail the open problems now (checks the mail works)")
    a = ap.parse_args(argv)
    look_only = a.dry_run or a.html

    lock = None
    if not look_only:
        try:
            C.STATE_DIR.mkdir(parents=True, exist_ok=True)
            lock = open(C.STATE_DIR / "run.lock", "w")
        except PermissionError:
            print(f"lobot-status: can't write {C.STATE_DIR}. The service has systemd make it; for a run by hand first:\n"
                  f"  sudo install -d -o $USER -g $USER -m 0755 {C.STATE_DIR}", file=sys.stderr)
            return 1
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            print("lobot-status: another run is still going; skipped", file=sys.stderr)
            return 0

    probe = checks.Probe()
    now = probe.now()
    r = checks.run(probe)
    st = State.load()
    if look_only:
        st = copy.deepcopy(st)
    changes = st.update(r.findings, now)
    daily = a.daily or (not a.hourly and now.astimezone().hour == C.DAILY_HOUR)
    subject = R.subject(r, st, daily, now)
    html_out = R.report_html(r, st, daily, now)

    if a.html:
        print(html_out)
        return 0
    if a.dry_run:
        print(subject)
        for f in r.findings:
            print(f"  {f.sev:5} {f.area:15} {f.text}" + (f"  (grace {f.grace} min)" if f.grace else ""))
        for c in changes:
            print(f"  would mail: {c.kind} {c.text}")
        print(f"  would send the {'day' if daily else 'so far today'} report to {C.PUBLISH}")
        return 0

    rc = 0
    try:
        R.write_json(C.STATE_DIR / "zabbix.json", R.zabbix_json(r, st, now))
    except OSError as ex:
        print(f"lobot-status: couldn't write zabbix.json: {ex}", file=sys.stderr)
        rc = 1
    if a.test_mail and not changes:
        changes = [Change("started", k, o["area"], o["sev"], o["text"], o["first"]) for k, o in st.active().items()] \
            or [Change("cleared", "test", "Cluster", "warn", "Test mail from lobot-status: all well", now.isoformat())]
    if changes and C.MAIL and C.MAIL_TO and not a.no_mail:
        s, text, h = R.mail(changes, r, st, now)
        try:
            T.send(s, text, h, C.MAIL_TO, C.MAIL_FROM, C.SMTP)
            print(f"mailed: {s}")
        except Exception as ex:  # noqa: BLE001  (the report still goes; the run fails so systemd shows it)
            print(f"lobot-status: couldn't mail: {ex}", file=sys.stderr)
            rc = 1
    st.save()
    if not a.no_publish and C.PUBLISH.lower() != "none":
        why = T.publish(subject if daily else f"--partial {subject}", html_out, C.PUBLISH, C.PUBLISH_KEY)
        if why:
            print(f"lobot-status: {why}", file=sys.stderr)
            rc = 1
        else:
            print(f"published: {subject}")
    for f in r.findings:
        if f.sev != "note":
            print(f"{f.sev}: [{f.area}] {f.text}")
    return rc


if __name__ == "__main__":
    sys.exit(main())
