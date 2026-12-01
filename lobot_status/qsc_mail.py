"""qsc_mail: the HTML of the Lobot tools' mails, in the QSC report theme (the same look as lobot-status and the DNS,
Kea and mail reports). image-pull.sh, image-cleanup.sh and auto-pull-images.sh call it to make their mail's body;
if it fails they fall back to their own plain one, so a mail always goes out. Standard library only.

    python3 -m lobot_status.qsc_mail log --title T --status success|failure|dryrun --script NAME [--run-by WHO]
        < run.log
        a run's log: a banner (green, red or gold), the run's SUMMARY section first ("Result"), then the whole log,
        its lines coloured by their marks
    python3 -m lobot_status.qsc_mail notice --title T --para TEXT ... --item TEXT ...
        a short notice for users (auto-pull's "image updated"): paragraphs, then a list
"""

from __future__ import annotations

import argparse
import datetime as dt
import re
import socket
import sys

from . import qsc_theme as T

AMBER = "#9a6700"
LEAD = re.compile(r"^[^\w(\[]+")          # a leading emoji and spaces ("✅ Completed Successfully")


def _colour(line: str) -> tuple[str, bool]:
    """(colour, bold) for a log line, from the marks the scripts already print."""
    s = line.strip()
    if "❌" in s or re.search(r"\b(FAILED|ERROR)\b", s):
        return T.RED, True
    if "⚠" in s or "TIMED OUT" in s:
        return AMBER, True
    if s.startswith("===") or s.startswith("STEP ") or s.startswith("SUMMARY"):
        return T.BLUE, True
    if "✅" in s or "🎉" in s:
        return T.GREEN, False
    if "⏭" in s:
        return T.MUTED, False
    return T.INK, False


def log_rows(text: str) -> str:
    lines = [ln.rstrip() for ln in text.splitlines()]
    while lines and not lines[-1].strip():
        lines.pop()
    out = ""
    for ln in lines:
        if set(ln.strip()) <= set("=-─"):          # the scripts' ===== rules: the theme draws its own
            if ln.strip():
                continue
        colour, bold = _colour(ln)
        out += (f'<div style="{T.MONO};font-size:12px;color:{colour};{"font-weight:700;" if bold else ""}'
                f'white-space:pre-wrap;word-wrap:break-word;overflow-wrap:anywhere;line-height:1.45">'
                f'{T.e(ln) or "&nbsp;"}</div>')
    return (f'<tr><td style="padding:14px 24px 0"><table role="presentation" cellpadding="0" cellspacing="0" '
            f'width="100%" style="background:{T.BG};border:1px solid {T.LINE}"><tr><td style="padding:10px 14px">'
            f'{out}</td></tr></table></td></tr>')


SUMMARY_RE = re.compile(r"^\s*(DRY RUN )?SUMMARY\b")


def summary_part(text: str) -> str:
    """The run's own SUMMARY section to the end (the result, node timings, the last word), or "" if it has none
    (a run that stopped early)."""
    lines = text.splitlines()
    starts = [i for i, ln in enumerate(lines) if SUMMARY_RE.match(ln)]
    return "\n".join(lines[starts[-1]:]) if starts else ""


def log_mail(title: str, status: str, script: str, text: str, run_by: str = "") -> str:
    host = socket.getfqdn()
    colour = {"success": T.GREEN, "failure": T.RED, "dryrun": T.GOLD}.get(status, T.BLUE)
    clean = LEAD.sub("", title).strip() or title
    who = f" · run by {run_by}" if run_by else ""
    summary = summary_part(text)
    rows = (T.h2("Result") + log_rows(summary) + T.h2("Full log") + log_rows(text)) if summary else log_rows(text)
    return T.page(clean, f"{script} on {host}{who} · {dt.datetime.now().astimezone():%A %d %B %Y, %H:%M}",
                  rows, [f"{script} on {host} (Lobot-tools){who}. The full log is in /opt/Lobot/logs/."],
                  attention={"success": "Succeeded", "failure": "Had errors", "dryrun": "Dry run: nothing changed"}
                  .get(status, status) + f" · {host.split('.')[0]}", attention_colour=colour)


def notice_mail(title: str, paras: list[str], items: list[str]) -> str:
    rows = "".join(T.para(p) for p in paras)
    if items:
        rows += "".join(T.mono(i) for i in items)
    clean = LEAD.sub("", title).strip() or title
    return T.page(clean, f"Lobot GPU cluster · {dt.datetime.now().astimezone():%A %d %B %Y}", rows,
                  ["Sent by the Lobot GPU cluster, School of Computing, Queen's University."])


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="qsc_mail")
    sub = ap.add_subparsers(dest="kind", required=True)
    lg = sub.add_parser("log")
    lg.add_argument("--title", required=True)
    lg.add_argument("--status", default="success")
    lg.add_argument("--script", required=True)
    lg.add_argument("--run-by", default="")
    no = sub.add_parser("notice")
    no.add_argument("--title", required=True)
    no.add_argument("--para", action="append", default=[])
    no.add_argument("--item", action="append", default=[])
    a = ap.parse_args(argv)
    if a.kind == "log":
        sys.stdout.write(log_mail(a.title, a.status, a.script, sys.stdin.read(), a.run_by))
    else:
        sys.stdout.write(notice_mail(a.title, a.para, a.item))
    return 0


if __name__ == "__main__":
    sys.exit(main())
