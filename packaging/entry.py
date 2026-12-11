# SPDX-License-Identifier: AGPL-3.0-or-later
"""The installed app's server program (statspad.exe; macOS statspad), bundled with and started by the tray app
(desktop/): the same command line as `python -m statspad` (statspad/cli.py)."""
import sys


def line_buffered(streams):
    """The tray app reads the server's output through a pipe and stamps each line into the log as it arrives. A
    frozen program ignores PYTHONUNBUFFERED, and a pipe is block-buffered, so lines would reach the log only in
    bursts (or at exit): flush at every line instead."""
    for s in streams:
        if s is not None and hasattr(s, "reconfigure") and not s.isatty():
            s.reconfigure(line_buffering=True)


if __name__ == "__main__":
    line_buffered((sys.stdout, sys.stderr))
    from statspad.cli import main
    sys.exit(main())
