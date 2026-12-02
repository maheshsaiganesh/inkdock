#!/bin/sh
# Mac host. Run from Terminal.app (it carries the Calendar/Reminders permission prompts EventKit needs).
#   serve            -> calendar+weather modes straight from this Mac (Kindle on a network it can reach)
#   export           -> keep a calendar snapshot fresh in a synced folder for the PC to read
#   push             -> offline mode: write frames to the USB-mounted Kindle
cd "$(dirname "$0")/.." || exit 1
case "$1" in
  export) shift; exec .venv/bin/python -m inkdock export-calendar --every 300 "$@" ;;   # e.g. --out ~/OneDrive/inkdock/calendar.json
  push)   shift; exec .venv/bin/python -m inkdock push "$@" ;;
  *)      exec .venv/bin/python -m inkdock serve ;;
esac
