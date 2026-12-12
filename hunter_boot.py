"""Startup safety net.

Hunter is started without a console, so if something breaks while it starts it would just quietly
not open. This catches that: it writes what happened to hunter-error.log and shows a message, and if
the download engine (yt-dlp and friends) is damaged, usually by an update that got cut off, it offers
to repair it and start Hunter again.

It also stops Hunter starting in the middle of a site-support update (see slice_app._update_on_exit),
which would load a half-installed engine.

Kept deliberately small, using only Python's own modules, so it works when the rest of Hunter can't load.
"""
from __future__ import annotations

import os
import subprocess
import sys
import time
import traceback
from pathlib import Path

HERE = Path(__file__).resolve().parent
NO_WINDOW = 0x08000000 if sys.platform == "win32" else 0
ENGINE = ("yt_dlp", "yt_dlp_ejs", "urllib3", "requests", "certifi", "websockets", "brotli", "mutagen",
          "Cryptodome", "curl_cffi", "charset_normalizer", "idna", "pylnk3")


def data_dir() -> Path:
    if sys.platform == "darwin":
        d = Path.home() / "Library" / "Application Support" / "Slice"
    else:
        d = Path(os.environ.get("APPDATA") or (Path.home() / ".config")) / "Slice"
    d.mkdir(parents=True, exist_ok=True)
    return d


def lock_file() -> Path:
    return data_dir() / "updating.lock"


def console_python() -> str:
    exe = Path(sys.executable)
    if sys.platform == "win32" and exe.name.lower() != "python.exe" and exe.with_name("python.exe").exists():
        return str(exe.with_name("python.exe"))
    return str(exe)


# ------------------------------------------------------------------ updates in progress

def update_running() -> bool:
    f = lock_file()
    try:
        return f.exists() and time.time() - f.stat().st_mtime < 10 * 60     # stale after 10 min
    except OSError:
        return False


def wait_for_update(limit: float = 180.0):
    """If a site-support update (started when Hunter last closed) is still installing, wait for it
    before loading anything from it. Shows a small window meanwhile when it can."""
    if not update_running():
        return
    win = app = None
    try:
        from PySide6.QtCore import Qt
        from PySide6.QtWidgets import QApplication, QLabel
        if QApplication.instance() is None:
            if sys.platform == "darwin":
                os.environ.setdefault("QT_MAC_SET_RAISE_PROCESS", "0")
            QApplication.setAttribute(Qt.AA_ShareOpenGLContexts)    # as Hunter's own startup would
        app = QApplication.instance() or QApplication(sys.argv)
        win = QLabel("  HUNTER — finishing a site-support update…  ")
        win.setWindowTitle("HUNTER")
        win.setAlignment(Qt.AlignCenter)
        win.setStyleSheet("QLabel { background: #000; color: #3cff3c; font: bold 14px; padding: 24px; }")
        win.show()
    except Exception:  # noqa: BLE001
        pass
    end = time.time() + limit
    while update_running() and time.time() < end:
        if app is not None:
            app.processEvents()
        time.sleep(0.1)
    if win is not None:
        win.close()


# ------------------------------------------------------------------ startup failures

def _log(text: str) -> Path | None:
    try:
        f = data_dir() / "hunter-error.log"
        with open(f, "a", encoding="utf-8") as fh:
            fh.write(f"\n===== {time.strftime('%Y-%m-%d %H:%M:%S')} =====\n{text}\n")
        return f
    except OSError:
        return None


def _engine_broken(exc: BaseException, tb: str) -> bool:
    name = getattr(exc, "name", "") or ""
    if any(name == m or name.startswith(m + ".") for m in ENGINE):
        return True
    low = tb.lower()
    return any(f"{os.sep}{m.lower()}{os.sep}" in low or f"/{m.lower()}/" in low for m in ENGINE)


def _message(title: str, text: str, ask: bool = False) -> bool:
    """Show a message (Yes/No when ask). Uses Qt if it works, else the system's own dialog."""
    try:
        from PySide6.QtWidgets import QApplication, QMessageBox
        app = QApplication.instance() or QApplication(sys.argv)  # noqa: F841
        if ask:
            return QMessageBox.question(None, title, text) == QMessageBox.Yes
        QMessageBox.warning(None, title, text)
        return False
    except Exception:  # noqa: BLE001
        pass
    if sys.platform == "win32":
        import ctypes
        flags = (0x04 | 0x30) if ask else 0x30            # MB_YESNO | MB_ICONWARNING
        return ctypes.windll.user32.MessageBoxW(None, text, title, flags) == 6        # IDYES
    if sys.platform == "darwin":
        btn = 'buttons {"Not now", "Repair"} default button "Repair"' if ask else 'buttons {"OK"}'
        safe = text.replace("\\", "\\\\").replace('"', '\\"')
        r = subprocess.run(["osascript", "-e", f'display dialog "{safe}" with title "{title}" {btn}'],
                           capture_output=True, text=True)
        return ask and "Repair" in r.stdout
    print(f"{title}\n{text}", file=sys.stderr)
    return False


def _repair() -> bool:
    """Reinstall the download engine from scratch (hidden console, so no window pops up)."""
    cmd = [console_python(), "-m", "pip", "install", "--force-reinstall", "--quiet", "yt-dlp[default,curl-cffi]"]
    if sys.platform == "win32":
        cmd.append("pylnk3")
    try:
        from PySide6.QtCore import Qt, QThread
        from PySide6.QtWidgets import QApplication, QLabel
        app = QApplication.instance() or QApplication(sys.argv)
        win = QLabel("  HUNTER — repairing the download engine…\n  (this takes a minute)  ")
        win.setWindowTitle("HUNTER")
        win.setAlignment(Qt.AlignCenter)
        win.setStyleSheet("QLabel { background: #000; color: #3cff3c; font: bold 14px; padding: 24px; }")
        win.show()
        result = {}

        class Worker(QThread):
            def run(self):
                result["r"] = subprocess.run(cmd, capture_output=True, text=True, creationflags=NO_WINDOW)
        w = Worker()
        w.start()
        while w.isRunning():
            app.processEvents()
            time.sleep(0.05)
        win.close()
        r = result.get("r")
    except Exception:  # noqa: BLE001
        r = subprocess.run(cmd, capture_output=True, text=True, creationflags=NO_WINDOW)
    if r is None or r.returncode != 0:
        _log("repair failed:\n" + ((r.stderr or "") if r else "no result"))
        return False
    return True


def startup_failed(exc: BaseException):
    """Hunter couldn't start: say why, and fix it if it's the download engine."""
    tb = "".join(traceback.format_exception(type(exc), exc, exc.__traceback__))
    log = _log(tb)
    where = f"\n\nDetails were saved to:\n{log}" if log else ""
    if _engine_broken(exc, tb):
        ok = _message("HUNTER :: REPAIR NEEDED",
                      "Hunter's download engine is damaged, probably because a site-support update got cut "
                      "off partway.\n\nRepair it now? It reinstalls the engine (takes about a minute), then "
                      "opens Hunter." + where, ask=True)
        if ok and _repair():
            flags = NO_WINDOW if sys.platform == "win32" else 0
            subprocess.Popen([sys.executable, str(HERE / "slice_app.py")], cwd=str(HERE), creationflags=flags)
        return
    _message("HUNTER :: COULDN'T START",
             f"Hunter hit a problem while starting:\n\n{type(exc).__name__}: {exc}\n\n"
             "Running setup again usually fixes it (setup.bat on Windows, setup.command on a Mac)." + where)
