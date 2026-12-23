"""APPEARANCE window: background picture, font size, text and display colours. Changes apply live."""
from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QColor, QFont, QKeySequence
from PySide6.QtWidgets import (QColorDialog, QDialog, QFileDialog, QFontComboBox, QGridLayout, QHBoxLayout, QLabel, QLayout,
                               QKeySequenceEdit, QMessageBox, QPushButton, QSlider, QSpinBox, QVBoxLayout, QWidget)

import header_picker
import keybinds
import theme

FONT_KEYS = tuple(f"font_{r}" for r in theme.ROLES)
SCALE_KEYS = ("scale_head", "scale_body", "scale_lcd")
KEYS = ("ui_text", "ui_display", "ui_scale", *FONT_KEYS, *SCALE_KEYS, "tx_px", "tx_line")


def load_look(settings):
    """Read saved look settings into the theme (call before building any widgets)."""
    try:
        scale = float(settings.value("ui_scale", 1.0) or 1.0)
    except (TypeError, ValueError):
        scale = 1.0
    theme.configure(settings.value("ui_text") or theme.DEFAULT_TEXT,
                    settings.value("ui_display") or theme.DEFAULT_FG, scale)
    theme.configure_fonts({r: settings.value(f"font_{r}", "") for r in theme.ROLES},
                          {r: settings.value(f"scale_{r}", 1.0) for r in ("head", "body", "lcd")},
                          settings.value("tx_px", 15), settings.value("tx_line", 1.35))
    try:
        theme.HEADER_OFFSET = float(settings.value("header_offset", 0.0) or 0.0)
    except (TypeError, ValueError):
        theme.HEADER_OFFSET = 0.0


class SettingsDialog(QDialog):
    def __init__(self, window, settings, apply_cb):
        super().__init__(window)
        self.setWindowTitle("HUNTER :: PREFERENCES")
        self.window_ = window
        self.settings = settings
        self.apply_cb = apply_cb             # re-skins the whole app

        def head(text):
            lbl = QLabel(text)
            lbl.setObjectName("title")
            return lbl

        lay = QVBoxLayout(self)
        lay.setSpacing(10)
        lay.setSizeConstraint(QLayout.SetMinimumSize)     # the window always grows to fit what's showing
        lay.addStrut(540)                                  # ...and stays at least this wide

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
        self._apply_timer = QTimer(self, singleShot=True, interval=300)   # changes settle, then re-skin once
        self._apply_timer.timeout.connect(self._apply)
        g = QGridLayout()
        g.setHorizontalSpacing(10)
        g.setVerticalSpacing(6)

        # Overall size: slider for quick changes, number box for exact ones (1% steps).
        g.addWidget(QLabel("OVERALL SIZE"), 0, 0)
        self.size = QSlider(Qt.Horizontal)
        self.size.setRange(50, 250)
        self.size.setSingleStep(1)
        self.size.setPageStep(10)
        self.size.setValue(round(theme.FONT_SCALE * 100))
        self.size_spin = self._spin(50, 250, "%", self.size.value(), "Everything at once")
        self.size.valueChanged.connect(self._size_moved)
        self.size.sliderReleased.connect(self._apply_size)
        self.size_spin.valueChanged.connect(lambda v: self.size.value() != v and self.size.setValue(v))
        g.addWidget(self.size, 0, 1)
        g.addWidget(self.size_spin, 0, 2)

        lay.addLayout(g)

        # Everything finer sits in a fold-out, closed unless you open it (remembered).
        open_ = self.settings.value("appearance_more", False, type=bool)
        self.more_btn = QPushButton()
        self.more_btn.setCheckable(True)
        self.more_btn.setChecked(open_)
        self.more_btn.setToolTip("A font and size for each kind of text, transcript spacing, and adding fonts")
        self.more_btn.setStyleSheet("text-align: left; padding-left: 12px;")
        self.more_box = QWidget()
        gm = QGridLayout(self.more_box)
        gm.setContentsMargins(12, 0, 0, 0)
        gm.setHorizontalSpacing(10)
        gm.setVerticalSpacing(6)

        hdr_font, hdr_size = QLabel("FONT"), QLabel("SIZE")
        for h in (hdr_font, hdr_size):
            h.setObjectName("dim")
        gm.addWidget(hdr_font, 1, 1)
        gm.addWidget(hdr_size, 1, 2)

        # One row per kind of text: any installed font (or one you add), and its own size.
        self.font_cb, self.font_size = {}, {}
        kinds = (("head", "HEADINGS & BUTTONS", "Section titles, buttons, notices"),
                 ("body", "LABELS", "Labels, options and plain text"),
                 ("lcd", "DISPLAYS", "The green screens: link box, lists, menus"),
                 ("tx", "TRANSCRIPT", "The TRANSCRIPT window's text (long reading)"))
        for i, (role, name, tip) in enumerate(kinds, start=2):
            lbl = QLabel(name)
            lbl.setToolTip(tip)
            gm.addWidget(lbl, i, 0)
            cb = QFontComboBox()
            cb.setToolTip(tip + ": pick any font on this computer, or add one with ADD A FONT FILE…")
            cb.setCurrentFont(QFont(self._font_now(role)))
            cb.currentFontChanged.connect(lambda f, r=role: self._font_picked(r, f.family()))
            gm.addWidget(cb, i, 1)
            if role == "tx":
                sp = self._spin(8, 60, " px", theme.TX_PX, "Transcript text size in pixels")
                sp.valueChanged.connect(lambda v: self._set("tx_px", v))
            else:
                sp = self._spin(50, 300, "%", round(theme.ROLE_SCALE[role] * 100),
                                f"{name.title()} size, on top of the overall size")
                sp.valueChanged.connect(lambda v, r=role: self._set(f"scale_{r}", v / 100))
            gm.addWidget(sp, i, 2)
            d = QPushButton("DEFAULT")
            d.setToolTip("Back to Hunter's own font and size for this")
            d.clicked.connect(lambda _=False, r=role: self._default_font(r))
            gm.addWidget(d, i, 3)
            self.font_cb[role], self.font_size[role] = cb, sp

        gm.addWidget(QLabel("TRANSCRIPT SPACING"), 6, 0)
        self.tx_line = self._spin(100, 250, "%", round(theme.TX_LINE * 100), "Space between transcript lines")
        self.tx_line.valueChanged.connect(lambda v: self._set("tx_line", v / 100))
        gm.addWidget(self.tx_line, 6, 2)
        add = QPushButton("ADD A FONT FILE…")
        add.setToolTip("Use a font that isn't installed: pick a .ttf or .otf file. Hunter keeps its own copy.")
        add.clicked.connect(self._add_font_file)
        gm.addWidget(add, 7, 1, Qt.AlignLeft)
        more = QLabel("fonts on this computer are all listed; add others from a file")
        more.setObjectName("dim")
        more.setWordWrap(True)
        gm.addWidget(more, 8, 1, 1, 3)

        self.sample = QLabel()
        self.sample.setMinimumHeight(40)
        self.sample.setWordWrap(True)
        gm.addWidget(self.sample, 9, 0, 1, 4)
        self._sample_role = "tx"
        self.more_btn.toggled.connect(self._show_more)
        self._show_more(open_)

        g = QGridLayout()
        g.setHorizontalSpacing(10)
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
        lay.addWidget(self.more_btn)
        lay.addWidget(self.more_box)

        # Keyboard shortcuts --------------------------------------------------------
        lay.addWidget(head("KEYBOARD"))
        open_k = self.settings.value("appearance_keys", False, type=bool)
        self.keys_btn = QPushButton()
        self.keys_btn.setCheckable(True)
        self.keys_btn.setChecked(open_k)
        self.keys_btn.setToolTip("Change the keys for copying clips, the link box and the CUT player")
        self.keys_btn.setStyleSheet("text-align: left; padding-left: 12px;")
        self.keys_box = QWidget()
        gk = QGridLayout(self.keys_box)
        gk.setContentsMargins(12, 0, 0, 0)
        gk.setHorizontalSpacing(10)
        gk.setVerticalSpacing(5)
        self.key_edits = {}
        for i, (action, label, default) in enumerate(keybinds.ACTIONS):
            gk.addWidget(QLabel(label), i, 0)
            ed = QKeySequenceEdit(QKeySequence(keybinds.key_for(self.settings, action)))
            ed.setMaximumSequenceLength(1)
            ed.setToolTip(f"Click, then press the keys you want. Default: {keybinds.pretty(default)}")
            ed.setMinimumWidth(150)
            ed.editingFinished.connect(lambda a=action, e=ed: self._key_typed(a, e))
            gk.addWidget(ed, i, 1)
            clear = QPushButton("NONE")
            clear.setToolTip("No shortcut for this")
            clear.clicked.connect(lambda _=False, a=action: self._set_key(a, ""))
            gk.addWidget(clear, i, 2)
            d = QPushButton("DEFAULT")
            d.setToolTip(f"Back to {keybinds.pretty(default)}")
            d.clicked.connect(lambda _=False, a=action: self._set_key(a, None))
            gk.addWidget(d, i, 3)
            self.key_edits[action] = ed
        n = len(keybinds.ACTIONS)
        self.keys_msg = QLabel("click a box and press the new keys · COPY CLIP only copies a clip when one is "
                               "selected in the download list and no text is selected")
        self.keys_msg.setObjectName("dim")
        self.keys_msg.setWordWrap(True)
        gk.addWidget(self.keys_msg, n, 0, 1, 4)
        reset_k = QPushButton("RESET SHORTCUTS")
        reset_k.clicked.connect(self._reset_keys)
        gk.addWidget(reset_k, n + 1, 0, 1, 2, Qt.AlignLeft)
        gk.setColumnStretch(1, 1)
        lay.addWidget(self.keys_btn)
        lay.addWidget(self.keys_box)
        self.keys_btn.toggled.connect(self._show_keys)
        self._show_keys(open_k)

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
        self.size_spin.blockSignals(True)
        self.size_spin.setValue(self.size.value())
        self.size_spin.blockSignals(False)
        self._show_sample(self._sample_role)
        for btn, col in ((self.text_btn, theme.TEXT), (self.disp_btn, theme.FG)):
            q = QColor(col)
            ink = "#000" if q.lightness() > 140 else "#fff"
            btn.setText(col.upper())
            btn.setStyleSheet(f"QPushButton {{ background: {col}; color: {ink}; border: 2px solid #111; }}")

    # ---------------------------------------------------------------- fonts
    # ---------------------------------------------------------------- shortcuts
    def _show_keys(self, on: bool):
        self.keys_btn.setText(("[-] " if on else "[+] ") + "KEYBOARD SHORTCUTS")
        self.keys_box.setVisible(on)
        self.settings.setValue("appearance_keys", on)
        self.adjustSize()

    def _key_typed(self, action, ed):
        keys = ed.keySequence().toString(QKeySequence.PortableText)
        self._set_key(action, keys)

    def _set_key(self, action, keys):
        """keys: the new shortcut, "" for none, None for the default."""
        want = keybinds.DEFAULTS[action] if keys is None else keys
        other = keybinds.clash(self.settings, action, want)
        ed = self.key_edits[action]
        if other:
            self.keys_msg.setText(f"{keybinds.pretty(want)} is already {other}: pick other keys, or change that one first.")
            ed.blockSignals(True)
            ed.setKeySequence(QKeySequence(keybinds.key_for(self.settings, action)))
            ed.blockSignals(False)
            return
        if keys is None:
            self.settings.remove(f"key_{action}")
        else:
            self.settings.setValue(f"key_{action}", keys)
        ed.blockSignals(True)
        ed.setKeySequence(QKeySequence(keybinds.key_for(self.settings, action)))
        ed.blockSignals(False)
        self.keys_msg.setText(f"{keybinds.LABELS[action]}: {keybinds.pretty(keybinds.key_for(self.settings, action))}")
        self._keys_changed()

    def _reset_keys(self):
        for action, _l, _d in keybinds.ACTIONS:
            self.settings.remove(f"key_{action}")
            ed = self.key_edits[action]
            ed.blockSignals(True)
            ed.setKeySequence(QKeySequence(keybinds.DEFAULTS[action]))
            ed.blockSignals(False)
        self.keys_msg.setText("shortcuts are back to the defaults")
        self._keys_changed()

    def _keys_changed(self):
        fn = getattr(self.parent(), "apply_keys", None)
        if fn:
            fn()

    def _show_more(self, on: bool):
        self.more_btn.setText(("[-] " if on else "[+] ") + "FONTS && FINE-TUNING")       # "&&" shows a plain "&" on a button
        self.more_box.setVisible(on)
        self.settings.setValue("appearance_more", on)
        self.adjustSize()

    def _spin(self, lo, hi, suffix, value, tip):
        sp = QSpinBox()
        sp.setRange(lo, hi)
        sp.setSuffix(suffix)
        sp.setValue(int(value))
        sp.setToolTip(tip + " (type a number, or use the arrows / mouse wheel)")
        sp.setKeyboardTracking(False)            # typing "120" applies 120, not 1, 12, then 120
        sp.setMinimumWidth(82)
        return sp

    @staticmethod
    def _font_now(role):
        return {"head": theme.HEAD_FONT, "body": theme.BODY_FONT, "lcd": theme.LCD_FONT, "tx": theme.TX_FONT}[role]

    def _set(self, key, value):
        self.settings.setValue(key, value)
        role = {"tx_px": "tx", "tx_line": "tx"}.get(key, key.replace("scale_", ""))
        self._sample_role = role if role in theme.ROLES else self._sample_role
        self._apply_timer.start()

    def _font_picked(self, role, family):
        if family == self._font_now(role):
            return
        self._set(f"font_{role}", family)

    def _default_font(self, role):
        self.settings.remove(f"font_{role}")
        self.settings.remove("tx_px" if role == "tx" else f"scale_{role}")
        if role == "tx":
            self.settings.remove("tx_line")
        self._sample_role = role
        self._apply()
        cb, sp = self.font_cb[role], self.font_size[role]
        cb.blockSignals(True)
        cb.setCurrentFont(QFont(self._font_now(role)))
        cb.blockSignals(False)
        sp.blockSignals(True)
        sp.setValue(theme.TX_PX if role == "tx" else 100)
        sp.blockSignals(False)
        if role == "tx":
            self.tx_line.blockSignals(True)
            self.tx_line.setValue(round(theme.TX_LINE * 100))
            self.tx_line.blockSignals(False)

    def _add_font_file(self):
        path, _ = QFileDialog.getOpenFileName(self, "Add a font", str(Path.home()), "Fonts (*.ttf *.otf *.ttc)")
        if not path:
            return
        fams = theme.add_font_file(path)
        if not fams:
            QMessageBox.warning(self, "ADD A FONT", "That file couldn't be read as a font.")
            return
        for cb in self.font_cb.values():           # refresh the lists so the new font shows up
            cur = cb.currentFont()
            cb.blockSignals(True)
            cb.setWritingSystem(cb.writingSystem())
            cb.setCurrentFont(cur)
            cb.blockSignals(False)
        QMessageBox.information(self, "ADD A FONT", f"Added \"{fams[0]}\". Pick it from any of the FONT lists.")

    def _show_sample(self, role):
        """A line of text in the font and size of whatever you last changed."""
        fam = self._font_now(role).replace("'", "")
        if role == "tx":
            px, col, bg = theme.TX_PX, theme.TEXT, theme.LCD_BG
            text = "[0:12]  Ashburn, Virginia handles a huge share of the world's internet traffic."
        else:
            base = {"head": 14, "body": 11, "lcd": 10}[role]
            px = theme.fpx(role, base)
            col, bg = (theme.FG, theme.LCD_BG) if role == "lcd" else (theme.TEXT, "transparent")
            text = {"head": "HUNT  ·  COPY  ·  TRANSCRIPT", "body": "Frame-accurate cuts · also save subtitles",
                    "lcd": "https://www.youtube.com/watch?v=dQw4w9WgXcQ  1080p"}[role]
        self.sample.setText(text)
        self.sample.setMinimumHeight(px * 3 + 16)       # room for two wrapped lines at this size
        self.sample.updateGeometry()
        self.more_box.layout().invalidate()                # make the fold-out re-measure, then the window
        self.more_box.adjustSize()
        self.layout().activate()
        self.adjustSize()
        self.sample.setStyleSheet(f"font-family: '{fam}'; font-size: {px}px; color: {col}; background: {bg}; "
                                  "padding: 6px; border: 1px solid #333;")

    def _size_moved(self, v):
        self.size_spin.blockSignals(True)
        self.size_spin.setValue(v)
        self.size_spin.blockSignals(False)
        if not self.size.isSliderDown():          # keyboard / click on the track / number box: apply right away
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
        for role, cb in self.font_cb.items():       # show the defaults again
            cb.blockSignals(True)
            cb.setCurrentFont(QFont(self._font_now(role)))
            cb.blockSignals(False)
        for role, sp in self.font_size.items():
            sp.blockSignals(True)
            sp.setValue(theme.TX_PX if role == "tx" else 100)
            sp.blockSignals(False)
        self.tx_line.blockSignals(True)
        self.tx_line.setValue(round(theme.TX_LINE * 100))
        self.tx_line.blockSignals(False)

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
        self._apply_timer.stop()
        load_look(self.settings)
        self.apply_cb()
        self._refresh()
        self.adjustSize()
