"""The TRANSCRIPT pop-out: search what's said in a video, and pick the cut by highlighting the words.

Opened from [02] CUT. Captions are only fetched when this window opens, so Hunter is no slower when
you don't use it.
"""
from __future__ import annotations

import bisect

from PySide6.QtCore import QEvent, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QTextCharFormat, QTextCursor
from PySide6.QtWidgets import (QComboBox, QHBoxLayout, QLabel, QLineEdit, QListWidget, QListWidgetItem,
                               QPlainTextEdit, QSplitter, QTextEdit, QVBoxLayout, QWidget)

import captions as cap

PARAGRAPH_GAP = 30.0          # start a new timestamped paragraph about every 30 s of speech


def _clock(t: float) -> str:
    t = int(t)
    h, m, s = t // 3600, t // 60 % 60, t % 60
    return f"{h}:{m:02}:{s:02}" if h else f"{m}:{s:02}"


class TranscriptWindow(QWidget):
    seekRequested = Signal(float)              # play from here
    sectionChosen = Signal(float, float)       # highlighted words -> cut from start to end
    trackWanted = Signal(object)               # cap.Track the user picked (the main window fetches it)

    def __init__(self, parent=None):
        super().__init__(parent, Qt.Window)
        self.setWindowTitle("Hunter — Transcript")
        self.setObjectName("transcriptwin")
        self.resize(560, 720)
        self.cues: list[cap.Cue] = []
        self._spans: list[tuple[int, int]] = []          # character range of each cue in the text
        self._starts: list[int] = []
        self._current = -1
        self._tracks: list[cap.Track] = []

        lay = QVBoxLayout(self)
        lay.setContentsMargins(10, 10, 10, 10)
        top = QHBoxLayout()
        top.addWidget(QLabel("LANGUAGE"))
        self.lang_cb = QComboBox()
        self.lang_cb.setMinimumWidth(220)
        self.lang_cb.activated.connect(self._lang_picked)
        top.addWidget(self.lang_cb)
        top.addStretch(1)
        self.status = QLabel("")
        top.addWidget(self.status)
        lay.addLayout(top)

        srow = QHBoxLayout()
        self.search = QLineEdit(placeholderText="search what's said…  (Enter = next match)")
        self.search.setClearButtonEnabled(True)
        self.search.textChanged.connect(lambda: self._search_timer.start())
        self.search.returnPressed.connect(self._next_hit)
        srow.addWidget(self.search, 1)
        self.count = QLabel("")
        srow.addWidget(self.count)
        lay.addLayout(srow)
        self._search_timer = QTimer(self, singleShot=True, interval=180)
        self._search_timer.timeout.connect(self._run_search)

        split = QSplitter(Qt.Vertical)
        self.results = QListWidget()
        self.results.setVisible(False)
        self.results.itemClicked.connect(self._hit_clicked)
        self.results.itemActivated.connect(self._hit_clicked)
        split.addWidget(self.results)
        self.text = QPlainTextEdit(readOnly=True)
        self.text.setTextInteractionFlags(Qt.TextSelectableByMouse | Qt.TextSelectableByKeyboard)
        self.text.viewport().installEventFilter(self)
        self.text.installEventFilter(self)
        split.addWidget(self.text)
        split.setStretchFactor(0, 1)
        split.setStretchFactor(1, 3)
        lay.addWidget(split, 1)

        self.hint = QLabel("highlight words to cut exactly that part · click a line to play from it")
        self.hint.setObjectName("dim")
        self.hint.setWordWrap(True)
        lay.addWidget(self.hint)
        self._hits: list[cap.Hit] = []
        self._hit_i = -1

    # ---------------------------------------------------------------- filling in
    def show_message(self, msg: str):
        self.status.setText(msg)

    def set_tracks(self, tracks: list[cap.Track], chosen: cap.Track | None):
        self._tracks = list(tracks)
        self.lang_cb.blockSignals(True)
        self.lang_cb.clear()
        for t in tracks:
            self.lang_cb.addItem(t.label)
        if chosen in tracks:
            self.lang_cb.setCurrentIndex(tracks.index(chosen))
        self.lang_cb.setEnabled(bool(tracks))
        self.lang_cb.blockSignals(False)

    def clear(self, msg: str = ""):
        self.cues, self._spans, self._starts, self._current = [], [], [], -1
        self.text.setPlainText("")
        self.results.clear()
        self.results.setVisible(False)
        self.count.setText("")
        self.status.setText(msg)

    def set_cues(self, cues: list[cap.Cue]):
        """Lay the captions out as paragraphs with a timestamp, remembering where each line sits."""
        parts, spans, pos, para_start = [], [], 0, None
        for c in cues:
            if para_start is None or c.start - para_start >= PARAGRAPH_GAP:
                head = ("\n\n" if parts else "") + f"[{_clock(c.start)}]  "
                parts.append(head)
                pos += len(head)
                para_start = c.start
            elif parts:
                parts.append(" ")
                pos += 1
            spans.append((pos, pos + len(c.text)))
            parts.append(c.text)
            pos += len(c.text)
        self.cues, self._spans = cues, spans
        self._starts = [s for s, _ in spans]
        self._current = -1
        self.text.setPlainText("".join(parts))
        self.status.setText(f"{len(cues)} lines")
        self._run_search()

    # ---------------------------------------------------------------- where's what
    def _cue_at_char(self, pos: int) -> int:
        i = bisect.bisect_right(self._starts, pos) - 1
        return max(0, min(i, len(self.cues) - 1))

    def _select_cues(self, first: int, last: int, scroll=True):
        cur = self.text.textCursor()
        cur.setPosition(self._spans[first][0])
        cur.setPosition(self._spans[last][1], QTextCursor.KeepAnchor)
        self.text.blockSignals(True)
        self.text.setTextCursor(cur)
        self.text.blockSignals(False)
        if scroll:
            self.text.centerCursor()

    def set_position(self, t: float):
        """Shade the line being spoken at time t (called as the player plays)."""
        if not self.cues or not self.isVisible():
            return
        i = self._bsearch(t)
        if i == self._current:
            return
        self._current = i
        sels = []
        if 0 <= i < len(self.cues) and t <= self.cues[i].end + 1.0:
            s = QTextEdit.ExtraSelection()
            fmt = QTextCharFormat()
            fmt.setBackground(QColor(255, 255, 255, 38))
            s.format = fmt
            cur = self.text.textCursor()
            cur.setPosition(self._spans[i][0])
            cur.setPosition(self._spans[i][1], QTextCursor.KeepAnchor)
            s.cursor = cur
            sels.append(s)
        self.text.setExtraSelections(sels)

    def _bsearch(self, t):
        lo, hi = 0, len(self.cues)
        while lo < hi:
            mid = (lo + hi) // 2
            if self.cues[mid].start <= t:
                lo = mid + 1
            else:
                hi = mid
        return lo - 1

    # ---------------------------------------------------------------- highlighting = cutting
    def eventFilter(self, obj, ev):
        if ev.type() == QEvent.MouseButtonRelease and obj is self.text.viewport():
            QTimer.singleShot(0, self._after_click)
        elif ev.type() == QEvent.KeyRelease and obj is self.text and ev.modifiers() & Qt.ShiftModifier:
            QTimer.singleShot(0, self._selection_to_cut)
        return False

    def _after_click(self):
        if not self.cues:
            return
        cur = self.text.textCursor()
        if cur.hasSelection():
            self._selection_to_cut()
        else:
            i = self._cue_at_char(cur.position())
            self.seekRequested.emit(self.cues[i].start)

    def _selection_to_cut(self):
        cur = self.text.textCursor()
        if not self.cues or not cur.hasSelection():
            return
        first = self._cue_at_char(cur.selectionStart())
        # the selection's end sits just after its last character
        last = self._cue_at_char(max(cur.selectionStart(), cur.selectionEnd() - 1))
        if self._spans[first][1] <= cur.selectionStart() and first < last:
            first += 1                     # started in the gap/timestamp before a line
        start, end = self.cues[first].start, self.cues[last].end
        self.sectionChosen.emit(start, end)
        self.status.setText(f"cut set: {_clock(start)} – {_clock(end)}")

    # ---------------------------------------------------------------- searching
    def _run_search(self):
        q = self.search.text().strip()
        self._hits = cap.search(self.cues, q) if q else []
        self._hit_i = -1
        self.results.clear()
        self.results.setVisible(bool(q))
        if not q:
            self.count.setText("")
            return
        self.count.setText(f"{len(self._hits)} found" if self._hits else "not said")
        for h in self._hits:
            item = QListWidgetItem(f"{_clock(h.start):>8}   …{h.before}{h.match.upper()}{h.after}…")
            item.setToolTip(f"{h.before}{h.match}{h.after}")
            self.results.addItem(item)

    def _hit_clicked(self, item):
        self._go_to_hit(self.results.row(item))

    def _next_hit(self):
        if self._hits:
            self._go_to_hit((self._hit_i + 1) % len(self._hits))

    def _go_to_hit(self, i: int):
        if not 0 <= i < len(self._hits):
            return
        self._hit_i = i
        h = self._hits[i]
        self.results.setCurrentRow(i)
        first = next((k for k, c in enumerate(self.cues) if c.start >= h.start - 1e-6), 0)
        last = next((k for k in range(first, len(self.cues)) if self.cues[k].end >= h.end - 1e-6), first)
        self._select_cues(first, last)
        self.seekRequested.emit(h.start)

    def _lang_picked(self, i: int):
        if 0 <= i < len(self._tracks):
            self.trackWanted.emit(self._tracks[i])
