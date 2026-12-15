"""lobot-github-live: which Lobot commit is main on, and is GitHub serving it yet?

GitHub's raw.githubusercontent.com/<repo>/main/<file> URLs can keep serving a
file's old content for up to ~5 minutes after a push. Anything that reads those
URLs (the hub's extraConfig at startup, sync_groups.sh, ensure_group_users.py,
lobot_status, ...) can silently get the old version.

This finds main's commit with `git ls-remote` (always current, no API rate
limit), then compares each file as served from .../main with the same file at
that exact commit. Commit URLs are never stale, so when the two match, GitHub is
serving the latest version of that file. See GITHUB-LIVE.md.

Standard library only, so the CLI and lobot-tui can both import it.
"""

from __future__ import annotations

import json
import os
import subprocess
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

REPO = os.environ.get("LOBOT_GITHUB_REPO", "Queens-School-of-Computing/Lobot")
BRANCH = "main"
CLUSTER_DIR = Path(os.environ.get("LOBOT_CLUSTER_DIR", "/opt/Lobot"))

# The files the cluster reads from GitHub's .../main URLs (GITHUB-LIVE.md lists who reads each).
DEFAULT_FILES = (
    "config.yaml.bk",
    "config-dev.yaml.bk",
    "config-prod.yaml.bk",
    "group-roles.yaml",
    "runtime_setting.yaml",
    "announcement.yaml",
    "rbac-mig-repartition.yaml",
)

API = "https://api.github.com"
RAW = "https://raw.githubusercontent.com"
TIMEOUT = 10
USER_AGENT = "lobot-github-live"


class GitHubError(Exception):
    """GitHub couldn't be reached, or answered with an error."""


def _get(url: str, accept: str | None = None) -> bytes:
    headers = {"User-Agent": USER_AGENT}
    if accept:
        headers["Accept"] = accept
    token = os.environ.get("LOBOT_GITHUB_TOKEN") or os.environ.get("GITHUB_TOKEN")
    if token and url.startswith(API):
        headers["Authorization"] = f"Bearer {token}"
    try:
        with urllib.request.urlopen(urllib.request.Request(url, headers=headers), timeout=TIMEOUT) as r:
            return r.read()
    except urllib.error.HTTPError as e:
        if e.code == 404:
            raise FileNotFoundError(url) from e
        raise GitHubError(f"HTTP {e.code} from {url}") from e
    except (urllib.error.URLError, TimeoutError, OSError) as e:
        raise GitHubError(f"cannot reach {url}: {e}") from e


def main_sha(repo: str = REPO, branch: str = BRANCH) -> str:
    """The commit branch is on right now, from `git ls-remote` (authoritative, not rate-limited)."""
    try:
        out = subprocess.run(
            ["git", "ls-remote", f"https://github.com/{repo}.git", f"refs/heads/{branch}"],
            capture_output=True, text=True, timeout=30,
            env={**os.environ, "GIT_TERMINAL_PROMPT": "0"},
        )
    except (OSError, subprocess.TimeoutExpired) as e:
        raise GitHubError(f"git ls-remote failed: {e}") from e
    sha = out.stdout.split("\t", 1)[0].strip()
    if out.returncode != 0 or len(sha) != 40:
        raise GitHubError(f"git ls-remote found no {branch} on {repo}: {out.stderr.strip() or out.stdout.strip()}")
    return sha


@dataclass
class Commit:
    sha: str
    message: str = ""           # first line; empty if the API couldn't be asked
    author: str = ""
    date: datetime | None = None

    @property
    def short(self) -> str:
        return self.sha[:7]


def commit_details(repo: str, sha: str) -> Commit:
    """Message, author and date for sha from the GitHub API. Best effort: on any
    error (e.g. the 60 requests/hour limit without a token) returns just the sha."""
    try:
        data = json.loads(_get(f"{API}/repos/{repo}/commits/{sha}"))
        c = data["commit"]
        date = datetime.fromisoformat(c["committer"]["date"].replace("Z", "+00:00"))
        return Commit(sha, c["message"].splitlines()[0] if c["message"] else "", c["author"]["name"], date)
    except (GitHubError, FileNotFoundError, KeyError, ValueError):
        return Commit(sha)


@dataclass
class FileState:
    path: str
    live: bool | None           # True: .../main serves this commit's version; False: still old; None: not in the repo
    note: str = ""


@dataclass
class Status:
    repo: str
    commit: Commit
    files: list[FileState] = field(default_factory=list)
    local_head: str | None = None   # LOBOT_CLUSTER_DIR's checkout, if it is a git checkout

    @property
    def stale(self) -> list[FileState]:
        return [f for f in self.files if f.live is False]

    @property
    def all_live(self) -> bool:
        return not self.stale

    @property
    def local_differs(self) -> bool:
        return self.local_head is not None and self.local_head != self.commit.sha


def local_head(cluster_dir: Path = CLUSTER_DIR) -> str | None:
    try:
        out = subprocess.run(["git", "-C", str(cluster_dir), "rev-parse", "HEAD"],
                             capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.TimeoutExpired):
        return None
    sha = out.stdout.strip()
    return sha if out.returncode == 0 and len(sha) == 40 else None


class _Checker:
    """Compares .../main with .../<sha> per file, keeping the pinned copies so a
    --wait loop only refetches the .../main side."""

    def __init__(self, repo: str, sha: str, branch: str = BRANCH):
        self.repo, self.sha, self.branch = repo, sha, branch
        self._pinned: dict[str, bytes | None] = {}

    def state(self, path: str) -> FileState:
        while path.startswith("./"):
            path = path[2:]
        if path not in self._pinned:
            try:
                self._pinned[path] = _get(f"{RAW}/{self.repo}/{self.sha}/{path}")
            except FileNotFoundError:
                self._pinned[path] = None
        pinned = self._pinned[path]
        if pinned is None:
            return FileState(path, None, "not in the repo at this commit")
        try:
            served = _get(f"{RAW}/{self.repo}/{self.branch}/{path}")
        except FileNotFoundError:
            return FileState(path, False, "not served from main yet")
        if served == pinned:
            return FileState(path, True)
        return FileState(path, False, "GitHub still serves the old copy")


def check(files=DEFAULT_FILES, repo: str = REPO, branch: str = BRANCH,
          cluster_dir: Path | None = CLUSTER_DIR, details: bool = True) -> Status:
    """One look: main's commit, each file's state, and the local checkout."""
    sha = main_sha(repo, branch)
    commit = commit_details(repo, sha) if details else Commit(sha)
    checker = _Checker(repo, sha, branch)
    status = Status(repo, commit, [checker.state(f) for f in files],
                    local_head(cluster_dir) if cluster_dir is not None else None)
    status._checker = checker  # type: ignore[attr-defined]  (reused by wait())
    return status


def wait(status: Status, timeout: float = 600, interval: float = 15, on_poll=None) -> Status:
    """Re-check the stale files every interval seconds until all are live or timeout.
    on_poll(status, elapsed) is called after each round. Returns the final status."""
    checker: _Checker = status._checker  # type: ignore[attr-defined]
    start = time.monotonic()
    while not status.all_live:
        elapsed = time.monotonic() - start
        if elapsed >= timeout:
            break
        time.sleep(min(interval, max(0.0, timeout - elapsed)))
        status.files = [checker.state(f.path) if f.live is False else f for f in status.files]
        if on_poll:
            on_poll(status, time.monotonic() - start)
    return status


def ago(dt: datetime | None, now: datetime | None = None) -> str:
    if dt is None:
        return ""
    secs = int(((now or datetime.now(timezone.utc)) - dt).total_seconds())
    if secs < 60:
        return f"{max(secs, 0)}s ago"
    if secs < 3600:
        return f"{secs // 60} min ago"
    if secs < 86400:
        return f"{secs // 3600} h ago"
    return f"{secs // 86400} d ago"
