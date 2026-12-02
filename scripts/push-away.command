#!/bin/sh
# Terminal.app context (has the Calendar/Reminders permission): render live frames and write them to the USB-mounted Kindle's inbox.
cd "$(dirname "$0")/.." || exit 1
.venv/bin/python -m inkdock push 2>&1 | tee .cache/push.txt
echo PUSHDONE >> .cache/push.txt
