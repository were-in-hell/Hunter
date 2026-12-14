"""Hover previews for pages with several videos.

AltCombo: the "video N of M" drop-down, with a ▶ VIEW PREVIEW tag on every row of the open list.
HoverTag: the same tag beside the closed drop-down (previews the selected video).
PreviewPopup: the small floating player that plays (muted) while the mouse rests on a tag.
"""
from __future__ import annotations

from PySide6.QtCore import QEvent, QPoint, QRect, QSize, Qt, QTimer, QUrl, Signal
from PySide6.QtGui import QColor, QFont, QFontMetrics, QPen
from PySide6.QtMultimedia import QAudioOutput, QMediaPlayer
from PySide6.QtMultimediaWidgets import QVideoWidget
from PySide6.QtWidgets import (QApplication, QComboBox, QLabel, QListView, QStackedWidget, QStyle,
                               QStyledItemDelegate, QVBoxLayout, QWidget)

import theme

TAG = "▶ VIEW PREVIEW"


def _tag_font() -> QFont:
    f = QFont(theme.BODY_FONT)
    f.setPixelSize(max(8, theme.fpx("body", 10)))
    return f


def tag_rect(row: QRect) -> QRect:
    fm = QFontMetrics(_tag_font())
    w = fm.horizontalAdvance(TAG) + 14
    h = min(row.height() - 4, fm.height() + 6)
    return QRect(row.right() - w - 6, row.top() + (row.height() - h) // 2, w, h)


def paint_tag(p, r: QRect, hot: bool):
    p.save()
    p.setFont(_tag_font())
    col = QColor(theme.FG)
    if hot:
        p.fillRect(r, col)
        p.setPen(QColor("#000000"))
    else:
        p.setPen(QPen(col, 1))
        p.drawRect(r.adjusted(0, 0, -1, -1))
    p.drawText(r, Qt.AlignCenter, TAG)
    p.restore()


class _AltDelegate(QStyledItemDelegate):
    def __init__(self, combo):
        super().__init__(combo)
        self.combo = combo

    def sizeHint(self, option, index):
        s = super().sizeHint(option, index)
        return QSize(s.width() + 160, max(s.height(), round(24 * theme.FONT_SCALE)))

    def paint(self, p, option, index):
        r = option.rect
        tag = tag_rect(r)
        selected = bool(option.state & (QStyle.State_Selected | QStyle.State_MouseOver))
        p.save()
        p.fillRect(r, QColor(theme.FG) if selected else QColor(theme.LCD_BG))
        p.setPen(QColor("#000000") if selected else QColor(theme.FG))
        p.setFont(option.font)
        text_r = QRect(r.left() + 8, r.top(), tag.left() - r.left() - 16, r.height())
        p.drawText(text_r, Qt.AlignVCenter | Qt.AlignLeft,
                   QFontMetrics(option.font).elidedText(index.data(), Qt.ElideRight, text_r.width()))
        p.restore()
        if selected:      # keep the tag readable on the highlighted row
            p.save()
            p.fillRect(tag, QColor("#000000"))
            p.restore()
        paint_tag(p, tag, index.row() == self.combo._hot_row)


class AltCombo(QComboBox):
    """Drop-down of the videos on a page; hovering a row's tag asks for a preview of that row."""

    hoverPreview = Signal(int, QPoint)      # row, where to show the preview (global)
    leavePreview = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self._hot_row = -1
        view = QListView()
        view.setMouseTracking(True)
        self.setView(view)
        self.setItemDelegate(_AltDelegate(self))
        view.viewport().installEventFilter(self)

    def eventFilter(self, obj, ev):
        if obj is self.view().viewport():
            if ev.type() == QEvent.MouseMove:
                pos = ev.position().toPoint()
                idx = self.view().indexAt(pos)
                hot = -1
                if idx.isValid():
                    vr = self.view().visualRect(idx)
                    if tag_rect(vr).contains(pos):
                        hot = idx.row()
                        anchor = self.view().viewport().mapToGlobal(QPoint(vr.right() + 12, vr.top()))
                if hot != self._hot_row:
                    self._hot_row = hot
                    self.view().viewport().update()
                    if hot >= 0:
                        self.hoverPreview.emit(hot, anchor)
                    else:
                        self.leavePreview.emit()
            elif ev.type() in (QEvent.Leave, QEvent.Hide):
                self._clear_hot()
        return super().eventFilter(obj, ev)

    def _clear_hot(self):
        if self._hot_row != -1:
            self._hot_row = -1
            self.view().viewport().update()
        self.leavePreview.emit()

    def hidePopup(self):
        self._clear_hot()
        super().hidePopup()


class HoverTag(QLabel):
    """The ▶ VIEW PREVIEW tag beside the closed drop-down."""

    entered = Signal(QPoint)
    left = Signal()

    def __init__(self, parent=None):
        super().__init__(TAG, parent)
        self.setObjectName("previewtag")
        self.setAlignment(Qt.AlignCenter)
        self.setCursor(Qt.PointingHandCursor)
        self.setToolTip("")
        from PySide6.QtWidgets import QSizePolicy
        self.setSizePolicy(QSizePolicy.Maximum, QSizePolicy.Fixed)
        self.restyle(False)

    def restyle(self, hot):
        fg, bg = (("#000000", theme.FG) if hot else (theme.FG, theme.LCD_BG))
        self.setStyleSheet(f"QLabel#previewtag {{ color: {fg}; background: {bg}; border: 1px solid {theme.FG}; "
                           f"padding: 3px 8px; font-family: '{theme.BODY_FONT}'; "
                           f"font-size: {max(8, round(10 * theme.FONT_SCALE))}px; }}")

    def enterEvent(self, e):
        self.restyle(True)
        self.entered.emit(self.mapToGlobal(QPoint(self.width() + 10, 0)))
        super().enterEvent(e)

    def leaveEvent(self, e):
        self.restyle(False)
        self.left.emit()
        super().leaveEvent(e)


class PreviewPopup(QWidget):
    """Small floating muted player. show_for() while hovering, hide_soon() when the mouse leaves."""

    W, H = 336, 189

    def __init__(self):
        super().__init__(None)
        self.setWindowFlags(Qt.ToolTip | Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint |
                            Qt.WindowDoesNotAcceptFocus)
        self.setAttribute(Qt.WA_ShowWithoutActivating)
        self.setAttribute(Qt.WA_TransparentForMouseEvents)
        self.key = None
        self._seek_to = 0.0
        lay = QVBoxLayout(self)
        lay.setContentsMargins(3, 3, 3, 3)
        lay.setSpacing(3)
        self.stack = QStackedWidget()
        self.video = QVideoWidget()
        self.msg = QLabel("FINDING VIDEO…")
        self.msg.setAlignment(Qt.AlignCenter)
        self.stack.addWidget(self.msg)
        self.stack.addWidget(self.video)
        self.stack.setFixedSize(self.W, self.H)
        self.caption = QLabel()
        lay.addWidget(self.stack)
        lay.addWidget(self.caption)
        self.player = QMediaPlayer(self)
        self.audio = QAudioOutput(self)
        self.audio.setMuted(True)
        self.player.setAudioOutput(self.audio)
        self.player.setVideoOutput(self.video)
        self.player.mediaStatusChanged.connect(self._status)
        self.player.errorOccurred.connect(lambda *_: self._show_msg("PREVIEW WON'T PLAY HERE"))
        self.hide_timer = QTimer(self, singleShot=True, interval=180)   # tiny grace so moving between tags doesn't flicker
        self.hide_timer.timeout.connect(self._hide_now)

    def _restyle(self):
        self.setStyleSheet(f"PreviewPopup {{ background: #000; border: 2px solid {theme.FG}; }}")
        self.msg.setStyleSheet(f"color: {theme.FG_DIM}; background: {theme.LCD_BG}; font-family: '{theme.LCD_FONT}'; "
                               f"font-size: {theme.fpx('lcd', 9)}px;")
        self.caption.setStyleSheet(f"color: {theme.FG}; font-family: '{theme.BODY_FONT}'; "
                                   f"font-size: {max(8, theme.fpx('body', 10))}px; padding: 0 2px;")

    def _show_msg(self, text):
        self.msg.setText(text)
        self.stack.setCurrentWidget(self.msg)

    def show_for(self, key, info, anchor: QPoint, label: str):
        """Preview `info` (None = still being looked up) next to `anchor`."""
        self.hide_timer.stop()
        self._restyle()
        if key != self.key:
            self.key = key
            self.player.stop()
            self.player.setSource(QUrl())
            self.caption.setText(QFontMetrics(self.caption.font()).elidedText(label, Qt.ElideRight, self.W))
            self._show_msg("FINDING VIDEO…")
            if info is not None:
                self._play(info)
        self._place(anchor)
        self.show()
        self.raise_()

    def show_paused(self, key, anchor: QPoint, label: str):
        """This video is downloading right now: say so instead of using its bandwidth for a preview."""
        self.hide_timer.stop()
        self._restyle()
        self.key = key
        self.player.stop()
        self.player.setSource(QUrl())
        self.caption.setText(QFontMetrics(self.caption.font()).elidedText(label, Qt.ElideRight, self.W))
        self._show_msg("PREVIEW PAUSED\nWHILE THIS ONE DOWNLOADS")
        self._place(anchor)
        self.show()
        self.raise_()

    def update_info(self, key, info, label: str):
        """A video finished resolving: if it's the one on show, start playing it."""
        if key == self.key and self.isVisible():
            self.caption.setText(QFontMetrics(self.caption.font()).elidedText(label, Qt.ElideRight, self.W))
            self._play(info)

    def _play(self, info):
        import preview_proxy
        if not info or not info.player_url:
            self._show_msg("NO PREVIEW FOR THIS ONE")
            return
        self._seek_to = (info.duration or 0) * 0.10          # skip past intros / slates
        self._show_msg("LOADING…")
        self.player.setSource(QUrl(preview_proxy.wrap(info.player_url, info.player_headers)))
        self.player.play()

    def _status(self, st):
        if st in (QMediaPlayer.LoadedMedia, QMediaPlayer.BufferedMedia):
            if self._seek_to > 1:
                self.player.setPosition(int(self._seek_to * 1000))
                self._seek_to = 0
            self.stack.setCurrentWidget(self.video)
        elif st == QMediaPlayer.InvalidMedia:
            self._show_msg("PREVIEW WON'T PLAY HERE")

    def _place(self, anchor: QPoint):
        self.adjustSize()
        scr = (QApplication.screenAt(anchor) or QApplication.primaryScreen()).availableGeometry()
        x, y = anchor.x(), anchor.y()
        if x + self.width() > scr.right():                    # no room on the right: go left of the list
            x = max(scr.left(), x - self.width() - 400)
        y = max(scr.top(), min(y, scr.bottom() - self.height()))
        self.move(x, y)

    def hide_soon(self):
        self.hide_timer.start()

    def _hide_now(self):
        self.player.stop()
        self.player.setSource(QUrl())
        self.key = None
        self.hide()
