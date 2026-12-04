"""The one log function. It lives in its own module so the small long-running helpers (watch-usb, the wired supervisor)
do not load Pillow just to print a line (`canvas` re-exports it for older imports)."""
from __future__ import annotations

import sys
import time


def log(*a) -> None:
    """One line on stderr (logs/server.log under the login agents), with the local time first so a line can be matched with the
    Kindle's own log (inkdock.log has times too)."""
    print(time.strftime("%Y-%m-%d %H:%M:%S"), *a, file=sys.stderr, flush=True)
