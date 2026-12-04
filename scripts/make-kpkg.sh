#!/bin/bash
# Build the KPM package (.kpkg) of the Kindle side: kindle/kpm/ (manifest, install/uninstall/launch hooks, scriptlet) plus the
# client kindle/inkdock/inkdock.sh as payload/inkdock.sh. The package version is the host's (inkdock/__init__.py __version__).
#   bash scripts/make-kpkg.sh [OUT_DIR]          (default dist/kpm; prints the .kpkg path last)
# Packs with KindleModding's kpm-helper.py (https://kindlemodding.org/kindle-dev/kpm/creating-a-package.html), pinned to one commit
# (raw.githubusercontent.com at a commit id serves exactly that commit's file); it is downloaded once into .cache/kpm. Needs Python 3.12+ (the helper uses nested f-string quotes).
# KPM_HELPER=/path/to/kpm-helper.py uses a local copy instead.
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
OUT="${1:-$ROOT/dist/kpm}"
PY="${PYTHON:-python3}"
HELPER_COMMIT=4800e09412ceee6cc85ca924dc13fb27ba867d9b

helper="${KPM_HELPER:-$ROOT/.cache/kpm/kpm-helper-$HELPER_COMMIT.py}"
if [ ! -f "$helper" ]; then
    mkdir -p "$(dirname "$helper")"
    curl -fsSL --proto '=https' -o "$helper.part" "https://raw.githubusercontent.com/KindleModding/KPM/$HELPER_COMMIT/kpm-helper.py"
    mv -f "$helper.part" "$helper"
fi

ver="$(sed -n 's/^__version__ = "\([0-9]*\.[0-9]*\.[0-9]*\)".*/\1/p' "$ROOT/inkdock/__init__.py")"
[ -n "$ver" ] || { echo "no __version__ in inkdock/__init__.py" >&2; exit 1; }

STAGE="$(mktemp -d)"; trap 'rm -rf "$STAGE"' EXIT
PKG="$STAGE/inkdock"
mkdir -p "$PKG/payload"
cp -R "$ROOT/kindle/kpm/." "$PKG/"
cp "$ROOT/kindle/inkdock/inkdock.sh" "$PKG/payload/inkdock.sh"
find "$PKG" \( -name '.DS_Store' -o -name '._*' \) -delete
# the library cover (kindle/cover.png, drawn by inkdock/cover.py) goes inline into the scriptlet, right after "# Author:"
# (SH_Integration reads only the first 6 lines of a scriptlet)
"$PY" - "$PKG/scriptlets/InkDock.sh" "$ROOT/kindle/cover.png" <<'PYEOF'
import base64, sys
path, cover = sys.argv[1], sys.argv[2]
s = open(path, encoding="utf-8").read()
head, sep, rest = s.partition("# Author: inkdock\n")
assert sep, "the scriptlet has no '# Author: inkdock' line"
line = "# Icon: data:image/png;base64," + base64.b64encode(open(cover, "rb").read()).decode("ascii") + "\n"
open(path, "w", encoding="utf-8", newline="\n").write(head + sep + line + rest)
PYEOF
chmod 755 "$PKG"/*.sh "$PKG"/scriptlets/*.sh "$PKG"/payload/inkdock.sh
for f in "$PKG"/*.sh "$PKG"/scriptlets/*.sh "$PKG"/payload/inkdock.sh; do
    head -n 1 "$f" | grep -qx '#!/bin/sh' || { echo "$f: must start with #!/bin/sh" >&2; exit 1; }
    sh -n "$f" 2>/dev/null || bash --posix -n "$f"
done

# the package version follows the host release
"$PY" - "$PKG/manifest.json" "$ver" <<'PYEOF'
import json, sys
path, ver = sys.argv[1], sys.argv[2]
m = json.load(open(path, encoding="utf-8"))
m["version"] = [int(x) for x in ver.split(".")]
open(path, "w", encoding="utf-8").write(json.dumps(m, indent=2) + "\n")
PYEOF

mkdir -p "$OUT"
rm -f "$OUT"/inkdock_"$ver"_*.kpkg
"$PY" "$helper" package pack "$PKG" "$OUT"
kpkg="$(ls "$OUT"/inkdock_"$ver"_*.kpkg)"

# Same layout, but no builder's user name, uid or clock in the archive: owner root, and every time stamp the last commit's, so the
# same commit always builds the same bytes.
when="${SOURCE_DATE_EPOCH:-$(git -C "$ROOT" log -1 --format=%ct 2>/dev/null || echo 0)}"
"$PY" - "$kpkg" "$when" <<'PYEOF'
import gzip, io, sys, tarfile
path, when = sys.argv[1], int(sys.argv[2])
with tarfile.open(path, "r:gz") as src:
    members = [(m, src.extractfile(m).read() if m.isfile() else None) for m in src.getmembers()]
buf = io.BytesIO()
with gzip.GzipFile(fileobj=buf, mode="wb", compresslevel=9, mtime=when) as gz, tarfile.open(fileobj=gz, mode="w", format=tarfile.USTAR_FORMAT) as dst:
    for m, data in sorted(members, key=lambda md: md[0].name):
        m.uid = m.gid = 0
        m.uname = m.gname = "root"
        m.mtime = when
        dst.addfile(m, io.BytesIO(data) if data is not None else None)
open(path, "wb").write(buf.getvalue())
PYEOF
echo "$kpkg"
