"""Wired link: serve the dashboard to a Kindle on the USB cable.

The Kindle's USB-network gadget appears on this PC as a network adapter fixed at 192.168.15.200 (the Kindle is
192.168.15.244). That adapter only exists while the Kindle is in network mode, so this supervisor binds the server
to that address when it appears and drops it when it vanishes. Idle cost is one tiny socket test every 3 seconds.

Optional auto_eject: when the Kindle shows up as a USB drive, leave it a note saying "this is the PC" and eject it
(what you would do by hand). The Kindle sees the note, leaves drive mode and starts the PC view by itself. Only acts on
a removable drive labelled "Kindle" that holds inkdock/auto.conf. Close the server to get plain drive behaviour back.
"""
from __future__ import annotations

import ctypes
import os
import re
import socket
import string
import subprocess
import sys
import threading
import time
import traceback
from pathlib import Path

from .log import log


def ip_present(ip: str) -> bool:
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        s.bind((ip, 0))
        return True
    except OSError:
        return False
    finally:
        s.close()


def kindle_drive(label: str = "Kindle") -> str | None:
    """Drive letter (Windows) or mount path (macOS) of the removable volume labelled `label` that has inkdock/auto.conf, else None."""
    if sys.platform == "darwin":
        root = Path("/Volumes") / label
        return str(root) if (root / "inkdock" / "auto.conf").exists() else None
    k32 = getattr(ctypes, "windll", None)
    if k32 is None:
        return None
    k32 = k32.kernel32
    buf = ctypes.create_unicode_buffer(261)
    for letter in string.ascii_uppercase:
        root = f"{letter}:\\"
        if k32.GetDriveTypeW(root) != 2:  # DRIVE_REMOVABLE
            continue
        if k32.GetVolumeInformationW(root, buf, 261, None, None, None, None, 0) and buf.value.lower() == label.lower():
            if (Path(root) / "inkdock" / "auto.conf").exists():
                return f"{letter}:"
    return None


def _vol(drive: str) -> Path:
    """The volume's root. A bare Windows drive ('E:') means 'the current directory on E:', so it needs its separator;
    anything else (a path, e.g. in tests or on another OS) is used as given."""
    return Path(drive + os.sep) if len(drive) == 2 and drive[1] == ":" else Path(drive)


def wants_files(drive: str) -> bool:
    """The Kindle's menu > USB drive leaves inkdock/keep: the user wants the drive for file access, so do not eject it."""
    return (_vol(drive) / "inkdock" / "keep").exists()


_dirty_denied_logged = False


def _fsctl_dirty(drive: str) -> bool | None:
    """Ask Windows directly for the volume's dirty flag; None if it refuses. Refused on the system drive without elevation (reproduced);
    whether a removable volume allows it is unverified on a real PC."""
    if getattr(ctypes, "windll", None) is None:
        return None
    from ctypes import wintypes
    k = ctypes.WinDLL("kernel32", use_last_error=True)      # its own handle: these argtypes must not affect other kernel32 callers
    k.CreateFileW.restype = wintypes.HANDLE
    k.CreateFileW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE]
    k.DeviceIoControl.argtypes = [wintypes.HANDLE, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD,
                                  ctypes.POINTER(wintypes.DWORD), ctypes.c_void_p]
    k.CloseHandle.argtypes = [wintypes.HANDLE]
    h = k.CreateFileW("\\\\.\\" + drive.rstrip("\\/"), 0x80000000, 3, None, 3, 0, None)   # GENERIC_READ, share read+write, OPEN_EXISTING
    if h == wintypes.HANDLE(-1).value:
        return None
    try:
        flags, returned = wintypes.DWORD(0), wintypes.DWORD(0)
        ok = k.DeviceIoControl(h, 0x00090078, None, 0, ctypes.byref(flags), 4, ctypes.byref(returned), None)   # FSCTL_IS_VOLUME_DIRTY
        return bool(flags.value & 1) if ok else None                                                            # VOLUME_IS_DIRTY
    finally:
        k.CloseHandle(h)


def is_dirty(drive: str) -> bool:
    """True if Windows has flagged the volume as not cleanly unmounted (the 'problem with this drive' state).
    Not checked on macOS (a verify pass is slow and macOS repairs FAT itself)."""
    if sys.platform == "darwin":
        return False
    direct = _fsctl_dirty(drive)
    if direct is not None:
        return direct
    try:
        r = subprocess.run(["fsutil", "dirty", "query", drive], capture_output=True, text=True, timeout=10,
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except (OSError, subprocess.SubprocessError):
        return False
    out = (r.stdout + r.stderr).lower()
    if "denied" in out or "error 5" in out:
        global _dirty_denied_logged
        if not _dirty_denied_logged:
            _dirty_denied_logged = True
            log("wired: cannot check the drive's dirty flag without elevation; ejecting without that check")
        return False
    return "is dirty" in out and "not dirty" not in out


def write_note(drive: str, host: str = "pc") -> None:
    """inkdock/host = '<pc|mac> <epoch>'; written atomically so the Kindle never reads half a line."""
    d = _vol(drive) / "inkdock"
    tmp = d / ".host.tmp"
    with open(tmp, "w", encoding="ascii", newline="\n") as f:
        f.write(f"{host} {int(time.time())}\n")
        f.flush()
        os.fsync(f.fileno())  # on the flash before the eject, so the Kindle never sees a half-written note
    os.replace(tmp, d / "host")


RETRY_ROUNDS = 6    # eject rounds before giving up and leaving the drive for the user
RETRY_AFTER = 20.0  # seconds between rounds
EJECT_WAIT = 8.0    # seconds to wait for the drive to vanish after an eject


EJECT_FALLBACK = [False]   # [wired] eject_fallback (set by `serve --wired` / `handback`): lock+dismount+eject the volume when the Shell verb failed
FALLBACK_SETTLE = 6.0      # seconds the drive gets to vanish after the Shell verb before the fallback is tried


def _kernel32():
    from ctypes import wintypes
    k = ctypes.WinDLL("kernel32", use_last_error=True)      # its own handle: these argtypes must not affect other kernel32 callers
    k.CreateFileW.restype = wintypes.HANDLE
    k.CreateFileW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE]
    k.DeviceIoControl.argtypes = [wintypes.HANDLE, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD,
                                  ctypes.POINTER(wintypes.DWORD), ctypes.c_void_p]
    k.CloseHandle.argtypes = [wintypes.HANDLE]
    return k


FSCTL_LOCK_VOLUME, FSCTL_DISMOUNT_VOLUME = 0x00090018, 0x00090020
IOCTL_STORAGE_MEDIA_REMOVAL, IOCTL_STORAGE_EJECT_MEDIA = 0x002D4804, 0x002D4808


def _eject_fallback(drive: str, k=None) -> bool:
    """Windows only: take the volume's lock, dismount it and ask the device to eject, the way Explorer does underneath the Shell verb.
    If the lock is refused (something still has files open) nothing else is attempted and False is returned. `k` is a kernel32 stand-in for
    tests. UNVERIFIED on the real Kindle: whether it treats the ioctl as a removal is not known."""
    if not re.fullmatch(r"[A-Z]:", drive or ""):
        return False
    if k is None:
        if getattr(ctypes, "windll", None) is None:
            return False
        k = _kernel32()
    from ctypes import wintypes
    h = k.CreateFileW("\\\\.\\" + drive, 0xC0000000, 3, None, 3, 0, None)   # GENERIC_READ|WRITE, share read+write, OPEN_EXISTING
    if h in (None, wintypes.HANDLE(-1).value, -1):
        return False
    returned = wintypes.DWORD(0)

    def ioctl(code: int, data=None, size: int = 0) -> bool:
        return bool(k.DeviceIoControl(h, code, data, size, None, 0, ctypes.byref(returned), None))
    try:
        if not ioctl(FSCTL_LOCK_VOLUME):
            log(f"wired: {drive} is in use (the volume lock was refused); not forcing the eject")
            return False
        if not ioctl(FSCTL_DISMOUNT_VOLUME):
            return False
        allow = ctypes.create_string_buffer(1)       # PREVENT_MEDIA_REMOVAL { BOOLEAN PreventMediaRemoval = FALSE }
        ioctl(IOCTL_STORAGE_MEDIA_REMOVAL, allow, 1)
        return ioctl(IOCTL_STORAGE_EJECT_MEDIA)
    finally:
        k.CloseHandle(h)


def eject(drive: str, fallback: bool | None = None) -> bool:
    if sys.platform == "darwin":
        try:
            return subprocess.run(["diskutil", "eject", drive], timeout=30, capture_output=True).returncode == 0
        except (OSError, subprocess.SubprocessError):
            return False
    # InvokeVerb returns at once and the verb runs inside this process, so PowerShell stays alive a moment for it to finish.
    # Unverified on a real PC whether this cures the "ignored from a hidden subprocess" eject.
    ps = f'(New-Object -ComObject Shell.Application).Namespace(17).ParseName("{drive}\\").InvokeVerb("Eject"); Start-Sleep -Seconds 6'
    try:
        subprocess.run(["powershell", "-NoProfile", "-Command", ps], timeout=30, capture_output=True,
                       creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except (OSError, subprocess.SubprocessError):
        return False
    # True means "the verb ran", not "the drive is gone" (callers poll for that). Only when the fallback is on is the drive checked here.
    if EJECT_FALLBACK[0] if fallback is None else fallback:
        end = time.monotonic() + FALLBACK_SETTLE
        while _vol(drive).exists() and time.monotonic() < end:
            time.sleep(0.5)
        if _vol(drive).exists():
            log(f"wired: the Shell eject did not release {drive}; trying the volume lock + dismount")
            return _eject_fallback(drive)
    return True


HANDBACK_ATTEMPTS = 3   # eject rounds `handback` / the panel's Resume try before telling the user to eject by hand
HANDBACK_GAP = 10.0     # seconds between rounds


def handback(drive: str | None = None, attempts: int | None = None, gap: float | None = None) -> tuple[bool, str]:
    """Give a Kindle that is mounted as a drive back to its dashboard: drop the 'keep' marker Menu > USB drive left, leave a FRESH PC note
    (the Kindle only trusts one younger than AUTO_HOST_MAX_AGE, so every round writes a new one) and eject, trying again when the eject is
    ignored. Shared by `python -m inkdock handback` and the control panel's Resume. Returns (ok, message)."""
    attempts = HANDBACK_ATTEMPTS if attempts is None else attempts
    gap = HANDBACK_GAP if gap is None else gap
    d = drive or kindle_drive()
    if not d:
        return False, "no mounted Kindle drive found"
    try:
        (_vol(d) / "inkdock" / "keep").unlink(missing_ok=True)
    except OSError as e:
        return False, f"could not hand over {d}: {e}"
    for n in range(1, attempts + 1):
        if not kindle_drive():          # an earlier round's eject finished late: nothing left to do
            return True, f"left the note on {d} and ejected it"
        try:
            write_note(d, "pc")
        except OSError as e:
            return (True, f"left the note on {d} and ejected it") if not kindle_drive() else (False, f"could not hand over {d}: {e}")
        eject(d)
        end = time.monotonic() + EJECT_WAIT
        while True:
            if not kindle_drive():
                return True, f"left the note on {d} and ejected it" + (f" (on try {n})" if n > 1 else "")
            if time.monotonic() >= end:
                break
            time.sleep(0.5)
        if n < attempts:
            time.sleep(gap)
    return False, f"left the note on {d} but it would not eject after {attempts} tries: close anything using it, or eject it by hand"


_lock_fh = None   # the open lock file; keeping it open is what holds the lock (the OS drops it if the process dies)


def _lock_path() -> Path:
    from . import config
    return config.ROOT / ".cache" / "serve.lock"


def _try_lock(path: Path):
    """Open `path` and take an exclusive non-blocking lock on it; the open file, or None if someone else holds it."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fh = open(path, "a+b")
    try:
        if sys.platform == "win32":
            import msvcrt
            fh.seek(0)
            msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        fh.close()
        return None
    return fh


def _unlock(fh) -> None:
    try:
        if sys.platform == "win32":
            import msvcrt
            fh.seek(0)
            msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1)
    except OSError:
        pass
    fh.close()


def single_instance(wait: float = 10.0, path: Path | None = None) -> bool:
    """Take the 'one wired server per machine' lock, retrying for `wait` seconds (a server that is just restarting still holds
    it for a moment). False = another server is running. Two servers on one port both answer on Windows, so the port alone
    cannot be the guard."""
    global _lock_fh
    if _lock_fh is not None:
        return True
    path = path or _lock_path()
    deadline = time.monotonic() + wait
    while True:
        fh = _try_lock(path)
        if fh is not None:
            _lock_fh = fh
            return True
        if time.monotonic() >= deadline:
            return False
        time.sleep(0.25)


def release_instance() -> None:
    global _lock_fh
    if _lock_fh is not None:
        _unlock(_lock_fh)
        _lock_fh = None


def run(hub, token: str, ip: str, port: int, cert: str, key: str, *, auto_eject: bool = False,
        poll: float = 3.0, settle: float = 6.0, find=None, note=None, eject_fn=None, keep_fn=None, dirty_fn=None,
        tailnet_ip=None, tailnet_port: int | None = None, idle_exit: float = 0.0, peer_token: str = "") -> None:
    """`tailnet_ip` (a function returning this machine's Tailscale address, or "") adds a second listener bound to that address only:
    the same server, token and pinned certificate, for a Kindle on Wi-Fi. `idle_exit` > 0: return once no Kindle is on the cable and
    nothing has asked for that many seconds (a server the watcher woke for a wireless Kindle)."""
    from .server import serve
    httpd = None
    tn_httpd, tn_bound = None, ""
    started = time.time()
    ejected_for: str | None = None
    seen_since: float | None = None
    tries = 0   # failed eject rounds for the drive now mounted
    last_err = ""   # the last unexpected error that was logged (the same one is not logged again)
    find, note, eject_fn = find or kindle_drive, note or write_note, eject_fn or eject
    keep_fn = keep_fn or wants_files
    dirty_fn = dirty_fn or is_dirty
    log(f"wired: waiting for the Kindle's USB network ({ip}) ...")
    try:
        while True:
            try:
                if httpd is None and ip_present(ip):
                    try:
                        httpd = serve(hub, token, ip, port, cert, key, **({"peer_token": peer_token} if peer_token else {}))
                        threading.Thread(target=httpd.serve_forever, daemon=True, name="wired-http").start()
                    except OSError as e:  # address still settling (tentative) or port busy: retry
                        log(f"wired: cannot bind {ip}:{port} yet ({e})")
                        httpd = None
                elif httpd is not None and not _address_alive(ip):
                    log("wired: the Kindle's USB network went away; waiting")
                    httpd.shutdown()
                    httpd.server_close()
                    httpd = None
                if tailnet_ip is not None:
                    tip = tailnet_ip()
                    if tn_httpd is not None and (tip != tn_bound or not _address_alive(tn_bound)):
                        log("wired: the Tailscale address went away; closed its listener")
                        tn_httpd.shutdown()
                        tn_httpd.server_close()
                        tn_httpd, tn_bound = None, ""
                    if tn_httpd is None and tip:
                        try:
                            tn_httpd = serve(hub, token, tip, tailnet_port or port, cert, key, **({"peer_token": peer_token} if peer_token else {}))
                            threading.Thread(target=tn_httpd.serve_forever, daemon=True, name="tailnet-http").start()
                            tn_bound = tip
                        except OSError as e:   # the watcher may still hold the port for a moment
                            if str(e) != last_err:
                                last_err = str(e)
                                log(f"wired: cannot bind the Tailscale address yet ({e})")
                            tn_httpd = None
                if idle_exit > 0 and httpd is None:
                    last_req = getattr(hub, "last_req", None)
                    # the other computer reading this one's stats (Performance from either computer) keeps it up too
                    if time.time() - max(started, last_req[0] if last_req else 0.0, getattr(hub, "last_peer", 0.0)) >= idle_exit:
                        log(f"wired: no Kindle on the cable and no request for {idle_exit:.0f} s; stopping (the watcher starts it again)")
                        return
                if auto_eject:
                    d = find()
                    if not d:
                        ejected_for = seen_since = None
                        tries = 0
                    elif d != ejected_for:
                        seen_since = seen_since or time.monotonic()
                        if time.monotonic() - seen_since >= settle:  # let Windows finish mounting before touching it
                            if keep_fn(d):
                                log(f"wired: {d} was opened on purpose (Kindle menu > USB drive); leaving it mounted")
                                ejected_for = d
                                time.sleep(poll)
                                continue
                            if dirty_fn(d):
                                log(f"wired: {d} is flagged 'not cleanly unmounted'; leaving it mounted so you can repair it "
                                    "(click the Windows notification > Scan and fix, or run scripts/fix-kindle-drive.bat)")
                                ejected_for = d
                                time.sleep(poll)
                                continue
                            gone = False
                            try:
                                note(d, "pc")
                                log(f"wired: left the PC note on {d} and ejecting it so the Kindle can start the PC view")
                                eject_fn(d)
                                for attempt in range(2):  # an eject can quietly fail while something is using the drive
                                    gone = False
                                    for _ in range(int(EJECT_WAIT / max(poll, 0.1))):
                                        time.sleep(poll)
                                        if not find():
                                            gone = True
                                            break
                                    if gone:
                                        break
                                    log(f"wired: {d} is still mounted after the eject; trying once more" if attempt == 0 else
                                        f"wired: {d} would not eject (in use). Close anything using it, or eject it by hand.")
                                    if attempt == 0:
                                        eject_fn(d)
                            except OSError as e:
                                log(f"wired: could not leave the note on {d}: {e}")
                            if not gone and tries < RETRY_ROUNDS:
                                # Windows is often busy right after mounting (indexer/antivirus). Try again shortly with a FRESH note:
                                # the Kindle ignores a note older than a few minutes and would start its offline view instead.
                                tries += 1
                                seen_since = time.monotonic() - settle + RETRY_AFTER
                                time.sleep(poll)
                                continue
                            tries = 0
                            ejected_for = d
                time.sleep(poll)
            except Exception as e:   # a drive that vanishes mid-probe (EACCES/EIO) must not end the only server
                msg = f"{type(e).__name__}: {e}"
                if msg != last_err:
                    last_err = msg
                    log("wired: supervisor step failed, carrying on: " + traceback.format_exc().rstrip())
                time.sleep(poll)
    except KeyboardInterrupt:
        pass
    finally:
        for h in (httpd, tn_httpd):
            if h is not None:
                h.shutdown()
                h.server_close()


def _address_alive(ip: str) -> bool:
    """True while `ip` is still assigned to a local interface (binding to it with the server's socket still open
    fails with 'address in use', so test with a UDP socket instead)."""
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.bind((ip, 0))
        return True
    except OSError:
        return False
    finally:
        s.close()
