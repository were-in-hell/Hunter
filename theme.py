"""Look and feel for Hunter: a 2003 media-player skin — brushed metal, chrome, green LCDs."""
from __future__ import annotations


def core_app_data_root():
    from pathlib import Path as _P
    import os as _os, sys as _sys
    if _sys.platform == "darwin":
        return _P.home() / "Library" / "Application Support"
    return _P(_os.environ.get("APPDATA") or (_P.home() / ".config"))

import collections
import os
import random
from pathlib import Path

from PySide6.QtCore import QPointF, QRectF, QSize, Qt
from PySide6.QtGui import (QBrush, QColor, QFont, QFontDatabase, QFontMetricsF, QImage, QLinearGradient, QPainter,
                           QPainterPath, QPen)
from PySide6.QtWidgets import QSizePolicy, QWidget

ASSETS = Path(__file__).resolve().parent / "assets"
APP_NAME = "HUNTER"

# Palette (names kept so the rest of the app can stay as it is)
BG = "#3a3b3e"
PANEL = "#2a2b2e"
LINE = "#2a2a2a"
FG = "#3cff3c"          # LCD green
FG_DIM = "#1d9e1d"
FG_FAINT = "#0d3d0d"
LCD_BG = "#061006"
WARN = "#ffd23c"
BAD = "#ff4040"
TEXT = "#f0f0f0"

DEFAULT_TEXT = TEXT
DEFAULT_FG = FG
FONT_SCALE = 1.0
HEADER_OFFSET = 0.0     # 0 = show the top of the header photo, 1 = the bottom

HEAD_FONT = "Audiowide"
BODY_FONT = "Silkscreen"
LCD_FONT = "Press Start 2P"

# Fonts and sizes you can change in APPEARANCE. Four kinds of text:
#   head = headings and buttons, body = labels and plain text, lcd = the green "display" screens,
#   tx = the TRANSCRIPT window (long reading, so it gets a plain readable font by default).
ROLES = ("head", "body", "lcd", "tx")
DEFAULT_FONTS = {"head": "Audiowide", "body": "Silkscreen", "lcd": "Press Start 2P", "tx": ""}
USER_FONTS = {r: "" for r in ROLES}          # "" = the default for that kind
ROLE_SCALE = {"head": 1.0, "body": 1.0, "lcd": 1.0}
TX_FONT = ""
TX_PX = 15                                   # transcript text size in pixels
TX_LINE = 1.35                               # transcript line spacing (1.0 = tight)
_fonts_loaded = False


def _custom_header_dir() -> Path:
    d = core_app_data_root() / "Slice"
    d.mkdir(parents=True, exist_ok=True)
    return d


def header_image_path() -> Path:
    """The user's own header image if they picked one, otherwise the bundled default."""
    for ext in (".jpg", ".jpeg", ".png", ".webp"):
        p = _custom_header_dir() / f"header{ext}"
        if p.exists():
            return p
    for name in ("header.jpg", "header.png"):
        if (ASSETS / name).exists():
            return ASSETS / name
    return ASSETS / "header_default.jpg"


def set_header_image(src: str) -> Path:
    import shutil
    d = _custom_header_dir()
    for old in d.glob("header.*"):
        old.unlink(missing_ok=True)
    dest = d / ("header" + Path(src).suffix.lower())
    shutil.copy2(src, dest)
    return dest


def reset_header_image():
    for old in _custom_header_dir().glob("header.*"):
        old.unlink(missing_ok=True)


def user_font_dir() -> Path:
    """Font files you've added with ADD A FONT FILE… (kept with Hunter's settings)."""
    d = _custom_header_dir() / "fonts"
    d.mkdir(parents=True, exist_ok=True)
    return d


def load_fonts():
    """Register the bundled fonts and any you've added (once), then apply your choices."""
    global _fonts_loaded
    if not _fonts_loaded:
        for f in ASSETS.glob("*.ttf"):
            fid = QFontDatabase.addApplicationFont(str(f))
            fams = QFontDatabase.applicationFontFamilies(fid) if fid >= 0 else []
            if not fams:
                continue
            if "Audiowide" in fams[0]:
                DEFAULT_FONTS["head"] = fams[0]
            elif "Silkscreen" in fams[0]:
                DEFAULT_FONTS["body"] = fams[0]
            elif "Press Start" in fams[0]:
                DEFAULT_FONTS["lcd"] = fams[0]
        for f in list(user_font_dir().glob("*.ttf")) + list(user_font_dir().glob("*.otf")):
            QFontDatabase.addApplicationFont(str(f))
        _fonts_loaded = True
    _resolve_fonts()


def add_font_file(src: str) -> list[str]:
    """Copy a .ttf/.otf into Hunter's fonts folder and make it available. Returns its family names."""
    import shutil
    dest = user_font_dir() / Path(src).name
    if Path(src).resolve() != dest.resolve():
        shutil.copy2(src, dest)
    fid = QFontDatabase.addApplicationFont(str(dest))
    fams = QFontDatabase.applicationFontFamilies(fid) if fid >= 0 else []
    if not fams:
        dest.unlink(missing_ok=True)
    return list(fams)


def readable_default() -> str:
    """A plain font for long text: the system's own UI font."""
    fam = QFontDatabase.systemFont(QFontDatabase.GeneralFont).family()
    return fam or "Arial"


def _resolve_fonts():
    global HEAD_FONT, BODY_FONT, LCD_FONT, TX_FONT
    have = set(QFontDatabase.families())
    def pick(role):
        want = USER_FONTS.get(role) or ""
        if want and want in have:
            return want
        return DEFAULT_FONTS[role] or readable_default()
    HEAD_FONT, BODY_FONT, LCD_FONT, TX_FONT = pick("head"), pick("body"), pick("lcd"), pick("tx")


def configure_fonts(fonts: dict, role_scale: dict, tx_px=None, tx_line=None):
    """Your font choices and per-kind sizes (from APPEARANCE)."""
    global TX_PX, TX_LINE
    for r in ROLES:
        USER_FONTS[r] = (fonts.get(r) or "").strip()
    for r in ROLE_SCALE:
        try:
            ROLE_SCALE[r] = max(0.5, min(3.0, float(role_scale.get(r) or 1.0)))
        except (TypeError, ValueError):
            ROLE_SCALE[r] = 1.0
    try:
        TX_PX = max(8, min(60, int(tx_px or 15)))
    except (TypeError, ValueError):
        TX_PX = 15
    try:
        TX_LINE = max(1.0, min(2.5, float(tx_line or 1.35)))
    except (TypeError, ValueError):
        TX_LINE = 1.35
    if _fonts_loaded:
        _resolve_fonts()


def fpx(role: str, base: float) -> int:
    """A font size in pixels for this kind of text, after the overall and per-kind size settings."""
    return max(6, round(base * FONT_SCALE * ROLE_SCALE.get(role, 1.0)))


def head_font(px: int) -> QFont:
    f = QFont(HEAD_FONT)
    f.setPixelSize(max(6, round(px * ROLE_SCALE["head"])))
    return f


def lcd_font(px: int) -> QFont:
    f = QFont(LCD_FONT)
    f.setPixelSize(max(6, round(px * ROLE_SCALE["lcd"])))
    f.setStyleStrategy(QFont.NoAntialias)
    return f


def _mix(c: str, k: float) -> str:
    q = QColor(c)
    return QColor(int(q.red() * k), int(q.green() * k), int(q.blue() * k)).name()


def configure(text: str | None = None, display: str | None = None, scale: float | None = None):
    """Apply the user's look settings: body text colour, display (LCD) colour, font size."""
    global TEXT, FG, FG_DIM, FG_FAINT, FONT_SCALE
    if text and QColor(text).isValid():
        TEXT = QColor(text).name()
    if display and QColor(display).isValid():
        FG = QColor(display).name()
        FG_DIM = _mix(FG, 0.6)
        FG_FAINT = _mix(FG, 0.25)
    if scale:
        FONT_SCALE = max(0.5, min(2.5, float(scale)))


def _arrow_svg() -> str:
    if FG == DEFAULT_FG:
        return (ASSETS / "arrow.svg").as_posix()
    d = _custom_header_dir()
    f = d / f"arrow_{FG.lstrip('#')}.svg"
    if not f.exists():
        f.write_text('<svg xmlns="http://www.w3.org/2000/svg" width="10" height="8" viewBox="0 0 10 8" '
                     f'shape-rendering="crispEdges"><path d="M0 0h10v2H8v2H6v2H4V4H2V2H0z" fill="{FG}"/></svg>')
    return f.as_posix()


def stylesheet() -> str:
    """The app's style, with each rule's text sized for its kind (head/body/lcd) and your fonts filled in."""
    import re
    global HEAD_FONT, BODY_FONT, LCD_FONT
    real = (HEAD_FONT, BODY_FONT, LCD_FONT)
    HEAD_FONT, BODY_FONT, LCD_FONT = "@@head@@", "@@body@@", "@@lcd@@"     # mark which rule uses which
    try:
        css = _stylesheet()
    finally:
        HEAD_FONT, BODY_FONT, LCD_FONT = real
    out = []
    for block in css.split("}"):
        m = re.search(r"@@(head|body|lcd)@@", block)
        role = m.group(1) if m else "body"           # no font named: inherits the labels' font
        k = FONT_SCALE * ROLE_SCALE[role]
        if abs(k - 1.0) > 0.005:
            block = re.sub(r"font-size: (\d+)px", lambda mm: f"font-size: {max(6, round(int(mm.group(1)) * k))}px", block)
        out.append(block)
    css = "}".join(out)
    q = lambda f: f.replace('"', "")
    return (css.replace("@@head@@", q(real[0])).replace("@@body@@", q(real[1])).replace("@@lcd@@", q(real[2])))


def transcript_css() -> str:
    """The TRANSCRIPT window's reading text (its own font, size and colours)."""
    fam = TX_FONT.replace('"', "")
    return (f'font-family: "{fam}"; font-size: {TX_PX}px; color: {TEXT}; background: {LCD_BG}; '
            f"selection-background-color: {FG}; selection-color: #000;")


def _stylesheet() -> str:
    return f"""
* {{ font-family: "{BODY_FONT}", Tahoma; font-size: 10px; color: {TEXT}; }}
#root {{ background: transparent; }}
QScrollArea, #scrollbody {{ background: transparent; border: none; }}
QScrollArea > QWidget > QWidget {{ background: transparent; }}
QGroupBox {{ border: 2px solid; border-color: #d4d4d4 #2e2e2e #2e2e2e #d4d4d4; border-radius: 6px; margin-top: 18px;
   padding: 12px 8px 8px 8px; background: rgba(52,54,58,208); }}
QGroupBox::title {{ subcontrol-origin: margin; left: 12px; padding: 1px 10px; color: #111; font-family: "{HEAD_FONT}";
   font-size: 13px; border-radius: 4px;
   background: qlineargradient(x1:0,y1:0,x2:0,y2:1, stop:0 #ffffff, stop:0.5 #b8b8b8, stop:0.51 #8c8c8c, stop:1 #d8d8d8); }}
QLabel {{ background: transparent; color: {TEXT}; }}
QLabel#dim {{ color: {_mix(TEXT, 0.85)}; }}
QLabel#warn {{ color: {WARN}; }}
QLabel#freshmeat {{ color: #ff0000; font-family: Arial, Helvetica, "Liberation Sans", "DejaVu Sans", sans-serif; font-size: 16px; }}
QLabel#title {{ font-family: "{LCD_FONT}"; font-size: 12px; color: {FG}; background: {LCD_BG};
   border: 2px inset #222; padding: 6px; }}
QFrame#titlebox {{ background: {LCD_BG}; border: 2px inset #222; }}
QLabel#titletext {{ font-family: "{LCD_FONT}"; font-size: 12px; color: {FG}; background: transparent; border: none;
   padding: 6px; }}
QLineEdit#titleedit {{ font-family: "{LCD_FONT}"; font-size: 12px; border: 1px solid {FG}; padding: 4px 6px; margin: 2px; }}
QLabel#prompt {{ font-family: "{HEAD_FONT}"; font-size: 18px; color: {FG}; }}
QLabel#frame {{ background: {LCD_BG}; border: 2px inset #333; color: {FG_DIM}; font-family: "{LCD_FONT}"; font-size: 8px; }}
QLineEdit, QComboBox {{ background: {LCD_BG}; color: {FG}; border: 2px inset #2a2a2a; border-radius: 3px; padding: 4px 6px;
   font-family: "{LCD_FONT}"; font-size: 9px; selection-background-color: {FG}; selection-color: #000; }}
QLineEdit:disabled, QComboBox:disabled {{ color: {FG_FAINT}; }}
QComboBox::drop-down {{ border: none; width: 20px; }}
QComboBox::down-arrow {{ image: url("{_arrow_svg()}"); width: 10px; height: 8px; }}
QComboBox QAbstractItemView {{ background: {LCD_BG}; color: {FG}; selection-background-color: {FG};
   selection-color: #000; border: 2px solid #888; }}
QPushButton, QToolButton {{ color: #111; font-family: "{HEAD_FONT}"; font-size: 12px; padding: 4px 12px; border-radius: 10px;
   background: qlineargradient(x1:0,y1:0,x2:0,y2:1, stop:0 #ffffff, stop:0.48 #c4c4c4, stop:0.52 #8e8e8e, stop:1 #e6e6e6);
   border: 1px solid #333; }}
QPushButton:hover, QToolButton:hover {{
   background: qlineargradient(x1:0,y1:0,x2:0,y2:1, stop:0 #f4fff4, stop:0.5 #9fe89f, stop:0.52 #4caf4c, stop:1 #c8f8c8); }}
QPushButton:pressed {{ background: qlineargradient(x1:0,y1:0,x2:0,y2:1, stop:0 #8e8e8e, stop:1 #d0d0d0); }}
QPushButton:disabled {{ color: #666; }}
QPushButton#primary {{ font-size: 18px; padding: 6px 24px; border-radius: 16px; color: #062006;
   background: qlineargradient(x1:0,y1:0,x2:0,y2:1, stop:0 #e8ffe8, stop:0.48 #6cff6c, stop:0.52 #18b818, stop:1 #8cff8c);
   border: 2px solid #0c3c0c; }}
QPushButton#primary:hover {{
   background: qlineargradient(x1:0,y1:0,x2:0,y2:1, stop:0 #ffffff, stop:0.48 #a8ffa8, stop:0.52 #2ad42a, stop:1 #b8ffb8); }}
QPushButton#toggle {{ text-align: left; border-radius: 6px; }}
QPushButton#danger {{ color: #fff;
   background: qlineargradient(x1:0,y1:0,x2:0,y2:1, stop:0 #ffd0d0, stop:0.5 #e04040, stop:0.52 #a01010, stop:1 #ff8080); }}
QCheckBox, QRadioButton {{ color: {TEXT}; spacing: 6px; }}
QListWidget {{ background: {LCD_BG}; border: 2px inset #2a2a2a; outline: 0; }}
QListWidget::item:selected {{ background: {FG}; color: #000; }}
QProgressBar {{ background: {LCD_BG}; border: 2px inset #2a2a2a; height: 14px; color: transparent; }}
QProgressBar::chunk {{ background: {FG}; width: 7px; margin: 2px 1px; }}
QScrollBar:vertical {{ background: rgba(40,40,40,160); width: 14px; }}
QScrollBar::handle:vertical {{ border-radius: 6px; min-height: 30px;
   background: qlineargradient(x1:0,y1:0,x2:1,y2:0, stop:0 #ffffff, stop:1 #888888); }}
QScrollBar::add-line, QScrollBar::sub-line {{ height: 0; width: 0; }}
QScrollBar::add-page, QScrollBar::sub-page {{ background: none; }}
QToolTip {{ background: {LCD_BG}; color: {FG}; border: 1px solid {FG}; padding: 4px; font-family: "{BODY_FONT}"; }}
QMenu {{ background: #d8d8d8; border: 2px outset #f0f0f0; color: #111; }}
QMenu::item {{ padding: 4px 18px; color: #111; }}
QMenu::item:selected {{ background: #18b818; color: #fff; }}
QMessageBox, QInputDialog, QDialog {{ background: #4a4b4f; }}
#accessbox {{ border: 2px solid; border-color: #d4d4d4 #2e2e2e #2e2e2e #d4d4d4; border-radius: 6px;
   background: rgba(58,60,64,190); }}
"""


class Backdrop(QWidget):
    """Window background: brushed metal, with the header photo laid full-width from the top.
    The photo stays solid well down the window, then fades into the metal."""

    SOLID_FRACTION = 0.38      # fully visible down to here (fraction of window height)
    FADE_FRACTION = 0.72       # gone by here

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("root")
        self.metal = QImage(str(ASSETS / "metal.png"))
        self._cache = None
        self._key = None
        self.reload_header()

    def reload_header(self):
        self.header_path = header_image_path()
        self.header = QImage(str(self.header_path))
        self._cache = None
        self.update()

    def resizeEvent(self, e):
        self._cache = None
        super().resizeEvent(e)

    def _render(self) -> QImage:
        size = self.size()
        if self._cache is not None and self._key == size:
            return self._cache
        w, h = size.width(), size.height()
        out = QImage(size, QImage.Format_ARGB32_Premultiplied)
        p = QPainter(out)
        p.fillRect(0, 0, w, h, QBrush(self.metal) if not self.metal.isNull() else QColor(BG))
        if not self.header.isNull():
            iw, ih = self.header.width(), self.header.height()
            # Full width, anchored at the top, natural proportions, so the subject sits in the header.
            scale = max(w / iw, 300 / ih)                # full width at natural proportions
            fade_end = max(300, min(int(ih * scale), max(360, int(h * self.FADE_FRACTION))))
            solid = max(120, min(fade_end - 120, max(200, int(h * self.SOLID_FRACTION))))
            sw = w / scale
            sx = max(0.0, (iw - sw) / 2)
            layer = QImage(w, fade_end, QImage.Format_ARGB32_Premultiplied)
            layer.fill(Qt.transparent)
            lp = QPainter(layer)
            lp.setRenderHint(QPainter.SmoothPixmapTransform)
            sy = max(0.0, ih - fade_end / scale) * max(0.0, min(1.0, HEADER_OFFSET))
            lp.drawImage(QRectF(0, 0, w, fade_end), self.header, QRectF(sx, sy, sw, fade_end / scale))
            # Darker behind the title bar so the wordmark and readouts stay crisp; lighter below.
            shade = QLinearGradient(0, 0, 0, fade_end)
            shade.setColorAt(0.0, QColor(0, 0, 0, 110))
            shade.setColorAt(min(0.4, 110 / fade_end), QColor(0, 0, 0, 90))
            shade.setColorAt(min(0.5, 160 / fade_end), QColor(0, 0, 0, 60))
            shade.setColorAt(min(0.6, 210 / fade_end), QColor(0, 0, 0, 95))
            shade.setColorAt(1.0, QColor(0, 0, 0, 95))
            lp.fillRect(0, 0, w, fade_end, shade)
            lp.setCompositionMode(QPainter.CompositionMode_DestinationIn)
            g = QLinearGradient(0, 0, 0, fade_end)
            g.setColorAt(0.0, QColor(0, 0, 0, 255))
            g.setColorAt(solid / fade_end, QColor(0, 0, 0, 255))
            g.setColorAt(1.0, QColor(0, 0, 0, 0))
            lp.fillRect(0, 0, w, fade_end, g)
            lp.end()
            p.drawImage(0, 0, layer)
        p.end()
        self._cache, self._key = out, size
        return out

    def paintEvent(self, e):
        p = QPainter(self)
        p.drawImage(0, 0, self._render())
        p.end()


def human_speed(bps: float) -> str:
    if bps <= 0:
        return "IDLE"
    for unit, n in (("GB/S", 1e9), ("MB/S", 1e6), ("KB/S", 1e3)):
        if bps >= n:
            return f"{bps / n:.1f} {unit}"
    return f"{bps:.0f} B/S"


class StormBanner(QWidget):
    """The header strip: wolf head, chrome HUNTER wordmark, LCD status line, and a live
    spectrum-style graph of total download speed with the number beside it."""

    BARS = 28

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFixedHeight(150)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        self.logo = QImage(str(ASSETS / "logo.png"))
        self._status = "READY"
        self.history = collections.deque([0.0] * self.BARS, maxlen=self.BARS)
        self.speed = 0.0
        self._peaks = [0.0] * self.BARS

    # -- API used by the main window
    @property
    def status(self):
        return self._status

    @status.setter
    def status(self, text):
        if text != self._status:
            self._status = text
            self.update()

    def push_speed(self, bps: float):
        bps = max(0.0, bps)
        # Nothing moving (no downloads, graph empty): don't redraw. Saves battery, especially on Retina Macs.
        idle = bps == 0 and self.speed == 0 and not any(self.history) and not any(self._peaks)
        self.speed = bps
        self.history.append(bps)
        if not idle:
            self.update()

    # -- painting
    def _static_layer(self, w: int, h: int):
        """Wolf head + chrome wordmark don't change: draw them once per size, not on every repaint."""
        from PySide6.QtGui import QPixmap
        dpr = self.devicePixelRatioF()
        key = (w, h, dpr)
        if getattr(self, "_static_key", None) == key:
            return self._static_pm
        pm = QPixmap(int(w * dpr), int(h * dpr))
        pm.setDevicePixelRatio(dpr)
        pm.fill(Qt.transparent)
        p = QPainter(pm)
        p.setRenderHint(QPainter.Antialiasing)
        p.setRenderHint(QPainter.SmoothPixmapTransform)
        if not self.logo.isNull():
            r = QRectF(10, 6, h - 12, h - 12)
            shadow = QImage(self.logo.size(), QImage.Format_ARGB32_Premultiplied)
            shadow.fill(Qt.transparent)
            sp = QPainter(shadow)
            sp.drawImage(0, 0, self.logo)
            sp.setCompositionMode(QPainter.CompositionMode_SourceIn)
            sp.fillRect(shadow.rect(), QColor(0, 0, 0, 170))
            sp.end()
            p.drawImage(r.translated(5, 5), shadow)
            p.drawImage(r, self.logo)

        # chrome wordmark
        x0 = h + 6
        f = head_font(66)
        path = QPainterPath()
        m = QFontMetricsF(f)
        path.addText(QPointF(x0, 14 + m.ascent()), f, APP_NAME)
        p.save()
        p.translate(4, 4)
        p.fillPath(path, QColor(0, 0, 0, 170))
        p.restore()
        g = QLinearGradient(0, 14, 0, 14 + m.height())
        for s, c in ((0, "#ffffff"), (0.48, "#d0d0d0"), (0.52, "#5a5a5a"), (1, "#e8e8e8")):
            g.setColorAt(s, QColor(c))
        p.setPen(QPen(QColor("#141414"), 3, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
        p.drawPath(path)
        p.fillPath(path, g)
        p.end()
        self._static_key, self._static_pm = key, pm
        return pm

    def paintEvent(self, e):
        p = QPainter(self)
        w, h = self.width(), self.height()
        p.drawPixmap(0, 0, self._static_layer(w, h))
        p.setRenderHint(QPainter.Antialiasing)
        x0 = h + 6
        f = head_font(66)
        m = QFontMetricsF(f)

        # Fit the right-hand side to the width: the graph gives up bars (and finally disappears)
        # before anything overlaps the wordmark or squeezes the status line too far.
        word_end = x0 + m.horizontalAdvance(APP_NAME) + 8
        lcd_x = x0 + 4
        gx_min = max(word_end + 16, lcd_x + 200 + 12 + 168)
        n = min(self.BARS, int((w - 16 - gx_min) // 10))
        if n >= 8:
            gw = n * 10
            gx = w - gw - 16
            num = QRectF(gx - 168, 102, 156, 34)
        else:
            n, gx = 0, w - 16
            num = QRectF(w - 16 - 156, 102, 156, 34)
        lcd_w = max(120.0, min(460.0, num.left() - 12 - lcd_x))

        # LCD status line
        lcd = QRectF(lcd_x, 102, lcd_w, 34)
        self._lcd(p, lcd)
        p.setFont(lcd_font(11))
        p.setPen(QColor(FG))
        text = f"*** {APP_NAME} *** {self._status.upper()}" if lcd.width() > 330 else self._status.upper()
        p.drawText(lcd.adjusted(10, 0, -6, 0), Qt.AlignVCenter | Qt.AlignLeft,
                   QFontMetricsF(lcd_font(11)).elidedText(text, Qt.ElideRight, lcd.width() - 16))

        # speed analyser + readout
        self._lcd(p, num)
        p.setFont(lcd_font(12))
        p.setPen(QColor(FG))
        p.drawText(num, Qt.AlignCenter, human_speed(self.speed))
        p.setFont(lcd_font(7))
        cap = QRectF(num.left() + 14, num.top() - 15, num.width() - 28, 13)
        p.fillRect(cap, QColor(LCD_BG))                 # backing plate so it reads over any photo
        p.setPen(QColor(FG))
        p.drawText(cap, Qt.AlignCenter, "DOWNLOAD SPEED")
        hist = list(self.history)[-n:] if n else []
        top = max(max(hist or [0]), 2e6)             # scale to the recent peak (min 2 MB/s)
        floor_y, max_h = h - 14, 112
        p.setRenderHint(QPainter.Antialiasing, False)
        for i, v in enumerate(hist):
            hh = int(max_h * v / top)
            i_pk = i + self.BARS - n
            self._peaks[i_pk] = max(hh, self._peaks[i_pk] - 3)
            for s in range(0, max_h, 6):
                lit = s < hh
                col = QColor(FG) if s < max_h * 0.6 else QColor(WARN) if s < max_h * 0.85 else QColor(BAD)
                if not lit:
                    col = QColor(col.red() // 6, col.green() // 6, col.blue() // 6)
                p.fillRect(QRectF(gx + i * 10, floor_y - s - 4, 8, 4), col)
            if self._peaks[i_pk] > 0:
                p.fillRect(QRectF(gx + i * 10, floor_y - self._peaks[i_pk] - 6, 8, 2), QColor("#ffffff"))
        p.end()

    @staticmethod
    def _lcd(p: QPainter, r: QRectF):
        p.setBrush(QColor(LCD_BG))
        p.setPen(QPen(QColor("#1a1a1a"), 2))
        p.drawRoundedRect(r, 4, 4)
        p.setPen(QPen(QColor(255, 255, 255, 60), 1))
        p.drawLine(r.bottomLeft() + QPointF(3, 1), r.bottomRight() + QPointF(-3, 1))
        p.setBrush(Qt.NoBrush)
