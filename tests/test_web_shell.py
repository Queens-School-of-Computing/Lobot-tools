"""lobot-tui-web-shell: the forced command socdocs' ssh key runs on a control plane.

It must only ever start lobot-tui for "<name> <columns> <rows>", and refuse
anything else. Runs the real script; never reaches sudo or lobot-tui.
"""

import os
import subprocess
from pathlib import Path

import pytest

SHELL = Path(__file__).resolve().parent.parent / "lobot-tui-web-shell"


def run(ssh_command=None, args=(), **env):
    e = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "HOME": os.environ.get("HOME", "/tmp")}
    if ssh_command is not None:
        e["SSH_ORIGINAL_COMMAND"] = ssh_command
    e.update(env)
    return subprocess.run([str(SHELL), *args], env=e, capture_output=True, text=True, timeout=10)


@pytest.mark.parametrize(
    "ssh_command, why",
    [
        ("", "expected: NAME COLUMNS ROWS"),
        ("bash -i", "expected: NAME COLUMNS ROWS"),
        ("aaron 120", "expected: NAME COLUMNS ROWS"),
        ("aaron 120 40 extra", "expected: NAME COLUMNS ROWS"),
        ("Aaron 120 40", "bad name"),
        ("root;id 120 40", "bad name"),
        ("$(id) 120 40", "bad name"),
        ("aaron 10 40", "bad width"),
        ("aaron 120x 40", "bad width"),
        ("aaron 120 5", "bad height"),
        ("aaron * 40", "bad width"),
    ],
)
def test_refuses_anything_but_name_columns_rows(ssh_command, why):
    r = run(ssh_command)
    assert r.returncode == 2
    assert why in r.stderr
    assert r.stdout == ""


def test_refuses_arguments_on_the_command_line():
    r = run("aaron 120 40", args=("aaron", "120", "40"))
    assert r.returncode == 2 and "no arguments" in r.stderr


def test_run_half_is_only_for_croot():
    """A valid request re-runs the script with --run (here without sudo): as anyone but croot it stops."""
    if os.environ.get("USER") == "croot":
        pytest.skip("running as croot")
    r = run("aaron 120 40", LOBOT_TUI_WEB_SUDO="")
    assert r.returncode == 2 and "--run is for croot" in r.stderr
    assert r.stdout == ""
