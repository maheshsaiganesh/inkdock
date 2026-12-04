#!/bin/bash
# Runs every test. Needs Git Bash (or any bash), Python 3.11+ and the project's venv or dependencies. No Kindle, no network.
#   bash tests/run_all.sh
HERE="$(cd "$(dirname "$0")" && pwd)"; P="$(cd "$HERE/.." && pwd)"
PY="${PYTHON:-$P/.venv/Scripts/python.exe}"; [ -x "$PY" ] || PY="${PYTHON:-$P/.venv/bin/python}"; [ -x "$PY" ] || PY="${PYTHON:-python3}"; command -v "$PY" >/dev/null 2>&1 || PY=python
case "$PY" in */*) PY="$(cd "$(dirname "$PY")" && pwd)/$(basename "$PY")";; esac   # a relative PYTHON=.venv/bin/python breaks the shell suites (they cd to a temp dir)
export PYTHON="$PY"
fail=0
# The suites are independent, so they run side by side (a full run takes about as long as the slowest one, the Python host tests)
# and their output is printed afterwards in the usual order. SERIAL=1 runs them one after another, as before.
OUT="$(mktemp -d)"; trap 'rm -rf "$OUT"' EXIT
run() {  # $1 name, then the command; exit code to $OUT/$1.rc
    n="$1"; shift
    ( "$@" > "$OUT/$n.log" 2>&1; echo $? > "$OUT/$n.rc" ) &
    [ "${SERIAL:-0}" = 1 ] && wait
}
run host     "$PY" -X faulthandler -m unittest discover -s "$HERE" -p "test_host.py"
run gestures bash "$HERE/kindle/test_gestures_menu.sh"
# The auto watcher's scenarios wait in real time, so its five independent groups run side by side too (about 70 s instead of 5 min).
# Not on Windows: Git Bash starts processes slowly, and seven suites at once there ran the scenarios' time windows out. There the
# groups run one after another in a single job, as before (WATCHER_SERIAL=1 does the same anywhere).
case "$(uname -s 2>/dev/null)" in MINGW*|MSYS*|CYGWIN*) WATCHER_SERIAL="${WATCHER_SERIAL:-1}" ;; esac
if [ "${WATCHER_SERIAL:-0}" = 1 ]; then
    run watcherA bash -c 'for g in A B C D E; do GROUP=$g bash "$0" || exit 1; done' "$HERE/kindle/test_auto_watcher.sh"
    for g in B C D E; do echo 0 > "$OUT/watcher$g.rc"; : > "$OUT/watcher$g.log"; done
else
    for g in A B C D E; do run "watcher$g" env GROUP=$g bash "$HERE/kindle/test_auto_watcher.sh"; done
fi
run privacy  "$PY" "$P/scripts/privacy_check.py" --all
wait
echo "##### host (python)";                       cat "$OUT/host.log"
echo "##### Kindle: gestures, menu, status bar";  grep -E "FAIL|RESULT" "$OUT/gestures.log" || true
echo "##### Kindle: auto watcher";                for g in A B C D E; do grep -E "FAIL|RESULT" "$OUT/watcher$g.log" || true; done
echo "##### privacy guard on tracked files";      cat "$OUT/privacy.log"
for n in host gestures watcherA watcherB watcherC watcherD watcherE privacy; do [ "$(cat "$OUT/$n.rc" 2>/dev/null)" = 0 ] || fail=1; done
[ "$fail" -eq 0 ] && echo "ALL TESTS PASSED" || echo "SOMETHING FAILED"
# What just passed: the git tree of exactly the files tested (tracked or not, ignored ones aside) and when, in .cache/tests-passed,
# so a release step can skip running the same tests on the same files again. A failed run removes it.
rm -f "$P/.cache/tests-passed"
if [ "$fail" -eq 0 ] && git -C "$P" rev-parse --git-dir >/dev/null 2>&1; then
    idx="$(mktemp -u)"
    tree="$(cd "$P" && GIT_INDEX_FILE="$idx" git add -A . 2>/dev/null && GIT_INDEX_FILE="$idx" git write-tree 2>/dev/null)"
    rm -f "$idx"
    [ -n "$tree" ] && mkdir -p "$P/.cache" && echo "$tree $(date +%s)" > "$P/.cache/tests-passed"
fi
exit "$fail"
