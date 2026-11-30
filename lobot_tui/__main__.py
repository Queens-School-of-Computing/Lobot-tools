"""Entry point: python3 -m lobot_tui"""

import sys

from .app import LobotApp


def main():
    app = LobotApp()
    app.run()
    if app.return_code:
        # A crash: leave Textual's traceback on screen (don't clear) and say where the log is.
        if app.crash_path:
            print(f"\nlobot-tui stopped on an error. Details: {app.crash_path}", file=sys.stderr)
        sys.exit(app.return_code)
    # Clear terminal after exit (works on both alternate-screen and inline modes)
    sys.stdout.write("\033[2J\033[H")
    sys.stdout.flush()


if __name__ == "__main__":
    main()
