#!/bin/bash
# Runs every test. Needs Git Bash (or any bash), Python 3.11+ and the project's venv or dependencies. No Kindle, no network.
#   bash tests/run_all.sh
HERE="$(cd "$(dirname "$0")" && pwd)"; P="$(cd "$HERE/.." && pwd)"
PY="${PYTHON:-$P/.venv/Scripts/python.exe}"; [ -x "$PY" ] || PY="${PYTHON:-$P/.venv/bin/python}"; [ -x "$PY" ] || PY="${PYTHON:-python3}"; command -v "$PY" >/dev/null 2>&1 || PY=python
case "$PY" in */*) PY="$(cd "$(dirname "$PY")" && pwd)/$(basename "$PY")";; esac   # a relative PYTHON=.venv/bin/python breaks the shell suites (they cd to a temp dir)
export PYTHON="$PY"
fail=0
# The four suites are independent, so they run side by side (a full run takes about as long as the slowest one, the auto watcher's
# real-time waits) and their output is printed afterwards in the usual order. SERIAL=1 runs them one after another, as before.
OUT="$(mktemp -d)"; trap 'rm -rf "$OUT"' EXIT
run() {  # $1 name, then the command; exit code to $OUT/$1.rc
    n="$1"; shift
    ( "$@" > "$OUT/$n.log" 2>&1; echo $? > "$OUT/$n.rc" ) &
    [ "${SERIAL:-0}" = 1 ] && wait
}
run host     "$PY" -X faulthandler -m unittest discover -s "$HERE" -p "test_host.py"
run gestures bash "$HERE/kindle/test_gestures_menu.sh"
run watcher  bash "$HERE/kindle/test_auto_watcher.sh"
run privacy  "$PY" "$P/scripts/privacy_check.py" --all
wait
echo "##### host (python)";                       cat "$OUT/host.log"
echo "##### Kindle: gestures, menu, status bar";  grep -E "FAIL|RESULT" "$OUT/gestures.log" || true
echo "##### Kindle: auto watcher";                grep -E "FAIL|RESULT" "$OUT/watcher.log" || true
echo "##### privacy guard on tracked files";      cat "$OUT/privacy.log"
for n in host gestures watcher privacy; do [ "$(cat "$OUT/$n.rc" 2>/dev/null)" = 0 ] || fail=1; done
[ "$fail" -eq 0 ] && echo "ALL TESTS PASSED" || echo "SOMETHING FAILED"
exit "$fail"
