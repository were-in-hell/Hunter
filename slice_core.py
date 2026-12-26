"""
Slice — core logic (no GUI).

Wraps yt-dlp for probing/downloading, ffmpeg for preview frames and
Premiere-friendly conversion, and handles finding the open Premiere Pro
project and putting files on the Windows clipboard.
"""
from __future__ import annotations

import copy
import functools
import json
import os
import threading
import re
import shutil
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

import yt_dlp

import fast_dl
from yt_dlp.utils import download_range_func

IS_WINDOWS = sys.platform == "win32"


def refresh_mac_path():
    """Apps opened from Finder/Dock get a bare PATH; add Homebrew so ffmpeg and deno are found."""
    if sys.platform != "darwin":
        return
    extra = ["/opt/homebrew/bin", "/opt/homebrew/sbin", "/usr/local/bin", "/usr/local/sbin"]
    cur = os.environ.get("PATH", "").split(":")
    os.environ["PATH"] = ":".join(dict.fromkeys([p for p in extra if os.path.isdir(p)] + cur))


refresh_mac_path()


def refresh_windows_path():
    """Pick up tools installed since Windows started (winget doesn't update
    already-running programs), so ffmpeg/deno are found without a reboot."""
    if not IS_WINDOWS:
        return
    import winreg
    parts = []
    for root, key in ((winreg.HKEY_CURRENT_USER, r"Environment"),
                      (winreg.HKEY_LOCAL_MACHINE, r"SYSTEM\CurrentControlSet\Control\Session Manager\Environment")):
        try:
            with winreg.OpenKey(root, key) as k:
                parts += os.path.expandvars(winreg.QueryValueEx(k, "Path")[0]).split(";")
        except OSError:
            pass
    parts.append(os.path.join(os.environ.get("LOCALAPPDATA", ""), "Microsoft", "WinGet", "Links"))
    current = os.environ.get("PATH", "").split(";")
    os.environ["PATH"] = ";".join(dict.fromkeys(p for p in current + parts if p))


refresh_windows_path()
# Stop ffmpeg/ffprobe flashing a console window on Windows.
NO_WINDOW = 0x08000000 if IS_WINDOWS else 0

QUALITY_CHOICES = ["Best available", "2160p (4K)", "1440p", "1080p", "720p", "480p", "360p"]
AUDIO_CHOICES = ["WAV (lossless, best for editing)", "M4A / AAC", "MP3 (320 kbps)", "Original (no conversion)"]
IS_MAC = sys.platform == "darwin"
PASTE_KEY = "Cmd+V" if IS_MAC else "Ctrl+V"
ALT_PASTE_KEY = "Cmd+Shift+V" if IS_MAC else "Ctrl+Shift+V"


def app_data_root() -> Path:
    """Where per-user app data lives: %APPDATA% on Windows, ~/Library/Application Support on a Mac."""
    if IS_MAC:
        return Path.home() / "Library" / "Application Support"
    return Path(os.environ.get("APPDATA") or (Path.home() / ".config"))
DEFAULT_BROWSER = "Default browser"
BROWSER_CHOICES = [DEFAULT_BROWSER, "None", "Firefox", "Chrome", "Edge", "Brave", "Opera", "Vivaldi", "Safari", "Chromium"]

# What yt-dlp calls each browser, keyed by how the OS identifies the default one.
_WIN_PROGID = {"chromehtml": "chrome", "msedgehtm": "edge", "firefoxurl": "firefox", "bravehtml": "brave",
               "operastable": "opera", "operagxstable": "opera", "vivaldihtm": "vivaldi", "chromiumhtm": "chromium",
               "whalehtml": "whale"}
_MAC_BUNDLE = {"com.google.chrome": "chrome", "com.microsoft.edgemac": "edge", "org.mozilla.firefox": "firefox",
               "com.brave.browser": "brave", "com.operasoftware.opera": "opera", "com.vivaldi.vivaldi": "vivaldi",
               "com.apple.safari": "safari", "org.chromium.chromium": "chromium"}
_default_browser_cache: str | None = None


def default_browser() -> str | None:
    """The system's default web browser, in yt-dlp's naming (firefox, chrome, safari…), or None."""
    global _default_browser_cache
    if _default_browser_cache is not None:
        return _default_browser_cache or None
    found = ""
    try:
        if IS_WINDOWS:
            import winreg
            for scheme in ("https", "http"):
                try:
                    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\Shell\Associations"
                                        rf"\UrlAssociations\{scheme}\UserChoice") as k:
                        progid = str(winreg.QueryValueEx(k, "ProgId")[0]).lower()
                except OSError:
                    continue
                found = next((v for key, v in _WIN_PROGID.items() if progid.startswith(key)), "")
                if found:
                    break
        elif IS_MAC:
            import plistlib
            plist = Path.home() / "Library/Preferences/com.apple.LaunchServices/com.apple.launchservices.secure.plist"
            bundle = "com.apple.safari"                      # macOS default when nothing else is set
            if plist.exists():
                data = plistlib.loads(plist.read_bytes())
                for h in data.get("LSHandlers", []):
                    if h.get("LSHandlerURLScheme") in ("https", "http") and h.get("LSHandlerRoleAll"):
                        bundle = str(h["LSHandlerRoleAll"]).lower()
                        break
            found = _MAC_BUNDLE.get(bundle, "")
    except Exception:  # noqa: BLE001
        found = ""
    _default_browser_cache = found
    return found or None


def resolve_browser(choice: str) -> str | None:
    """'Default browser' → the real one; 'None' → None; otherwise the lower-case name."""
    if not choice or choice == "None":
        return None
    if choice == DEFAULT_BROWSER:
        return default_browser()
    return choice.lower()

# Codecs Premiere Pro opens reliably on Windows.
# What Premiere Pro 2025 (v25) imports without plugins. AV1, VP9 (WebM), Opus, Vorbis, FLAC
# and the MKV/WebM containers are NOT on the list.
PREMIERE_OK_VIDEO = {"h264", "hevc", "prores", "dnxhd", "mpeg2video", "mjpeg"}
PREMIERE_OK_AUDIO = {"aac", "mp3", "pcm_s16le", "pcm_s24le", "pcm_s32le", "pcm_f32le", "ac3", "eac3", "alac"}
PREMIERE_OK_CONTAINERS = {".mp4", ".mov", ".m4v", ".mxf", ".m4a", ".mp3", ".wav", ".aif", ".aiff"}

CONVERT_CHOICES = [
    "H.264 MP4 — recommended",
    "HEVC MP4 — smaller files",
    "ProRes 422 MOV — smoothest editing, huge files",
    "DNxHR HQ MOV — smooth editing, huge files",
    "Keep original — don't convert",
]
CONVERT_KEYS = ["h264", "hevc", "prores", "dnxhr", "keep"]


class Cancelled(Exception):
    pass


# ---- live download speed (all jobs together), read by the speed graph
_SPEEDS: dict[tuple, tuple[float, float]] = {}
_SPEED_LOCK = threading.Lock()


def _set_speed(key: tuple, bps: float | None):
    import time as _t
    with _SPEED_LOCK:
        _SPEEDS[key] = (_t.time(), float(bps or 0))


def _clear_speed(job_key: int):
    with _SPEED_LOCK:
        for k in [k for k in _SPEEDS if k[0] == job_key]:
            del _SPEEDS[k]


def total_speed() -> float:
    """Bytes per second across every running download (stale readings ignored)."""
    import time as _t
    now = _t.time()
    with _SPEED_LOCK:
        return sum(v for (t, v) in _SPEEDS.values() if now - t < 2.5)


@dataclass
class VideoInfo:
    url: str
    title: str
    duration: float | None
    thumbnail: str | None
    extractor: str
    heights: list[int]
    is_live: bool
    preview_url: str | None = None          # a direct stream ffmpeg can seek in
    player_audio_url: str | None = None     # separate sound for the player when its video stream is silent
    player_headers: dict = field(default_factory=dict)       # what the site expects with those requests
    player_audio_headers: dict = field(default_factory=dict)
    preview_headers: dict = field(default_factory=dict)
    player_url: str | None = None           # best stream for the built-in player (prefers video+audio)
    raw: dict = field(default_factory=dict, repr=False)   # yt-dlp's info, reused so we don't look it up twice
    source_url: str = ""                    # the link exactly as entered


@dataclass
class Auth:
    username: str = ""
    password: str = ""
    video_password: str = ""      # e.g. password-protected Vimeo videos
    referer: str = ""             # page a private embed lives on (Vimeo "embed only")

    def apply(self, opts: dict):
        if self.username:
            opts["username"] = self.username
        if self.password:
            opts["password"] = self.password
        if self.video_password:
            opts["videopassword"] = self.video_password
        if self.referer:
            opts.setdefault("http_headers", {})["Referer"] = self.referer


@dataclass
class DownloadRequest:
    url: str
    out_dir: Path
    audio_only: bool = False
    quality: str = QUALITY_CHOICES[0]
    audio_format: str = AUDIO_CHOICES[0]
    sections: list[tuple[float, float]] | None = None   # None = whole video
    accurate_cuts: bool = True
    premiere_compatible: bool = True        # False == "keep original"
    convert_to: str = "h264"                # used only when Premiere 2025 can't open what the site has
    cookies_browser: str = "None"
    auth: Auth = field(default_factory=Auth)
    info_raw: dict | None = field(default=None, repr=False)   # from probe(); skips a second lookup
    stats: dict = field(default_factory=dict, repr=False)      # live: total/done bytes, speed, eta (for the UI)
    file_name: str = ""                     # your own name for the file ("" = the video's title)
    subtitles: bool = False                 # also save the captions as an .srt next to each file
    subtitle_lang: str = ""                 # caption track code to use ("" = the best one the video has)


# --------------------------------------------------------------------- yt-dlp

def _base_opts(cookies_browser: str, auth: "Auth | None" = None) -> dict:
    opts = {
        "quiet": True,
        "no_warnings": True,
        "noplaylist": True,
        "noprogress": True,
        "restrictfilenames": False,
        "windowsfilenames": True,
        "trim_file_name": 150,
        # speed: grab many fragments at once on HLS/DASH sites (X, Instagram, Twitch, Reddit…).
        # (yt-dlp already splits YouTube files into 10 MB requests itself; forcing that
        # on every site only slows the others down, so it's not set here.)
        "concurrent_fragment_downloads": 16,      # backs off to 8, then 4, if a site objects
        "continuedl": True,                       # pick up partial downloads instead of starting over
        "retries": 10,
        "fragment_retries": 10,
    }
    browser = resolve_browser(cookies_browser)
    if browser:
        cookie_file = _browser_cookie_file(browser)
        if cookie_file:
            opts["cookiefile"] = cookie_file
    if auth:
        auth.apply(opts)
    return opts


_COOKIE_TTL = 45 * 60
_cookie_cache: dict[str, tuple[float, str | None]] = {}
_cookie_lock = threading.Lock()


_cookie_jobs: dict[str, threading.Thread] = {}


def cookie_dir() -> Path:
    """Where copies of browser logins live while Hunter runs: inside your own app-data folder, readable
    only by you, and emptied whenever Hunter opens or closes (clear_cookie_files)."""
    d = app_data_root() / "Slice" / "cookies"
    d.mkdir(parents=True, exist_ok=True)
    if not IS_WINDOWS:
        try:
            os.chmod(d, 0o700)
        except OSError:
            pass
    return d


def write_private(path: Path, text: str):
    """Write a sensitive file so it's never seen half-written and only your account can read it."""
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    if not IS_WINDOWS:
        os.chmod(tmp, 0o600)
    os.replace(tmp, path)


def clear_cookie_files():
    """Delete every copy of browser logins Hunter made (they're as sensitive as passwords)."""
    import tempfile
    with _cookie_lock:
        _cookie_cache.clear()
    for f in list(cookie_dir().glob("*")):
        try:
            f.unlink()
        except OSError:
            pass
    # Older versions of Hunter left these behind:
    legacy = [app_data_root() / "Slice" / "browser" / "sniffed-cookies.txt"]
    legacy += list(Path(tempfile.gettempdir()).glob("slice-*-*.txt"))
    for f in legacy:
        try:
            f.unlink()
        except OSError:
            pass


def _read_browser_cookies(key: str):
    import time as _t
    path = None
    try:
        from yt_dlp.cookies import extract_cookies_from_browser
        jar = extract_cookies_from_browser(key)
        dest = cookie_dir() / f"{re.sub(r'[^a-z0-9]', '', key) or 'browser'}.txt"
        tmp = dest.with_name(dest.name + ".tmp")
        jar.save(str(tmp), ignore_discard=True, ignore_expires=True)
        if not IS_WINDOWS:
            os.chmod(tmp, 0o600)
        os.replace(tmp, dest)                     # same file each time: refreshed, never piled up
        path = str(dest)
    except Exception:  # noqa: BLE001 - no cookies is better than no download
        path = None
    with _cookie_lock:
        _cookie_cache[key] = (_t.time(), path)


def _browser_cookie_file(browser: str, wait: float = 6.0) -> str | None:
    """The browser's logins as a cookie file, read once and reused for 15 minutes.

    Reading can hang: on a Mac, Chrome-family browsers ask Keychain for permission first and the
    prompt may sit unanswered. So it happens in the background, and a lookup only waits a few
    seconds for it before carrying on without logins (later lookups pick them up once read)."""
    import time as _t
    key = browser.lower()
    with _cookie_lock:
        hit = _cookie_cache.get(key)
        if hit and _t.time() - hit[0] < _COOKIE_TTL:
            return hit[1]
        th = _cookie_jobs.get(key)
        if th is None or not th.is_alive():
            th = threading.Thread(target=_read_browser_cookies, args=(key,), name=f"cookies-{key}", daemon=True)
            _cookie_jobs[key] = th
            th.start()
        else:
            wait = min(wait, 0.3)                # already waiting on a prompt: don't make every lookup wait too
    th.join(wait)
    with _cookie_lock:
        hit = _cookie_cache.get(key)
        return hit[1] if hit else None


_BLOCK_HINTS = ("http error 403", "cloudflare", "impersonat", "captcha", "are you a robot", "access denied",
                "429", "too many requests", "just a moment")


def _impersonation_available() -> bool:
    try:
        import curl_cffi  # noqa: F401
        return True
    except Exception:  # noqa: BLE001
        return False


def _impersonate(opts: dict) -> dict:
    """Make yt-dlp's requests look like Chrome's (gets past many bot/Cloudflare checks)."""
    from yt_dlp.networking.impersonate import ImpersonateTarget
    o = dict(opts)
    o["impersonate"] = ImpersonateTarget.from_str("chrome")
    ea = dict(o.get("extractor_args") or {})
    ea.setdefault("generic", {})["impersonate"] = [""]
    o["extractor_args"] = ea
    return o


def _with_cookie_fallback(fn, cookies_browser: str, auth: "Auth | None" = None, extra: dict | None = None):
    """Run fn(opts). If browser cookies can't be read, retry without them; if the site
    blocks plain downloaders, retry pretending to be Chrome."""
    def opts_for(browser):
        o = _base_opts(browser, auth)
        if extra:
            o.update(extra)
        return o
    try:
        return fn(opts_for(cookies_browser))
    except Cancelled:
        raise
    except Exception as e:  # noqa: BLE001
        msg = str(e).lower()
        if cookies_browser != "None" and ("cookie" in msg or ("could not find" in msg and "browser" in msg)):
            return _with_cookie_fallback(fn, "None", auth, extra)
        if "requested format is not available" in msg and resolve_browser(cookies_browser):
            # Logged-in requests can get fewer formats (YouTube especially): try once without logins.
            return _with_cookie_fallback(fn, "None", auth, extra)
        if any(h in msg for h in _BLOCK_HINTS) and not (extra or {}).get("impersonate"):
            if resolve_browser(cookies_browser) and not (extra or {}).get("_tried_plain"):
                # Some sites (TikTok especially) refuse your logins when they arrive with a different
                # browser's identity, but serve public videos fine without them. Try that first.
                try:
                    return _with_cookie_fallback(fn, "None", auth, {**(extra or {}), "_tried_plain": True})
                except Cancelled:
                    raise
                except Exception:  # noqa: BLE001 - fall back to the old way: pretend to be Chrome, with logins
                    pass
            if _impersonation_available():
                return fn(_impersonate(opts_for(cookies_browser)))
        if login_wall(msg) and not (extra or {}).get("_no_sweep"):
            return _past_login_wall(fn, cookies_browser, opts_for, e)
        if any(h in msg for h in _NET_HINTS) and not (extra or {}).get("source_address"):
            # Some home connections route IPv6 badly: try once more over IPv4.
            return _with_cookie_fallback(fn, cookies_browser, auth, {**(extra or {}), "source_address": "0.0.0.0"})
        raise


_NET_HINTS = ("timed out", "network is unreachable", "connection reset", "no route to host", "getaddrinfo",
              "temporary failure in name resolution", "connection aborted", "remote end closed")


def _throttled(msg: str) -> bool:
    m = msg.lower()
    return "429" in m or "too many requests" in m or ("403" in m and "fragment" in m)


_ALL_BROWSERS = ["firefox", "chrome", "edge", "brave", "safari", "opera", "vivaldi", "chromium"]


def _past_login_wall(fn, cookies_browser, opts_for, first_error):
    """The site wants a logged-in visitor (Instagram does this on and off). Try the logins of every
    browser on this computer that can be read, then one more plain try after a pause."""
    import time as _t
    first_b = resolve_browser(cookies_browser)
    tried = {first_b}
    if first_b:                                  # you may have just logged in: re-read your browser's logins first
        with _cookie_lock:
            _cookie_cache.pop(first_b, None)
        if _browser_cookie_file(first_b):
            try:
                return fn(opts_for(cookies_browser))
            except Cancelled:
                raise
            except Exception:  # noqa: BLE001
                pass
    # On a Mac, Chrome-family browsers pop up a Keychain prompt each: only try the quiet ones there.
    sweep = ["firefox", "safari"] if IS_MAC else _ALL_BROWSERS
    started = _t.time()
    for b in sweep:
        if b in tried or (b == "safari" and not IS_MAC):
            continue
        if _t.time() - started > 25:             # don't keep you waiting forever
            break
        tried.add(b)
        if not _browser_cookie_file(b, wait=4.0):  # not installed, no logins, or locked: skip quickly
            continue
        try:
            return fn(opts_for(b))
        except Cancelled:
            raise
        except Exception:  # noqa: BLE001
            continue
    _t.sleep(2.5)                                # rate limits often clear after a moment
    try:
        return fn(opts_for(cookies_browser))
    except Cancelled:
        raise
    except Exception:  # noqa: BLE001
        raise first_error from None


def login_wall(msg: str) -> bool:
    """The site refused because it wants you logged in (or is rate-limiting logged-out visitors)."""
    m = msg.lower()
    if needs_login(m):
        return True
    return "[instagram]" in m and any(k in m for k in ("unable to extract", "rate-limit", "rate limit", "login",
                                                       "empty media response", "not available"))


def needs_video_password(msg: str) -> bool:
    m = msg.lower()
    return "video-password" in m or "videopassword" in m or "protected by a password" in m or "wrong video password" in m


def needs_login(msg: str) -> bool:
    m = msg.lower()
    return any(k in m for k in ("--username", "login required", "log in", "sign in to", "requires authentication",
                                "private video", "rate-limit reached or login", "locked behind the login"))


_PROBE_TTL = 20 * 60
_probe_lock = threading.Lock()
_probe_cache: dict[tuple, tuple[float, "VideoInfo"]] = {}
_probe_inflight: dict[tuple, threading.Event] = {}


_PROBE_CACHE_MAX = 60


def _trim_probe_cache():
    """Drop lookups older than half an hour and keep the cache to a sensible size."""
    import time as _t
    now = _t.time()
    for k in [k for k, (t, _) in _probe_cache.items() if now - t > 30 * 60]:
        _probe_cache.pop(k, None)
    if len(_probe_cache) > _PROBE_CACHE_MAX:
        for k, _ in sorted(_probe_cache.items(), key=lambda kv: kv[1][0])[: len(_probe_cache) - _PROBE_CACHE_MAX]:
            _probe_cache.pop(k, None)


def forget_probe(url: str):
    """Drop remembered lookups for this link, so the next probe gets fresh stream addresses."""
    with _probe_lock:
        for k in [k for k, (_t, inf) in _probe_cache.items()
                  if k[0] == url or getattr(inf, "source_url", None) == url]:
            _probe_cache.pop(k, None)


def probe(url: str, cookies_browser: str = "None", auth: "Auth | None" = None) -> VideoInfo:
    """Look a video up. Results are cached, and if the same link is already being
    looked up (e.g. auto-load on paste, then EXECUTE), this waits for that lookup
    instead of starting a second one."""
    import time as _t
    key = (url, cookies_browser, repr(auth))
    while True:
        with _probe_lock:
            hit = _probe_cache.get(key)
            if hit and _t.time() - hit[0] < _PROBE_TTL:
                return hit[1]
            ev = _probe_inflight.get(key)
            if ev is None:
                ev = threading.Event()
                _probe_inflight[key] = ev
                owner = True
            else:
                owner = False
        if not owner:
            ev.wait(120)
            with _probe_lock:
                hit = _probe_cache.get(key)
            if hit:
                return hit[1]
            continue            # the other lookup failed: try ourselves
        try:
            info = _probe_uncached(url, cookies_browser, auth)
            with _probe_lock:
                _probe_cache[key] = (_t.time(), info)
                _trim_probe_cache()
            return info
        finally:
            with _probe_lock:
                _probe_inflight.pop(key, None)
            ev.set()


def forget_probe(url: str):
    with _probe_lock:
        for k in [k for k in _probe_cache if k[0] == url]:
            del _probe_cache[k]


def _host(url: str) -> str:
    return (url.split("/")[2] if "://" in url else url).lower() + "/"


def lookup_without_logins_first(url: str) -> bool:
    """Sites that tend to work worse with your browser's logins than without them, for public videos:
    YouTube (fewer formats) and TikTok (refuses logins that don't match the request's browser)."""
    return is_youtube(url) or bool(re.search(r"(^|\.)tiktok\.com(/|$|:)", _host(url)))


def is_youtube(url: str) -> bool:
    return bool(re.search(r"(^|\.)(youtube\.com|youtu\.be|youtube-nocookie\.com)(/|$|:)",
                          (url.split("/")[2] if "://" in url else url).lower() + "/"))


_MEDIA_FILE = re.compile(r"\.(m3u8|mpd|f4m|ism/manifest|mp4|m4v|m4a|mov|webm|mkv|ts|mp3|aac|flac|ogg|opus|wav)$", re.I)


def is_media_file_link(url: str) -> bool:
    """A link straight to a video/stream file (e.g. an .m3u8 copied from cat-catch), not a page."""
    from urllib.parse import urlsplit
    try:
        return bool(_MEDIA_FILE.search(urlsplit(url).path.rstrip("/")))
    except ValueError:
        return False


def _probe_uncached(url: str, cookies_browser: str = "None", auth: "Auth | None" = None) -> VideoInfo:
    used_logins = []
    # A link straight to a stream file is read directly. On a site's own address (bloomberg.com, say),
    # the site's plugin would otherwise claim it, and it only understands that site's pages.
    direct = is_media_file_link(url)

    def run(opts):
        with yt_dlp.YoutubeDL(opts) as ydl:
            raw = ydl.sanitize_info(ydl.extract_info(url, download=False, force_generic_extractor=direct))
        used_logins.append(bool(opts.get("cookiefile")))
        if direct:
            raw["_hunter_direct"] = True              # downloads read it directly too (see slice_extras)
        return raw

    info = None
    if lookup_without_logins_first(url) and resolve_browser(cookies_browser):
        # YouTube with your browser's logins often hands back no usable video streams ("Requested format
        # is not available"), and TikTok refuses logins that don't match the request's browser, so look
        # it up without them and only use them if the site asks for a login (age-restricted, private,
        # members-only). TikTok also gets one try with logins after any other failure.
        try:
            info = _with_cookie_fallback(run, "None", auth, {"_no_sweep": True})
        except Cancelled:
            raise
        except Exception as e:  # noqa: BLE001
            if not login_wall(str(e)) and is_youtube(url):
                raise
    if info is None:
        info = _with_cookie_fallback(run, cookies_browser, auth)
    if info.get("_type") == "playlist":
        entries = [e for e in (info.get("entries") or []) if e]
        if not entries:
            raise RuntimeError("That link is a playlist/post with no downloadable video.")
        info = entries[0]
    # Remember whether this worked without your logins, so the download goes the same way.
    info["_hunter_logins"] = used_logins[-1] if used_logins else True
    return _video_info_from_raw(info, url)


def _video_info_from_raw(info: dict, url: str) -> VideoInfo:
    formats = info.get("formats") or []
    heights = sorted({f["height"] for f in formats if f.get("height") and f.get("vcodec") != "none"}, reverse=True)

    # Pick a small, seekable video stream for timeline previews.
    preview, headers = None, {}
    candidates = [
        f for f in formats
        if f.get("url") and f.get("vcodec") not in (None, "none")
        and not str(f.get("format_id", "")).startswith("sb")      # storyboards
        and f.get("protocol", "https") in ("https", "http", "m3u8", "m3u8_native")
    ]
    if candidates:
        def score(f):
            h = f.get("height") or 9999
            proto_penalty = 0 if f.get("protocol", "https").startswith("http") else 1
            return (proto_penalty, abs(h - 360))
        best = min(candidates, key=score)
        preview, headers = best["url"], best.get("http_headers") or {}
    elif info.get("url") and info.get("vcodec") != "none":
        preview, headers = info["url"], info.get("http_headers") or {}

    # Player stream: something with sound, small, that a media player can seek in.
    # Sites label codecs unevenly: "none" means definitely absent, None means "didn't say".
    player = None
    player_audio = None
    player_headers: dict = {}
    audio_headers: dict = {}
    ok_proto = ("https", "http", "m3u8", "m3u8_native")
    video_ext = ("mp4", "m4v", "mov", "webm", "mkv", "ts", "flv")

    def is_video(f):
        vc = f.get("vcodec")
        return vc != "none" and (vc is not None or f.get("height") or f.get("width") or f.get("ext") in video_ext)

    sounds = [f for f in formats if f.get("url") and f.get("vcodec") == "none" and f.get("acodec") != "none"
              and f.get("protocol", "https") in ok_proto]
    playable = [f for f in formats if f.get("url") and is_video(f) and f.get("protocol", "https") in ok_proto
                and not str(f.get("format_id", "")).startswith("sb")]
    if playable:
        def pscore(f):
            ac = f.get("acodec")
            # known sound first; "didn't say" counts as sound only when the site has no separate sound streams
            audio_rank = 0 if ac not in (None, "none") else (1 if ac is None and not sounds else 2)
            h = f.get("height") or 720
            return (audio_rank, 0 if f.get("protocol", "https").startswith("http") else 1,
                    abs(h - 720) if h <= 720 else 1000 + h)
        pick = min(playable, key=pscore)
        player, player_headers = pick["url"], pick.get("http_headers") or {}
        silent = pick.get("acodec") == "none" or (pick.get("acodec") is None and sounds)
        if silent and sounds:
            # Picture and sound come separately (Instagram, Facebook, news players): play both together.
            def ascore(f):
                return (0 if f.get("acodec") else 1,
                        0 if f.get("protocol", "https").startswith("http") else 1,
                        0 if str(f.get("ext")) in ("m4a", "mp4", "mp3") else 1,
                        abs((f.get("abr") or f.get("tbr") or 128) - 128))
            snd = min(sounds, key=ascore)
            player_audio, audio_headers = snd["url"], snd.get("http_headers") or {}
    elif info.get("url"):
        player, player_headers = info["url"], info.get("http_headers") or {}

    duration = float(info["duration"]) if info.get("duration") else None
    if duration is None and preview and not info.get("is_live"):
        duration = _duration(preview, headers)   # direct file links often lack metadata

    return VideoInfo(
        url=info.get("webpage_url") or url,
        title=info.get("title") or "video",
        duration=duration,
        thumbnail=info.get("thumbnail"),
        extractor=info.get("extractor_key") or info.get("extractor") or "",
        heights=heights,
        is_live=bool(info.get("is_live")),
        preview_url=preview,
        preview_headers=headers,
        player_url=player,
        player_audio_url=player_audio,
        player_headers=player_headers,
        player_audio_headers=audio_headers,
        raw=info,
        source_url=url,
    )


_NVENC_MAX_WIDTH = 4096


def target_spec(target: str, width_hint: int = 0) -> tuple[list[str], list[str], str]:
    """(video encoder args, audio encoder args, container extension) for a convert target."""
    nv = _has_nvenc()
    vt = _has_videotoolbox()                   # Apple's hardware encoder on Macs
    if target == "hevc":
        if nv:
            v = ["-c:v", "hevc_nvenc", "-preset", "p5", "-rc", "vbr", "-cq", "21", "-b:v", "0"]
        elif vt and _encoder_works("hevc_videotoolbox"):
            v = ["-c:v", "hevc_videotoolbox", "-q:v", "65", "-allow_sw", "1"]
        else:
            v = ["-c:v", "libx265", "-preset", "fast", "-crf", "20"]
        return v + ["-tag:v", "hvc1", "-pix_fmt", "yuv420p"], ["-c:a", "aac", "-b:a", "320k"], ".mp4"
    if target == "prores":
        if vt and _encoder_works("prores_videotoolbox"):     # Apple silicon: hardware ProRes
            return (["-c:v", "prores_videotoolbox", "-profile:v", "2", "-pix_fmt", "p210le"],
                    ["-c:a", "pcm_s16le"], ".mov")
        return (["-c:v", "prores_ks", "-profile:v", "2", "-vendor", "apl0", "-pix_fmt", "yuv422p10le"],
                ["-c:a", "pcm_s16le"], ".mov")
    if target == "dnxhr":
        return (["-c:v", "dnxhd", "-profile:v", "dnxhr_hq", "-pix_fmt", "yuv422p"], ["-c:a", "pcm_s16le"], ".mov")
    # h264 (also used for "keep" when a re-encode is unavoidable, e.g. frame-accurate cuts)
    if nv and width_hint <= _NVENC_MAX_WIDTH:
        v = ["-c:v", "h264_nvenc", "-preset", "p5", "-rc", "vbr", "-cq", "18", "-b:v", "0",
             "-profile:v", "high", "-pix_fmt", "yuv420p"]
    elif vt and width_hint <= 4096:
        v = ["-c:v", "h264_videotoolbox", "-q:v", "70", "-allow_sw", "1", "-profile:v", "high", "-pix_fmt", "yuv420p"]
    else:
        v = ["-c:v", "libx264", "-preset", "veryfast", "-crf", "16", "-pix_fmt", "yuv420p"]
    return v, ["-c:a", "aac", "-b:a", "320k"], ".mp4"


def encoder_args(width_hint: int = 0, target: str = "h264") -> list[str]:
    v, a, _ = target_spec(target, width_hint)
    return v + a


def decoder_args() -> list[str]:
    # Decode on the GPU where possible (VP9/AV1/H.264/HEVC on modern NVIDIA cards);
    # ffmpeg quietly falls back to the CPU if a codec isn't supported.
    if _has_nvenc():
        return ["-hwaccel", "cuda"]
    if _has_videotoolbox():
        return ["-hwaccel", "videotoolbox"]
    return []


def _format_selector(req: DownloadRequest) -> str:
    if req.audio_only:
        return "bestaudio/best"
    m = re.match(r"(\d+)p", req.quality)
    if not m:
        return "bestvideo*+bestaudio/best"
    h = int(m.group(1))
    return f"bestvideo*[height<={h}]+bestaudio/best[height<={h}]/best"


def _selection_opts(req: "DownloadRequest") -> dict:
    opts = _base_opts("None")
    opts["format"] = _format_selector(req)
    if not req.audio_only:
        opts["merge_output_format"] = "mp4/mkv"
        if req.premiere_compatible and req.convert_to != "keep":
            opts["format_sort"] = ["res", "fps", "vcodec:h264", "acodec:aac"]
    return opts


def select_formats(info_raw: dict, req: "DownloadRequest") -> list[dict]:
    """The exact formats a download would use (no network needed: works on looked-up info)."""
    with yt_dlp.YoutubeDL(_selection_opts(req)) as ydl:
        res = ydl.process_ie_result(copy.deepcopy(info_raw), download=False)
    return res.get("requested_formats") or [res]


def plan(info_raw: dict, req: "DownloadRequest") -> dict:
    """What will be downloaded and whether Premiere 2025 can open it as-is."""
    fmts = select_formats(info_raw, req)
    v = next((f for f in fmts if f.get("vcodec") not in (None, "none")), None)
    a = next((f for f in fmts if f.get("acodec") not in (None, "none")), None)
    vfam = _codec_family(v.get("vcodec")) if v else None
    afam = _codec_family(a.get("acodec")) if a else None
    if req.audio_only:
        vfam = None
    ok_v = vfam is None or vfam in PREMIERE_OK_VIDEO
    ok_a = afam is None or afam in {"aac", "mp3", "ac3", "eac3", "alac"} or req.audio_only and not \
        req.audio_format.startswith("Original")
    h264_heights = [f.get("height") or 0 for f in info_raw.get("formats") or []
                    if _codec_family(f.get("vcodec")) == "h264"]
    size = sum((f.get("filesize") or f.get("filesize_approx") or 0) for f in fmts)
    unknown = v is None and a is None and not req.audio_only
    return {
        "video": vfam, "audio": afam, "height": (v or {}).get("height") or (fmts[0].get("height") if fmts else None),
        "ok": ok_v and ok_a and not unknown, "unknown": unknown, "h264_max": max(h264_heights or [0]), "size": size,
    }


def drive_label(folder: Path) -> str:
    """How to name the drive a folder is on: "D:" on Windows, the disk's name on a Mac."""
    p = Path(folder).resolve() if Path(folder).exists() else Path(folder)
    if sys.platform == "win32":
        return (p.drive or str(p.anchor)).rstrip("\\") or str(p)
    parts = p.parts
    if len(parts) > 2 and parts[1] == "Volumes":
        return f"\"{parts[2]}\""
    return "your main drive"


def space_check(folder: Path, size: int, *, sections=None, duration: float | None = None,
                converting: bool = False, already_queued: int = 0, reserve: int = 1_000_000_000) -> dict:
    """Is there room in folder for this download?

    size is the site's estimate for the whole video (0 = unknown). Cut sections only need their share.
    Converting for Premiere briefly needs room for the download and the converted copy at once.
    already_queued is what other running downloads to the same drive still have to write. A 1 GB
    margin is kept so the drive isn't left completely full."""
    d = Path(folder)
    while not d.exists() and d.parent != d:
        d = d.parent
    try:
        free = shutil.disk_usage(d).free
    except OSError:
        return {"ok": True, "known": False, "need": 0, "free": 0, "drive": drive_label(folder)}
    need = 0
    if size:
        need = size
        if sections and duration:
            share = sum(b - a for a, b in sections) / duration
            need = int(size * min(1.0, share * 1.15 + 0.02))     # sections: a bit over their share
        need = int(need * (2.0 if converting else 1.1))
    need += max(0, already_queued)
    if size:
        ok = free >= need + reserve
    else:
        ok = free >= reserve * 2 + already_queued                # unknown size: only warn when nearly full
    return {"ok": ok, "known": bool(size), "need": need, "free": free, "drive": drive_label(folder)}


def _drop_temp(path, reader: "threading.Thread | None" = None):
    """Delete a temporary file without ever failing the job over it.

    On Windows a file can't be deleted while anything has it open, and the progress reader opens the
    cut-progress file every 0.4 s, so: let the reader finish first, retry briefly, then give up quietly
    (leftovers in the temp folder are cleared when Hunter next starts)."""
    import time as _t
    if reader is not None and reader.is_alive():
        reader.join(timeout=1.5)
    for _ in range(10):
        try:
            Path(path).unlink(missing_ok=True)
            return
        except OSError:
            _t.sleep(0.1)


def _parallel_streams(req: "DownloadRequest", opts: dict, name: str, on_progress, is_cancelled) -> list[Path] | None:
    """Download the video and audio streams at the same time (two connections), then
    merge them — converting at the same time if Premiere 2025 needs it — in one ffmpeg pass.
    Returns None when this doesn't apply, so the normal path runs instead."""
    fmts = select_formats(req.info_raw, req)
    if len(fmts) != 2 or any(not f.get("format_id") for f in fmts):
        return None
    with yt_dlp.YoutubeDL({**opts, "outtmpl": str(req.out_dir / name)}) as ydl:
        base = Path(ydl.prepare_filename(req.info_raw)).with_suffix("")
    done = [0, 0]
    total = [f.get("filesize") or f.get("filesize_approx") or 0 for f in fmts]
    files: list[Path | None] = [None, None]
    errors: list[BaseException] = []
    stop = threading.Event()

    speeds = [0.0, 0.0]

    def report():
        import time as _t
        t = sum(total)
        sp = sum(speeds)
        req.stats.update(total=t, done=sum(done), speed=sp, t=_t.time(),
                         eta=(t - sum(done)) / sp if (t and sp) else None)
        frac = sum(done) / t if t else None
        on_progress(min(1.0, frac) if frac is not None else None, "Downloading video + audio together…")

    def worker(i, fmt):
        def hook(d):
            if stop.is_set() or is_cancelled():
                raise Cancelled()
            if d["status"] == "downloading":
                _set_speed((id(req), i), d.get("speed"))
                done[i] = d.get("downloaded_bytes") or 0
                speeds[i] = float(d.get("speed") or 0)
                total[i] = d.get("total_bytes") or d.get("total_bytes_estimate") or total[i]
                report()
            elif d["status"] == "finished":
                files[i] = Path(d["filename"])
        if fmt.get("url") and fmt.get("protocol", "https") in ("http", "https"):
            dest = Path(f"{base}.f{fmt['format_id']}.{fmt.get('ext') or 'mp4'}")

            def fast_progress(b, tot, sp, i=i):
                _set_speed((id(req), i), sp)
                done[i], total[i], speeds[i] = b, tot, sp
                report()
            try:
                files[i] = fast_dl.download(fmt["url"], dest, fmt.get("http_headers"), fast_progress,
                                            lambda: stop.is_set() or is_cancelled(),
                                            cookiefile=opts.get("cookiefile"),
                                            identity=f"{(req.info_raw or {}).get('id')}:{fmt.get('format_id')}")
                return
            except fast_dl.Cancelled:
                errors.append(Cancelled())
                stop.set()
                return
            except Exception:  # noqa: BLE001 - this site won't do multi-connection: use the regular way
                fast_dl.cleanup(dest)
                done[i] = 0
        o = dict(opts)
        o.update({"format": fmt["format_id"], "outtmpl": f"{base}.f{fmt['format_id']}.%(ext)s",
                  "progress_hooks": [hook], "postprocessors": []})
        o.pop("merge_output_format", None)
        o.pop("format_sort", None)
        try:
            with yt_dlp.YoutubeDL(o) as ydl:
                ydl.process_ie_result(copy.deepcopy(req.info_raw), download=True)
        except BaseException as e:  # noqa: BLE001
            errors.append(e)
            stop.set()

    threads = [threading.Thread(target=worker, args=(i, f), daemon=True) for i, f in enumerate(fmts)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    if errors:
        if is_cancelled():
            for f in files:
                if f:
                    f.unlink(missing_ok=True)
            raise Cancelled()
        # One stream failed and the other was stopped because of it: report the real
        # failure (the caller then falls back to the standard one-at-a-time route).
        real = [e for e in errors if not isinstance(e, Cancelled)]
        raise (real[0] if real else RuntimeError("parallel download failed"))
    target = req.convert_to if req.premiere_compatible else "keep"
    on_progress(None, "Merging…")
    out = finalize_media([f for f in files if f], target,
                         lambda fr: on_progress(fr, "Merging + converting for Premiere…" if target != "keep"
                                                else "Merging…"), is_cancelled, out_stem=base)
    return [out]


def _is_stale_link_error(msg: str) -> bool:
    m = msg.lower()
    return any(k in m for k in ("http error 403", "http error 404", "http error 410", "forbidden",
                                "unable to download video data", "fragment", "expired"))


# ---------------------------------------------------------------- which file is which

_reserved: set = set()                 # output names claimed by downloads running right now
_reserve_lock = threading.Lock()
_registry_lock = threading.Lock()
_REG_SKIP = (".part", ".hunter-part", ".json", ".ytdl", ".tmp")


def _registry_file() -> Path:
    return app_data_root() / "Slice" / "downloads.json"


def _norm(p: Path) -> str:
    return os.path.normcase(str(p.resolve()))


def _load_registry() -> dict:
    import json as _json
    try:
        return _json.loads(_registry_file().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _record(paths: list[Path], identity: str):
    """Remember which video and quality each finished file is, so it's only ever reused for that."""
    import json as _json
    with _registry_lock:
        reg = _load_registry()
        for p in paths:
            try:
                reg[_norm(p)] = {"id": identity, "size": p.stat().st_size}
            except OSError:
                pass
        if len(reg) > 800:
            reg = dict(list(reg.items())[-800:])
        f = _registry_file()
        f.parent.mkdir(parents=True, exist_ok=True)
        tmp = f.with_name(f.name + ".tmp")
        tmp.write_text(_json.dumps(reg), encoding="utf-8")
        os.replace(tmp, f)


def is_same_download(path: Path, identity: str) -> bool:
    """Is the file at path exactly this video at this quality (per Hunter's own record)?"""
    entry = _load_registry().get(_norm(path))
    try:
        return bool(entry) and entry.get("id") == identity and entry.get("size") == path.stat().st_size
    except OSError:
        return False


def _identity(req: "DownloadRequest") -> str:
    raw = req.info_raw or {}
    vid = f"{raw.get('extractor_key') or raw.get('extractor') or ''}:{raw.get('id') or req.url}"
    secs = ",".join(f"{a:.2f}-{b:.2f}" for a, b in (req.sections or []))
    conv = req.convert_to if req.premiere_compatible else "keep"
    return f"{vid}|{req.quality}|{int(req.audio_only)}|{req.audio_format}|{conv}|{secs}"


def _free_custom_name(out_dir: Path, stem: str, identity: str) -> str:
    """Your chosen name, or "name (2)", "(3)"… if that name is already a different video or in use."""
    import glob as _glob
    n, cand = 1, stem
    while True:
        key = ("name", os.path.normcase(str(out_dir)), cand.lower())
        taken = [f for f in out_dir.glob(_glob.escape(cand) + ".*") if not f.name.endswith(_REG_SKIP)]
        if key not in _reserved and all(is_same_download(f, identity) for f in taken):
            return cand
        n += 1
        cand = f"{stem} ({n})"


def download(req: "DownloadRequest",
             on_progress: Callable[[float | None, str], None],
             is_cancelled: Callable[[], bool],
             on_title: Callable[[str], None] | None = None) -> list[Path]:
    """Download per the request. Returns the final file paths."""
    req.out_dir.mkdir(parents=True, exist_ok=True)
    if not req.info_raw:
        on_progress(None, "Looking up video…")
        try:
            info = probe_any(req.url, req.cookies_browser, req.auth,
                             on_stage=lambda m: on_progress(None, m))
            req.info_raw = info.raw
            if on_title:
                on_title(info.title)
        except Exception:  # noqa: BLE001 - let yt-dlp try (and report) the normal way
            req.info_raw = None
    if is_cancelled():
        raise Cancelled()
    if (req.info_raw or {}).get("_hunter_logins") is False:
        req.cookies_browser = "None"            # the lookup worked without logins: download the same way
    identity = _identity(req)
    req._identity = identity
    with _reserve_lock:
        if req.file_name:
            # A name you chose: never land on a different video's file, or on another running download.
            req.file_name = _free_custom_name(req.out_dir, safe_file_name(req.file_name), identity)
            key = ("name", os.path.normcase(str(req.out_dir)), req.file_name.lower())
        else:
            key = ("same", os.path.normcase(str(req.out_dir)), identity)
            if key in _reserved:
                raise RuntimeError("That exact download is already running.")
        _reserved.add(key)
    try:
        paths = _download(req, on_progress, is_cancelled)
    finally:
        with _reserve_lock:
            _reserved.discard(key)
    _record(paths, identity)
    if req.subtitles and paths:
        try:
            on_progress(None, "Saving subtitles…")
            req.stats["subtitles"] = _save_subtitles(req, paths)
        except Exception as e:  # noqa: BLE001 - the video itself is fine; just say the captions failed
            req.stats["subtitles"] = []
            req.stats["subtitles_error"] = str(e).splitlines()[0][:120] if str(e) else e.__class__.__name__
    return paths


def _save_subtitles(req: "DownloadRequest", paths: list[Path]) -> list[Path]:
    """An .srt beside each downloaded file. Cut sections get captions re-timed to start at 0:00,
    so they line up with the clip in Premiere."""
    import captions as cap
    raw = req.info_raw or {}
    tracks = cap.tracks(raw)
    if not tracks:
        raise RuntimeError("this video has no captions")
    track = next((t for t in tracks if t.code == req.subtitle_lang), tracks[0])
    browser = "None" if is_youtube(req.url) else req.cookies_browser
    cues = cap.fetch(raw, track, _base_opts(browser, req.auth))
    lang = track.code.replace("-orig", "")
    sections = sorted(req.sections) if req.sections else None
    saved = []
    for i, p in enumerate(paths):
        sec = sections[i] if sections and len(sections) == len(paths) else None
        out = cap.save_srt(cues, p, sec, lang)
        if out:
            saved.append(out)
    return saved


def _download(req: "DownloadRequest", on_progress, is_cancelled) -> list[Path]:
    finished: list[Path] = []
    on_progress(None, "Starting…")

    def hook(d):
        if is_cancelled():
            raise Cancelled()
        if d["status"] == "downloading":
            _set_speed((id(req), "main"), d.get("speed"))
            total = d.get("total_bytes") or d.get("total_bytes_estimate")
            done = d.get("downloaded_bytes") or 0
            import time as _t
            req.stats.update(total=total or req.stats.get("total"), done=done, speed=d.get("speed"),
                             eta=d.get("eta"), t=_t.time())
            frac = done / total if total else None
            speed = d.get("_speed_str", "").strip()
            eta = d.get("_eta_str", "").strip()
            idict = d.get("info_dict", {})
            kind = "audio" if idict.get("vcodec") == "none" else "video"
            label = f"Downloading {kind}"
            if idict.get("section_start") is not None:
                n = idict.get("section_number")
                label = f"Cutting section {n}" if n else "Cutting section"
            on_progress(frac, f"{label}… {speed} {('ETA ' + eta) if eta else ''}".strip())
        elif d["status"] == "finished":
            on_progress(None, "Processing…")

    def post_hook(path):
        finished.append(Path(path))

    custom = safe_file_name(req.file_name)
    if custom:
        stem = custom.replace("%", "%%")                 # it's used as a template: keep % literal
        name = (f"{stem} (%(section_start>%H.%M.%S)s-%(section_end>%H.%M.%S)s).%(ext)s" if req.sections
                else f"{stem}.%(ext)s")
    elif req.sections:
        name = "%(title).120B [%(id)s] (%(section_start>%H.%M.%S)s-%(section_end>%H.%M.%S)s).%(ext)s"
    else:
        # The quality is in the name, so a different quality never reuses an older file of the same video.
        name = "%(title).120B [%(id)s]%(height& {}p|)s.%(ext)s"

    def run(opts):
        opts.update(slice_extras(req.info_raw))
        opts.update({
            "format": _format_selector(req),
            "outtmpl": str(req.out_dir / name),
            "progress_hooks": [hook],
            "post_hooks": [post_hook],
        })
        if req.audio_only:
            pp = {"key": "FFmpegExtractAudio"}
            if req.audio_format.startswith("WAV"):
                pp["preferredcodec"] = "wav"
            elif req.audio_format.startswith("M4A"):
                pp.update(preferredcodec="m4a", preferredquality="320")
            elif req.audio_format.startswith("MP3"):
                pp.update(preferredcodec="mp3", preferredquality="320")
            else:
                pp["preferredcodec"] = "best"
            opts["postprocessors"] = [pp]
        else:
            opts["merge_output_format"] = "mp4/mkv"
            if req.premiere_compatible:
                # Same top resolution/fps, but prefer H.264 + AAC when the site offers them,
                # so the file opens in Premiere without any conversion.
                opts["format_sort"] = ["res", "fps", "vcodec:h264", "acodec:aac"]
        if req.sections:
            opts["download_ranges"] = download_range_func(None, [tuple(s) for s in req.sections])
            opts["force_keyframes_at_cuts"] = req.accurate_cuts
            # ffmpeg does the cutting and normally reports nothing; have it write progress to a file.
            opts["external_downloader_args"] = {"ffmpeg_o": ["-progress", progress_file, "-stats_period", "0.5"]}
            if req.accurate_cuts and not req.audio_only:
                # Exact cuts need a re-encode. Do it once, on the GPU, straight to
                # Premiere-friendly H.264/AAC in an MP4 (instead of yt-dlp's slow CPU default).
                width = 0
                m = re.match(r"(\d+)p", req.quality)
                if req.info_raw:
                    hs = [f.get("width") or 0 for f in req.info_raw.get("formats") or []
                          if (f.get("height") or 0) <= (int(m.group(1)) if m else 99999)]
                    width = max(hs or [0])
                tgt = req.convert_to if req.premiere_compatible and req.convert_to != "keep" else "h264"
                v, a, ext = target_spec(tgt, width)
                opts["external_downloader_args"] = {
                    "ffmpeg_i": decoder_args(),
                    "ffmpeg_o": v + a + ["-f", "mov" if ext == ".mov" else "mp4",
                                         "-progress", progress_file, "-stats_period", "0.5"],
                }
        with yt_dlp.YoutubeDL(opts) as ydl:
            if req.info_raw and not used_fresh[0]:
                ydl.process_ie_result(copy.deepcopy(req.info_raw), download=True)
            else:
                # a video found inside a page is re-looked-up at the player/stream, not the page
                target = ((req.info_raw or {}).get("slice") or {}).get("target_url") or req.url
                ydl.download([target])

    # Section progress: watch the file ffmpeg writes its progress to.
    import tempfile
    fd, progress_file = tempfile.mkstemp(prefix="slice-progress-", suffix=".txt")
    os.close(fd)
    stop_watch = threading.Event()

    watch_state: dict = {}

    def watch_sections():
        n = len(req.sections or [])
        last = None
        while not stop_watch.wait(0.4):
            try:
                text = Path(progress_file).read_text(errors="ignore")
            except OSError:
                continue
            sizes = re.findall(r"total_size=(\d+)", text)
            if sizes:
                import time as _t
                now, size = _t.time(), int(sizes[-1])
                if watch_state.get("t") and size >= watch_state["size"]:
                    _set_speed((id(req), "cut"), (size - watch_state["size"]) / max(0.1, now - watch_state["t"]))
                watch_state.update(t=now, size=size)
            times = re.findall(r"out_time_us=(\d+)", text)
            if not times or times[-1] == last:
                continue
            last = times[-1]
            idx = min(len(finished), n - 1)
            a, b = req.sections[idx]
            frac = min(1.0, int(times[-1]) / 1e6 / max(0.1, b - a))
            speeds = re.findall(r"speed=\s*([\d.]+x)", text)
            on_progress((idx + frac) / n,
                        f"Cutting section {idx + 1}/{n}… {speeds[-1] if speeds else ''}".strip())

    watcher = threading.Thread(target=watch_sections, daemon=True) if req.sections else None
    if watcher:
        watcher.start()

    used_fresh = [False]
    finished.clear()

    # Fast path: video and audio side by side, merged (and converted if needed) in one pass.
    if req.info_raw and not req.sections and not req.audio_only:
        try:
            fast = _parallel_streams(req, {**_base_opts(req.cookies_browser, req.auth), **slice_extras(req.info_raw)},
                                     name, on_progress, is_cancelled)
        except Cancelled:
            stop_watch.set()
            _drop_temp(progress_file, watcher)
            raise
        except Exception:  # noqa: BLE001 - fall back to the standard route below
            fast = None
        if fast:
            stop_watch.set()
            _drop_temp(progress_file, watcher)
            return fast

    def run_adaptive():
        """Many pieces at once; if the site starts refusing, ease off (16 -> 8 -> 4) and carry on."""
        for n in (16, 8, 4):
            try:
                return _with_cookie_fallback(run, req.cookies_browser, req.auth,
                                             {"concurrent_fragment_downloads": n})
            except Cancelled:
                raise
            except Exception as e:  # noqa: BLE001
                if n == 4 or not _throttled(str(e)):
                    raise
                finished.clear()

    # Single plain file (X, Facebook, direct links…): fetch it over several connections.
    if req.info_raw and not req.sections and not req.audio_only:
        try:
            single = _fast_single(req, name, on_progress, is_cancelled)
        except Cancelled:
            stop_watch.set()
            _drop_temp(progress_file, watcher)
            raise
        except Exception:  # noqa: BLE001
            single = None
        if single:
            stop_watch.set()
            _drop_temp(progress_file, watcher)
            _clear_speed(id(req))
            return single

    try:
        try:
            run_adaptive()
        except Cancelled:
            raise
        except Exception as e:
            if not req.info_raw or not _is_stale_link_error(str(e)):
                raise
            # The saved stream links have expired; look the video up again and retry once.
            used_fresh[0] = True
            finished.clear()
            forget_probe(req.url)
            tgt = ((req.info_raw or {}).get("slice") or {}).get("target_url")
            if tgt:
                forget_probe(tgt)
            on_progress(None, "Refreshing links…")
            run_adaptive()
    finally:
        stop_watch.set()
        _drop_temp(progress_file, watcher)
        _clear_speed(id(req))
    # De-dupe while keeping order (post_hooks can fire more than once).
    paths = list(dict.fromkeys(p for p in finished if p.exists()))

    target = req.convert_to if req.premiere_compatible else "keep"
    if target != "keep":
        out = []
        for i, p in enumerate(paths, 1):
            if is_cancelled():
                raise Cancelled()
            out.append(finalize_media(
                [p], target, lambda f, i=i: on_progress(f, f"Converting for Premiere ({i}/{len(paths)})…"),
                is_cancelled))
        paths = out
    return paths


def safe_file_name(name: str) -> str:
    """A name Windows and macOS both accept: no \\ / : * ? " < > |, no trailing dots or spaces."""
    name = re.sub(r"\s*:\s*", " - ", name or "")
    name = re.sub(r"[\\/|]", "-", name)
    name = re.sub(r'[*?"<>\x00-\x1f]', "", name).strip().rstrip(". ")
    for ext in (".mp4", ".mov", ".mkv", ".webm", ".m4a", ".mp3", ".wav"):
        if name.lower().endswith(ext):                   # typed an extension: Hunter adds the right one
            name = name[: -len(ext)].rstrip(". ")
    if re.fullmatch(r"(?i)(con|prn|aux|nul|com[0-9¹²³]|lpt[0-9¹²³])(\..*)?", name):
        head, dot, rest = name.partition(".")
        name = f"{head}_{dot}{rest}"                     # names Windows reserves for devices, even with a dot
    return name[:150]


def _fast_single(req: "DownloadRequest", name: str, on_progress, is_cancelled) -> list[Path] | None:
    """One plain web file (not a playlist of pieces): multi-connection download, then make it
    Premiere-ready. Returns None when this doesn't apply."""
    fmts = select_formats(req.info_raw, req)
    if len(fmts) != 1 or not fmts[0].get("url") or fmts[0].get("protocol", "https") not in ("http", "https"):
        return None
    fmt = fmts[0]
    opts = {**_base_opts(req.cookies_browser, req.auth), **slice_extras(req.info_raw)}
    with yt_dlp.YoutubeDL({**opts, "outtmpl": str(req.out_dir / name)}) as ydl:
        dest = Path(ydl.prepare_filename({**req.info_raw, **fmt, "ext": fmt.get("ext") or "mp4"}))
    ident = getattr(req, "_identity", "")
    reusable = dest.exists() and dest.stat().st_size > 0 and (
        is_same_download(dest, ident) or (not req.file_name and f"[{req.info_raw.get('id')}]" in dest.name))
    if reusable:
        f = dest                                         # already have exactly this one
    else:
        import time as _t

        def prog(b, tot, sp):
            _set_speed((id(req), "single"), sp)
            req.stats.update(total=tot, done=b, speed=sp, t=_t.time(), eta=(tot - b) / sp if sp else None)
            on_progress(b / tot if tot else None, "Downloading…")
        try:
            f = fast_dl.download(fmt["url"], dest, fmt.get("http_headers"), prog, is_cancelled,
                                 cookiefile=opts.get("cookiefile"),
                                 identity=f"{req.info_raw.get('id')}:{fmt.get('format_id')}")
        except fast_dl.Cancelled:
            raise Cancelled() from None
        except Exception:
            fast_dl.cleanup(dest)                        # the regular downloader takes over from here
            raise
    target = req.convert_to if req.premiere_compatible else "keep"
    on_progress(None, "Processing…")
    out = finalize_media([f], target, lambda fr: on_progress(fr, "Converting for Premiere…"), is_cancelled,
                         out_stem=f.with_suffix(""))
    return [out]


def console_python() -> str:
    """Python's console program for helper jobs (pip and the like). Started with NO_WINDOW it gets a
    hidden console that everything it starts shares, so no window can pop up. (The windowless
    pythonw.exe is worse here: anything it starts gets a brand-new, visible console window.)"""
    exe = Path(sys.executable)
    if IS_WINDOWS and exe.name.lower() != "python.exe" and exe.with_name("python.exe").exists():
        return str(exe.with_name("python.exe"))
    return str(exe)


def hide_own_console():
    """Windows: if Hunter was started in a way that opened a console window for it (double-clicking
    slice_app.py, say), hide that window. A terminal you opened yourself and ran Hunter from is
    shared with other programs, so it's left alone."""
    if not IS_WINDOWS:
        return
    try:
        import ctypes
        k32, u32 = ctypes.windll.kernel32, ctypes.windll.user32
        hwnd = k32.GetConsoleWindow()
        if not hwnd:
            return
        ids = (ctypes.c_uint * 8)()
        if k32.GetConsoleProcessList(ids, 8) <= 2:          # just Hunter (and the py launcher)
            u32.ShowWindow(hwnd, 0)                          # SW_HIDE
    except Exception:  # noqa: BLE001
        pass


def update_ytdlp(nightly: bool = False) -> str:
    """Upgrade yt-dlp inside the running Python environment. Nightly builds get site fixes
    days or weeks before a stable release (the same choice Stacher offers)."""
    r = subprocess.run(
        [console_python(), "-m", "pip", "install", "-U"] + (["--pre"] if nightly else []) +
        ["yt-dlp[default,curl-cffi]"],
        capture_output=True, text=True, creationflags=NO_WINDOW)
    if r.returncode != 0:
        raise RuntimeError(r.stderr.strip()[-800:])
    return r.stdout.strip().splitlines()[-1] if r.stdout.strip() else "Up to date."


# --------------------------------------------------------------------- ffmpeg

def _ffmpeg() -> str:
    exe = shutil.which("ffmpeg")
    if not exe:
        raise RuntimeError("ffmpeg isn't installed or isn't on PATH. Re-run setup.bat.")
    return exe


def grab_frame(stream_url: str, headers: dict, t: float, width: int = 320) -> bytes | None:
    """Return a JPEG of the frame at t seconds, or None if it can't be fetched."""
    cmd = [_ffmpeg(), "-hide_banner", "-loglevel", "error"]
    if headers:
        cmd += ["-headers", "".join(f"{k}: {v}\r\n" for k, v in headers.items())]
    cmd += ["-ss", f"{max(0.0, t):.3f}", "-i", stream_url, "-frames:v", "1",
            "-vf", f"scale={width}:-2", "-f", "image2pipe", "-vcodec", "mjpeg", "-q:v", "4", "-"]
    try:
        r = subprocess.run(cmd, capture_output=True, timeout=25, creationflags=NO_WINDOW)
    except subprocess.TimeoutExpired:
        return None
    return r.stdout if r.returncode == 0 and r.stdout else None


_facts_cache: dict[tuple, dict] = {}
_facts_lock = threading.Lock()


def media_facts(path: Path) -> dict:
    """Video/audio codecs, width and duration of a local file, from ONE ffprobe run (with a time limit,
    so a stuck network drive can't hang Hunter). Remembered until the file changes."""
    empty = {"video": None, "audio": None, "width": 0, "duration": None}
    try:
        st = os.stat(path)
    except OSError:
        return empty
    key = (os.path.normcase(str(path)), st.st_size, st.st_mtime_ns)
    with _facts_lock:
        if key in _facts_cache:
            return _facts_cache[key]
    exe = shutil.which("ffprobe")
    if not exe:
        return empty
    try:
        r = subprocess.run([exe, "-v", "error", "-show_entries",
                            "stream=codec_type,codec_name,width:format=duration", "-of", "json", str(path)],
                           capture_output=True, text=True, timeout=30, creationflags=NO_WINDOW)
        data = json.loads(r.stdout or "{}")
    except (subprocess.TimeoutExpired, json.JSONDecodeError, OSError):
        return empty
    streams = data.get("streams") or []
    v = next((s for s in streams if s.get("codec_type") == "video"), {})
    a = next((s for s in streams if s.get("codec_type") == "audio"), {})
    try:
        dur = float((data.get("format") or {}).get("duration"))
    except (TypeError, ValueError):
        dur = None
    facts = {"video": v.get("codec_name"), "audio": a.get("codec_name"), "width": int(v.get("width") or 0),
             "duration": dur}
    with _facts_lock:
        _facts_cache[key] = facts
        while len(_facts_cache) > 300:
            _facts_cache.pop(next(iter(_facts_cache)))
    return facts


def ffprobe_codecs(path: Path) -> tuple[str | None, str | None, int]:
    f = media_facts(path)
    return f["video"], f["audio"], f["width"]


_NVENC: bool | None = None


_ENC_OK: dict[str, bool] = {}


def _encoder_works(name: str) -> bool:
    """Does this ffmpeg + machine actually have a working `name` encoder? (tested once)"""
    if name not in _ENC_OK:
        try:
            r = subprocess.run([_ffmpeg(), "-hide_banner", "-f", "lavfi", "-i", "color=black:s=256x256:d=0.1",
                                "-c:v", name, "-f", "null", "-"],
                               capture_output=True, timeout=20, creationflags=NO_WINDOW)
            _ENC_OK[name] = r.returncode == 0
        except Exception:  # noqa: BLE001
            _ENC_OK[name] = False
    return _ENC_OK[name]


def _has_videotoolbox() -> bool:
    return sys.platform == "darwin" and _encoder_works("h264_videotoolbox")


def _has_nvenc() -> bool:
    global _NVENC
    if sys.platform == "darwin":
        return False
    if _NVENC is None:
        try:
            r = subprocess.run([_ffmpeg(), "-hide_banner", "-f", "lavfi", "-i", "color=black:s=256x256:d=0.1",
                                "-c:v", "h264_nvenc", "-f", "null", "-"],
                               capture_output=True, timeout=20, creationflags=NO_WINDOW)
            _NVENC = r.returncode == 0
        except Exception:  # noqa: BLE001
            _NVENC = False
    return _NVENC


def _codec_family(name: str | None) -> str | None:
    if not name or name == "none":
        return None
    n = name.lower()
    for key, fam in (("avc", "h264"), ("h264", "h264"), ("hev", "hevc"), ("hvc", "hevc"), ("h265", "hevc"),
                     ("vp09", "vp9"), ("vp9", "vp9"), ("vp8", "vp8"), ("av01", "av1"), ("av1", "av1"),
                     ("mp4a", "aac"), ("aac", "aac"), ("opus", "opus"), ("vorbis", "vorbis"), ("mp3", "mp3"),
                     ("flac", "flac"), ("ac-3", "ac3"), ("ac3", "ac3"), ("ec-3", "eac3")):
        if n.startswith(key):
            return fam
    return n.split(".")[0]


def finalize_media(inputs: list[Path], target: str, on_progress: Callable[[float | None], None],
                   is_cancelled: Callable[[], bool], out_stem: Path | None = None) -> Path:
    """Merge separate video/audio files (if more than one) and make the result open in
    Premiere 2025: streams Premiere can read are copied untouched; anything it can't
    (AV1, VP9, Opus…) is converted to `target` in the same single ffmpeg pass.
    Only the finished file is left behind."""
    probes = [ffprobe_codecs(p) for p in inputs]
    v_in = next((i for i, pr in enumerate(probes) if pr[0]), None)
    a_in = next((i for i, pr in enumerate(probes) if pr[1] and i != v_in), None)
    if a_in is None:
        a_in = next((i for i, pr in enumerate(probes) if pr[1]), None)
    vcodec = probes[v_in][0] if v_in is not None else None
    acodec = probes[a_in][1] if a_in is not None else None
    width = probes[v_in][2] if v_in is not None else 0
    video_ok = vcodec is None or vcodec in PREMIERE_OK_VIDEO
    audio_ok = acodec is None or acodec in PREMIERE_OK_AUDIO
    keep = target == "keep"
    src = inputs[0]
    stem = out_stem or src.with_suffix("")

    if len(inputs) == 1 and (keep or (video_ok and audio_ok and src.suffix.lower() in PREMIERE_OK_CONTAINERS)):
        return src                                     # nothing to do

    tv, ta, text = target_spec("h264" if keep else target, width)
    if keep:
        ext = src.suffix if len(inputs) == 1 else ".mkv"
        vargs, aargs = ["-c:v", "copy"], ["-c:a", "copy"]
    else:
        if video_ok:
            ext = ".mp4" if (vcodec or "h264") in ("h264", "hevc", "mpeg2video") else ".mov"
            vargs = ["-c:v", "copy"]
        else:
            ext, vargs = text, tv
        if vcodec is None and acodec is not None:      # audio only
            ext = ".wav" if not audio_ok else (src.suffix if src.suffix.lower() in PREMIERE_OK_CONTAINERS else ".m4a")
        mp4_audio_ok = acodec in ("aac", "mp3", "ac3", "eac3", "alac")
        if audio_ok and (ext != ".mp4" or mp4_audio_ok):
            aargs = ["-c:a", "copy"]
        elif ext == ".wav":
            aargs = ["-c:a", "pcm_s16le"]
        else:
            aargs = ta if ext == ".mov" or ext == ".mp4" else ["-c:a", "aac", "-b:a", "320k"]
            if ext == ".mp4" and aargs[1].startswith("pcm"):
                aargs = ["-c:a", "aac", "-b:a", "320k"]

    out = stem.with_suffix(ext)
    import secrets
    tmp = out.with_name(f"{out.stem}.hunter-{secrets.token_hex(4)}{ext}")    # unique: jobs can't collide
    cmd = [_ffmpeg(), "-hide_banner", "-loglevel", "error", "-y"]
    for i, p in enumerate(inputs):
        if i == v_in and vargs[1] != "copy":
            cmd += decoder_args()
        cmd += ["-i", str(p)]
    if v_in is not None:
        cmd += ["-map", f"{v_in}:v:0"]
    if a_in is not None:
        cmd += ["-map", f"{a_in}:a:0"]
    cmd += (vargs if v_in is not None else []) + (aargs if a_in is not None else [])
    cmd += ["-progress", "pipe:1", "-nostats", str(tmp)]

    total_s = _duration(inputs[v_in if v_in is not None else 0])
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                            creationflags=NO_WINDOW)
    assert proc.stdout
    err_lines: list[str] = []
    drain = threading.Thread(target=lambda: err_lines.extend(proc.stderr), daemon=True)   # never let it clog
    drain.start()
    for line in proc.stdout:
        if is_cancelled():
            proc.kill()
            proc.wait()
            tmp.unlink(missing_ok=True)
            raise Cancelled()
        if line.startswith("out_time_us=") and total_s:
            try:
                on_progress(min(1.0, int(line.split("=")[1]) / 1e6 / total_s))
            except ValueError:
                pass
    proc.wait()
    drain.join(timeout=5)
    if proc.returncode != 0:
        err = "".join(err_lines)[-600:]
        tmp.unlink(missing_ok=True)
        raise RuntimeError(f"Conversion failed:\n{err}")
    try:
        ok = tmp.stat().st_size > 0
    except OSError:
        ok = False
    if not ok:
        tmp.unlink(missing_ok=True)
        raise RuntimeError("Conversion produced an empty file.")
    tmp.replace(out)                              # finished file in place first…
    for p in inputs:                              # …and only then remove what it was made from
        if p.resolve() != out.resolve():
            p.unlink(missing_ok=True)
    return out


def make_premiere_compatible(path: Path, on_progress: Callable[[float | None], None],
                             is_cancelled: Callable[[], bool], target: str = "h264") -> Path:
    return finalize_media([path], target, on_progress, is_cancelled)


def _duration(path, headers: dict | None = None) -> float | None:
    exe = shutil.which("ffprobe")
    if not exe:
        return None
    cmd = [exe, "-v", "error"]
    if headers:
        cmd += ["-headers", "".join(f"{k}: {v}\r\n" for k, v in headers.items())]
    cmd += ["-show_entries", "format=duration", "-of", "csv=p=0", str(path)]
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=30, creationflags=NO_WINDOW)
        return float(r.stdout.strip())
    except (ValueError, subprocess.TimeoutExpired):
        return None


# ------------------------------------------------------------------ Premiere

_PRPROJ_RE = re.compile(r"([A-Za-z]:\\.*?\.prproj)", re.IGNORECASE)


def find_open_premiere_projects() -> list[Path]:
    """Read open Premiere Pro window titles to find the .prproj file(s) in use.

    Premiere puts the full project path in its main window title on Windows
    (e.g. "Adobe Premiere Pro 2026 - D:\\Jobs\\Edit\\Edit.prproj *").
    """
    if not IS_WINDOWS:
        return []
    import ctypes
    from ctypes import wintypes

    user32 = ctypes.windll.user32
    kernel32 = ctypes.windll.kernel32
    found: list[Path] = []

    def exe_name(hwnd) -> str:
        pid = wintypes.DWORD()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        h = kernel32.OpenProcess(0x1000, False, pid.value)  # PROCESS_QUERY_LIMITED_INFORMATION
        if not h:
            return ""
        try:
            buf = ctypes.create_unicode_buffer(1024)
            size = wintypes.DWORD(1024)
            if kernel32.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(size)):
                return os.path.basename(buf.value).lower()
            return ""
        finally:
            kernel32.CloseHandle(h)

    @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    def cb(hwnd, _):
        length = user32.GetWindowTextLengthW(hwnd)
        if length and user32.IsWindowVisible(hwnd):
            buf = ctypes.create_unicode_buffer(length + 1)
            user32.GetWindowTextW(hwnd, buf, length + 1)
            m = _PRPROJ_RE.search(buf.value)
            if m and "premiere" in exe_name(hwnd):
                p = Path(m.group(1))
                if p not in found:
                    found.append(p)
        return True

    user32.EnumWindows(cb, 0)
    return found


def stage_into_project(src: Path, project_file: Path, folder_name: str, move: bool) -> Path:
    """Put src into <project folder>/<folder_name>/ and return the new path."""
    return stage_into_dir(src, project_file.parent / folder_name, move)


def same_drive(src: Path, dest_dir: Path) -> bool:
    """Would moving src into dest_dir be an instant rename (same drive) rather than a full copy?"""
    d = Path(dest_dir)
    while not d.exists() and d.parent != d:
        d = d.parent
    try:
        return os.stat(src).st_dev == os.stat(d).st_dev
    except OSError:
        return False


def _copy_with_progress(src: Path, dest: Path, on_bytes: Callable[[int], None] | None):
    """Copy to "<name>.hunter-moving" first and rename at the end, so a half-copied file never
    sits under the real name (where an editor could pick it up)."""
    tmp = dest.with_name(dest.name + ".hunter-moving")
    try:
        with open(src, "rb") as fi, open(tmp, "wb") as fo:
            while True:
                buf = fi.read(8 * 1024 * 1024)
                if not buf:
                    break
                fo.write(buf)
                if on_bytes:
                    on_bytes(len(buf))
        shutil.copystat(src, tmp)
        os.replace(tmp, dest)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise


def stage_with_subtitles(src: Path, dest_dir: Path, on_bytes: Callable[[int], None] | None = None) -> Path:
    """Move a finished file (and its .srt files) into dest_dir; returns its new path."""
    import glob as _glob
    new = stage_into_dir(src, dest_dir, move=True, on_bytes=on_bytes)
    if new != src:
        for srt in src.parent.glob(_glob.escape(src.stem) + ".*srt"):
            try:
                shutil.move(str(srt), str(new.with_name(new.stem + srt.name[len(src.stem):])))
            except OSError:
                pass
    return new


def stage_into_dir(src: Path, dest_dir: Path, move: bool, on_bytes: Callable[[int], None] | None = None) -> Path:
    dest_dir.mkdir(parents=True, exist_ok=True)
    if src.parent.resolve() == dest_dir.resolve():
        return src
    dest = dest_dir / src.name
    if dest.exists():
        if dest.stat().st_size == src.stat().st_size:
            if move:
                src.unlink(missing_ok=True)
            return dest
        stem, n = dest.stem, 2
        while dest.exists():
            dest = dest_dir / f"{stem} ({n}){dest.suffix}"
            n += 1
    if move and same_drive(src, dest_dir):
        os.replace(src, dest)                         # same drive: instant
    else:
        _copy_with_progress(src, dest, on_bytes)
        if move:
            src.unlink(missing_ok=True)
    return dest


def fmt_time(t: float, ms: bool = True) -> str:
    t = max(0.0, t)
    h, rem = divmod(t, 3600)
    m, s = divmod(rem, 60)
    if ms:
        return f"{int(h)}:{int(m):02d}:{s:06.3f}" if h else f"{int(m)}:{s:06.3f}"
    return f"{int(h)}:{int(m):02d}:{int(s):02d}" if h else f"{int(m)}:{int(s):02d}"


def parse_time(text: str) -> float:
    """Accept '90', '1:30', '1:30.5', '01:02:03.250'."""
    parts = text.strip().split(":")
    if not parts or len(parts) > 3:
        raise ValueError(text)
    total = 0.0
    for p in parts:
        total = total * 60 + float(p)
    return total


# ------------------------------------------------- recent Premiere projects

_SKIP_DIRS = {"windows", "program files", "program files (x86)", "programdata", "$recycle.bin", "appdata",
              "system volume information", "node_modules", ".git", "recovery", "perflogs", "msocache",
              "adobe premiere pro auto-save", "adobe premiere pro video previews", "adobe premiere pro audio previews",
              "adobe premiere pro captured video", "adobe premiere pro captured audio", "media cache files",
              "media cache", "common", "steamapps", "$windows.~ws", "$windows.~bt",
              "library", "applications", "photos library.photoslibrary"}


def _known_folder(csidl: int) -> Path | None:
    if not IS_WINDOWS:
        return None
    import ctypes
    buf = ctypes.create_unicode_buffer(260)
    if ctypes.windll.shell32.SHGetFolderPathW(None, csidl, None, 0, buf) == 0:
        return Path(buf.value)
    return None


def _usable_project(p: Path) -> bool:
    s = str(p).lower()
    return p.suffix.lower() == ".prproj" and "auto-save" not in s and p.is_file()


def _lnk_target(lnk: Path) -> Path | None:
    """Return the local target path of a Windows shortcut (.lnk)."""
    try:
        import pylnk3
        p = pylnk3.parse(str(lnk)).path
        if p:
            return Path(p)
    except Exception:  # noqa: BLE001 - fall back to the minimal reader below
        pass
    try:
        data = lnk.read_bytes()
        if len(data) < 0x4C or data[:4] != b"\x4c\x00\x00\x00":
            return None
        flags = int.from_bytes(data[0x14:0x18], "little")
        pos = 0x4C
        if flags & 0x01:                                   # HasLinkTargetIDList
            pos += 2 + int.from_bytes(data[pos:pos + 2], "little")
        if not flags & 0x02:                               # HasLinkInfo
            return None
        li = pos
        hdr = int.from_bytes(data[li + 4:li + 8], "little")
        li_flags = int.from_bytes(data[li + 8:li + 12], "little")
        if not li_flags & 0x01:                            # VolumeIDAndLocalBasePath
            return None
        if hdr >= 0x24:                                    # unicode path available
            off = int.from_bytes(data[li + 0x1C:li + 0x20], "little")
            end = data.find(b"\x00\x00", li + off)
            while end != -1 and (end - (li + off)) % 2:
                end = data.find(b"\x00\x00", end + 1)
            return Path(data[li + off:end].decode("utf-16-le", "ignore"))
        off = int.from_bytes(data[li + 0x10:li + 0x14], "little")
        end = data.find(b"\x00", li + off)
        return Path(data[li + off:end].decode("mbcs" if IS_WINDOWS else "latin-1", "ignore"))
    except (OSError, ValueError):
        return None


def find_recent_premiere_projects(limit: int = 6, scan_seconds: float = 6.0) -> list[tuple[Path, float]]:
    """Most recently opened/edited .prproj files, newest first.

    Looks in three places: Premiere's own preference files (which hold its
    recent-projects list), Windows' Recent Items, and a quick, time-limited
    scan of the usual places people keep projects (Documents, Desktop,
    Videos, and other drives such as external SSDs).
    """
    import time
    found: dict[str, tuple[Path, float]] = {}

    def add(p: Path, when: float | None = None):
        try:
            if not _usable_project(p):
                return
            t = max(when or 0.0, p.stat().st_mtime)
        except OSError:
            return
        key = str(p).lower()
        if key not in found or found[key][1] < t:
            found[key] = (p, t)

    if IS_MAC:
        return _find_recent_mac(add, found, limit, scan_seconds)
    if not IS_WINDOWS:
        return []
    docs = _known_folder(5) or Path.home() / "Documents"          # CSIDL_PERSONAL
    appdata = app_data_root()

    # 1) Premiere preference files list recent projects by path.
    for base in (docs / "Adobe" / "Premiere Pro", appdata / "Adobe" / "Premiere Pro"):
        if not base.is_dir():
            continue
        for f in base.glob("*/*/*"):
            try:
                if not f.is_file() or f.stat().st_size > 30_000_000 or f.suffix.lower() in (".prproj", ".dll"):
                    continue
                raw = f.read_bytes()
            except OSError:
                continue
            texts = [raw.decode("utf-8", "ignore")]
            if b"\x00" in raw[:4000]:
                texts.append(raw.decode("utf-16-le", "ignore"))
            for text in texts:
                for m in re.finditer(r"([A-Za-z]:[\\/][^<>\"|?*\r\n\x00]{1,400}?\.prproj)", text, re.IGNORECASE):
                    add(Path(m.group(1).replace("/", "\\")))

    # 2) Windows Recent Items (files opened from Explorer, the Open dialog, etc.)
    recent = appdata / "Microsoft" / "Windows" / "Recent"
    if recent.is_dir():
        for lnk in recent.glob("*.prproj.lnk"):
            tgt = _lnk_target(lnk)
            if tgt:
                try:
                    add(tgt, lnk.stat().st_mtime)
                except OSError:
                    pass

    # 3) Quick scan of likely folders (time-boxed so it never hangs the app).
    if scan_seconds <= 0:                         # quick check: Premiere's own list + Recent Items only
        return sorted(found.values(), key=lambda x: x[1], reverse=True)[:limit]
    deadline = time.monotonic() + scan_seconds
    roots = [docs, _known_folder(0x10) or Path.home() / "Desktop", _known_folder(0x0E) or Path.home() / "Videos",
             Path.home() / "Downloads"]
    import string
    for letter in string.ascii_uppercase[2:]:          # C: covered by the folders above; add D:, E:, …
        if letter == "C":
            continue
        drive = Path(f"{letter}:\\")
        try:
            if drive.exists():
                roots.append(drive)
        except OSError:
            pass

    def walk(d: Path, depth: int):
        if depth > 5 or time.monotonic() > deadline:
            return
        try:
            entries = list(os.scandir(d))
        except OSError:
            return
        for e in entries:
            if time.monotonic() > deadline:
                return
            try:
                if e.is_file(follow_symlinks=False):
                    if e.name.lower().endswith(".prproj"):
                        add(Path(e.path))
                elif e.is_dir(follow_symlinks=False) and e.name.lower() not in _SKIP_DIRS \
                        and not e.name.startswith("."):
                    walk(Path(e.path), depth + 1)
            except OSError:
                continue

    for r in roots:
        if r and r.is_dir():
            walk(r, 0)

    return sorted(found.values(), key=lambda x: x[1], reverse=True)[:limit]


def _scan_tree(roots, add, deadline):
    import time

    def walk(d: Path, depth: int):
        if depth > 5 or time.monotonic() > deadline:
            return
        try:
            entries = list(os.scandir(d))
        except OSError:
            return
        for e in entries:
            if time.monotonic() > deadline:
                return
            try:
                if e.is_file(follow_symlinks=False):
                    if e.name.lower().endswith(".prproj"):
                        add(Path(e.path))
                elif e.is_dir(follow_symlinks=False) and e.name.lower() not in _SKIP_DIRS \
                        and not e.name.startswith(".") and not e.name.endswith((".app", ".photoslibrary")):
                    walk(Path(e.path), depth + 1)
            except OSError:
                continue

    for r in roots:
        try:
            if r and r.is_dir():
                walk(r, 0)
        except OSError:
            continue


def _find_recent_mac(add, found, limit, scan_seconds):
    """Mac version: Premiere's preference files, then a quick scan of the usual folders and external drives."""
    import time
    home = Path.home()
    pref_bases = [home / "Documents" / "Adobe" / "Premiere Pro", home / "Library" / "Preferences"]
    for base in pref_bases:
        if not base.is_dir():
            continue
        files = list(base.glob("*/*/*")) if base.name == "Premiere Pro" else list(base.glob("com.adobe.PremierePro*"))
        for f in files:
            try:
                if not f.is_file() or f.stat().st_size > 30_000_000 or f.suffix.lower() == ".prproj":
                    continue
                raw = f.read_bytes()
            except OSError:
                continue
            texts = [raw.decode("utf-8", "ignore")]
            if b"\x00" in raw[:4000]:
                texts.append(raw.decode("utf-16-le", "ignore"))
                texts.append(raw.decode("utf-16-be", "ignore"))
            for text in texts:
                for m in re.finditer(r"(/(?:Users|Volumes)/[^<>\"\r\n\x00]{1,400}?\.prproj)", text, re.IGNORECASE):
                    add(Path(m.group(1)))
    if scan_seconds <= 0:                         # quick check: Premiere's own list only
        return sorted(found.values(), key=lambda x: x[1], reverse=True)[:limit]
    roots = [home / "Documents", home / "Desktop", home / "Movies", home / "Downloads"]
    vols = Path("/Volumes")
    try:
        for v in vols.iterdir():
            if not v.is_symlink():               # skip "Macintosh HD", which just points back at /
                roots.append(v)
    except OSError:
        pass
    _scan_tree(roots, add, time.monotonic() + scan_seconds)
    return sorted(found.values(), key=lambda x: x[1], reverse=True)[:limit]


def ago(ts: float) -> str:
    import time
    s = max(0, time.time() - ts)
    for unit, n in (("d", 86400), ("h", 3600), ("m", 60)):
        if s >= n:
            return f"{int(s // n)}{unit} ago"
    return "just now"


# ------------------------------------------------------------ link grabbing

_URL_RE = re.compile(r"https?://[^\s<>\"'`]+", re.IGNORECASE)
_MEDIA_EXT_RE = re.compile(r"\.(mp4|m4v|mov|webm|mkv|avi|m3u8|mpd|mp3|m4a|wav|flac|ogg)$", re.IGNORECASE)
_extractors_cache = None
_extractors_lock = threading.Lock()


def _site_extractors():
    global _extractors_cache
    with _extractors_lock:
        if _extractors_cache is None:
            from yt_dlp.extractor import gen_extractor_classes
            _extractors_cache = [ie for ie in gen_extractor_classes() if ie.ie_key() != "Generic"]
        return _extractors_cache


def valid_url(u: str) -> bool:
    """Parses as a web address. (Page code is full of fragments like "https://[" that crash URL parsers.)"""
    from urllib.parse import urlsplit
    try:
        parts = urlsplit(u)
        return parts.scheme in ("http", "https") and bool(parts.hostname)
    except ValueError:
        return False


def find_urls(text: str) -> list[str]:
    out = []
    for m in _URL_RE.finditer(text or ""):
        u = m.group(0).rstrip(".,;:!?)]}>")
        if u not in out and valid_url(u):
            out.append(u)
    return out


def warm_up_link_check():
    """Get yt-dlp's site list ready in the background at startup. The first check otherwise pays a
    one-off ~0.3 s (more on older Macs) preparing every site's address pattern, right when you copy a link."""
    try:
        for ie in _site_extractors():
            try:
                ie.suitable("https://warm-up.invalid/")
            except Exception:  # noqa: BLE001
                pass
    except Exception:  # noqa: BLE001
        pass


@functools.lru_cache(maxsize=512)
def is_supported_url(url: str) -> bool:
    """True if a site plugin knows this link (like JDownloader's LinkGrabber), or it's a direct media file."""
    from urllib.parse import urlparse
    if not re.match(r"https?://", url, re.IGNORECASE) or not valid_url(url):
        return False
    if _MEDIA_EXT_RE.search(urlparse(url).path):
        return True
    return any(ie.suitable(url) for ie in _site_extractors())


def grab_links(text: str, limit: int = 6) -> list[str]:
    return [u for u in find_urls(text)[:20] if is_supported_url(u)][:limit]


# ------------------------------------------------- finding videos inside pages
# When no site plugin handles a page (typical for news sites), look inside it for
# players that DO have plugins: iframes/scripts pointing at Brightcove, JW Player,
# Kaltura, YouTube, Vimeo… plus video IDs that only appear in the page's data
# (e.g. Bell Media/CTV "axisId"). Each hit is a link yt-dlp can then download.

_VIDEO_HOSTS = ("youtube.com", "youtu.be", "vimeo.com", "dailymotion.com", "dai.ly", "brightcove", "jwplayer.com",
                "jwplatform.com", "jwpcdn.com", "kaltura.com", "wistia", "vidyard.com", "streamable.com",
                "twitter.com", "x.com/", "facebook.com", "instagram.com", "tiktok.com", "rumble.com", "twitch.tv",
                "soundcloud.com", "9c9media.com", "anvato", "cbsnews.com", "cnn.com", "nbcnews.com", "foxnews.com",
                "reuters.com", "bloomberg.com", "washingtonpost.com", "nytimes.com", "cbc.ca", "globalnews.ca",
                "ctvnews.ca", "theplatform.com", "ooyala", "vevo.com", "bitchute.com", "odysee.com", "loom.com",
                "mediadelivery.net", "bunny", "spotify.com", "podcasts.apple.com", "omny.fm", "simplecast")
_SKIP_EXT = re.compile(r"\.(js|css|png|jpe?g|gif|svg|webp|ico|woff2?|ttf|otf|map|json)(\?|$)", re.I)
_PAGE_URL_RE = re.compile(r"""(?:https?:)?\\?/\\?/[^\s"'<>()\\]+(?:\\/[^\s"'<>()\\]*)*""")

# (regex on page source, how to build a yt-dlp link from the match)
_ID_PATTERNS = [
    # Bell Media (CTV News, CP24, BNN Bloomberg…)
    (re.compile(r'"axisId"\s*:\s*"?(\d{5,})'), lambda m, host: f"9c9media:ctvnews_web:{m.group(1)}"),
    # Brightcove in-page player
    (re.compile(r'data-account="(\d+)"[^>]*?data-player="([\w-]+)"[^>]*?data-video-id="([\w:-]+)"', re.S),
     lambda m, host: f"https://players.brightcove.net/{m.group(1)}/{m.group(2)}_default/index.html?videoId={m.group(3)}"),
    (re.compile(r'data-video-id="([\w:-]+)"[^>]*?data-account="(\d+)"[^>]*?data-player="([\w-]+)"', re.S),
     lambda m, host: f"https://players.brightcove.net/{m.group(2)}/{m.group(3)}_default/index.html?videoId={m.group(1)}"),
    # JW Player media ids
    (re.compile(r'"(?:mediaid|mediaId|jwMediaId)"\s*:\s*"([A-Za-z0-9]{8})"'), lambda m, host: f"jwplatform:{m.group(1)}"),
    # Kaltura entries
    (re.compile(r'partner_?[iI]d["\']?\s*[:=]\s*["\']?(\d{3,})[\s\S]{0,400}?entry_?[iI]d["\']?\s*[:=]\s*["\']?([01]_[a-z0-9]{8})'),
     lambda m, host: f"kaltura:{m.group(1)}:{m.group(2)}"),
]


def _fetch_page(url: str, cookies_browser: str, auth) -> tuple[str, str]:
    """Page HTML via yt-dlp's networking (cookies, impersonation fallback). Returns (html, title)."""
    def run(opts):
        with yt_dlp.YoutubeDL(opts) as ydl:
            ie = ydl.get_info_extractor("Generic")
            ie.set_downloader(ydl)
            return ie._download_webpage(url, None, note=False, errnote=False, fatal=True)
    try:
        html = _with_cookie_fallback(run, cookies_browser, auth)
    except Exception:  # noqa: BLE001
        html = ""
    m = re.search(r'<meta[^>]+property="og:title"[^>]+content="([^"]+)"', html or "") or \
        re.search(r"<title[^>]*>([^<]+)</title>", html or "", re.I)
    import html as _html
    return html or "", _html.unescape(m.group(1).strip()) if m else ""


def scan_page_html(html: str, page_url: str, limit: int = 8) -> list[str]:
    """Links/IDs for players yt-dlp supports, most likely main video first."""
    from urllib.parse import urljoin, urlparse
    host = urlparse(page_url).netloc.lower()
    found: list[str] = []

    def add(u):
        if u and u not in found and u.rstrip("/") != page_url.rstrip("/"):
            found.append(u)

    for pat, build in _ID_PATTERNS:
        for m in pat.finditer(html):
            add(build(m, host))
    # og:video / embedUrl / contentUrl point at the page's main video
    for m in re.finditer(r'(?:property="og:video(?::url|:secure_url)?"\s+content|"embedUrl"\s*:|"contentUrl"\s*:)\s*"([^"]+)"',
                         html):
        try:
            add(urljoin(page_url, m.group(1).replace("\\/", "/")))
        except ValueError:
            pass
    urls = []
    for m in _PAGE_URL_RE.finditer(html):
        u = m.group(0).replace("\\/", "/")
        if u.startswith("//"):
            u = "https:" + u
        if not u.startswith("http") or _SKIP_EXT.search(u) or len(u) > 400 or not valid_url(u):
            continue
        if u not in urls:
            urls.append(u)
    likely = [u for u in urls if any(h in u.lower() for h in _VIDEO_HOSTS) or _MEDIA_EXT_RE.search(urlparse(u).path)]
    for u in likely[:120]:
        if is_supported_url(u):
            add(u)
    return found[:limit]


def has_own_plugin(url: str) -> bool:
    """A site Hunter has a dedicated plugin for (YouTube, Vimeo, Instagram…), as opposed to 'some web page'."""
    if not valid_url(url):
        return False
    try:
        for ie in _site_extractors():
            if ie.ie_key() not in ("Generic", "GenericEmbed") and ie.suitable(url):
                return True
    except Exception:  # noqa: BLE001
        pass
    return False


def probe_any(url: str, cookies_browser: str = "None", auth: "Auth | None" = None,
              on_stage: Callable[[str], None] | None = None) -> "VideoInfo":
    """probe(), and if no plugin understands the page, look inside it for a player that one does."""
    try:
        return probe(url, cookies_browser, auth)
    except Exception as first:  # noqa: BLE001
        msg = str(first)
        if needs_video_password(msg) or needs_login(msg) or has_own_plugin(url):
            raise                 # e.g. YouTube: its own error says what's wrong; searching the page won't help
        if on_stage:
            on_stage("Looking inside the page for its video player…")
        try:
            html, page_title = _fetch_page(url, cookies_browser, auth)
            cands = scan_page_html(html, url) if html else []
        except Exception:  # noqa: BLE001 - a hiccup while searching must not hide the real error
            raise first from None
        for cand in cands[:4]:
            try:
                info = probe(cand, cookies_browser, auth)
            except Exception:  # noqa: BLE001
                continue
            if not info.duration and not info.raw.get("formats"):
                continue
            return _adopt(info, url, page_title, target_url=cand, alternatives=cands)
        raise first


def _adopt(info: "VideoInfo", page_url: str, page_title: str, target_url: str,
           alternatives: list | None = None, headers: dict | None = None, cookiefile: str | None = None,
           raw_stream: bool = False) -> "VideoInfo":
    """Present a video found inside a page as that page's video. raw_stream: target_url is the video
    stream itself (an .m3u8/.mpd/.mp4 the page played), not a player page."""
    raw = dict(info.raw)
    raw["slice"] = {"target_url": target_url, "page_url": page_url, "headers": headers or {},
                    "cookiefile": cookiefile or "", "alternatives": alternatives or [], "stream": raw_stream}
    if page_title and (not raw.get("title") or re.fullmatch(r"[\w\s.-]{0,40}", raw.get("title") or "")
                       and len(page_title) > 8):
        raw["title"] = page_title
    info.raw = raw
    info.title = raw.get("title") or info.title
    info.source_url = page_url
    with _probe_lock:
        _probe_cache[(page_url, "None", repr(None))] = (__import__("time").time(), info)
    return info


def probe_stream(stream_url: str, page_url: str, page_title: str, headers: dict,
                 cookiefile: str | None = None, alternatives: list | None = None) -> "VideoInfo":
    """Look up a raw stream caught by the page sniffer, sending the same headers/cookies the page used.

    Always read with yt-dlp's general-purpose handler: a stream file on a site's own address (Bloomberg's,
    say) would otherwise be claimed by that site's plugin, which only understands its article pages and
    fails ("Unable to extract id")."""
    extra = {"http_headers": headers, "force_generic_extractor": True}
    if cookiefile:
        extra["cookiefile"] = cookiefile

    def run(opts):
        with yt_dlp.YoutubeDL(opts) as ydl:
            # (the option above covers downloads; a lookup needs it said directly)
            return ydl.sanitize_info(ydl.extract_info(stream_url, download=False, force_generic_extractor=True))
    raw = _with_cookie_fallback(run, "None", None, extra=extra)
    if raw.get("_type") == "playlist":
        raw = next((e for e in raw.get("entries") or [] if e), raw)
    raw["webpage_url"] = page_url
    import hashlib
    raw["id"] = "web-" + hashlib.sha1(page_url.encode()).hexdigest()[:6]     # tidy file names
    raw["display_id"] = raw["id"]
    if page_title:
        raw["title"] = page_title
    info = _video_info_from_raw(raw, page_url)
    info.preview_headers = headers
    return _adopt(info, page_url, page_title, target_url=stream_url, alternatives=alternatives,
                  headers=headers, cookiefile=cookiefile, raw_stream=True)


def slice_extras(info_raw: dict | None) -> dict:
    """yt-dlp options needed to fetch a video that was found inside a page (headers, cookies)."""
    sl = (info_raw or {}).get("slice") or {}
    extra = {}
    if sl.get("headers"):
        extra["http_headers"] = dict(sl["headers"])
    if sl.get("cookiefile") and Path(sl["cookiefile"]).exists():
        extra["cookiefile"] = sl["cookiefile"]
    if sl.get("stream") or (info_raw or {}).get("_hunter_direct"):
        extra["force_generic_extractor"] = True       # a stream file: never a site plugin (see probe_stream)
    return extra
