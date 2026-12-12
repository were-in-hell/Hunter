"""APPEARANCE window: background picture, font size, text and display colours. Changes apply live."""
from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (QColorDialog, QDialog, QGridLayout, QHBoxLayout, QLabel, QPushButton,
                               QSlider, QVBoxLayout)

import header_picker
import theme

KEYS = ("ui_text", "ui_display", "ui_scale")


def load_look(settings):
    """Read saved look settings into the theme (call before building any widgets)."""
    try:
        scale = float(settings.value("ui_scale", 1.0) or 1.0)
    except (TypeError, ValueError):
        scale = 1.0
    theme.configure(settings.value("ui_text") or theme.DEFAULT_TEXT,
                    settings.value("ui_display") or theme.DEFAULT_FG, scale)
    try:
        theme.HEADER_OFFSET = float(settings.value("header_offset", 0.0) or 0.0)
    except (TypeError, ValueError):
        theme.HEADER_OFFSET = 0.0


class SettingsDialog(QDialog):
    def __init__(self, window, settings, apply_cb):
        super().__init__(window)
        self.setWindowTitle("HUNTER :: APPEARANCE")
        self.window_ = window
        self.settings = settings
        self.apply_cb = apply_cb             # re-skins the whole app

        def head(text):
            lbl = QLabel(text)
            lbl.setObjectName("title")
            return lbl

        lay = QVBoxLayout(self)
        lay.setSpacing(10)

        # Background ----------------------------------------------------------
        lay.addWidget(head("BACKGROUND"))
        self.bg_lbl = QLabel()
        self.bg_lbl.setObjectName("dim")
        lay.addWidget(self.bg_lbl)
        self.bg_lbl.setWordWrap(True)
        bg = QHBoxLayout()
        choose = QPushButton("CHOOSE HEADER…")
        choose.setToolTip("Pick a snow-wolves photo from Wikimedia Commons")
        choose.clicked.connect(self._pick_bg)
        reset_bg = QPushButton("DEFAULT WOLVES")
        reset_bg.clicked.connect(self._reset_bg)
        bg.addWidget(choose)
        bg.addWidget(reset_bg)
        bg.addStretch(1)
        lay.addLayout(bg)
        pos = QHBoxLayout()
        pos.addWidget(QLabel("HEADER POSITION"))
        self.pos = QSlider(Qt.Horizontal)
        self.pos.setRange(0, 100)
        self.pos.setToolTip("Slide to move the photo up or down so the wolves sit in the header")
        self.pos.setValue(round(theme.HEADER_OFFSET * 100))
        self.pos.valueChanged.connect(self._move_header)
        pos.addWidget(QLabel("TOP"))
        pos.addWidget(self.pos, 1)
        pos.addWidget(QLabel("BOTTOM"))
        lay.addLayout(pos)

        # Text ------------------------------------------------------------------
        lay.addWidget(head("TEXT"))
        g = QGridLayout()
        g.setHorizontalSpacing(10)
        g.addWidget(QLabel("FONT SIZE"), 0, 0)
        self.size = QSlider(Qt.Horizontal)
        self.size.setRange(70, 200)
        self.size.setSingleStep(5)
        self.size.setPageStep(10)
        self.size.setValue(round(theme.FONT_SCALE * 100))
        self.size_lbl = QLabel()
        self.size.valueChanged.connect(self._size_moved)
        self.size.sliderReleased.connect(self._apply_size)
        g.addWidget(self.size, 0, 1)
        g.addWidget(self.size_lbl, 0, 2)

        g.addWidget(QLabel("TEXT COLOUR"), 1, 0)
        self.text_btn = QPushButton()
        self.text_btn.setToolTip("Labels and plain text")
        self.text_btn.clicked.connect(lambda: self._pick_colour("ui_text", theme.TEXT, "Text colour"))
        g.addWidget(self.text_btn, 1, 1, 1, 2)

        g.addWidget(QLabel("DISPLAY COLOUR"), 2, 0)
        self.disp_btn = QPushButton()
        self.disp_btn.setToolTip("The LCD screens: fields, lists, progress bars, speed graph")
        self.disp_btn.clicked.connect(lambda: self._pick_colour("ui_display", theme.FG, "Display colour"))
        g.addWidget(self.disp_btn, 2, 1, 1, 2)
        g.setColumnStretch(1, 1)
        lay.addLayout(g)

        # Buttons -----------------------------------------------------------------
        row = QHBoxLayout()
        reset = QPushButton("RESET TEXT")
        reset.setObjectName("danger")
        reset.clicked.connect(self._reset_text)
        close = QPushButton("DONE")
        close.setObjectName("primary")
        close.clicked.connect(self.accept)
        row.addWidget(reset)
        row.addStretch(1)
        row.addWidget(close)
        lay.addLayout(row)
        self.setMinimumWidth(560)
        self._refresh()

    # ------------------------------------------------------------------
    def _refresh(self):
        p = theme.header_image_path()
        cr = header_picker.current_credit()
        if p.parent == theme.ASSETS:
            txt = "now showing: default wolves — \"Timber Wolves Fighting\" by Martin Cathrae (CC BY-SA 2.0)"
        elif cr:
            txt = f"now showing: \"{cr['name']}\" by {cr['author']} ({cr['license']}) — from wikimedia commons"
        else:
            txt = "now showing: your own image"
        self.bg_lbl.setText(txt)
        self.bg_lbl.setToolTip(cr["page"] if cr and p.parent != theme.ASSETS else "")
        self.size_lbl.setText(f"{self.size.value()}%")
        for btn, col in ((self.text_btn, theme.TEXT), (self.disp_btn, theme.FG)):
            q = QColor(col)
            ink = "#000" if q.lightness() > 140 else "#fff"
            btn.setText(col.upper())
            btn.setStyleSheet(f"QPushButton {{ background: {col}; color: {ink}; border: 2px solid #111; }}")

    def _size_moved(self, v):
        self.size_lbl.setText(f"{v}%")
        if not self.size.isSliderDown():          # keyboard / click on the track: apply right away
            self._apply_size()

    def _apply_size(self):
        self.settings.setValue("ui_scale", self.size.value() / 100)
        self._apply()

    def _pick_colour(self, key, current, title):
        c = QColorDialog.getColor(QColor(current), self, title)
        if c.isValid():
            self.settings.setValue(key, c.name())
            self._apply()

    def _reset_text(self):
        for k in KEYS:
            self.settings.remove(k)
        self.size.blockSignals(True)
        self.size.setValue(100)
        self.size.blockSignals(False)
        self._apply()

    def _pick_bg(self):
        dlg = header_picker.HeaderPicker(self)
        if dlg.exec():
            self.pos.setValue(35)                    # most photos have their subject a bit below the top
            self._move_header(35)
            self.window_.backdrop.reload_header()
            self._refresh()

    def _reset_bg(self):
        theme.reset_header_image()
        header_picker.clear_credit()
        self.pos.setValue(0)
        self._move_header(0)
        self.window_.backdrop.reload_header()
        self._refresh()

    def _move_header(self, v):
        theme.HEADER_OFFSET = v / 100
        self.settings.setValue("header_offset", theme.HEADER_OFFSET)
        self.window_.backdrop.reload_header()

    def _apply(self):
        load_look(self.settings)
        self.apply_cb()
        self._refresh()
        self.adjustSize()
