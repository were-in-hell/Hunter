"""Hunter <-> DaVinci Resolve.

* Finding where downloads should go. Resolve keeps projects inside its own database rather
  than as files in a folder, so each project gets a folder of its own named after it
  (see project_folder), which you can change.
    - Resolve Studio: asks Resolve directly (current project and its clips).
    - Free Resolve: reads Resolve's project database on disk (the newest-saved project is the
      one that's open).
* Pasting (Studio only): import into the current bin, or place at the playhead on free tracks.
  Everything goes through resolve_helper.py in a separate process.
"""
from __future__ import annotations

import json
import os
import re
import sqlite3
import subprocess
import sys
import time
import zlib
from collections import Counter
from pathlib import Path

IS_WINDOWS = sys.platform == "win32"
IS_MAC = sys.platform == "darwin"
HERE = Path(__file__).resolve().parent
HELPER = HERE / "resolve_helper.py"
NO_WINDOW = 0x08000000 if IS_WINDOWS else 0

MEDIA_EXT = ("mp4", "mov", "mxf", "m4v", "mkv", "avi", "webm", "mts", "m2ts", "braw", "r3d", "ari", "dng",
             "mpg", "mpeg", "wav", "mp3", "m4a", "aac", "aif", "aiff", "flac", "png", "jpg", "jpeg", "tif",
             "tiff", "exr", "psd", "gif", "webp", "heic")
_EXT = "|".join(MEDIA_EXT)
_WIN_PATH = re.compile(r"([A-Za-z]:[\\/][^\x00-\x1f<>\"|?*]{1,400}?\.(?:" + _EXT + r"))(?![A-Za-z0-9])", re.I)
_UNIX_PATH = re.compile(r"(/(?:Users|Volumes|home|mnt|media|Shared)/[^\x00-\x1f<>\"]{1,400}?\.(?:" + _EXT +
                        r"))(?![A-Za-z0-9])", re.I)
GENERIC_DIRS = {"footage", "media", "video", "videos", "clips", "raw", "assets", "audio", "music", "sfx", "b-roll",
                "broll", "b roll", "source", "sources", "src", "camera", "cam", "a-cam", "b-cam", "proxy", "proxies",
                "images", "stills", "graphics", "gfx", "downloads", "downloaded media", "imports", "import",
                "dcim", "private", "100media"}
_SKIP_PARTS = ("resolve disk database", "cacheclip", "proxymedia", ".gallery", "appdata", "library/caches",
               "optimizedmedia", "render cache", "/tmp/", "\\temp\\")


# ------------------------------------------------------------------ is it running?

def running() -> bool:
    try:
        if IS_WINDOWS:
            r = subprocess.run(["tasklist", "/FI", "IMAGENAME eq Resolve.exe", "/NH"], capture_output=True,
                               text=True, timeout=5, creationflags=NO_WINDOW)
            return "resolve.exe" in r.stdout.lower()
        r = subprocess.run(["pgrep", "-x", "Resolve" if IS_MAC else "resolve"], capture_output=True, timeout=5)
        return r.returncode == 0
    except Exception:  # noqa: BLE001
        return False


# ------------------------------------------------------------------ talking to Resolve (Studio)

def _python() -> str:
    exe = Path(sys.executable)
    if IS_WINDOWS and exe.name.lower() == "pythonw.exe":       # want a console-less run that still prints
        alt = exe.with_name("python.exe")
        if alt.exists():
            return str(alt)
    return str(exe)


def call(cmd: str, args: dict | None = None, timeout: float = 25.0) -> dict:
    try:
        r = subprocess.run([_python(), str(HELPER), cmd, json.dumps(args or {})], capture_output=True, text=True,
                           timeout=timeout, creationflags=NO_WINDOW, cwd=str(HERE))
    except subprocess.TimeoutExpired:
        return {"ok": False, "message": "Resolve didn't answer in time."}
    out = (r.stdout or "").strip().splitlines()
    try:
        return json.loads(out[-1]) if out else {"ok": False, "message": (r.stderr or "no answer").strip()[-300:]}
    except ValueError:
        return {"ok": False, "message": out[-1][-300:]}


def status() -> dict:
    return call("status", timeout=15)


def paste(action: str, files: list[dict]) -> dict:
    return call("paste", {"action": action, "files": files}, timeout=60)


# ------------------------------------------------------------------ the project database (any edition)

def db_roots() -> list[Path]:
    home = Path.home()
    if IS_WINDOWS:
        roots = [Path(os.environ.get("APPDATA", home / "AppData" / "Roaming")) / "Blackmagic Design" /
                 "DaVinci Resolve" / "Support" / "Resolve Disk Database",
                 Path(os.environ.get("PROGRAMDATA", r"C:\ProgramData")) / "Blackmagic Design" /
                 "DaVinci Resolve" / "Support" / "Resolve Disk Database"]
    elif IS_MAC:
        roots = [home / "Library" / "Application Support" / "Blackmagic Design" / "DaVinci Resolve" /
                 "Resolve Disk Database",
                 Path("/Library/Application Support/Blackmagic Design/DaVinci Resolve/Resolve Disk Database")]
    else:
        roots = [home / ".local" / "share" / "DaVinciResolve" / "Resolve Disk Database",
                 Path("/opt/resolve/Resolve Disk Database")]
    return [r for r in roots if r.is_dir()]


def find_projects(limit: int = 6) -> list[tuple[str, Path, float]]:
    """(project name, Project.db, last saved), newest first, across the local databases."""
    found: dict[str, tuple[str, Path, float]] = {}
    for root in db_roots():
        try:
            dbs = list(root.glob("Resolve Projects/Users/*/Projects/**/Project.db"))
        except OSError:
            continue
        for db in dbs:
            try:
                t = db.stat().st_mtime
            except OSError:
                continue
            name = db.parent.name
            key = str(db).lower()
            if key not in found:
                found[key] = (name, db, t)
    return sorted(found.values(), key=lambda x: x[2], reverse=True)[:limit]


def _paths_in_text(text: str, out: set):
    for rx in (_WIN_PATH, _UNIX_PATH):
        for m in rx.finditer(text):
            out.add(m.group(1))


def _scan_blob(b: bytes, out: set):
    if not b:
        return
    _paths_in_text(b.decode("utf-8", "ignore"), out)
    if b"\x00" in b[:2000]:
        _paths_in_text(b.decode("utf-16-le", "ignore"), out)
    # Resolve compresses some of what it stores; look inside anything that looks like zlib.
    for m in re.finditer(rb"\x78[\x01\x5e\x9c\xda]", b[:64]):
        try:
            inner = zlib.decompress(b[m.start():])
        except zlib.error:
            continue
        _paths_in_text(inner.decode("utf-8", "ignore"), out)
        if b"\x00" in inner[:2000]:
            _paths_in_text(inner.decode("utf-16-le", "ignore"), out)
        break


def media_in_db(db: Path, budget_s: float = 8.0) -> list[str]:
    """Media file paths referenced by a Resolve project database (best effort, read-only)."""
    out: set[str] = set()
    end = time.monotonic() + budget_s
    try:
        uri = "file:" + db.as_posix().replace("?", "%3f").replace("#", "%23") + "?mode=ro&immutable=1"
        con = sqlite3.connect(uri, uri=True, timeout=2)
        try:
            tables = [r[0] for r in con.execute("select name from sqlite_master where type='table'")]
            for t in tables:
                if time.monotonic() > end:
                    break
                try:
                    cur = con.execute(f'select * from "{t}"')
                except sqlite3.Error:
                    continue
                for row in cur:
                    for v in row:
                        if isinstance(v, str):
                            if "." in v and ("/" in v or "\\" in v):
                                _paths_in_text(v, out)
                        elif isinstance(v, (bytes, memoryview)):
                            _scan_blob(bytes(v), out)
                    if time.monotonic() > end:
                        break
        finally:
            con.close()
    except sqlite3.Error:
        pass
    if not out:                     # not SQLite (or unreadable): just look through the raw bytes
        try:
            if db.stat().st_size < 400_000_000:
                _scan_blob(db.read_bytes(), out)
        except OSError:
            pass
    return sorted(out)


# ------------------------------------------------------------------ where downloads should go

def _norm(p: str) -> str:
    return p.replace("\\", "/") if not re.match(r"^[A-Za-z]:", p) else p


def project_root(media: list[str]) -> Path | None:
    """The folder a project's media lives under: where 'Downloaded Media' should go."""
    paths = [Path(p) for p in media if p and not any(s in p.lower().replace("\\", "/") for s in
                                                     [x.replace("\\", "/") for x in _SKIP_PARTS])]
    if not paths:
        return None
    existing = [p for p in paths if p.parent.exists()]
    paths = existing or paths
    # Stick to the drive holding most of the media.
    drives = Counter(p.anchor.lower() for p in paths)
    drive = drives.most_common(1)[0][0]
    paths = [p for p in paths if p.anchor.lower() == drive]
    dirs = Counter(p.parent for p in paths)
    try:
        common = Path(os.path.commonpath([str(d) for d in dirs]))
    except ValueError:
        common = dirs.most_common(1)[0][0]
    home = Path.home()
    too_broad = {home, home / "Desktop", home / "Documents", home / "Movies", home / "Videos",
                 home / "Downloads", home / "Pictures", home / "Music", Path("/Volumes"), Path("/Users")}
    if len(common.parts) <= 1 or common in too_broad or common == Path(common.anchor):
        common = dirs.most_common(1)[0][0]       # media is all over the place: use where most of it is
    while common.name.lower() in GENERIC_DIRS and len(common.parts) > 2 and common.parent not in too_broad:
        common = common.parent                   # ".../Doc/Footage" -> ".../Doc"
    return common


def _clean_media(media: list[str]) -> list[Path]:
    skip = [x.replace("\\", "/") for x in _SKIP_PARTS]
    paths = [Path(p) for p in media if p and not any(k in p.lower().replace("\\", "/") for k in skip)]
    existing = [p for p in paths if p.parent.exists()]
    return existing or paths


def media_home(media: list[str]) -> Path | None:
    """The folder most of a project's footage sits in."""
    paths = _clean_media(media)
    if not paths:
        return None
    return Counter(p.parent for p in paths).most_common(1)[0][0]


def safe_name(name: str) -> str:
    return "".join(c for c in name if c not in '<>:"/\\|?*').strip(" .") or "Resolve Project"


def _same(a: str, b: str) -> bool:
    k = lambda x: re.sub(r"[^a-z0-9]", "", x.lower())
    return bool(k(a)) and k(a) == k(b)


def default_base() -> Path:
    home = Path.home()
    return (home / "Movies" if IS_MAC else home / "Videos") / "DaVinci Resolve Projects"


def project_folder(name: str, home: str | None, base: str | None) -> Path:
    """This Resolve project's own folder (downloads go in a subfolder of it).

    * base set by you  -> <base>/<project name>
    * otherwise, beside the footage: if the footage already sits in a folder named after the
      project (…/Wolf Doc/Footage), that folder; else <footage folder>/<project name>
      (so projects that share one media folder still each get their own)
    * no footage yet   -> Videos (Mac: Movies)/DaVinci Resolve Projects/<project name>
    """
    if base:
        return Path(base) / safe_name(name)
    if home:
        h = Path(home)
        for anc in [h, *list(h.parents)[:3]]:
            if _same(anc.name, name):
                return anc
        return h / safe_name(name)
    return default_base() / safe_name(name)


_describe_cache: dict = {}


def describe() -> dict:
    """For free Resolve (or when Studio isn't reachable): best guess at the open project and its folder.
    Re-reads the project database only when Resolve has saved it since last time."""
    projects = find_projects(limit=4)
    if not projects:
        return {}
    name, db, t = projects[0]
    hit = _describe_cache.get(str(db))
    if hit and hit[0] == t:
        return hit[1]
    res = {"project": name, "db": str(db), "time": t, "home": str(media_home(media_in_db(db)) or "")}
    _describe_cache[str(db)] = (t, res)
    return res


def recent(limit: int = 3) -> list[dict]:
    out = []
    for name, db, t in find_projects(limit=limit):
        out.append({"project": name, "time": t, "home": str(media_home(media_in_db(db, budget_s=4)) or "")})
    return out
