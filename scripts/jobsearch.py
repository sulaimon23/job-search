#!/usr/bin/env python3
"""job-search CLI entry point (Python 3.9 stdlib only)."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from jobsearch_lib.cli import main  # noqa: E402


def _utf8_streams():
    """Output is JSON with real characters (names, accents, other scripts); a Windows console code page must not crash it."""
    for stream in (sys.stdout, sys.stderr, sys.stdin):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is not None:
            try:
                reconfigure(encoding="utf-8")
            except (OSError, ValueError):
                pass


if __name__ == "__main__":
    _utf8_streams()
    sys.exit(main(sys.argv[1:]))
