# lobot-tui in a browser

lobot-tui, with everything it does, at **https://newsocdocs.cs.queensu.ca/lobot-tui/**, for the tech staff. Nothing
is re-implemented: the same lobot-tui runs on the cluster's control plane, as croot, and its screen is drawn in the
browser. It's built exactly like dns-tui's and kea-tui's web consoles on socdocs (qsc-dns and qsc-kea-dhcp repos),
with its own sign-in, addresses and secrets.

It is **not** part of the public JupyterHub site (https://lobot.cs.queensu.ca, GitHub sign-in): it's served from
socdocs, behind socdocs' sign-in, like the other internal tools.

| Address | Opens |
|---|---|
| `/lobot-tui/` | **prod**, `lobot.cs.queensu.ca`. Never falls back to dev, even if prod doesn't answer: an action meant for prod mustn't land on dev. |
| `/lobot-tui/prod/` | prod, explicitly |
| `/lobot-tui/dev/` | `lobot-dev.cs.queensu.ca` |

## How it works

```
browser ──https──▶ socdocs Apache: sign-in form (mod_auth_form) + allowed names
        ──────────▶ lobot-tui-web (textual-serve, 127.0.0.1:8022)
        ──ssh, key with a forced command──▶ lobot / lobot-dev: lobot-tui-web-shell "<name> <cols> <rows>"
        ──sudo -u croot──▶ lobot-tui (Textual's web driver: the screen goes back over the same ssh)
```

- **Signing in** is a form on the page, checked against socdocs' own users (`/var/www_private/.htpasswd-soc`),
  from any address, and only for the allowed names (below). A session cookie (encrypted, https only, not readable by
  scripts) keeps you signed in; it lapses after 8 hours without use.
- **Quitting lobot-tui** (`q q`) signs out and goes back to the sign-in page. So does
  https://newsocdocs.cs.queensu.ca/lobot-tui-login/logout.
- **The name** you signed in with is the lobot-tui user in the audit log (`/opt/Lobot/logs/lobot-tui-YYYY-MM-DD.log`
  on the control plane): `[aaron (web)]`. (Over ssh as croot, it's `croot@<your address>`.)
- **Closing the tab** ends that lobot-tui. A background job it started keeps running to the end (jobs never depend
  on the lobot-tui that started them); its output is in its `lobot-tui-job-…` log file.
- **One background job at a time on the cluster,** browser or ssh: image-pull, image-cleanup, apply-config,
  sync-groups, hub upgrade and generate-resource are refused while another session's job runs, with who started it,
  when, and where its output is. The dashboard's hint bar shows another session's job while it runs.
- **Not in the browser:** anything that hands the terminal to another program: `x` (exec into a pod), and `t` (view
  in the raw terminal) on the log, describe and jobs screens. They say so; use ssh for those. `s` (save) still works.

## Who can use it

Any address, but only these socdocs sign-in names, set in one line, `Define LOBOT_TUI_USERS`, at the top of
`/etc/apache2/lobot-tui-web.conf` on socdocs:

```
bhall doug aaron zack sjw3 sjw lkelly jmzen
```

The same list as dns-tui's and kea-tui's. The shared accounts in `.htpasswd-soc` (sysstaff, rootnt, rootwin) are left
out: the audit log wouldn't say who it was. Any other name signs in, then gets "not with a name that's allowed in
lobot-tui". Remember that lobot-tui can drain nodes, delete pods and volumes, and run helm upgrade.

To change it, edit that line, then `apachectl configtest && systemctl reload apache2`, and make the same change in the
Lobot-tools repo (`web/apache-lobot-tui.conf`).

## Who used it

On the control plane:

```sh
grep -h '(web)' /opt/Lobot/logs/lobot-tui-*.log | tail -20     # started, quit, every command, with the name
sudo journalctl -t lobot-tui-web --since today                 # the wrapper: one line per session
```

On socdocs: `journalctl -u lobot-tui-web` (`lobot-tui on prod (lobot.cs.queensu.ca) for <name> (<w>x<h>)` per
connection), and Apache's access log for `/lobot-tui/` requests.

## What's where

**On socdocs:**

| What | Where |
|---|---|
| The service | `lobot-tui-web.service`, `/usr/local/lib/lobot-tui-web/lobot-tui-web` (+ `templates/app_index.html`: textual-serve's page, plus keyboard focus and phone handling) |
| Its settings | `/etc/lobot-tui-web.conf` (the public address, port 8022) |
| Its Python | `/opt/lobot-tui-web/.venv`, textual-serve **1.1.3** (pinned: lobot-tui-web replaces its connection handler) |
| Its key to the control planes, their host keys, the shared secret | `/etc/lobot-tui-web/` (`id_ed25519` is 0600 lobottuiweb; the rest 0640 root:lobottuiweb) |
| Apache: the sign-in, the proxy | `/etc/apache2/lobot-tui-web.conf`, included at the end of the HTTPS site in `/etc/apache2/sites-available/000-default.conf` |
| Apache's secrets (root-only, 0600) | `/etc/apache2/lobot-tui-web-key.conf` (the shared secret), `/etc/apache2/lobot-tui-session-key.conf` (encrypts the session cookie) |
| The sign-in page | `/usr/local/share/lobot-tui-web/login/index.html` |
| The "not with a name that's allowed" page | `/usr/local/share/lobot-tui-web/denied/index.html`, served at `/lobot-tui-denied/` |

**On each control plane (lobot, lobot-dev):**

| What | Where |
|---|---|
| The wrapper (forced command) | `/opt/Lobot/tools/lobot-tui-web-shell` (Lobot-tools repo: comes with `git pull`) |
| The account socdocs logs in as | `lobottui-web`; its key in `/var/lib/lobottui-web/.ssh/authorized_keys` (`from="130.15.1.91",restrict,command=…`) |
| What it may run | `/etc/sudoers.d/lobottui-web`: only `lobot-tui-web-shell --run *`, as croot |
| The job lock | `/run/lock/lobot-tui-job.lock` (who started the running job, as JSON) |

The sources are in the Lobot-tools repo: `web/` (socdocs' files) and `lobot-tui-web-shell`.

## Checks

- From any machine: `/lobot-tui` (with or without the slash) shows the sign-in page; a wrong password comes back
  with "didn't match"; the right one shows the dashboard, with the key hints, and keys work without a click.
- The top bar says **PROD** at `/lobot-tui/` and `/lobot-tui/prod/`, **DEV** at `/lobot-tui/dev/`.
- The audit log on the control plane says `[<name> (web)] lobot-tui started (web)`.
- Signed in as a socdocs name that isn't in `LOBOT_TUI_USERS`: the page "not with a name that's allowed in
  lobot-tui" (still a 403).
- `x` on a pod says it isn't available in the browser.
- With a job running in an ssh lobot-tui, pressing `1` in the browser says who is running what.
- `q q` goes back to the sign-in page ("Signed out"), and `/lobot-tui/` asks again.
- Close the tab: on the control plane, `pgrep -fa 'lobot_tui'` shows that lobot-tui gone within a few seconds.
- On socdocs, `curl -s -o /dev/null -w '%{http_code}\n' http://127.0.0.1:8022/` says 403 (nothing gets in without
  Apache's secret).

## Troubleshooting

| Symptom | Likely cause / fix |
|---|---|
| "not with a name that's allowed in lobot-tui" | Your sign-in name isn't in `LOBOT_TUI_USERS` (above). |
| "Session ended. Restart" straight after signing in | lobot-tui couldn't start on the control plane. On socdocs, `journalctl -u lobot-tui-web -n 30`; then test the hop by hand (below). |
| The hop prints `lobot-tui's Python environment is missing` | The control plane's venv: see lobot-tui.md, *Installation*. |
| The hop prints `sudo: a password is required` | `/etc/sudoers.d/lobottui-web` missing or wrong on that control plane (step 1). |
| The hop prints `ModuleNotFoundError` | The venv lacks a package: `/opt/Lobot/tools/lobot_tui/.venv/bin/pip install -r /opt/Lobot/tools/lobot_tui/requirements-tui.txt` |
| No key hints, keys do nothing until a click | Update lobot-tui (`git pull`) and the page template on socdocs from the repo. |
| A tool says another session's job is running, but none is | Check `cat /run/lock/lobot-tui-job.lock` (who, what, its log) and `pgrep -fa <its command>`. The lock is held by the job's processes themselves: it frees the moment the last one ends. |
| Page loads, then nothing | The service: `systemctl status lobot-tui-web` on socdocs. |

**The ssh hop by hand,** as root on socdocs. It should print binary data starting `__GANGLION__` (Textual's web
driver), with no other text before it:

```sh
timeout 8 sudo -u lobottuiweb ssh -T -o BatchMode=yes -o StrictHostKeyChecking=yes \
  -o UserKnownHostsFile=/etc/lobot-tui-web/known_hosts -i /etc/lobot-tui-web/id_ed25519 \
  lobottui-web@lobot-dev.cs.queensu.ca test 120 40 | head -c 120 | od -c | head -3
```

The same with `'bash -i'` instead of `test 120 40` must be refused: `lobot-tui-web-shell: expected: NAME COLUMNS ROWS`.

## Updating

- **lobot-tui and the wrapper** come with every `cd /opt/Lobot/tools && git pull` on the control planes. Open
  browser sessions keep the old code until they're reopened.
- **socdocs' files** aren't installed by a script: copy the changed ones from the repo's `web/` (for example with
  `scp` to croot's home) and put them in place as in the table above. After changing `lobot-tui-web` or its
  template, `systemctl restart lobot-tui-web` (it ends open browser sessions; their running jobs carry on). After
  changing the Apache file, `apachectl configtest && systemctl reload apache2`. The sign-in page needs neither.
- **textual-serve and Textual** must stay compatible: the page's scripts come from textual-serve on socdocs, the web
  driver from Textual in the control plane's `/opt/Lobot/tools/lobot_tui/.venv`. Tested with textual-serve 1.1.3 and
  Textual 8.1.1: update them together, and test.

## Setting it up from scratch

Steps 1 and 3 are on **each** control plane (lobot and lobot-dev); 2, 4 and 5 on socdocs, once.

**1. On the control plane (as croot):** the account socdocs logs in as, and what it may run.

```sh
sudo useradd --system --create-home --home-dir /var/lib/lobottui-web --shell /bin/sh lobottui-web
sudo install -d -m 0700 -o lobottui-web -g lobottui-web /var/lib/lobottui-web/.ssh
echo 'lobottui-web ALL=(croot) NOPASSWD: /opt/Lobot/tools/lobot-tui-web-shell --run *' | sudo tee /etc/sudoers.d/lobottui-web
sudo chmod 0440 /etc/sudoers.d/lobottui-web && sudo visudo -cf /etc/sudoers.d/lobottui-web
sudo -u lobottui-web test -x /opt/Lobot/tools/lobot-tui-web-shell && echo "wrapper reachable"
```

The wrapper must stay writable only by croot (it is, as part of the `/opt/Lobot/tools` clone): `lobottui-web` may run
it as croot, so it must not be able to change it.

**2. On socdocs (as root):** the service account, its Python, its key, the control planes' host keys and the secret.

```sh
useradd --system --home-dir /var/lib/lobot-tui-web --create-home --shell /usr/sbin/nologin lobottuiweb
python3 -m venv /opt/lobot-tui-web/.venv
/opt/lobot-tui-web/.venv/bin/pip install 'textual-serve==1.1.3'
install -d -m 0750 -o root -g lobottuiweb /etc/lobot-tui-web
ssh-keygen -t ed25519 -N '' -C 'lobot-tui-web@socdocs' -f /etc/lobot-tui-web/id_ed25519
chown lobottuiweb:lobottuiweb /etc/lobot-tui-web/id_ed25519 && chmod 0600 /etc/lobot-tui-web/id_ed25519
ssh-keyscan -t ed25519 lobot.cs.queensu.ca lobot-dev.cs.queensu.ca > /etc/lobot-tui-web/known_hosts
openssl rand -hex 32 > /etc/lobot-tui-web/key
chown root:lobottuiweb /etc/lobot-tui-web/known_hosts /etc/lobot-tui-web/key /etc/lobot-tui-web/id_ed25519.pub
chmod 0640 /etc/lobot-tui-web/known_hosts /etc/lobot-tui-web/key /etc/lobot-tui-web/id_ed25519.pub
ssh-keygen -lf /etc/lobot-tui-web/known_hosts     # must match, on each: sudo ssh-keygen -lf /etc/ssh/ssh_host_ed25519_key.pub
cat /etc/lobot-tui-web/id_ed25519.pub             # for step 3
```

**3. On the control plane:** socdocs' key, and ssh letting the account in.

```sh
echo 'from="130.15.1.91",restrict,command="/opt/Lobot/tools/lobot-tui-web-shell" ssh-ed25519 AAAA… lobot-tui-web@socdocs' \
  | sudo tee /var/lib/lobottui-web/.ssh/authorized_keys
sudo chown lobottui-web:lobottui-web /var/lib/lobottui-web/.ssh/authorized_keys
sudo chmod 0600 /var/lib/lobottui-web/.ssh/authorized_keys
sudo sshd -T | grep -iE '^(allowusers|allowgroups|passwordauthentication)'   # an AllowUsers line? add lobottui-web@130.15.1.91 to it
sudo ufw status 2>/dev/null | head -20                                        # a firewall? port 22 must be open to 130.15.1.91
```

If `AllowUsers` was changed: `sudo sshd -t && sudo systemctl reload ssh`. Then test the hop from socdocs
(Troubleshooting, above), for both control planes.

**4. On socdocs:** the service. Copy `web/lobot-tui-web`, `web/lobot-tui-web.service` and
`web/templates/app_index.html` from the repo to croot's home first.

```sh
install -d -m 0755 /usr/local/lib/lobot-tui-web/templates
install -m 0755 /home/croot/lobot-tui-web /usr/local/lib/lobot-tui-web/lobot-tui-web
install -m 0644 /home/croot/app_index.html /usr/local/lib/lobot-tui-web/templates/app_index.html
install -m 0644 /home/croot/lobot-tui-web.service /etc/systemd/system/lobot-tui-web.service
cat > /etc/lobot-tui-web.conf <<'EOF'
LOBOT_TUI_WEB_URL=https://newsocdocs.cs.queensu.ca/lobot-tui
LOBOT_TUI_WEB_PORT=8022
LOBOT_TUI_WEB_KEY_FILE=/etc/lobot-tui-web/key
LOBOT_TUI_WEB_CLUSTERS="prod=lobot dev=lobot-dev"
EOF
systemctl daemon-reload && systemctl enable --now lobot-tui-web
```

**5. On socdocs:** Apache. Copy `web/apache-lobot-tui.conf`, and `web/login/index.html` and `web/denied/index.html`
as `login.html` and `denied.html`, to croot's home first. (The Apache modules are already enabled for dns-tui.)

```sh
install -d -m 0755 /usr/local/share/lobot-tui-web/login /usr/local/share/lobot-tui-web/denied
install -m 0644 /home/croot/login.html /usr/local/share/lobot-tui-web/login/index.html
install -m 0644 /home/croot/denied.html /usr/local/share/lobot-tui-web/denied/index.html
printf 'RequestHeader set X-Lobot-TUI-Key "%s"\n' "$(cat /etc/lobot-tui-web/key)" > /etc/apache2/lobot-tui-web-key.conf
printf 'SessionCryptoPassphrase %s\n' "$(openssl rand -hex 32)" > /etc/apache2/lobot-tui-session-key.conf
chmod 0600 /etc/apache2/lobot-tui-web-key.conf /etc/apache2/lobot-tui-session-key.conf
install -m 0644 /home/croot/apache-lobot-tui.conf /etc/apache2/lobot-tui-web.conf
# once: include it at the end of the HTTPS site, just above its </VirtualHost>, next to the dns-tui and kea-tui lines
#   Include /etc/apache2/lobot-tui-web.conf
apachectl configtest && systemctl reload apache2
```

## Turning it off

On socdocs, `systemctl disable --now lobot-tui-web`, and take the `Include /etc/apache2/lobot-tui-web.conf` line out of
the HTTPS site (`apachectl configtest && systemctl reload apache2`). On each control plane, delete
`/var/lib/lobottui-web/.ssh/authorized_keys` and `/etc/sudoers.d/lobottui-web`: they're the only ways in.

## Testing without the servers

The whole chain runs on one machine with demo data (no cluster, no ssh, no Apache): run `web/lobot-tui-web` with
`LOBOT_TUI_WEB_KEY_FILE` pointing at a test secret and `LOBOT_TUI_WEB_COMMAND` set to the wrapper itself with
`LOBOT_TUI_DEV=1 LOBOT_TUI_WEB_SUDO= SSH_ORIGINAL_COMMAND='{name} {width} {height}'`, and send requests with
`X-Remote-User` and `X-Lobot-TUI-Key` headers. `tests/test_web_shell.py` checks the wrapper refuses everything but
`NAME COLUMNS ROWS`; `tests/test_tui.py` covers the browser mode and the cluster-wide job lock.
