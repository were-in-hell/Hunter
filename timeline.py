"""Range-selection timeline widget for Hunter."""
from __future__ import annotations

from PySide6.QtCore import QPointF, QRectF, Qt, Signal
from PySide6.QtGui import QAction, QColor, QFont, QImage, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import QMenu, QSizePolicy, QWidget

from slice_core import fmt_time
import theme

MIN_LEN = 0.1          # seconds
HANDLE_HIT = 8         # px either side of a handle that counts as grabbing it
ACCENT = QColor(theme.FG)
ACCENT_DIM = QColor(theme.FG_DIM)
INK = QColor("#000000")


class RangeTimeline(QWidget):
    """A filmstrip with draggable in/out handles.

    Click or drag the scrub bar along the top to move the playhead without touching the selection
    (like Premiere's time ruler). Click or drag elsewhere on the strip to move the playhead too.
    Drag a handle to trim (the player shows that frame); drag inside a section to slide it.
    Multi mode: several non-overlapping sections; right-click (or Delete) removes one.
    """

    rangesChanged = Signal()
    activeChanged = Signal(int)
    scrubbed = Signal(float, str)      # time, "in" | "out" | "move" while trimming
    seekRequested = Signal(float)      # user clicked/dragged the playhead

    def __init__(self, parent=None):
        super().__init__(parent)
        self.duration = 0.0
        self.ranges: list[list[float]] = []
        self.active = 0
        self.multi = False
        self.thumbs: dict[int, QImage] = {}
        self.thumb_count = 12
        self._drag = None              # (kind, index, extra)
        self._hover_x: float | None = None
        self._hover_y: float | None = None
        self.playhead: float | None = None
        self._press_x = 0.0
        self.setMouseTracking(True)
        self.setFocusPolicy(Qt.StrongFocus)
        self.setMinimumHeight(130)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        self.setEnabled(False)

    # ------------------------------------------------------------ public API
    def load(self, duration: float):
        self.duration = max(0.0, duration)
        self.thumbs.clear()
        self.reset()
        self.setEnabled(self.duration > 0)

    def reset(self):
        self.ranges = [[0.0, self.duration]] if self.duration else []
        self.active = 0
        self.rangesChanged.emit()
        self.activeChanged.emit(self.active)
        self.update()

    def set_multi(self, on: bool):
        self.multi = on
        if not on and len(self.ranges) > 1:
            self.ranges = [self.ranges[self.active]]
            self.active = 0
            self.rangesChanged.emit()
            self.activeChanged.emit(0)
        self.update()

    def set_playhead(self, t: float | None):
        self.playhead = t
        self.update()

    def add_range_at(self, t: float, length: float = 5.0) -> bool:
        """Multi mode: start a new section at t (up to `length` s, stopping at the next one)."""
        for s, e in self.ranges:
            if s <= t < e:
                return False
        nxt = min([s for s, _ in self.ranges if s > t] + [self.duration])
        end = min(nxt, t + length)
        if end - t < MIN_LEN:
            return False
        self._insert([t, end])
        return True

    def set_thumb(self, idx: int, img: QImage):
        self.thumbs[idx] = img
        self.update()

    def is_whole(self) -> bool:
        return (len(self.ranges) == 1 and self.ranges[0][0] <= 0.05
                and self.ranges[0][1] >= self.duration - 0.05)

    def sections(self) -> list[tuple[float, float]] | None:
        """Ranges to download, or None when the whole video is selected."""
        if not self.ranges or self.is_whole():
            return None
        return [(round(s, 3), round(e, 3)) for s, e in sorted(self.ranges)]

    def set_active_bounds(self, start: float | None = None, end: float | None = None):
        if not self.ranges:
            return
        s, e = self.ranges[self.active]
        lo, hi = self._neighbour_limits(self.active)
        if start is not None:
            s = min(max(lo, start), e - MIN_LEN)
        if end is not None:
            e = max(min(hi, end), s + MIN_LEN)
        self.ranges[self.active] = [s, e]
        self.rangesChanged.emit()
        self.update()

    def add_range(self) -> bool:
        """Add a range in the largest gap. Returns False if there's no room."""
        gaps, cur = [], 0.0
        for s, e in sorted(self.ranges):
            gaps.append((cur, s))
            cur = e
        gaps.append((cur, self.duration))
        a, b = max(gaps, key=lambda g: g[1] - g[0])
        if b - a < MIN_LEN * 2:
            return False
        length = min(b - a, max(MIN_LEN * 2, self.duration * 0.1))
        mid = (a + b) / 2
        self._insert([mid - length / 2, mid + length / 2])
        return True

    def remove_active(self):
        if len(self.ranges) <= 1:
            return
        self.ranges.pop(self.active)
        self.active = max(0, self.active - 1)
        self.rangesChanged.emit()
        self.activeChanged.emit(self.active)
        self.update()

    # -------------------------------------------------------------- geometry
    SCRUB_H = 16                       # the scrub bar along the top: moves the playhead only

    def _scrub(self) -> QRectF:
        return QRectF(14, 2, self.width() - 28, self.SCRUB_H)

    def _track(self) -> QRectF:
        return QRectF(14, 2 + self.SCRUB_H + 10, self.width() - 28, 58)

    def _in_scrub(self, y: float) -> bool:
        return y <= self._scrub().bottom() + 2

    def _x(self, t: float) -> float:
        r = self._track()
        return r.left() + (t / self.duration) * r.width() if self.duration else r.left()

    def _t(self, x: float) -> float:
        r = self._track()
        if not self.duration:
            return 0.0
        return min(self.duration, max(0.0, (x - r.left()) / r.width() * self.duration))

    def _neighbour_limits(self, idx: int) -> tuple[float, float]:
        s0 = self.ranges[idx][0]
        lo, hi = 0.0, self.duration
        for i, (s, e) in enumerate(self.ranges):
            if i == idx:
                continue
            if e <= s0 + 1e-9:
                lo = max(lo, e)
            elif s >= s0:
                hi = min(hi, s)
        return lo, hi

    def _insert(self, rng: list[float]):
        self.ranges.append(rng)
        self.ranges.sort()
        self.active = self.ranges.index(rng)
        self.rangesChanged.emit()
        self.activeChanged.emit(self.active)
        self.update()

    def _hit(self, x: float):
        # Handles of the active range win ties, then the nearest handle.
        best = None
        order = [self.active] + [i for i in range(len(self.ranges)) if i != self.active]
        for i in order:
            s, e = self.ranges[i]
            for kind, t in (("in", s), ("out", e)):
                d = abs(self._x(t) - x)
                if d <= HANDLE_HIT and (best is None or d < best[0] - 0.5):
                    best = (d, kind, i)
        if best:
            return best[1], best[2]
        for i, (s, e) in enumerate(self.ranges):
            if self._x(s) < x < self._x(e):
                return "body", i
        return None, None

    # ---------------------------------------------------------------- events
    def mousePressEvent(self, ev):
        if not self.duration or ev.button() not in (Qt.LeftButton, Qt.RightButton):
            return
        x = ev.position().x()
        self._press_x = x
        if ev.button() == Qt.LeftButton and self._in_scrub(ev.position().y()):
            self._drag = ("seek", None, None)          # the scrub bar never touches the selection
            self.seekRequested.emit(self._t(x))
            self.update()
            return
        kind, idx = self._hit(x)
        if ev.button() == Qt.RightButton:
            if idx is not None and self.multi and len(self.ranges) > 1:
                self._set_active(idx)
                menu = QMenu(self)
                act = QAction("Remove this section", menu)
                act.triggered.connect(self.remove_active)
                menu.addAction(act)
                menu.exec(ev.globalPosition().toPoint())
            return
        if kind in ("in", "out"):
            self._set_active(idx)
            self._drag = (kind, idx, None)
            s, e = self.ranges[idx]
            self.scrubbed.emit(s if kind == "in" else e, kind)
        elif kind == "body":
            self._set_active(idx)
            self._drag = ("body", idx, self._t(x) - self.ranges[idx][0])
        else:
            self._drag = ("seek", None, None)
            self.seekRequested.emit(self._t(x))

    def mouseMoveEvent(self, ev):
        x = ev.position().x()
        self._hover_x = x
        self._hover_y = ev.position().y()
        if not self._drag:
            kind, _ = (None, None) if self._in_scrub(ev.position().y()) else self._hit(x)
            self.setCursor(Qt.SizeHorCursor if kind in ("in", "out")
                           else Qt.OpenHandCursor if kind == "body" else Qt.PointingHandCursor)
            self.update()
            return
        kind, idx, extra = self._drag
        t = self._t(x)
        if kind == "seek":
            self.seekRequested.emit(t)
            self.update()
            return
        lo, hi = self._neighbour_limits(idx)
        s, e = self.ranges[idx]
        if kind == "in":
            s = min(max(lo, t), e - MIN_LEN)
            self.scrubbed.emit(s, "in")
        elif kind == "out":
            e = max(min(hi, t), s + MIN_LEN)
            self.scrubbed.emit(e, "out")
        elif kind == "body":
            if abs(x - self._press_x) < 3:
                return
            self.setCursor(Qt.ClosedHandCursor)
            length = e - s
            s = min(max(lo, t - extra), hi - length)
            e = s + length
            self.scrubbed.emit(s, "move")
        self.ranges[idx] = [s, e]
        self.rangesChanged.emit()
        self.update()

    def mouseReleaseEvent(self, ev):
        if self._drag and self._drag[0] == "body" and abs(ev.position().x() - self._press_x) < 3:
            self.seekRequested.emit(self._t(ev.position().x()))     # a click inside a section seeks
        self._drag = None

    def leaveEvent(self, ev):
        self._hover_x = None
        self.update()

    def keyPressEvent(self, ev):
        if ev.key() in (Qt.Key_Delete, Qt.Key_Backspace) and self.multi:
            self.remove_active()
        else:
            super().keyPressEvent(ev)

    def _set_active(self, idx: int):
        if idx != self.active:
            self.active = idx
            self.activeChanged.emit(idx)
            self.update()

    # --------------------------------------------------------------- paint
    def paintEvent(self, ev):
        p = QPainter(self)
        pal = self.palette()
        r = self._track()

        # Filmstrip background
        clip = QPainterPath()
        clip.addRect(r)
        p.save()
        p.setClipPath(clip)
        p.fillRect(r, INK)
        # empty-track hatch so it reads as a terminal field before thumbnails load
        p.setPen(QPen(QColor(theme.FG_FAINT), 1))
        x = r.left()
        while x < r.right():
            p.drawLine(QPointF(x, r.bottom()), QPointF(x + 8, r.top()))
            x += 10
        if self.thumbs and self.duration:
            w = r.width() / self.thumb_count
            for i in range(self.thumb_count):
                img = self.thumbs.get(i)
                if img is None:
                    continue
                cell = QRectF(r.left() + i * w, r.top(), w + 1, r.height())
                scaled = img.scaled(int(cell.width() * 2), int(cell.height()), Qt.KeepAspectRatioByExpanding,
                                    Qt.SmoothTransformation)
                sx = (scaled.width() - cell.width()) / 2
                p.drawImage(cell, scaled, QRectF(sx, 0, cell.width(), cell.height()))
        # Dim everything not selected
        p.fillRect(r, QColor(0, 0, 0, 175))
        for i, (s, e) in enumerate(self.ranges):
            sel = QRectF(self._x(s), r.top(), self._x(e) - self._x(s), r.height())
            if self.thumbs:
                # Re-draw thumbs undimmed inside the selection
                p.save()
                p.setClipRect(sel)
                w = r.width() / self.thumb_count
                for k in range(self.thumb_count):
                    img = self.thumbs.get(k)
                    if img is None:
                        continue
                    cell = QRectF(r.left() + k * w, r.top(), w + 1, r.height())
                    scaled = img.scaled(int(cell.width() * 2), int(cell.height()),
                                        Qt.KeepAspectRatioByExpanding, Qt.SmoothTransformation)
                    sx = (scaled.width() - cell.width()) / 2
                    p.drawImage(cell, scaled, QRectF(sx, 0, cell.width(), cell.height()))
                p.restore()
            else:
                p.fillRect(sel, QColor(77, 255, 195, 55 if i == self.active else 30))
        p.restore()

        # Range outlines + handles
        for i, (s, e) in enumerate(self.ranges):
            col = ACCENT if i == self.active else ACCENT_DIM
            x0, x1 = self._x(s), self._x(e)
            p.setPen(QPen(col, 2))
            p.setBrush(Qt.NoBrush)
            p.drawRect(QRectF(x0, r.top() + 1, x1 - x0, r.height() - 2))
            for x, side in ((x0, -1), (x1, 1)):
                grip = QRectF(x - 5, r.top() - 7, 10, r.height() + 14)
                p.setPen(Qt.NoPen)
                p.setBrush(col)
                p.drawRect(grip)
                p.setBrush(INK)
                for gy in (grip.center().y() - 6, grip.center().y(), grip.center().y() + 6):
                    p.drawRect(QRectF(x - 2, gy - 1.5, 4, 3))
            if self.multi and len(self.ranges) > 1 and x1 - x0 > 18:
                p.setFont(theme.head_font(18))
                badge = QRectF(x0 + 7, r.top() + 2, 18, 18)
                p.setBrush(col)
                p.setPen(Qt.NoPen)
                p.drawRect(badge)
                p.setPen(INK)
                p.drawText(badge, Qt.AlignCenter, str(sorted(self.ranges).index([s, e]) + 1))

        # Scrub bar (top): a thin dark strip with minor ticks; dragging here only moves the playhead
        sb = self._scrub()
        p.setPen(QPen(QColor(theme.FG_FAINT), 1))
        p.setBrush(QColor(12, 12, 12))
        p.drawRect(sb)
        if self.duration:
            p.setPen(QPen(QColor(theme.FG_FAINT), 1))
            n = max(1, int(sb.width() // 12))
            for k in range(n + 1):
                x = sb.left() + k * sb.width() / n
                h = 6 if k % 5 == 0 else 3
                p.drawLine(QPointF(x, sb.bottom() - h), QPointF(x, sb.bottom()))
        if self._hover_x is not None and self._hover_y is not None and self._in_scrub(self._hover_y):
            p.fillRect(sb.adjusted(1, 1, -1, -1), QColor(255, 255, 255, 14))   # it's live: you're over it

        # Ruler
        text_col = QColor(theme.FG_DIM)
        tick_col = QColor(theme.FG_DIM)
        p.setFont(theme.head_font(17))
        if self.duration:
            steps = [1, 2, 5, 10, 15, 30, 60, 120, 300, 600, 900, 1800, 3600, 7200]
            px_per_s = r.width() / self.duration
            step = next((s for s in steps if s * px_per_s >= 70), steps[-1])
            t = 0.0
            y = r.bottom() + 8
            while t <= self.duration + 1e-6:
                x = self._x(t)
                p.setPen(QPen(tick_col, 1))
                p.drawLine(QPointF(x, y), QPointF(x, y + 5))
                p.setPen(text_col)
                p.drawText(QRectF(x - 40, y + 6, 80, 16), Qt.AlignHCenter, fmt_time(t, ms=False))
                t += step

        # Playhead: its marker sits in the scrub bar (grab it there), its line runs down through the strip
        if self.playhead is not None and self.duration:
            x = self._x(self.playhead)
            p.setPen(QPen(QColor("#ffffff"), 2))
            p.drawLine(QPointF(x, sb.bottom()), QPointF(x, r.bottom() + 4))
            p.setPen(Qt.NoPen)
            p.setBrush(QColor("#ffffff"))
            head = QPainterPath()
            head.moveTo(x - 6, sb.top() + 1)
            head.lineTo(x + 6, sb.top() + 1)
            head.lineTo(x + 6, sb.bottom() - 5)
            head.lineTo(x, sb.bottom())
            head.lineTo(x - 6, sb.bottom() - 5)
            head.closeSubpath()
            p.drawPath(head)

        # Hover cursor
        if self._hover_x is not None and self.duration and r.left() <= self._hover_x <= r.right():
            x = self._hover_x
            p.setPen(QPen(QColor(theme.FG), 1, Qt.DotLine))
            p.drawLine(QPointF(x, self._scrub().bottom()), QPointF(x, r.bottom()))
            label = fmt_time(self._t(x))
            fm = p.fontMetrics()
            w = fm.horizontalAdvance(label) + 10
            sbx = self._scrub()
            box = QRectF(min(max(r.left(), x - w / 2), r.right() - w), sbx.top(), w, sbx.height())
            p.setPen(QColor(theme.FG))
            p.setBrush(INK)
            p.drawRect(box)
            p.setPen(QColor(theme.FG))
            p.drawText(box, Qt.AlignCenter, label)
        p.end()
