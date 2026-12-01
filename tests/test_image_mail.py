"""image-pull.sh and image-cleanup.sh mails: a run that stops early still mails why, the subject names the tag, the
mail says who ran it, and the result comes first. The real scripts run with a kubectl that can't reach the cluster,
no network for DockerHub, and the mail written to a file (LOBOT_MAIL_TO_FILE) instead of sent."""

import os
import subprocess
from pathlib import Path

import pytest

from lobot_status import qsc_mail

TOOLS = Path(__file__).resolve().parent.parent
TAG = "queensschoolofcomputingdocker/gpu-jupyter-latest:13.2.1cudnn-2.20.0tf-u24.04-20260424-nightly"


def run(script, args, tmp_path, **env):
    bin_ = tmp_path / "bin"
    bin_.mkdir(exist_ok=True)
    (bin_ / "kubectl").write_text("#!/bin/sh\necho 'The connection to the server was refused' >&2\nexit 1\n")
    (bin_ / "kubectl").chmod(0o755)
    mail = tmp_path / "mail.txt"
    e = {"PATH": f"{bin_}:{os.environ['PATH']}", "HOME": str(tmp_path), "LOBOT_CLUSTER_DIR": str(tmp_path),
         "LOBOT_MAIL_TO_FILE": str(mail), "https_proxy": "http://127.0.0.1:9", "HTTPS_PROXY": "http://127.0.0.1:9",
         "USER": "croot", **env}
    p = subprocess.run(["bash", str(TOOLS / script), *args], env=e, capture_output=True, text=True, timeout=60)
    return p, (mail.read_text() if mail.exists() else "")


@pytest.mark.parametrize("script", ["image-pull.sh", "image-cleanup.sh"])
def test_a_run_that_stops_early_mails_why(script, tmp_path):
    p, mail = run(script, ["-i", TAG, "--yes"], tmp_path, LOBOT_RUN_BY="aaron (web)")
    assert p.returncode != 0
    subject = mail.splitlines()[0]
    assert "stopped early" in subject and "13.2.1cudnn-2.20.0tf-u24.04-20260424-nightly" in subject
    assert "kubectl cannot reach the cluster" in subject or "ERROR" in subject
    assert "gpu-jupyter-latest |" not in subject                  # the tag, not just the repository
    assert "aaron (web)" in mail                                  # who ran it
    assert "Run by" in (tmp_path / "logs").glob("*.log").__next__().read_text()


def test_noemail_still_means_no_mail(tmp_path):
    p, mail = run("image-pull.sh", ["-i", TAG, "--yes", "--noemail"], tmp_path)
    assert p.returncode != 0 and mail == ""


def test_run_by_falls_back_to_the_sudo_user(tmp_path):
    _, mail = run("image-cleanup.sh", ["-i", TAG, "--yes"], tmp_path, SUDO_USER="whb1")
    assert "run by whb1" in mail


def test_result_comes_first():
    log = ("=====\n Image Pull - Staggered Batch Run\n  🚀 Starting pull on gpu1...\n  disk before ...\n"
           "==========\n SUMMARY - Tue Dec  1\n==========\n ✅ Succeeded:  2\n ❌ Still failed: 1\n")
    h = qsc_mail.log_mail("❌ Completed With Errors", "failure", "image-pull.sh", log, "aaron (web)")
    assert h.index("Result") < h.index("Full log") < h.index("Starting pull on gpu1")
    assert h.index("Still failed") < h.index("Starting pull on gpu1")
    assert "run by aaron (web)" in h
    h = qsc_mail.log_mail("❌ stopped", "failure", "image-pull.sh", "❌ ERROR: kubectl cannot reach the cluster!\n")
    assert "Result" not in h and "kubectl cannot reach" in h      # stopped early: no summary, just the log
