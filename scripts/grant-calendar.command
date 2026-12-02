#!/bin/sh
# Opens in Terminal.app so macOS attributes the Calendar/Reminders permission to Terminal.
# Prints access state and COUNTS ONLY (no event or reminder titles).
cd "$(dirname "$0")/.." || exit 1
echo "inkdock: requesting Calendar + Reminders access. Click Allow in each macOS prompt..."
.venv/bin/python -m inkdock check-calendar 2>&1 | tee .cache/calendar-check.txt
echo; echo "Done. You can close this window."
