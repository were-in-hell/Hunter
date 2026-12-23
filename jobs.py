"""Download jobs: several can run at once; each is a row in the [06] list.

Columns:  [STATE] FILE | DESTINATION | SIZE | PROGRESS | FINISHED / ETA
They share out the row's width, so the list uses whatever room the window gives it, and
drop the destination column (it moves under the file name) only when the list gets narrow.
"""
from __future__ import annotations

import itertools
import time
from dataclasses import dataclass, field
from pathlib import Path

from PySide6.QtCore import QDateTime, QLocale, QRectF, QSize, Qt
from PySide6.QtGui import QColor, QFont, QFontMetrics, QPainter
from PySide6.QtWidgets import QStyle, QStyledItemDelegate, QToolTip, QWidget

import theme

JOB_ROLE = Qt.UserRole + 1
_ids = itertools.count(1)


@dataclass
class Job:
    title: str
    url: str
    detail: str = ""                         # e.g. "2 sections · audio"
    state: str = "WAIT"                      # WAIT RUN DONE FAIL ABORT
    progress: float | None = 0.0             # 0..1, None = busy/unknown
    message: str = "queued"
    files: list[Path] = field(default_factory=list)
    cancel: bool = False
    id: int = field(default_factory=lambda: next(_ids))
    dest: Path | None = None                 # where it's being saved
    size: int = 0                            # bytes: expected while running, actual when done
    done_bytes: int = 0
    started: float = 0.0
    finished: float = 0.0
    eta: float | None = None                 # seconds left

    @property
    def active(self) -> bool:
        return self.state in ("WAIT", "RUN")

    def where(self) -> Path | None:
        return self.files[0].parent if (self.state == "DONE" and self.files) else self.dest


# ------------------------------------------------------------------ formatting

def human_size(n: float) -> str:
    if not n:
        return "—"
    for unit, k in (("GB", 1e9), ("MB", 1e6), ("KB", 1e3)):
        if n >= k:
            v = n / k
            return f"{v:.1f} {unit}" if v < 100 else f"{v:.0f} {unit}"
    return f"{int(n)} B"


def human_eta(s: float | None) -> str:
    if s is None or s != s or s < 0:
        return "ETA: …"
    s = int(round(s))
    if s < 60:
        return f"ETA: {s}s"
    if s < 3600:
        return f"ETA: {s // 60}m {s % 60:02d}s"
    return f"ETA: {s // 3600}h {(s % 3600) // 60:02d}m"


def _when(ts: float) -> tuple[str, str]:
    dt = QDateTime.fromSecsSinceEpoch(int(ts))
    loc = QLocale.system()
    return loc.toString(dt.time(), QLocale.ShortFormat), loc.toString(dt.date(), "MMM d, yyyy")


# ------------------------------------------------------------------ geometry shared by rows and header

def _fonts():
    body = QFont(theme.BODY_FONT)
    body.setPixelSize(max(9, theme.fpx("body", 13)))
    small = QFont(theme.BODY_FONT)
    small.setPixelSize(max(8, theme.fpx("body", 11)))
    return body, small


def columns(width: float) -> dict:
    """x positions and widths of each column for a row this wide."""
    s = theme.FONT_SCALE
    body, small = _fonts()
    fm = QFontMetrics(body)
    pad = round(10 * s)
    tag_w = round(56 * s)
    _, small_f = _fonts()
    end_w = max(fm.horizontalAdvance("ETA: 88m 88s"), QFontMetrics(small_f).horizontalAdvance("MMM 88, 8888"),
                fm.horizontalAdvance("88:88 PM"), fm.horizontalAdvance("ABORTED")) + pad
    size_w = fm.horizontalAdvance("888.8 MB") + pad
    bar_w = max((70 if width < 820 * s else 110) * s, min(280 * s, width * 0.13))
    fixed = 8 + tag_w + pad + size_w + pad + bar_w + pad + end_w + 8
    rest = max(0.0, width - fixed - pad)
    min_title = 170 * s
    dest_w = max(130 * s, min(480 * s, rest * 0.4))
    if rest - dest_w < min_title:
        dest_w = rest - min_title
    if dest_w < 110 * s:                      # too narrow: destination moves under the file name
        dest_w = 0
    title_w = rest - dest_w - (pad if dest_w else 0)
    x = 8
    cols = {"tag": (x, tag_w)}
    x += tag_w + pad
    cols["title"] = (x, title_w)
    x += title_w + pad
    cols["dest"] = (x, dest_w)
    x += dest_w + (pad if dest_w else 0)
    cols["size"] = (x, size_w)
    x += size_w + pad
    cols["bar"] = (x, bar_w)
    x += bar_w + pad
    cols["end"] = (x, end_w)
    return cols


def row_height() -> int:
    return max(44, round(52 * theme.FONT_SCALE))


# ------------------------------------------------------------------ painting

class JobDelegate(QStyledItemDelegate):

    def sizeHint(self, option, index):
        return QSize(option.rect.width(), row_height())

    def helpEvent(self, event, view, option, index):
        job: Job = index.data(JOB_ROLE)
        if job is not None:
            cols = columns(option.rect.width())
            x = event.pos().x() - option.rect.left()
            dx, dw = cols["dest"]
            tip = ""
            if dw and dx <= x <= dx + dw and job.where():
                tip = str(job.where())
            elif cols["title"][0] <= x <= cols["title"][0] + cols["title"][1]:
                tip = job.title + (f"\n{job.message}" if job.message else "")
            if tip:
                QToolTip.showText(event.globalPos(), tip, view)
                return True
        return super().helpEvent(event, view, option, index)

    def paint(self, p: QPainter, option, index):
        job: Job = index.data(JOB_ROLE)
        if job is None:
            return super().paint(p, option, index)
        r = option.rect
        selected = bool(option.state & QStyle.State_Selected)
        if getattr(job, "_flash", False):         # copy confirmation: the highlight blinks
            selected = not selected
        fg = QColor("#000000") if selected else QColor(theme.FG)
        dim = QColor(theme.LCD_BG) if selected else QColor(theme.FG_DIM)
        bad = QColor("#000000") if selected else QColor(theme.BAD)
        p.save()
        p.fillRect(r, QColor(theme.FG) if selected else QColor("#000000"))
        p.setPen(QColor(theme.FG_FAINT))
        p.drawLine(r.bottomLeft(), r.bottomRight())

        cols = columns(r.width())
        body, small = _fonts()
        fm, sfm = QFontMetrics(body), QFontMetrics(small)
        h = r.height()
        line1 = QRectF(0, r.top() + h * 0.10, 0, h * 0.42)
        line2 = QRectF(0, r.top() + h * 0.52, 0, h * 0.40)

        def cell(col, rect_line, text, font, metrics, color, elide=Qt.ElideRight, align=Qt.AlignLeft):
            x, w = cols[col]
            if w <= 0 or not text:
                return
            p.setFont(font)
            p.setPen(color)
            rr = QRectF(r.left() + x, rect_line.top(), w, rect_line.height())
            p.drawText(rr, align | Qt.AlignVCenter, metrics.elidedText(text, elide, int(w)))

        # state tag
        tag_col = {"DONE": theme.FG, "RUN": theme.FG, "WAIT": theme.FG_DIM,
                   "FAIL": theme.BAD, "ABORT": theme.WARN}[job.state]
        tx, tw = cols["tag"]
        th = min(h - 12, round(20 * theme.FONT_SCALE))
        tag = QRectF(r.left() + tx, r.top() + (h - th) / 2, tw, th)
        p.fillRect(tag, QColor("#000000") if selected else QColor(tag_col))
        p.setPen(QColor(tag_col) if selected else QColor("#000000"))
        p.setFont(theme.head_font(max(12, round(17 * theme.FONT_SCALE))))
        p.drawText(tag, Qt.AlignCenter, job.state)

        # file name + status line
        title = job.title + (f"   [{job.detail}]" if job.detail else "")
        cell("title", line1, title, body, fm, fg)
        where = job.where()
        msg = job.message
        elide = Qt.ElideMiddle
        if job.state == "DONE" and job.files:
            msg = f"{len(job.files)} file{'s' if len(job.files) > 1 else ''} ready"
        if not cols["dest"][1] and where and job.state in ("DONE", "WAIT", "ABORT"):
            msg, elide = f"-> {where}", Qt.ElideLeft      # narrow list: the folder shows here instead
        cell("title", line2, msg, small, sfm, bad if job.state == "FAIL" else dim, elide)

        # destination
        if where:
            short = f"{where.parent.name}/{where.name}" if where.parent.name else str(where)
            cell("dest", line1, short, body, fm, fg, Qt.ElideLeft)
            cell("dest", line2, str(where), small, sfm, dim, Qt.ElideLeft)

        # size
        if job.state == "DONE":
            cell("size", line1, human_size(job.size), body, fm, fg, align=Qt.AlignRight)
        elif job.size:
            cell("size", line1, "~" + human_size(job.size), body, fm, fg, align=Qt.AlignRight)
            if job.state == "RUN" and job.done_bytes:
                cell("size", line2, human_size(job.done_bytes) + " in", small, sfm, dim, align=Qt.AlignRight)
        else:
            cell("size", line1, "—", body, fm, dim, align=Qt.AlignRight)

        # segmented progress bar
        bx, bw = cols["bar"]
        bh = max(12, round(16 * theme.FONT_SCALE))
        bar = QRectF(r.left() + bx, r.top() + (h - bh) / 2, bw, bh)
        p.setPen(dim)
        p.setBrush(Qt.NoBrush)
        p.drawRect(bar)
        segs = max(10, int(bw // 9))
        seg_w = (bar.width() - 4) / segs
        if job.state == "DONE":
            filled = segs
        elif job.progress is None and job.state == "RUN":
            pos = int(time.time() * 12) % (2 * (segs - 4))
            pos = pos if pos < segs - 4 else 2 * (segs - 4) - pos
            filled = -1
            for k in range(pos, pos + 4):
                p.fillRect(QRectF(bar.left() + 2 + k * seg_w + 1, bar.top() + 3, seg_w - 2, bar.height() - 6), fg)
        else:
            filled = int(round((job.progress or 0) * segs))
        if filled > 0:
            col = fg if job.state != "FAIL" else QColor(theme.BAD)
            for k in range(filled):
                p.fillRect(QRectF(bar.left() + 2 + k * seg_w + 1, bar.top() + 3, seg_w - 2, bar.height() - 6), col)

        # finished at / ETA
        if job.state == "RUN":
            cell("end", line1, human_eta(job.eta), body, fm, fg)
        elif job.state == "WAIT":
            cell("end", line1, "queued", body, fm, dim)
        elif job.finished:
            t, d = _when(job.finished)
            label = {"DONE": t, "FAIL": "failed", "ABORT": "aborted"}[job.state]
            cell("end", line1, label, body, fm, bad if job.state == "FAIL" else fg)
            cell("end", line2, d if job.state == "DONE" else f"{t} {d}", small, sfm, dim)
        p.restore()


class JobHeader(QWidget):
    """Column titles, drawn with the same geometry as the rows below."""

    LABELS = (("title", "FILE"), ("dest", "DESTINATION"), ("size", "SIZE"), ("bar", "PROGRESS"),
              ("end", "FINISHED / ETA"))

    def height_hint(self) -> int:
        return max(18, round(22 * theme.FONT_SCALE))

    def paintEvent(self, e):
        p = QPainter(self)
        p.fillRect(self.rect(), QColor(theme.LCD_BG))
        p.setPen(QColor(theme.FG_FAINT))
        p.drawLine(0, self.height() - 1, self.width(), self.height() - 1)
        _, small = _fonts()
        p.setFont(small)
        p.setPen(QColor(theme.FG_DIM))
        fm = QFontMetrics(small)
        cols = columns(self.width())
        for key, label in self.LABELS:
            x, w = cols[key]
            if w <= 0:
                continue
            align = Qt.AlignRight if key == "size" else Qt.AlignLeft
            p.drawText(QRectF(x, 0, w, self.height()), align | Qt.AlignVCenter,
                       fm.elidedText(label, Qt.ElideRight, int(w)))
        p.end()
