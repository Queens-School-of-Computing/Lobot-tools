"""Tests for lobot_github_live, with GitHub faked (no network)."""

import json
from datetime import datetime, timedelta, timezone

import pytest

import lobot_github_live as gl
from lobot_github_live.__main__ import main

SHA = "a" * 40
OLD = "b" * 40
REPO = gl.REPO


class FakeGitHub:
    """Serves raw files: pinned[path] at SHA, served[path] from .../main.
    A served value of None means .../main returns 404; a missing pinned path is a 404 too."""

    def __init__(self, pinned, served, api_ok=True):
        self.pinned, self.served, self.api_ok = pinned, served, api_ok
        self.calls = []

    def get(self, url, accept=None):
        self.calls.append(url)
        if url.startswith(gl.API):
            if not self.api_ok:
                raise gl.GitHubError("HTTP 403 (rate limit)")
            return json.dumps({"commit": {"message": "Add a thing\n\nbody",
                                          "author": {"name": "Aaron Visser"},
                                          "committer": {"date": "2026-12-15T17:00:00Z"}}}).encode()
        prefix_sha = f"{gl.RAW}/{REPO}/{SHA}/"
        prefix_main = f"{gl.RAW}/{REPO}/{gl.BRANCH}/"
        if url.startswith(prefix_sha):
            path = url[len(prefix_sha):]
            if path not in self.pinned:
                raise FileNotFoundError(url)
            return self.pinned[path]
        if url.startswith(prefix_main):
            path = url[len(prefix_main):]
            if self.served.get(path) is None:
                raise FileNotFoundError(url)
            return self.served[path]
        raise AssertionError(f"unexpected URL {url}")


@pytest.fixture
def fake(monkeypatch):
    def install(pinned, served, api_ok=True, local=SHA):
        fg = FakeGitHub(pinned, served, api_ok)
        monkeypatch.setattr(gl, "_get", fg.get)
        monkeypatch.setattr(gl, "main_sha", lambda repo=REPO, branch=gl.BRANCH: SHA)
        monkeypatch.setattr(gl, "local_head", lambda cluster_dir=None: local)
        monkeypatch.setattr(gl.time, "sleep", lambda s: None)
        return fg
    return install


def test_all_live(fake):
    fake({"a.yaml": b"new", "b.yaml": b"x"}, {"a.yaml": b"new", "b.yaml": b"x"})
    st = gl.check(("a.yaml", "b.yaml"))
    assert st.all_live and not st.stale
    assert st.commit.short == "aaaaaaa" and st.commit.message == "Add a thing"
    assert st.commit.author == "Aaron Visser"
    assert not st.local_differs


def test_stale_file_detected(fake):
    fake({"a.yaml": b"new"}, {"a.yaml": b"old"})
    st = gl.check(("a.yaml",))
    assert not st.all_live
    assert [f.path for f in st.stale] == ["a.yaml"]
    assert "old copy" in st.stale[0].note


def test_new_file_not_served_yet_is_stale(fake):
    fake({"new.yaml": b"x"}, {"new.yaml": None})
    st = gl.check(("new.yaml",))
    assert st.stale and st.stale[0].note == "not served from main yet"


def test_file_missing_from_repo_is_not_stale(fake):
    fake({}, {})
    st = gl.check(("typo.yaml",))
    assert st.all_live
    assert st.files[0].live is None


def test_leading_dot_slash_is_stripped_but_dotfiles_kept(fake):
    fake({".github/x.yml": b"1"}, {".github/x.yml": b"1"})
    st = gl.check(("./.github/x.yml",))
    assert st.files[0].path == ".github/x.yml" and st.files[0].live is True


def test_api_failure_still_gives_sha(fake):
    fake({"a.yaml": b"1"}, {"a.yaml": b"1"}, api_ok=False)
    st = gl.check(("a.yaml",))
    assert st.commit.sha == SHA and st.commit.message == ""


def test_local_checkout_differs(fake):
    fake({"a.yaml": b"1"}, {"a.yaml": b"1"}, local=OLD)
    assert gl.check(("a.yaml",)).local_differs


def test_wait_until_live_refetches_only_main(fake):
    fg = fake({"a.yaml": b"new", "b.yaml": b"same"}, {"a.yaml": b"old", "b.yaml": b"same"})
    st = gl.check(("a.yaml", "b.yaml"))
    rounds = []

    def poll(status, elapsed):
        rounds.append([f.path for f in status.stale])
        if len(rounds) == 2:                 # GitHub catches up on the second re-check
            fg.served["a.yaml"] = b"new"

    pinned_fetches_before = sum(f"/{SHA}/" in u for u in fg.calls)
    st = gl.wait(st, timeout=600, interval=15, on_poll=poll)
    assert st.all_live
    assert rounds == [["a.yaml"], ["a.yaml"], []]
    assert sum(f"/{SHA}/" in u for u in fg.calls) == pinned_fetches_before   # pinned copies cached
    assert not any("b.yaml" in u for u in fg.calls[-3:])                     # live files not refetched


def test_wait_times_out(fake, monkeypatch):
    fake({"a.yaml": b"new"}, {"a.yaml": b"old"})
    clock = iter(range(0, 10_000, 100))
    monkeypatch.setattr(gl.time, "monotonic", lambda: next(clock))
    st = gl.wait(gl.check(("a.yaml",)), timeout=300, interval=15)
    assert not st.all_live


def test_cli_exit_codes(fake, capsys):
    fake({"a.yaml": b"1"}, {"a.yaml": b"1"})
    assert main(["a.yaml"]) == 0
    assert "Live" in capsys.readouterr().out

    fake({"a.yaml": b"new"}, {"a.yaml": b"old"})
    assert main(["a.yaml"]) == 1
    out = capsys.readouterr().out
    assert "⏳ a.yaml" in out and "--wait" in out


def test_cli_github_unreachable(monkeypatch, capsys):
    def boom(repo=REPO, branch=gl.BRANCH):
        raise gl.GitHubError("git ls-remote failed: no network")
    monkeypatch.setattr(gl, "main_sha", boom)
    monkeypatch.setattr("lobot_github_live.__main__.check", lambda *a, **k: boom())
    assert main([]) == 2
    assert "no network" in capsys.readouterr().err


def test_ago():
    now = datetime(2026, 12, 15, 18, 0, tzinfo=timezone.utc)
    assert gl.ago(now - timedelta(seconds=30), now) == "30s ago"
    assert gl.ago(now - timedelta(minutes=12), now) == "12 min ago"
    assert gl.ago(now - timedelta(hours=3), now) == "3 h ago"
    assert gl.ago(None) == ""
