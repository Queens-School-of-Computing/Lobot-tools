"""lobot-github-live: is GitHub serving the latest Lobot commit yet? See GITHUB-LIVE.md.

    lobot-github-live                       main's commit, the local checkout, and whether GitHub's
                                            .../main URLs serve that commit for the files the cluster reads
    lobot-github-live group-roles.yaml      the same, for just the files named
    lobot-github-live --wait [FILE ...]     wait until they are all live (default up to 10 minutes)

Exit status: 0 all live, 1 still stale (or --wait timed out), 2 GitHub couldn't be asked.
"""

from __future__ import annotations

import argparse
import sys

from . import BRANCH, CLUSTER_DIR, DEFAULT_FILES, REPO, GitHubError, ago, check, wait


def _fmt_secs(s: float) -> str:
    s = int(s)
    return f"{s // 60}m{s % 60:02d}s" if s >= 60 else f"{s}s"


def _print_files(status, quiet: bool) -> None:
    for f in status.files:
        if f.live is True:
            if not quiet:
                print(f"  ✓ {f.path}")
        elif f.live is False:
            print(f"  ⏳ {f.path}: {f.note}")
        else:  # not in the repo: likely a typo, so shown even with --quiet
            print(f"  – {f.path}: {f.note}")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="lobot-github-live",
                                 description="Which Lobot commit is main on, and is GitHub serving it yet?")
    ap.add_argument("files", nargs="*", metavar="FILE",
                    help="repo paths to check (default: the files the cluster reads from GitHub)")
    ap.add_argument("--wait", action="store_true", help="wait until every file is live")
    ap.add_argument("--timeout", type=float, default=600, help="seconds --wait gives up after (default 600)")
    ap.add_argument("--interval", type=float, default=15, help="seconds between checks with --wait (default 15)")
    ap.add_argument("--repo", default=REPO, help=f"GitHub repo (default {REPO})")
    ap.add_argument("--quiet", "-q", action="store_true", help="only print stale files and the result")
    args = ap.parse_args(argv)

    files = tuple(args.files) or DEFAULT_FILES
    try:
        status = check(files, repo=args.repo, branch=BRANCH, cluster_dir=CLUSTER_DIR)
    except GitHubError as e:
        print(f"lobot-github-live: {e}", file=sys.stderr)
        return 2

    c = status.commit
    detail = f'  "{c.message}"' if c.message else ""
    who = ", ".join(x for x in (c.author, ago(c.date)) if x)
    print(f"{args.repo.split('/')[-1]} {BRANCH} is at {c.short}{detail}" + (f"  ({who})" if who else ""))
    if status.local_head:
        if status.local_differs:
            print(f"{CLUSTER_DIR} is checked out at {status.local_head[:7]}, not {c.short}:"
                  f" cd {CLUSTER_DIR} && git pull --ff-only")
        elif not args.quiet:
            print(f"{CLUSTER_DIR} is up to date ({c.short})")
    if not args.quiet:
        print(f"GitHub's .../{BRANCH} URLs:")
    _print_files(status, args.quiet)

    if status.all_live:
        print(f"Live: GitHub serves {c.short} for {'these files' if args.files else 'every file the cluster reads'}.")
        return 0
    if not args.wait:
        print("Not live yet: GitHub can take up to ~5 minutes after a push. Re-run with --wait to wait for it.")
        return 1

    def poll(st, elapsed):
        names = ", ".join(f.path for f in st.stale)
        if names:
            print(f"  {_fmt_secs(elapsed)}: still waiting for {names}", flush=True)

    print(f"Waiting up to {_fmt_secs(args.timeout)} (checking every {_fmt_secs(args.interval)})...", flush=True)
    try:
        status = wait(status, timeout=args.timeout, interval=args.interval, on_poll=poll)
    except GitHubError as e:
        print(f"lobot-github-live: {e}", file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        print("\nStopped.")
        return 1
    if status.all_live:
        print(f"Live: GitHub now serves {c.short}.")
        return 0
    print(f"Gave up after {_fmt_secs(args.timeout)}; still stale: {', '.join(f.path for f in status.stale)}")
    return 1


if __name__ == "__main__":
    sys.exit(main())
