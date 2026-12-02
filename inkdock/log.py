"""The one log function. It lives in its own module so the small long-running helpers (watch-usb, the wired supervisor)
do not load Pillow just to print a line (`canvas` re-exports it for older imports)."""
from __future__ import annotations

import sys


def log(*a) -> None:
    print(*a, file=sys.stderr, flush=True)
