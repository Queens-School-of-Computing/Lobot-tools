"""qsc_theme: HTML in the QSC report theme (Queen's Blue #002452, Gold #fabd0f, Red #b90e31), the mail sender and
the socdocs publisher. Inline styles and tables only, so it renders in Outlook, with the light colours pinned for
dark mode.

A copy of qsc-dns's tui/dns_mail.py (itself a copy of qsc-kea-dhcp's tui/kea_mail.py): the building blocks,
send() and publish(), unchanged but for one thing: publish() puts "--" before the host, because ssh takes a command
starting with "--" (lobot-status's hourly "--partial …") as its own option. Only dns-alert's part is left out. Keep it in step when the theme changes, so
lobot-status's report looks like the others on socdocs' Reports page.
"""
from __future__ import annotations

import datetime as dt
import html
import os
import re
import smtplib
import subprocess
from email.message import EmailMessage
from urllib.parse import urlparse

BLUE, GOLD, RED, GREEN = "#002452", "#fabd0f", "#b90e31", "#008700"
INK, MUTED, LINE, BG = "#1f2328", "#57606a", "#d0d7de", "#f6f8fa"
SKY, GREY = "#5b8bd0", "#8c959f"
FONT = "font-family:Segoe UI,Helvetica,Arial,sans-serif"
MONO = "font-family:Menlo,Consolas,monospace"
SEV = {"ok": GREEN, "info": BLUE, "warn": GOLD, "crit": RED}


def e(s) -> str:
    return html.escape(str(s if s is not None else ""), quote=True)


# ── building blocks: each returns <tr> rows for the 900 px page table ──
def h2(text: str) -> str:
    return (f'<tr><td style="padding:22px 24px 6px;{FONT};font-size:15px;font-weight:700;color:{BLUE};'
            f'border-bottom:2px solid {GOLD}">{e(text)}</td></tr>')


def note(text: str, raw: bool = False) -> str:
    return (f'<tr><td style="padding:6px 24px 0;{FONT};font-size:12px;color:{MUTED}">'
            f'{text if raw else e(text)}</td></tr>')


def para(text: str, raw: bool = False) -> str:
    return (f'<tr><td style="padding:8px 24px 0;{FONT};font-size:13px;color:{INK};line-height:1.5">'
            f'{text if raw else e(text)}</td></tr>')


def mono(text: str) -> str:
    return (f'<tr><td style="padding:1px 24px 0 36px;{MONO};font-size:12px;color:{INK};white-space:pre-wrap;'
            f'word-wrap:break-word;overflow-wrap:anywhere">{e(text)}</td></tr>')


def tiles(items: list) -> str:
    """items: (label, value, colour); three to a row."""
    out = ""
    for i in range(0, len(items), 3):
        row = items[i:i + 3]
        cells = "".join(
            f'<td width="33%" valign="top" style="padding:6px"><table role="presentation" cellpadding="0" '
            f'cellspacing="0" width="100%" style="border:1px solid {LINE};border-top:4px solid {c};background:#fff">'
            f'<tr><td style="padding:10px 12px;{FONT}"><div style="font-size:24px;font-weight:700;color:{INK}">'
            f'{e(v)}</div><div style="font-size:12px;color:{MUTED};text-transform:uppercase;letter-spacing:.04em">'
            f'{e(lab)}</div></td></tr></table></td>' for lab, v, c in row)
        cells += '<td width="33%" style="padding:6px">&nbsp;</td>' * (3 - len(row))
        out += (f'<tr><td style="padding:{"18px" if not i else "0"} 18px 0"><table role="presentation" '
                f'cellpadding="0" cellspacing="0" width="100%"><tr>{cells}</tr></table></td></tr>')
    return out


def worth_a_look(groups: list) -> str:
    """groups: (heading, [item, ...]); empty = "Nothing unusual." Items are plain text, shown monospace."""
    if groups:
        inner = "".join(
            f'<div style="padding:8px 0 2px;font-weight:600">{e(g)}</div>'
            + "".join(f'<div style="padding:2px 0 2px 18px;{MONO};font-size:12px;white-space:pre-wrap">{e(x)}</div>'
                      for x in items)
            for g, items in groups)
    else:
        inner = f'<div style="color:{GREEN};font-weight:600">Nothing unusual.</div>'
    return (f'<tr><td style="padding:18px 24px 0"><table role="presentation" cellpadding="0" cellspacing="0" '
            f'width="100%" style="background:#fff8e1;border-left:4px solid {GOLD if groups else GREEN}"><tr>'
            f'<td style="padding:10px 14px;{FONT};font-size:13px;color:{INK}">'
            f'<div style="font-weight:700;color:{BLUE};padding-bottom:4px">Worth a look</div>{inner}'
            f'</td></tr></table></td></tr>')


def table(headers: list, rows: list, mono_cols: tuple = (), widths: tuple = (), nowrap_cols: tuple = ()) -> str:
    """rows: lists of cells; a cell is text, or (text, colour) for a coloured, bold cell."""
    if not rows:
        return ""
    th = "".join(f'<td style="padding:6px 10px 4px 0;{FONT};font-size:11px;color:{MUTED};text-transform:uppercase;'
                 f'letter-spacing:.04em;border-bottom:1px solid {LINE}"'
                 f'{f" width={chr(34)}{widths[i]}{chr(34)}" if i < len(widths) and widths[i] else ""}>{e(h)}</td>'
                 for i, h in enumerate(headers))
    body = ""
    for r in rows:
        cells = ""
        for i, c in enumerate(r):
            colour, weight = INK, ""
            if isinstance(c, tuple):
                c, colour = c
                weight = "font-weight:600;"
            fam = f"{MONO};font-size:11px" if i in mono_cols else f"{FONT};font-size:12px"
            if i in nowrap_cols:
                fam += ";white-space:nowrap"
            cells += (f'<td valign="top" style="padding:3px 10px 3px 0;border-bottom:1px solid {BG};{fam};'
                      f'color:{colour};{weight}word-wrap:break-word;overflow-wrap:anywhere">{e(c)}</td>')
        body += f"<tr>{cells}</tr>"
    return (f'<tr><td style="padding:8px 24px 0"><table role="presentation" cellpadding="0" cellspacing="0" '
            f'width="100%"><tr>{th}</tr>{body}</table></td></tr>')


def bar_rows(items: list) -> str:
    """items: (label, used, total, colour, detail): a labelled horizontal bar each (pool use)."""
    body = ""
    for label, used, total, colour, detail in items:
        pct = 0 if not total else min(100, round(100 * used / total))
        fill = (f'<td width="{pct}%" style="background:{colour};height:12px;font-size:0;line-height:0">&nbsp;</td>'
                if pct else "")
        rest = (f'<td style="background:{BG};height:12px;font-size:0;line-height:0">&nbsp;</td>'
                if pct < 100 else "")
        body += (f'<tr><td valign="middle" style="padding:4px 10px 4px 0;{FONT};font-size:12px;color:{INK};'
                 f'font-weight:600;white-space:nowrap;border-bottom:1px solid {BG}">{e(label)}</td>'
                 f'<td valign="middle" style="padding:4px 10px 4px 0;width:40%;border-bottom:1px solid {BG}">'
                 f'<table role="presentation" cellpadding="0" cellspacing="0" width="100%"><tr>{fill}{rest}</tr>'
                 f'</table></td><td valign="middle" style="padding:4px 10px 4px 0;{FONT};font-size:12px;'
                 f'color:{INK};white-space:nowrap;border-bottom:1px solid {BG};text-align:right">'
                 f'<b>{used}</b> / {total}</td><td valign="middle" style="padding:4px 0;{FONT};font-size:12px;'
                 f'color:{MUTED};border-bottom:1px solid {BG}">{e(detail)}</td></tr>')
    return (f'<tr><td style="padding:8px 24px 0"><table role="presentation" cellpadding="0" cellspacing="0" '
            f'width="100%">{body}</table></td></tr>')


def banner(text: str, colour: str = RED, ink: str = "#fff") -> str:
    return (f'<tr><td style="background:{colour};color:{ink};padding:10px 24px;{FONT};font-size:14px;'
            f'font-weight:700">{e(text)}</td></tr>')


def page(title: str, subtitle: str, rows: str, footer: list, attention: str = "",
         attention_colour: str = RED) -> str:
    """The whole message: blue header with the gold/red rule, optional attention banner, the rows, footer."""
    h = (f'<!doctype html><html><head><meta charset="utf-8"><meta name="viewport" content="width=device-width">'
         f'<meta name="color-scheme" content="light only"><meta name="supported-color-schemes" content="light only">'
         f'</head><body style="margin:0;padding:0;background-color:{BG};color:{INK}"><table role="presentation" '
         f'cellpadding="0" cellspacing="0" width="100%" style="background:{BG}"><tr><td align="center" '
         f'style="padding:16px 8px"><table role="presentation" cellpadding="0" cellspacing="0" width="900" '
         f'style="max-width:900px;width:100%;background:#fff;border:1px solid {LINE}">'
         f'<tr><td style="background:{BLUE};padding:18px 24px;{FONT}"><div style="color:#fff;font-size:20px;'
         f'font-weight:700">{e(title)}</div><div style="color:#c9d4e3;font-size:13px;padding-top:4px">'
         f'{e(subtitle)}</div></td></tr>'
         f'<tr><td style="padding:0;font-size:0;line-height:0"><table role="presentation" cellpadding="0" '
         f'cellspacing="0" width="100%"><tr><td width="50%" style="background:{GOLD};height:5px">&nbsp;</td>'
         f'<td width="50%" style="background:{RED};height:5px">&nbsp;</td></tr></table></td></tr>')
    if attention:
        h += banner(attention, attention_colour, INK if attention_colour == GOLD else "#fff")
    h += rows
    h += (f'<tr><td style="padding:24px 24px 18px;{FONT};font-size:12px;color:{MUTED};border-top:1px solid {LINE}">'
          + "<br>".join(e(x) for x in footer) + '</td></tr>'
          f'<tr><td style="padding:0;font-size:0;line-height:0"><table role="presentation" cellpadding="0" '
          f'cellspacing="0" width="100%"><tr><td style="background:{BLUE};height:6px">&nbsp;</td></tr></table>'
          f'</td></tr></table></td></tr></table></body></html>')
    return pin_light(h)


def pin_light(h: str) -> str:
    """Dark mode: Outlook (new/web) recolours messages and tags what it changed with data-ogsc (text) and
    data-ogsb (background). Give every coloured element a class and pin the light colours back with those
    attributes; the same rules apply to clients that honour prefers-color-scheme. (As in mail-report.sh.)"""
    bgs, fgs = set(), set()

    def full(x):
        x = x.lower()
        return "#" + "".join(c * 2 for c in x[1:]) if len(x) == 4 else x

    def tag(m):
        t, attrs, st = m.group(1), m.group(2), m.group(3)
        cls = []
        b = re.search(r"(?:^|;)background:(#[0-9a-fA-F]{3,6})", st)
        if b:
            bgs.add(full(b.group(1)))
            cls.append("arb-" + full(b.group(1))[1:])
        c = re.search(r"(?:^|;)color:(#[0-9a-fA-F]{3,6})", st)
        if c:
            fgs.add(full(c.group(1)))
            cls.append("art-" + full(c.group(1))[1:])
        return f'<{t}{attrs}{" class=" + chr(34) + " ".join(cls) + chr(34) if cls else ""} style="{st}"'

    h = re.sub(r'<(td|table|div)\b([^>]*?) style="([^"]*)"', tag, h)
    css = "".join(f"[data-ogsb] .arb-{k[1:]},[data-ogsb].arb-{k[1:]}{{background-color:{k} !important;"
                  f"background-image:none !important}}" for k in sorted(bgs))
    css += "".join(f"[data-ogsc] .art-{k[1:]},[data-ogsc].art-{k[1:]}{{color:{k} !important}}" for k in sorted(fgs))
    mq = "".join(f".arb-{k[1:]}{{background-color:{k} !important}}" for k in sorted(bgs))
    mq += "".join(f".art-{k[1:]}{{color:{k} !important}}" for k in sorted(fgs))
    return h.replace("</head>", '<style type="text/css">:root{color-scheme:light only;supported-color-schemes:'
                                f'light only}}{css}@media (prefers-color-scheme:dark){{{mq}}}</style></head>', 1)


# ── sending ──
def send(subject: str, text: str, html_body: str, rcpts: list, sender: str, smtp_url: str) -> None:
    msg = EmailMessage()
    msg["Subject"], msg["From"], msg["To"] = subject, sender, ", ".join(rcpts)
    msg["Date"] = dt.datetime.now().astimezone().strftime("%a, %d %b %Y %H:%M:%S %z")
    msg.set_content(text, cte="quoted-printable")
    msg.add_alternative(html_body, subtype="html", cte="base64")   # short lines: SMTP splits lines over ~990 chars
    u = urlparse(smtp_url if "://" in smtp_url else "smtp://" + smtp_url)
    with smtplib.SMTP(u.hostname or "localhost", u.port or 25, timeout=30) as s:
        s.send_message(msg, from_addr=sender, to_addrs=rcpts)


# ── publishing: a copy on socdocs' Reports page (/inventory/reports/) ──
def publish(subject: str, html_body: str, target: str, key: str) -> str:
    """Send the report's HTML to socdocs over ssh. The key's forced command there is `report-put NAME`, so
    the key decides which report this is; the subject goes as the command line (report-put takes it as text).
    Returns "" if it worked, else why not: publishing never fails the report."""
    if not target:
        return "not published: no target set"
    if not os.path.exists(key):
        return f"not published: no key {key}"
    try:
        p = subprocess.run(["ssh", "-i", key, "-o", "BatchMode=yes", "-o", "ConnectTimeout=15",
                            "-o", "IdentitiesOnly=yes", "--", target, subject.replace("\n", " ")],
                           input=html_body.encode(), capture_output=True, timeout=120)
    except (OSError, subprocess.TimeoutExpired) as ex:
        return f"not published: {ex}"
    if p.returncode != 0:
        return f"not published (exit {p.returncode}): {p.stderr.decode(errors='replace').strip()[:300]}"
    return ""


