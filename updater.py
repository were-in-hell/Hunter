"""Hunter updates from GitHub Releases.

The person publishing Hunter puts their repository in update_source.json ("owner/name") and publishes a
release whose tag is the version (v1.2.0) with Hunter-Windows.zip and Hunter-Mac.zip attached (the GitHub
Action in .github/workflows does that). Everyone else's Hunter then:

  1. checks the latest release (at most once a day, or when you press UPDATES),
  2. downloads the zip for its system and checks it (GitHub's checksum, the version inside, safe paths),
  3. closes, and a small helper (update_apply.py) copies the new files over the old ones, keeping a backup
     and putting everything back if anything fails, then reopens Hunter.

Only Hunter's own files change: your settings, downloads, logins and its Python setup (.venv) are kept.
"""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path
from typing import Callable

APP_DIR = Path(__file__).resolve().parent
ASSET = "Hunter-Mac.zip" if sys.platform == "darwin" else "Hunter-Windows.zip"
API = "https://api.github.com/repos/{repo}/releases/latest"


class UpdateError(Exception):
    pass


def current_version() -> str:
    try:
        return (APP_DIR / "VERSION").read_text(encoding="utf-8").strip() or "0"
    except OSError:
        return "0"


def source() -> str:
    """The GitHub repository updates come from ("owner/name"), or "" if not set up."""
    try:
        repo = json.loads((APP_DIR / "update_source.json").read_text(encoding="utf-8")).get("repo", "")
    except (OSError, ValueError):
        return ""
    repo = repo.strip().strip("/")
    if repo.startswith("https://github.com/"):
        repo = repo[len("https://github.com/"):]
    return repo if repo.count("/") == 1 and " " not in repo else ""


def vtuple(v: str) -> tuple:
    parts = []
    for p in v.strip().lstrip("vV").split("."):
        num = "".join(ch for ch in p if ch.isdigit())
        parts.append(int(num) if num else 0)
    while len(parts) < 3:
        parts.append(0)
    return tuple(parts)


def is_newer(remote: str, local: str) -> bool:
    return vtuple(remote) > vtuple(local)


def _get(url: str, stream=False, timeout=15):
    import requests
    r = requests.get(url, stream=stream, timeout=timeout,
                     headers={"Accept": "application/vnd.github+json", "User-Agent": "Hunter-updater"})
    return r


def check(repo: str | None = None) -> dict | None:
    """The latest release if it's newer than this copy, else None. Raises UpdateError with a plain reason."""
    repo = repo or source()
    if not repo:
        raise UpdateError("updates aren't set up in this copy (no GitHub repository in update_source.json)")
    try:
        r = _get(API.format(repo=repo))
    except Exception as e:  # noqa: BLE001
        raise UpdateError(f"couldn't reach GitHub ({e.__class__.__name__})") from e
    if r.status_code == 404:
        raise UpdateError("no published release found (or the repository is private, which GitHub "
                          "hides from anyone not signed in)")
    if r.status_code == 403:
        raise UpdateError("GitHub is rate-limiting update checks right now; try again in an hour")
    if r.status_code != 200:
        raise UpdateError(f"GitHub answered {r.status_code}")
    rel = r.json()
    version = (rel.get("tag_name") or "").lstrip("vV")
    asset = next((a for a in rel.get("assets") or [] if a.get("name") == ASSET), None)
    if not version:
        raise UpdateError("the latest release has no version tag")
    if not asset:
        raise UpdateError("the newest release is still being prepared (its download isn't attached yet); "
                          "try again in a few minutes")
    if not is_newer(version, current_version()):
        return None
    digest = asset.get("digest") or ""
    return {"version": version, "notes": (rel.get("body") or "").strip(), "page": rel.get("html_url", ""),
            "url": asset["browser_download_url"], "size": asset.get("size") or 0,
            "sha256": digest.split(":", 1)[1] if digest.startswith("sha256:") else ""}


def download(info: dict, on_progress: Callable[[float], None] | None = None,
             is_cancelled: Callable[[], bool] | None = None) -> Path:
    """Download and check the release zip. Returns the folder holding the new Hunter files."""
    work = Path(tempfile.mkdtemp(prefix="hunter-update-"))
    zpath = work / ASSET
    h = hashlib.sha256()
    try:
        r = _get(info["url"], stream=True, timeout=30)
        if r.status_code != 200:
            raise UpdateError(f"download failed (GitHub answered {r.status_code})")
        total = int(r.headers.get("Content-Length") or info.get("size") or 0)
        got = 0
        with open(zpath, "wb") as f:
            for chunk in r.iter_content(256 * 1024):
                if is_cancelled and is_cancelled():
                    raise UpdateError("cancelled")
                f.write(chunk)
                h.update(chunk)
                got += len(chunk)
                if on_progress and total:
                    on_progress(min(1.0, got / total))
        if info.get("sha256") and h.hexdigest() != info["sha256"].lower():
            raise UpdateError("the download doesn't match GitHub's checksum (damaged or tampered); nothing changed")
        return _unpack(zpath, info["version"], work)
    except BaseException:
        shutil.rmtree(work, ignore_errors=True)
        raise


def _unpack(zpath: Path, version: str, work: Path) -> Path:
    try:
        z = zipfile.ZipFile(zpath)
    except zipfile.BadZipFile as e:
        raise UpdateError("the download isn't a valid zip") from e
    with z:
        names = z.namelist()
        for n in names:                              # every file must sit inside Hunter/, no tricks
            parts = Path(n).parts
            if not n.startswith("Hunter/") or ".." in parts or n.startswith("/") or ":" in n:
                raise UpdateError(f"the zip has an unexpected file ({n}); nothing changed")
        if "Hunter/slice_app.py" not in names or "Hunter/VERSION" not in names:
            raise UpdateError("the zip isn't a Hunter release")
        inside = z.read("Hunter/VERSION").decode("utf-8", "replace").strip()
        if vtuple(inside) != vtuple(version):
            raise UpdateError(f"the zip says it's version {inside}, not {version}; nothing changed")
        out = work / "unpacked"
        z.extractall(out)
    for f in (out / "Hunter").glob("*.command"):     # zip tools sometimes drop the "can run" flag
        f.chmod(0o755)
    return out / "Hunter"


def apply_and_restart(new_dir: Path, lock_file: Path, log_file: Path, bridge_dest: Path | None) -> None:
    """Start the helper that swaps the files in once Hunter has closed. The caller then closes Hunter."""
    helper = Path(tempfile.mkdtemp(prefix="hunter-apply-")) / "update_apply.py"
    shutil.copy2(new_dir / "update_apply.py" if (new_dir / "update_apply.py").exists()
                 else APP_DIR / "update_apply.py", helper)          # run a copy: the original gets replaced
    if sys.platform == "win32":
        py = APP_DIR / ".venv" / "Scripts" / "python.exe"
        relaunch = [str(APP_DIR / ".venv" / "Scripts" / "pythonw.exe"), str(APP_DIR / "slice_app.py")]
    else:
        py = APP_DIR / ".venv" / "bin" / "python3"
        relaunch = [str(py), str(APP_DIR / "slice_app.py")]
    if not py.exists():
        py = Path(sys.executable)
    cmd = [str(py), str(helper), "--src", str(new_dir), "--dst", str(APP_DIR), "--pid", str(os.getpid()),
           "--lock", str(lock_file), "--log", str(log_file), "--relaunch", json.dumps(relaunch)]
    if bridge_dest:
        cmd += ["--bridge", str(bridge_dest)]
    if sys.platform == "win32":
        subprocess.Popen(cmd, creationflags=0x08000000 | 0x00000200, stdin=subprocess.DEVNULL,
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, close_fds=True)
    else:
        subprocess.Popen(cmd, start_new_session=True, stdin=subprocess.DEVNULL,
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
