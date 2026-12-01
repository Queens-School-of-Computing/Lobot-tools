#!/bin/bash
# Launcher for lobot-collector service.
# WorkingDirectory must be the tools directory so lobot_tui is importable.
TOOLS_DIR="${LOBOT_TOOLS_DIR:-/opt/Lobot/tools}"
# lobot_tui and lobot_status (the mails' theme) are beside it: importable from anywhere, not only from there
export PYTHONPATH="$TOOLS_DIR${PYTHONPATH:+:$PYTHONPATH}"
exec "$TOOLS_DIR/lobot_collector/.venv/bin/python3" -m lobot_collector
