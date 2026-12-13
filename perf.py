"""A small timing log, so speed changes can be measured instead of guessed.

Each step of a hunt, sniff, copy or paste writes one line: when it happened, what it was, and how long it
took since the start (and since the previous step). The log lives next to Hunter's settings as
hunter-timing.log, keeps itself under about half a megabyte (one older copy is kept), and holds no links
or file names, only step names and times.

    m = perf.start("sniff")
    m.step("page loaded")
    m.done("3 streams")
"""
from __future__ import annotations

import os
import sys
import threading
import time
from pathlib import Path

_MAX = 512 * 1024
_lock = threading.Lock()
_ids = iter(range(1, 10**9))


def log_file() -> Path:
    if sys.platform == "win32":
        base = Path(os.environ.get("APPDATA") or Path.home() / "AppData" / "Roaming")
    elif sys.platform == "darwin":
        base = Path.home() / "Library" / "Application Support"
    else:
        base = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config")
    return base / "Slice" / "hunter-timing.log"


def _write(line: str):
    try:
        f = log_file()
        with _lock:
            f.parent.mkdir(parents=True, exist_ok=True)
            if f.exists() and f.stat().st_size > _MAX:
                old = f.with_suffix(".old.log")
                old.unlink(missing_ok=True)
                f.rename(old)
            with open(f, "a", encoding="utf-8") as fh:
                fh.write(line + "\n")
    except OSError:
        pass                                     # timing is a nice-to-have: never let it break anything


class Mark:
    def __init__(self, what: str):
        self.what = what
        self.id = next(_ids)
        self.t0 = self.last = time.perf_counter()
        self.closed = False
        _write(f"{time.strftime('%Y-%m-%d %H:%M:%S')}  #{self.id:<5} {what:<24} start")

    def step(self, label: str):
        if self.closed:
            return
        now = time.perf_counter()
        _write(f"{time.strftime('%Y-%m-%d %H:%M:%S')}  #{self.id:<5} {self.what:<24} {label:<28} "
               f"+{now - self.last:7.3f}s  (total {now - self.t0:7.3f}s)")
        self.last = now

    def done(self, note: str = ""):
        if self.closed:
            return
        self.step("done" + (f" ({note})" if note else ""))
        self.closed = True


def note(what: str, text: str):
    """A single line, for one-off events (e.g. a site refusing a preview request)."""
    _write(f"{time.strftime('%Y-%m-%d %H:%M:%S')}  {'':6} {what:<24} {text}")


def start(what: str) -> Mark:
    return Mark(what)
