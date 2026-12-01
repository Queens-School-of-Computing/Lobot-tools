# lobot-status: the GPU cluster's hourly status

Every hour, on the control plane, lobot-status checks the parts of the cluster that Zabbix can't see:
JupyterHub, the GPUs, Longhorn, and the images and certificates. It then does three things:

- **Report:** sends a report to **socdocs' Reports page** (https://newsocdocs.cs.queensu.ca/inventory/reports/,
  behind socdocs' sign-in, like the DNS, Kea, mail and Zabbix reports). The 07:05 run sends the whole day's report.
  The other runs send a "so far today" one, which replaces the last.
- **Email:** sends an email **only when a problem starts or clears**, never every hour. It goes to the same people
  as proxy-fd-watchdog and image-pull.
- **Zabbix:** writes **`/var/lib/lobot-status/zabbix.json`**. The Zabbix agent reads it (template "QSC Lobot
  status", qsc-zabbix `changes/020`), so the problems appear on the QSC Operations dashboard and in the daily
  digest. Zabbix also notices if lobot-status itself stops.

Zabbix already alerts on nodes that are Not Ready, nodes under pressure, crash-looping pods and the control
plane's Linux health (template "Kubernetes nodes by HTTP", qsc-zabbix `changes/005`). lobot-status shows those
too, so its report gives the whole picture.

## What it checks

| Area | Problem (mailed) | Severity | Grace |
|---|---|---|---|
| JupyterHub | The hub doesn't answer at `https://<host>/hub/api` | critical | 10 min |
| | The hub or proxy pod isn't ready | critical | 10 min |
| | The proxy is leaking: open files ≥ 20000 or memory ≥ 1.5 GB (proxy-fd-watchdog's thresholds) | warning | — |
| | The hub process holds ≥ 900 open files (its soft limit is 1024 after a hub restart; "Too many open files" breaks spawns). From proxy-fd-watchdog, which is retired: see PROXY-FD-WATCHDOG.md | warning | — |
| | The hub or proxy pod restarted in the last 24 hours (a hub restart loses the open-file limit patch) | warning | — |
| | A user's server hasn't started after 15 min, or is stuck pulling or crash-looping (with Kubernetes' reason, e.g. "Insufficient nvidia.com/gpu") | warning | — |
| GPUs | A GPU node offers no GPUs to pods (NVIDIA device plugin or GPU operator broken) | warning | 30 min |
| Longhorn | A volume is faulted | critical | — |
| | A volume is degraded (normal for a while after a node reboot, while it rebuilds) | warning | 60 min |
| | A Longhorn disk is ≥ 80 % full (≥ 90 %: critical) | warning | 30 min |
| | A Longhorn node isn't Ready or Schedulable | warning | 10 min |
| | No backup for 48 hours (the newest of all volumes), or the backup target is unavailable | warning | — / 60 min |
| Images & certs | An image isn't on a node that `auto-pull-images.conf` says should have it (its pull failed, or something deleted it) | warning | 6 h |
| | A nightly pushed to DockerHub over 3 hours ago isn't pulled yet on a node auto-pull-images keeps it on (its cache holds the DockerHub digest it pulled per node, so this is exact) | warning | — |
| | No new nightly on DockerHub for 48 hours: two nights without a push (a note from 30 hours: the build skips nights with no changes, and its own mail says so) | warning | — |
| | An `image-cleanup-*` or `image-pull-*` pod still running after 2 hours: a leftover that can repeat an old run (an image-cleanup DaemonSet did, hourly for 180 days on kickstart) | warning | — |
| | `lobot.cs.queensu.ca`'s certificate has under 20 days left (Certbot renews at 30, so renewal is failing); under 7 days, or invalid: critical | warning | — |
| | A kubeadm certificate (`/etc/kubernetes/pki`, `admin.conf` and the other kubeconfigs) runs out within 30 days (7: critical) | warning | — |
| Cluster | A node is Not Ready (critical), or under memory, disk or PID pressure | | 10 min |
| | A system pod is crash-looping, can't pull, or has been Pending or not ready for 15 min | warning | 10 min |
| | lobot-collector (behind /hub/status, lobot-tui, lobot-metrics) isn't answering, has had no pods or nodes from kubectl for 5 minutes, or hasn't written `current.json` for 5 minutes. Its own mails only say when it starts and stops | warning | 5–10 min |
| | lobot-metrics hasn't recorded a snapshot for 45 minutes (usage isn't being counted for billing) | warning | — |
| | A check couldn't run (kubectl failed, etc.) | warning | 60 min |

**Notes** appear in the report but are never mailed. They cover cordoned nodes, pods that have held GPUs for over
7 days (the idle culler stops servers after 72 hours idle, so these are in use), and volumes with no backup recorded.

The report also shows:
- the running servers (user, node, GPUs, when started);
- GPUs in use against free on each node;
- the fullest Longhorn disks;
- which nodes have each image (spawn form and auto-pull);
- how many days each certificate has left.

**Images.** Images aren't meant to be on every node. auto-pull-images keeps each nightly only on the nodes its
config names (`/opt/Lobot/tools/auto-pull-images.conf`: every worker except the line's `exclude=`), and an image a
node doesn't have is pulled by the first server that needs it there: slower, but it works. So the only problem is a
node that auto-pull-images should keep an image on, without it. Cordoned and Not Ready nodes, and the control plane,
aren't expected to have anything. The report's table shows which nodes have each image on the spawn form (read from
`runtime_setting.yaml` on GitHub, the copy the hub uses, or `/opt/Lobot/runtime_setting.yaml`) or in
auto-pull-images.conf. The kubelet reports at most 50 images per node, so a node with 50 or more counts as
"unknown", not "missing".

## Mail: started and cleared

A problem is mailed once it has lasted its **grace**. A degraded volume that finishes rebuilding within an hour,
or a new nightly image that `auto-pull-images` pulls within 6 hours, never sends an email. Each problem then sends
one email when it starts and one when it clears. A warning that becomes critical (a disk going from 85 % to 92 %)
is mailed again as "worse". One run sends one email, listing what's new, what cleared and what's still open, with
a link to the report.

**If a check couldn't run** (kubectl timed out, say), nothing clears that run: its problems would only *seem* to
have gone.

The open problems and the last 8 days of started/cleared are kept in `/var/lib/lobot-status/state.json`. The
daily report's "Last 24 hours" comes from there.

## Install (on lobot)

lobot-status runs on the production cluster only. lobot-dev has no report on socdocs and no Zabbix template.

It uses only the standard library (python3, kubectl, openssl, ssh), from `/opt/Lobot/tools`. It runs as
**croot**, like proxy-fd-watchdog and lobot-tui: croot's kubectl, and croot's key for socdocs. The kubeadm
certificates in `/etc/kubernetes/pki` are world-readable (only their private keys aren't, and those aren't needed);
`admin.conf` is root's, but croot's `~/.kube/config` is a copy of it, so its certificate is checked there.

1. **The key for socdocs.** As croot on the control plane:

        ssh-keygen -t ed25519 -N '' -C 'lobot-status@lobot: report to socdocs' -f ~/.ssh/socdocs-reports
        cat ~/.ssh/socdocs-reports.pub
        ssh-keyscan newsocdocs.cs.queensu.ca >> ~/.ssh/known_hosts

    On socdocs, as root, add one line to `/var/lib/reports/.ssh/authorized_keys`, with this server's address in
    `from="…"` and the report's name, `lobot`, in `command="…"`. The key can only send that report. Use the one address `dig +short lobot.cs.queensu.ca` gives (lobot: 130.15.6.201),
    not `hostname -I`: that also lists Docker's and Kubernetes' addresses, separated by spaces, and sshd then
    matches none of them ("correct key but not from a permitted host" in socdocs' auth log). Several addresses
    would be separated by commas.

        echo 'from="130.15.6.201",restrict,command="/usr/local/sbin/report-put lobot" ssh-ed25519 AAAA… lobot-status@lobot: report to socdocs' \
         >> /var/lib/reports/.ssh/authorized_keys

    First, socdocs needs the `report-put` that knows `lobot`. From your Mac (it installs qsc-socdocs'
    main from GitLab; no copying). `reports` installs report-put and the Reports page with the Lobot card; `lock`
    the menu page, whose Daily reports card names Lobot. (No comments on these lines: zsh passes them to ssh.)

        ssh socdocs-deploy reports
        ssh socdocs-deploy lock

    The GPU cluster page's Status report card (`web/gpu_cluster.html`) isn't a deploy piece: copy it over and
    `install` it by hand, as in qsc-socdocs' README.

    Check the key from the control plane, as croot (`--` stops ssh taking `--partial` as its own option); it
    answers `ok lobot partial`:

        printf '<!doctype html><p>key test</p>\n' | ssh -i ~/.ssh/socdocs-reports -o BatchMode=yes -o IdentitiesOnly=yes -- reports@newsocdocs.cs.queensu.ca '--partial key test'

2. **Try it** as croot, changing nothing and sending nothing (the second line writes the report to look at):

        cd /opt/Lobot/tools && python3 -m lobot_status --dry-run
        python3 -m lobot_status --html > /tmp/lobot-status.html

3. **Check the email and socdocs.** The service has systemd make its folder; for this first run by hand, make it
    once yourself:

        sudo install -d -o croot -g croot -m 0755 /var/lib/lobot-status
        cd /opt/Lobot/tools && python3 -m lobot_status --test-mail --hourly

    This emails the open problems (or "all well") and puts a "so far today" report on the Reports page.

4. **The timer:**

        sudo cp /opt/Lobot/tools/lobot-status.{service,timer} /etc/systemd/system/
        sudo systemctl daemon-reload
        sudo systemctl enable --now lobot-status.timer
        systemctl list-timers lobot-status.timer
        journalctl -u lobot-status -n 30        # what the last run printed

5. **Zabbix** (from a Mac with the qsc-zabbix repo): `changes/020_lobot_status.py`, then `--apply`. It makes the
    template and links it to `lobot.cs.queensu.ca`. Its agent runs in a pod and reads the file through
    `/hostfs/root`.

## Settings

The defaults suit lobot. To change a setting, put `KEY=value` lines in `/etc/lobot-status.conf`,
or set `LOBOT_STATUS_<KEY>` in the environment (a drop-in for the service).

| Key | Default | |
|---|---|---|
| `REPORT_NAME` | the host's short name | `lobot`: the report's title and mail subject (the key on socdocs decides where it's filed) |
| `PUBLIC_HOST` | `<short name>.cs.queensu.ca` | where the hub and its certificate are checked |
| `PUBLISH` | `reports@newsocdocs.cs.queensu.ca` | `none`: don't send the report |
| `PUBLISH_KEY` | `~/.ssh/socdocs-reports` (croot's) | |
| `DAILY_HOUR` | `7` | the run in this hour sends the whole day's report |
| `MAIL` | `true` | `false`: never mail |
| `MAIL_TO` | `aaron.visser+lobot@queensu.ca,whb1+lobot@queensu.ca` | |
| `MAIL_FROM` | `<short name>+status@cs.queensu.ca` | |
| `SMTP` | `smtp://innovate.cs.queensu.ca:25` | |
| `STATE_DIR` | `/var/lib/lobot-status` | state.json, zabbix.json, run.lock |
| `PROXY_FD`, `PROXY_RSS_KB` | `20000`, `1500000` | as proxy-fd-watchdog |
| `COLLECTOR_STALE_MIN` | `5` | lobot-collector's data older than this: warn |
| `METRICS_STALE_MIN` | `45` | lobot-metrics' newest snapshot older than this: warn |
| `HUB_FD` | `900` | the hub process's open files, as proxy-fd-watchdog |
| `SPAWN_STUCK_MIN`, `POD_STUCK_MIN` | `15`, `15` | |
| `DISK_WARN_PCT`, `DISK_CRIT_PCT` | `80`, `90` | Longhorn disks |
| `DISK_LIMITS` | (none) | per disk, for one full on purpose and not growing: `pluto=90` (a node, or `node:disk`) warns at 90 and is critical at 95; the report still shows its real level |
| `BACKUP_MAX_AGE_H` | `48` | |
| `DEGRADED_GRACE_MIN` | `60` | |
| `TLS_WARN_DAYS`, `TLS_CRIT_DAYS` | `20`, `7` | |
| `KUBE_CERT_WARN_DAYS`, `KUBE_CERT_CRIT_DAYS` | `30`, `7` | |
| `IMAGE_GRACE_H` | `6` | a new nightly, before auto-pull-images has pulled it |
| `NIGHTLY_PULL_GRACE_H` | `3` | a nightly pushed this long ago and not pulled: warn |
| `NIGHTLY_NOTE_H`, `NIGHTLY_WARN_H` | `30`, `48` | no new nightly on DockerHub this long: a note, then a warning |
| `AUTO_PULL_CACHE` | `/opt/Lobot/tools/pull-digests` | auto-pull-images' record of what it pulled where |
| `AUTO_PULL_CONF` | `/opt/Lobot/tools/auto-pull-images.conf` | |
| `GPU_POD_LONG_DAYS` | `7` | the note about pods holding GPUs |

## Commands

| | |
|---|---|
| `python3 -m lobot_status` | what the timer runs |
| `--dry-run` | the checks, and what would be mailed and sent; changes nothing |
| `--html` | print the report's HTML; changes nothing |
| `--daily` / `--hourly` | send the whole day's / a "so far today" report, whatever the hour |
| `--no-mail`, `--no-publish` | |
| `--test-mail` | mail the open problems now (or an "all well" test) |

Exit status: 0, or 1 if the email, the report or the Zabbix file couldn't be sent or written. systemd then shows
the run as failed, and the journal says why. Two runs never overlap (`run.lock`).

## Zabbix: what the template reads

`zabbix.json` holds numbers, with -1 meaning unknown. It counts only problems past their grace, the same ones
that were mailed:

| Key | |
|---|---|
| `meta.generated` | when it was written (Unix time): the template warns when it's over 2 hours old |
| `problems.crit`, `problems.warn`, `problems.list` | the open problems |
| `hub.up`, `hub.hub_ready`, `hub.proxy_ready`, `hub.proxy_fd`, `hub.proxy_rss_mb`, `hub.users_active`, `hub.users_stuck` | |
| `gpus.used`, `gpus.total`, `gpus.nodes`, `gpus.nodes_out` | |
| `longhorn.faulted`, `longhorn.degraded`, `longhorn.disk_max_pct`, `longhorn.backup_age_h`, `longhorn.target_ok` | |
| `images.missing` | images missing past their grace |
| `certs.tls_days`, `certs.kube_days` | |

Zabbix's triggers are **Average** for critical problems and for lobot-status going quiet, and **Warning** for
the rest. Following qsc-zabbix `changes/002`, they show on the dashboard and in the digest straight away. Zabbix
emails an Average problem only if it stays unacknowledged for 24 hours, so lobot-status's own email stays the
first one.

## Files

| File | |
|---|---|
| `lobot_status/checks.py` | the checks |
| `lobot_status/probe.py` | everything it reads from the cluster and the network (the tests replace it) |
| `lobot_status/state.py` | started / cleared |
| `lobot_status/report.py` | the report, the email and zabbix.json |
| `lobot_status/qsc_mail.py` | the mails of image-pull.sh, image-cleanup.sh and auto-pull-images.sh in the same theme (they fall back to their own) |
| `lobot_status/qsc_theme.py` | the QSC report theme, the sender and the publisher: a copy of qsc-dns's `tui/dns_mail.py`; keep in step |
| `lobot_status/config.py` | settings |
| `lobot-status.service`, `lobot-status.timer` | |
| `tests/test_status.py` | a made-up cluster; touches nothing real |
