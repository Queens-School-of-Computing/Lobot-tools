# lobot-github-live

Tells you which commit the Lobot repo's `main` is on, and whether GitHub is serving it yet.

## Why

Much of the cluster reads its configuration straight from GitHub's
`raw.githubusercontent.com/Queens-School-of-Computing/Lobot/main/<file>` URLs.
After a push, GitHub can keep serving the **old** copy of a file at those URLs
for up to about 5 minutes. Anything that reads them in that window silently
gets the old version, and nothing tells you so.

| Reads from `.../main` | File | When |
|---|---|---|
| JupyterHub (`hub.extraConfig`) | `group-roles.yaml` | at hub start: a restart right after a push can load **old roles until the next restart** |
| JupyterHub (`hub.extraConfig`) | `announcement.yaml`, `runtime_setting.yaml` | on page loads: catches up by itself within minutes |
| `sync_groups.sh`, `ensure_group_users.py` | `group-roles.yaml` | when run |
| `generate-resource-page.py`, `lobot_status` | `config.yaml.bk`, `runtime_setting.yaml` | periodically |
| lobot-tui (image tags, announcements) | `runtime_setting.yaml`, `announcement.yaml` | display only |

`apply-config.sh` doesn't have this problem: it fetches from the exact commit
`main` is on and prints it (see [apply-config.md](apply-config.md)).

## Usage

```bash
/opt/Lobot/tools/lobot-github-live                     # main's commit; the files the cluster reads
/opt/Lobot/tools/lobot-github-live group-roles.yaml    # just the files named (repo paths)
/opt/Lobot/tools/lobot-github-live --wait group-roles.yaml && <restart the hub, run sync_groups.sh, ...>
```

| Option | Meaning |
|---|---|
| `FILE ...` | Repo paths to check. Default: `config.yaml.bk`, `config-dev.yaml.bk`, `config-prod.yaml.bk`, `group-roles.yaml`, `runtime_setting.yaml`, `announcement.yaml`, `rbac-mig-repartition.yaml` |
| `--wait` | Wait until every file is live, checking every `--interval` seconds (default 15), for up to `--timeout` seconds (default 600) |
| `--quiet`, `-q` | Only print stale or missing files and the result |
| `--repo OWNER/NAME` | Another repo (default `Queens-School-of-Computing/Lobot`, or `$LOBOT_GITHUB_REPO`) |

Exit status: `0` all live, `1` still stale (or `--wait` timed out), `2` GitHub couldn't be asked.

### Example

```
$ /opt/Lobot/tools/lobot-github-live --wait group-roles.yaml
Lobot main is at b0a2255  "Add group-foo"  (Aaron Visser, 1 min ago)
/opt/Lobot is checked out at a0afd36, not b0a2255: cd /opt/Lobot && git pull --ff-only
GitHub's .../main URLs:
  ⏳ group-roles.yaml: GitHub still serves the old copy
Waiting up to 10m00s (checking every 15s)...
  15s: still waiting for group-roles.yaml
  ...
Live: GitHub now serves b0a2255.
```

## In lobot-tui

The status bar shows the same thing, checked every 5 minutes in the background:

- `Lobot a0afd36 ✓`: `main` is at `a0afd36`, and GitHub serves it for every file the cluster reads.
- `Lobot b0a2255 ⏳ GitHub catching up (1)`: one file is still the old copy.
- `checkout a0afd36` added in amber: `/opt/Lobot` is on another commit (`git pull`).
- `Lobot main ?`: GitHub couldn't be asked.

## How it works

1. `git ls-remote https://github.com/<repo>.git refs/heads/main` gives `main`'s commit. This is
   always current and, unlike the GitHub API, isn't limited to 60 requests an hour without a token.
2. The commit's message, author and date come from the GitHub API, if it answers (the CLI only;
   lobot-tui skips this to save the API quota). Set `LOBOT_GITHUB_TOKEN` to raise the limit.
3. Each file is fetched twice: from `.../<commit>/<file>`, which is never stale, and from
   `.../main/<file>`, what everything else reads. If they're the same, that file is live.
4. `git -C $LOBOT_CLUSTER_DIR rev-parse HEAD` (default `/opt/Lobot`) shows whether the local checkout
   is on the same commit.

Code: `lobot_github_live/` (standard library only), wrapper `lobot-github-live`, tests
`tests/test_github_live.py`.
