"""Privacy guard: refuses a commit that stages personal or secret information.

  python scripts/privacy_check.py --staged     what is about to be committed (this is what the pre-commit hook runs)
  python scripts/privacy_check.py --added      only the LINES the staged changes add (a release: text already published is not re-judged)
  python scripts/privacy_check.py --all        every tracked file
  python scripts/privacy_check.py --history    every file in every commit (what a push would publish)

Generic rules are built in (emails, MAC addresses, coordinates, stray IP addresses, home-directory paths, keys, tokens,
files that must never be committed). YOUR OWN terms (name, city, hardware models, hostnames...) go one regex per line in
secrets/privacy-patterns.txt, which git ignores, so the list itself is never published.
"""
from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SKIP_SUFFIX = {".ttf", ".png", ".jpg", ".jpeg", ".webp", ".gif", ".mp4", ".webm", ".mov", ".pyc", ".ico"}   # binary media: their bytes can look like text
FORBIDDEN_PATH = re.compile(r"(^|/)(secrets/|logs/|private/|backup/|dist/|\.venv/|config\.toml$|\.env$|shared\.toml$|shared-settings\.json[^/]*$|calendar\.json[^/]*$|canvas_feed$)|\.(pem|key|p8|p12|pfx)$", re.I)

IPV4 = re.compile(r"(?<![\d.])(\d{1,3})\.(\d{1,3})\.(\d{1,3})\.(\d{1,3})(?![\d.])")
GENERIC = [
    ("email address", re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,}")),
    ("MAC address", re.compile(r"(?<![0-9A-Fa-f])(?:[0-9A-Fa-f]{2}[:-]){5}[0-9A-Fa-f]{2}(?![0-9A-Fa-f])")),
    ("coordinates", re.compile(r"-?\d{1,3}\.\d{3,}\s*,\s*-?\d{1,3}\.\d{3,}")),
    ("home-directory path", re.compile(r"(?i)(?:[A-Z]:[\\/]Users[\\/]|/Users/|/home/)(?!you\b|user\b|name\b|<|\$|%|\.\.\.|\{)[A-Za-z0-9._-]+")),
    ("private key", re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----")),
    ("bearer token", re.compile(r"(?i)bearer\s+[A-Za-z0-9._~+/-]{20,}")),
    ("Canvas calendar-feed URL", re.compile(r"(?i)/feeds/calendars/user_[A-Za-z0-9]+\.ics|webcal://[^\s\"']*/feeds/calendars/")),
    ("long random string", re.compile(r"(?<![A-Za-z0-9_/+-])[A-Za-z0-9_-]{43,}(?![A-Za-z0-9_/+-])")),
]
EMAIL_OK = ("noreply@anthropic.com", "users.noreply.github.com", "@example.", "@types/", "you@", "name@", "@localhost")
IP_OK_PREFIX = ("127.", "0.0.0.0", "255.", "192.168.15.", "169.254.", "192.0.2.", "198.51.100.", "203.0.113.", "100.64.0.0")  # RFC 5737 documentation ranges (never real) and the NAME of the shared 100.64.0.0/10 range Tailscale uses (a network constant, not a device);  # 192.168.15.x = the Kindle firmware's own USB-network defaults


def own_patterns() -> list[re.Pattern]:
    f = ROOT / "secrets" / "privacy-patterns.txt"
    out = []
    if f.exists():
        for line in f.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if line and not line.startswith("#"):
                out.append(re.compile(line, re.I))
    return out


def scan_text(path: str, text: str, mine: list[re.Pattern]) -> list[str]:
    found = []
    for n, line in enumerate(text.splitlines(), 1):
        for label, rx in GENERIC:
            for m in rx.finditer(line):
                hit = m.group(0)
                if label == "email address" and any(k in hit for k in EMAIL_OK):
                    continue
                if label == "long random string" and ("/" in hit or hit.count("-") > 6 or hit.isalpha() or hit.startswith("test_")):
                    continue
                found.append(f"{path}:{n}: {label}: {hit[:60]}")
        for m in IPV4.finditer(line):
            ip = m.group(0)
            if all(0 <= int(g) <= 255 for g in m.groups()) and not ip.startswith(IP_OK_PREFIX) and not line.lstrip().startswith(("# e.g.", "#   e.g.")):
                found.append(f"{path}:{n}: IP address: {ip}")
        for rx in mine:
            m = rx.search(line)
            if m:
                found.append(f"{path}:{n}: your private term (secrets/privacy-patterns.txt): {m.group(0)}")
    return found


def git(*args: str) -> str:
    return subprocess.run(["git", *args], cwd=ROOT, capture_output=True, text=True, check=True, encoding="utf-8", errors="replace").stdout


def check_paths(paths: list[str], show) -> list[str]:
    mine, bad = own_patterns(), []
    for p in paths:
        if FORBIDDEN_PATH.search(p):
            bad.append(f"{p}: a file that must never be committed")
            continue
        if Path(p).suffix.lower() in SKIP_SUFFIX:
            continue
        try:
            bad += scan_text(p, show(p), mine)
        except (subprocess.CalledProcessError, UnicodeDecodeError):
            continue
    return bad


def added_lines(diff: str) -> dict[str, list[tuple[int, str]]]:
    """`git diff -U0` text -> {path: [(line number in the new file, added text)]}. Deleted files and removed lines are not listed."""
    out: dict[str, list[tuple[int, str]]] = {}
    path, n = None, 0
    for line in diff.splitlines():
        if line.startswith("+++ "):
            path = None if line[4:] == "/dev/null" else line[6:] if line.startswith("+++ b/") else line[4:]
            if path is not None:
                out.setdefault(path, [])
        elif line.startswith("@@"):
            m = re.match(r"@@ -\d+(?:,\d+)? \+(\d+)", line)
            n = int(m.group(1)) if m else 0
        elif path is not None and line.startswith("+"):
            out[path].append((n, line[1:]))
            n += 1
    return out


def check_added(diff: str) -> list[str]:
    mine, bad = own_patterns(), []
    for p, lines in added_lines(diff).items():
        if FORBIDDEN_PATH.search(p):
            bad.append(f"{p}: a file that must never be committed")
            continue
        if Path(p).suffix.lower() in SKIP_SUFFIX:
            continue
        for n, text in lines:
            bad += [re.sub(r"^([^:]*):1:", lambda m: f"{m.group(1)}:{n}:", f, count=1) for f in scan_text(p, text, mine)]
    return bad


def main() -> int:
    mode = sys.argv[1] if len(sys.argv) > 1 else "--staged"
    problems: list[str] = []
    if mode == "--staged":
        names = git("diff", "--cached", "--name-only", "--diff-filter=ACM").splitlines()
        problems = check_paths(names, lambda p: git("show", f":{p}"))
    elif mode == "--added":
        problems = check_added(git("diff", "--cached", "-U0", "--no-color", "--diff-filter=ACMR"))
    elif mode == "--all":
        names = [n for n in git("ls-files").splitlines() if (ROOT / n).is_file()]   # a file deleted but not yet committed is skipped
        problems = check_paths(names, lambda p: (ROOT / p).read_text(encoding="utf-8", errors="replace"))
    elif mode == "--history":
        for c in git("rev-list", "--all").split():
            names = git("ls-tree", "-r", "--name-only", c).splitlines()
            problems += [f"[{c[:7]}] {x}" for x in check_paths(names, lambda p, c=c: git("show", f"{c}:{p}"))]
    else:
        print(__doc__)
        return 2
    if problems:
        print(f"PRIVACY CHECK FAILED ({len(problems)} finding(s)):", file=sys.stderr)
        for x in dict.fromkeys(problems):
            print("  " + x, file=sys.stderr)
        print("\nFix the lines above (or unstage the file). Placeholders such as you@example.com are allowed.", file=sys.stderr)
        return 1
    print(f"privacy check ({mode}): clean")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
