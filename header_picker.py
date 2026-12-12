"""Pick a header photo from Wikimedia Commons ("snow wolves"), inside Hunter's own window.

Everything on Commons is free to use, but most licences ask you to credit the photographer,
so each photo shows its author and licence, and the credit is saved with the header.
"""
from __future__ import annotations

import html
import json
import re
import tempfile
import urllib.parse
import urllib.request
from pathlib import Path

from PySide6.QtCore import QObject, QRunnable, QSize, Qt, QThreadPool, Signal
from PySide6.QtGui import QColor, QFont, QIcon, QImage, QPainter, QPixmap
from PySide6.QtWidgets import (QDialog, QHBoxLayout, QLabel, QListView, QListWidget, QListWidgetItem, QPushButton,
                               QVBoxLayout)

import theme

API = "https://commons.wikimedia.org/w/api.php"
UA = "Hunter/1.0 (personal video tool; header picker)"
QUERY = "snow wolves"
THUMB_W = 330                       # a standard Commons thumbnail size (they're cached, so quick)
CREDIT_FILE = "header_credit.json"


# ------------------------------------------------------------------ Commons

def _get(url: str, timeout: float = 25) -> bytes:
    """Fetch from Commons; if it says 'slow down' (429/503), wait as asked and try again."""
    import time
    import urllib.error
    for attempt in range(4):
        req = urllib.request.Request(url, headers={"User-Agent": UA})
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return r.read()
        except urllib.error.HTTPError as e:
            if e.code not in (429, 503) or attempt == 3:
                if e.code in (429, 503):
                    raise RuntimeError("Wikimedia Commons is busy right now — try again in a minute.") from None
                raise
            try:
                wait = float(e.headers.get("Retry-After") or 0)
            except ValueError:
                wait = 0
            time.sleep(min(20.0, wait or 2.0 * (attempt + 1)))
    raise RuntimeError("Wikimedia Commons didn't answer.")


def _strip(s: str) -> str:
    return html.unescape(re.sub(r"<[^>]+>", "", s or "")).strip()


def search(query: str = QUERY, offset: int = 0) -> tuple[list[dict], int | None]:
    """Landscape photos big enough for a header. Returns (photos, offset for the next page)."""
    params = {
        "action": "query", "format": "json", "generator": "search", "gsrsearch": query,
        "gsrnamespace": "6", "gsrlimit": "50", "gsroffset": str(offset), "prop": "imageinfo",
        "iiprop": "url|size|mime|extmetadata", "iiurlwidth": str(THUMB_W),
        "iiextmetadatafilter": "LicenseShortName|Artist|ObjectName",
    }
    data = json.loads(_get(API + "?" + urllib.parse.urlencode(params)))
    pages = sorted((data.get("query") or {}).get("pages", {}).values(), key=lambda p: p.get("index", 0))
    out = []
    for p in pages:
        ii = (p.get("imageinfo") or [{}])[0]
        if ii.get("mime") not in ("image/jpeg", "image/png"):
            continue
        w, h = ii.get("width") or 0, ii.get("height") or 0
        if w < 1200 or w < h * 1.15:               # too small, or not wide enough for a header
            continue
        if not re.search(r"wol(f|ves)|lupus", p["title"], re.I):     # keep it to actual wolf photos
            continue
        if re.search(r"flier|flyer|poster|\bmap\b|stamp|cover|\bpage\b|scan|diagram|logo|coat of arms", p["title"], re.I):
            continue
        meta = ii.get("extmetadata") or {}
        name = _strip((meta.get("ObjectName") or {}).get("value")) or p["title"].removeprefix("File:").rsplit(".", 1)[0]
        out.append({
            "title": p["title"], "name": name, "thumb": ii.get("thumburl"), "width": w, "height": h,
            "page": ii.get("descriptionurl") or f"https://commons.wikimedia.org/wiki/{urllib.parse.quote(p['title'])}",
            "license": _strip((meta.get("LicenseShortName") or {}).get("value")) or "see page",
            "author": _strip((meta.get("Artist") or {}).get("value")) or "unknown",
        })
    nxt = (data.get("continue") or {}).get("gsroffset")
    return out, (int(nxt) if nxt is not None else None)


def full_image(photo: dict) -> bytes:
    """A big version for the header (a standard size, so Commons serves it from cache)."""
    w = photo["width"]
    target = 3840 if w >= 3840 else 1920 if w >= 1920 else None
    url = None
    if target:
        params = {"action": "query", "format": "json", "titles": photo["title"], "prop": "imageinfo",
                  "iiprop": "url", "iiurlwidth": str(target)}
        data = json.loads(_get(API + "?" + urllib.parse.urlencode(params)))
        for p in (data.get("query") or {}).get("pages", {}).values():
            url = (p.get("imageinfo") or [{}])[0].get("thumburl")
    if not url:
        params = {"action": "query", "format": "json", "titles": photo["title"], "prop": "imageinfo", "iiprop": "url"}
        data = json.loads(_get(API + "?" + urllib.parse.urlencode(params)))
        for p in (data.get("query") or {}).get("pages", {}).values():
            url = (p.get("imageinfo") or [{}])[0].get("url")
    if not url:
        raise RuntimeError("Commons didn't give a download link for that photo.")
    return _get(url, timeout=90)


# ------------------------------------------------------------------ credit for the current header

def credit_path() -> Path:
    return theme._custom_header_dir() / CREDIT_FILE


def current_credit() -> dict | None:
    try:
        return json.loads(credit_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def clear_credit():
    credit_path().unlink(missing_ok=True)


# ------------------------------------------------------------------ background work

class _Sig(QObject):
    done = Signal(object)
    failed = Signal(str)


class _Job(QRunnable):
    def __init__(self, fn, *args):
        super().__init__()
        self.fn, self.args, self.sig = fn, args, _Sig()

    def run(self):
        try:
            res = self.fn(*self.args)
        except Exception as e:  # noqa: BLE001
            self.sig.failed.emit(str(e) or type(e).__name__)
        else:
            self.sig.done.emit(res)


# ------------------------------------------------------------------ the window

PHOTO = Qt.UserRole + 7


class HeaderPicker(QDialog):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("HUNTER :: PICK A HEADER")
        self.pool = QThreadPool(self)
        self.pool.setMaxThreadCount(4)             # gentle on Commons
        self._jobs: set = set()
        self.next_offset: int | None = 0
        self.chosen: dict | None = None

        lay = QVBoxLayout(self)

        self.grid = QListWidget()
        self.grid.setViewMode(QListView.IconMode)
        self.grid.setResizeMode(QListView.Adjust)
        self.grid.setMovement(QListView.Static)
        self.grid.setWrapping(True)
        self.grid.setUniformItemSizes(True)
        self.grid.setWordWrap(True)
        self.grid.setSpacing(8)
        s = theme.FONT_SCALE
        self.grid.setIconSize(QSize(260, 150))
        self.grid.setGridSize(QSize(280, round(150 + 64 * s)))
        self.grid.setStyleSheet(f"QListWidget {{ font-family: '{theme.BODY_FONT}'; font-size: {max(8, round(10 * s))}px; "
                                f"color: {theme.FG}; }}")
        self.grid.itemDoubleClicked.connect(lambda it: self._use(it))
        self.grid.currentItemChanged.connect(lambda *_: self._sync_buttons())
        lay.addWidget(self.grid, 1)

        self.status = QLabel("")
        self.status.setObjectName("dim")
        self.status.setWordWrap(True)
        lay.addWidget(self.status)

        row = QHBoxLayout()
        self.more_btn = QPushButton("MORE")
        self.more_btn.clicked.connect(self._load_more)
        cancel = QPushButton("CANCEL")
        cancel.clicked.connect(self.reject)
        self.use_btn = QPushButton("USE AS HEADER")
        self.use_btn.setObjectName("primary")
        self.use_btn.clicked.connect(lambda: self._use(self.grid.currentItem()))
        row.addWidget(self.more_btn)
        row.addStretch(1)
        row.addWidget(cancel)
        row.addWidget(self.use_btn)
        lay.addLayout(row)

        self.resize(940, 680)
        self._placeholder = self._make_placeholder()
        self._sync_buttons()
        self._load_more()

    # ------------------------------------------------------------------
    def _run(self, fn, *args, done=None, failed=None):
        job = _Job(fn, *args)
        self._jobs.add(job)

        def finish(*_):
            self._jobs.discard(job)
        job.sig.done.connect(finish)
        job.sig.failed.connect(finish)
        if done:
            job.sig.done.connect(done)
        if failed:
            job.sig.failed.connect(failed)
        self.pool.start(job)

    def _make_placeholder(self) -> QIcon:
        pm = QPixmap(260, 150)
        pm.fill(QColor(theme.LCD_BG))
        p = QPainter(pm)
        p.setPen(QColor(theme.FG_DIM))
        f = QFont(theme.LCD_FONT)
        f.setPixelSize(9)
        p.setFont(f)
        p.drawText(pm.rect(), Qt.AlignCenter, "LOADING…")
        p.end()
        return QIcon(pm)

    def _sync_buttons(self):
        busy = self.chosen is not None
        self.use_btn.setEnabled(self.grid.currentItem() is not None and not busy)
        self.more_btn.setEnabled(self.next_offset is not None and not busy)

    def _load_more(self):
        if self.next_offset is None:
            return
        self.more_btn.setEnabled(False)
        self.status.setText("searching wikimedia commons…")
        self._run(search, QUERY, self.next_offset, done=self._got_page, failed=self._search_failed)

    def _search_failed(self, msg):
        self.status.setText(f"couldn't reach wikimedia commons: {msg}")
        self._sync_buttons()

    def _got_page(self, res):
        photos, self.next_offset = res
        for ph in photos:
            it = QListWidgetItem(self._placeholder, f"{ph['name']}\n{ph['author']} · {ph['license']}")
            it.setData(PHOTO, ph)
            it.setToolTip(f"{ph['name']}\nby {ph['author']}\nlicence: {ph['license']}\n"
                          f"{ph['width']}×{ph['height']}\n{ph['page']}")
            it.setTextAlignment(Qt.AlignHCenter | Qt.AlignTop)
            self.grid.addItem(it)
            if ph.get("thumb"):
                self._run(_get, ph["thumb"], done=lambda data, it=it: self._got_thumb(it, data))
        n = self.grid.count()
        self.status.setText(f"{n} photo{'s' if n != 1 else ''}" +
                            ("" if self.next_offset is not None else " — that's all of them") +
                            ("" if photos else " (nothing usable on that page)"))
        self._sync_buttons()

    def _got_thumb(self, item, data):
        img = QImage.fromData(data)
        if img.isNull():
            return
        # Centre-crop to the tile so every photo fills it.
        tw, th = 260, 150
        sc = img.scaled(tw, th, Qt.KeepAspectRatioByExpanding, Qt.SmoothTransformation)
        x, y = (sc.width() - tw) // 2, (sc.height() - th) // 2
        item.setIcon(QIcon(QPixmap.fromImage(sc.copy(x, y, tw, th))))

    def _use(self, item):
        if item is None or self.chosen is not None:
            return
        ph = item.data(PHOTO)
        self.chosen = ph
        self._sync_buttons()
        self.status.setText(f"downloading \"{ph['name']}\"…")
        self._run(full_image, ph, done=lambda data: self._apply(ph, data), failed=self._download_failed)

    def _download_failed(self, msg):
        self.chosen = None
        self.status.setText(f"couldn't download that photo: {msg}")
        self._sync_buttons()

    def _apply(self, ph, data: bytes):
        if QImage.fromData(data).isNull():
            self._download_failed("that wasn't an image")
            return
        ext = ".png" if data[:4] == b"\x89PNG" else ".jpg"
        tmp = Path(tempfile.gettempdir()) / f"hunter_header{ext}"
        tmp.write_bytes(data)
        theme.set_header_image(str(tmp))
        tmp.unlink(missing_ok=True)
        credit_path().write_text(json.dumps({k: ph[k] for k in ("name", "author", "license", "page", "title")}),
                                 encoding="utf-8")
        self.accept()
