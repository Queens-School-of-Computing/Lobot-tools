# lobot-tui in a browser: socdocs' files

lobot-tui at **https://newsocdocs.cs.queensu.ca/lobot-tui/**, built the same way as dns-tui's and kea-tui's web
consoles (qsc-dns and qsc-kea-dhcp repos, `web/`): textual-serve on socdocs behind Apache's sign-in, one lobot-tui
over ssh per browser tab. Setup, checks and troubleshooting: `LOBOT-TUI-WEB.md` (and `.html`) at the repo root.
This folder holds socdocs' files:

| Here | Installed on socdocs |
|---|---|
| `lobot-tui-web` | `/usr/local/lib/lobot-tui-web/lobot-tui-web`: textual-serve, one lobot-tui over ssh per browser tab; `/` (prod), `/prod/`, `/dev/` |
| `templates/app_index.html` | `/usr/local/lib/lobot-tui-web/templates/app_index.html`: textual-serve 1.1.3's page, plus keyboard focus, and the phone viewport, swipe and keyboard handling (as kea-tui's) |
| `lobot-tui-web.service` | `/etc/systemd/system/lobot-tui-web.service` |
| `apache-lobot-tui.conf` | `/etc/apache2/lobot-tui-web.conf`: the sign-in, the allowed names, the proxy |
| `login/index.html` | `/usr/local/share/lobot-tui-web/login/index.html`: the sign-in page |
| `denied/index.html` | `/usr/local/share/lobot-tui-web/denied/index.html`: "not with a name that's allowed in lobot-tui" |

The control planes' half is `lobot-tui-web-shell` at the repo root (the forced command), which comes with
`git pull` in `/opt/Lobot/tools`.
