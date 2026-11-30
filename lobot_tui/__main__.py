"""Entry point: python3 -m lobot_tui"""

import sys

from .app import LobotApp
from .config import VIA_WEB


def main():
    app = LobotApp()
    app.run()
    if app.return_code:
        # A crash: leave Textual's traceback on screen (don't clear) and say where the log is.
        if app.crash_path and not VIA_WEB:
            print(f"\nlobot-tui stopped on an error. Details: {app.crash_path}", file=sys.stderr)
        sys.exit(app.return_code)
    # Clear terminal after exit (works on both alternate-screen and inline modes). Not in the browser:
    # there stdout is the web driver's channel, and nothing else may be written to it.
    if not VIA_WEB:
        sys.stdout.write("\033[2J\033[H")
        sys.stdout.flush()


if __name__ == "__main__":
    main()
