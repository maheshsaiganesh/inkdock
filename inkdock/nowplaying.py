"""On-demand system media metadata. Track data is never written to logs or disk."""
from __future__ import annotations

import asyncio
import re
import subprocess
import sys
import tempfile
import urllib.request
from pathlib import Path
from dataclasses import dataclass


@dataclass
class Playback:
    title: str = ""
    artist: str = ""
    album: str = ""
    image: bytes | None = None
    playing: bool = False
    source: str = ""


_manager = None  # cached GSMTC session manager: request_async() per lookup leaked ~3 KB each


def _windows(prefer: list[str], show_art: bool) -> Playback | None:
    """Read Windows GSMTC once. Imports stay optional so non-Windows hosts need no WinRT."""
    try:
        from winrt.windows.media.control import GlobalSystemMediaTransportControlsSessionManager as Manager
        from winrt.windows.storage.streams import DataReader
    except (ImportError, OSError):
        return None

    async def read():
        global _manager
        if _manager is None:
            _manager = await Manager.request_async()
        manager = _manager
        sessions = list(manager.get_sessions())
        current = manager.get_current_session()
        order = {name.casefold(): i for i, name in enumerate(prefer)}
        sessions.sort(key=lambda s: (int(s.get_playback_info().playback_status) != 4,
                                     s.source_app_user_model_id.casefold() not in order,
                                     order.get(s.source_app_user_model_id.casefold(), 999),
                                     s is not current))
        for session in sessions:
            props = await session.try_get_media_properties_async()
            title = (props.title or "").strip()
            if not title:
                continue
            status = session.get_playback_info().playback_status
            playing = int(status) == 4
            art = None
            if show_art and props.thumbnail:
                try:
                    stream = await props.thumbnail.open_read_async()
                    count = min(int(stream.size), 8_000_000)
                    reader = DataReader(stream.get_input_stream_at(0))
                    await reader.load_async(count)
                    raw = bytearray(count)
                    reader.read_bytes(raw)
                    art = bytes(raw)
                except Exception:
                    art = None
            return Playback(title, (props.artist or "").strip(), (props.album_title or "").strip(),
                            art, playing, session.source_app_user_model_id)
        return None

    global _manager
    try:
        return asyncio.run(read())
    except Exception:
        _manager = None  # a restarted media service gets a fresh manager next time
        return None


def _osa(script: str, timeout: float = 4.0) -> str:
    try:
        r = subprocess.run(["osascript", "-e", script], capture_output=True, text=True, timeout=timeout, check=False)
    except (OSError, subprocess.SubprocessError):
        return ""
    return r.stdout.strip() if r.returncode == 0 else ""


def _https_image(url: str, limit: int = 8_000_000) -> bytes | None:
    if not url.startswith("https://"):
        return None
    try:
        from . import net
        return net.fetch(url, limit, 4, headers={"User-Agent": "inkdock/1"}, content_type="image/")
    except Exception:
        pass
    return None


# The last track Spotify reported, kept in memory only (never written to disk or logs). It is the placeholder shown when
# nothing is playing, so the screen keeps the last album cover instead of going blank. Only a long-running process (the
# Mac watcher) can build this up; it is lost when that process stops.
_last_spotify: Playback | None = None
_last_art: tuple[str, bytes | None] = ("", None)


def _mac_spotify(show_art: bool) -> Playback | None:
    fields = _osa(r'''tell application "Spotify"
      if player state is playing or player state is paused then
        return (name of current track) & tab & (artist of current track) & tab & (album of current track) & tab & (artwork url of current track) & tab & (player state as text)
      end if
    end tell
    return ""''').split("\t")
    if len(fields) < 5 or not fields[0]:
        return None
    global _last_spotify, _last_art
    title, artist, album, art_url, state = fields[:5]
    art = None
    if show_art:
        if _last_art[0] != art_url:    # one download per cover, however often this is polled
            _last_art = (art_url, _https_image(art_url))
        art = _last_art[1]
    now = Playback(title, artist, album, art, state.casefold() == "playing", "spotify")
    _last_spotify = Playback(title, artist, album, art, False, "spotify")
    return now


def remember_spotify(show_art: bool = True) -> None:
    """Cheap poll for the long-running watcher: note what Spotify last played (no-op if it is not running)."""
    if sys.platform != "darwin":
        return
    names = {n.strip() for n in _osa('tell application "System Events" to get name of every process whose background only is false').split(",")}
    if "Spotify" in names:
        _mac_spotify(show_art)


# Apple Music artwork, kept in memory by the track's database ID so the cover is exported to a temp file (an SSD write)
# once per track instead of on every lookup. Without an ID (unverified property) every lookup exports, as before.
_last_music_art: tuple[str, bytes | None] = ("", None)

_MUSIC_META = r'''tell application "Music"
  if player state is playing or player state is paused then
    set dbid to ""
    try
      set dbid to (database ID of current track) as text
    end try
    return (name of current track) & tab & (artist of current track) & tab & (album of current track) & tab & dbid & tab & (player state as text)
  end if
end tell
return ""'''

_MUSIC_ART = r'''tell application "Music"
  try
    if (count of artworks of current track) > 0 then
      set outFile to open for access POSIX file "__P__" with write permission
      set eof outFile to 0
      write (get data of artwork 1 of current track) to outFile
      close access outFile
      return "__P__"
    end if
  end try
end tell
return ""'''


def _export_music_art() -> bytes | None:
    handle = tempfile.NamedTemporaryFile(prefix="inkdock-cover-", suffix=".img", delete=False)
    cover = handle.name
    handle.close()
    try:
        apple_path = cover.replace("\\", "\\\\").replace('"', '\\"')
        written = _osa(_MUSIC_ART.replace("__P__", apple_path))
        if written != apple_path:
            return None
        try:
            return Path(cover).read_bytes() if Path(cover).is_file() else None
        except OSError:
            return None
    finally:
        try:
            Path(cover).unlink(missing_ok=True)
        except OSError:
            pass


def _mac_music(show_art: bool) -> Playback | None:
    global _last_music_art
    fields = _osa(_MUSIC_META).split("\t")
    if len(fields) < 5 or not fields[0]:
        return None
    title, artist, album, dbid, state = fields[:5]
    art = None
    if show_art:
        if dbid and _last_music_art[0] == dbid:
            art = _last_music_art[1]
        else:
            art = _export_music_art()
            _last_music_art = (dbid, art) if dbid else ("", None)
    return Playback(title, artist, album, art, state.casefold() == "playing", "music")


_YT_JS = ("(function(){var v=document.querySelector('video');if(!v)return '';var c=document.querySelector('#owner #channel-name a, ytd-channel-name a');"
          "return (v.paused?'paused':'playing')+'|'+(c?c.textContent.trim():'')+'|'+document.title;})()")


def _mac_arc_youtube(show_art: bool) -> Playback | None:
    """A YouTube watch page that is the active tab of an Arc window, else a background YouTube tab whose video is playing (a paused background tab is ignored). (Inside `tell application "Arc"` the word `tab` means Arc's tab class, not the
    tab character, so the separator is an explicit ASCII 9; and `st` is a reserved word on current macOS.) Other tabs are never reported (no blank or
    unrelated 'now playing'). Play/pause and channel come from the page; if Arc blocks that, the tab title is used."""
    out = _osa(f'''set tb to (ASCII character 9)
    tell application "Arc"
      repeat with w in windows
        try
          set u to URL of active tab of w
          if u contains "youtube.com/watch" or u contains "youtu.be/" then
            set pageState to ""
            try
              tell active tab of w to set pageState to (execute javascript "{_YT_JS}")
            end try
            return (title of active tab of w) & tb & u & tb & pageState
          end if
        end try
      end repeat
      repeat with w in windows
        try
          repeat with t in tabs of w
            try
              set u to URL of t
              if u contains "youtube.com/watch" or u contains "youtu.be/" then
                set pageState to ""
                try
                  tell t to set pageState to (execute javascript "{_YT_JS}")
                end try
                if pageState contains "playing|" then return (title of t) & tb & u & tb & pageState
              end if
            end try
          end repeat
        end try
      end repeat
    end tell
    return ""''')
    fields = out.split("\t")
    if len(fields) < 2 or not fields[0]:
        return None
    title, url = fields[0], fields[1]
    page = fields[2].strip().strip('"') if len(fields) > 2 else ""   # osascript wraps the page's answer in quotes
    state, _, rest = page.partition("|")
    channel, _, page_title = rest.partition("|")     # the video's name may itself contain "|", so it is the last field
    title = page_title.strip() or title             # Arc's own tab title is just "YouTube"; the page knows the video's name
    title = re.sub(r"^\(\d+\)\s*", "", title)           # YouTube's unread-notification prefix
    title = re.sub(r"\s*-\s*YouTube$", "", title).strip()
    if not title:
        return None
    art = None
    m = re.search(r"(?:[?&]v=|youtu\.be/)([A-Za-z0-9_-]{11})", url)
    if show_art and m:
        global _last_art
        thumb = f"https://i.ytimg.com/vi/{m.group(1)}/mqdefault.jpg"   # 16:9 without the black bars hqdefault has baked in
        if _last_art[0] != thumb:      # one download per video, however often this is polled
            _last_art = (thumb, _https_image(thumb))
        art = _last_art[1]
    return Playback(title, channel.strip(), "", art, state != "paused", "youtube")


def _running_apps() -> set[str]:
    """Names of running executables, from one `ps` (~40 ms). The System Events query it replaced took ~0.4 s per lookup. Only exact
    names are compared (Spotify, Arc, Music), so helpers ("Spotify Helper") never count; an app that is not running is never
    addressed, because `tell application` would launch it."""
    try:
        r = subprocess.run(["ps", "-axco", "comm="], capture_output=True, text=True, timeout=4.0, check=False)
    except (OSError, subprocess.SubprocessError):
        return set()
    return {n.strip() for n in r.stdout.splitlines() if n.strip()} if r.returncode == 0 else set()


def _mac(show_art: bool) -> Playback | None:
    """Spotify first (when playing), then YouTube in Arc, then a paused Spotify, then Apple Music, then the last
    Spotify track as a placeholder. Anything else (other browsers, other Arc tabs) is deliberately ignored rather than guessed at."""
    names = _running_apps()
    spotify = _mac_spotify(show_art) if "Spotify" in names else None
    if spotify and spotify.playing:
        return spotify
    youtube = _mac_arc_youtube(show_art) if "Arc" in names else None
    if youtube:
        return youtube
    if spotify:
        return spotify
    music = _mac_music(show_art) if "Music" in names else None
    return music or _last_spotify   # nothing live: the last Spotify cover as a placeholder (None if never seen)


def fetch(cfg: dict) -> Playback | None:
    options = cfg.get("nowplaying", {})
    if not options.get("enabled", True):
        return None
    if sys.platform == "win32":
        return _windows(list(options.get("prefer", [])), bool(options.get("show_art", True)))
    if sys.platform == "darwin":
        return _mac(bool(options.get("show_art", True)))
    return None
