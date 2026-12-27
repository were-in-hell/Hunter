"""Hunter — download whole videos or just the parts you need, straight into Premiere Pro."""
from __future__ import annotations

import json
import struct
import subprocess
import sys
import time
import traceback
import urllib.request
from pathlib import Path

import hunter_boot
import perf

hunter_boot.wait_for_update()          # a site-support update from last close still installing? wait for it
try:
    from PySide6.QtCore import (QByteArray, QEvent, QMimeData, QObject, QPoint, QPointF, QRunnable, QSettings, QSize, Qt, QThreadPool,
                                QTimer, QUrl, Signal)
    from PySide6.QtGui import QColor, QCursor, QDesktopServices, QIcon, QImage, QKeySequence, QPalette, QPixmap, QShortcut
    from PySide6.QtWidgets import (QAbstractItemView, QApplication, QBoxLayout, QButtonGroup, QCheckBox, QComboBox, QFileDialog,
                                   QFrame, QGraphicsDropShadowEffect, QGridLayout, QGroupBox, QHBoxLayout, QInputDialog, QLabel, QLineEdit, QPlainTextEdit, QTextEdit,
                                   QListWidget, QListWidgetItem, QMainWindow, QMenu, QMessageBox, QProgressDialog, QPushButton,
                                   QRadioButton, QScrollArea, QVBoxLayout, QWidget)

    import premiere_link as link
    import resolve_link as rlink
    import settings_dialog
    import preview_proxy
    from preview_popup import AltCombo, HoverTag, PreviewPopup
    import slice_core as core
    import theme
    from jobs import JOB_ROLE, Job, JobDelegate, JobHeader
    from player import PlayerPanel
    from timeline import RangeTimeline
except Exception as _boot_error:  # noqa: BLE001 - a damaged install must say so, not silently not open
    hunter_boot.startup_failed(_boot_error)
    raise SystemExit(1)

import importlib.util


class _LazySniffer:
    """The page sniffer needs Qt's built-in web browser, which is big. Load it the first time it's
    actually used instead of at every launch (noticeably quicker start and less memory on older Macs)."""
    _mod = None

    @property
    def AVAILABLE(self) -> bool:
        if self._mod is not None:
            return self._mod.AVAILABLE
        try:
            return importlib.util.find_spec("PySide6.QtWebEngineWidgets") is not None
        except (ImportError, ValueError):
            return False

    def __getattr__(self, name):
        if _LazySniffer._mod is None:
            import sniffer as _s
            _LazySniffer._mod = _s
        return getattr(_LazySniffer._mod, name)


sniffer = _LazySniffer()

APP = "Slice"
HERE = Path(__file__).resolve().parent
MAX_PARALLEL = 3          # downloads at once to start with
MAX_PARALLEL_CAP = 6      # the most Hunter will try when sites are holding each one back


# ------------------------------------------------------------------ threading

class _Signals(QObject):
    done = Signal(object)
    failed = Signal(str)
    progress = Signal(object, str)


class Task(QRunnable):
    """Run fn(*args) on a worker thread. With with_progress, fn gets an on_progress callback."""

    def __init__(self, fn, *args, with_progress=False, **kwargs):
        super().__init__()
        self.fn, self.args, self.kwargs = fn, args, kwargs
        self.sig = _Signals()
        self.with_progress = with_progress

    def run(self):
        try:
            if self.with_progress:
                self.kwargs["on_progress"] = lambda f, msg: self.sig.progress.emit(f, msg)
            self.sig.done.emit(self.fn(*self.args, **self.kwargs))
        except core.Cancelled:
            self.sig.failed.emit("__cancelled__")
        except Exception as e:  # noqa: BLE001
            msg = str(e).replace("ERROR: ", "").strip() or e.__class__.__name__
            traceback.print_exc()
            self.sig.failed.emit(msg)


class HookRelay(QObject):
    pasted = Signal(str, str)        # ("primary" | "alternate", app), emitted from the hook thread


# ---------------------------------------------------------------- job list

class JobList(QListWidget):
    """Downloads, newest first. Finished rows drag straight into Premiere."""

    def __init__(self, stage_fn, parent=None):
        super().__init__(parent)
        self.stage_fn = stage_fn
        self.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self.setDragEnabled(True)
        self.setDragDropMode(QAbstractItemView.DragOnly)
        self.setDefaultDropAction(Qt.CopyAction)
        self.setItemDelegate(JobDelegate(self))
        self.setUniformItemSizes(True)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.header = JobHeader(self)
        self.relayout()

    def relayout(self):
        """Re-fit the header and rows (after a window resize or a font-size change)."""
        h = self.header.height_hint()
        self.setViewportMargins(0, h, 0, 0)
        fw = self.frameWidth()
        self.header.setGeometry(fw, fw, self.viewport().width(), h)
        self.header.update()
        self.doItemsLayout()

    def resizeEvent(self, e):
        super().resizeEvent(e)
        h = self.header.height_hint()
        fw = self.frameWidth()
        self.header.setGeometry(fw, fw, self.viewport().width(), h)

    def jobs(self, selected_only=False) -> list[Job]:
        items = self.selectedItems() if selected_only else [self.item(i) for i in range(self.count())]
        return [it.data(JOB_ROLE) for it in items if it is not None]

    def mimeData(self, items):
        jobs = [it.data(JOB_ROLE) for it in items]
        paths = self.stage_fn([j for j in jobs if j.state == "DONE"])
        md = QMimeData()
        md.setUrls([QUrl.fromLocalFile(str(p)) for p in paths])
        return md

    def supportedDropActions(self):
        return Qt.CopyAction


def file_mime(paths: list[Path]) -> QMimeData:
    """Files on the clipboard the way Explorer / Finder put them there."""
    md = QMimeData()
    md.setUrls([QUrl.fromLocalFile(str(p)) for p in paths])
    if core.IS_WINDOWS:
        md.setData('application/x-qt-windows-mime;value="Preferred DropEffect"', QByteArray(struct.pack("<I", 1)))
    md.setData("application/x-slice-clip", QByteArray(b"1"))
    return md


def dim(text: str) -> QLabel:
    lbl = QLabel(text)
    lbl.setObjectName("dim")
    return lbl


class Toast(QLabel):
    """A small message that pops up near the mouse, even over Premiere, without stealing focus."""

    def __init__(self):
        super().__init__(None)
        self.setWindowFlags(Qt.ToolTip | Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint |
                            Qt.WindowDoesNotAcceptFocus)
        self.setAttribute(Qt.WA_ShowWithoutActivating)
        self.timer = QTimer(self, singleShot=True)
        self.timer.timeout.connect(self.hide)

    def pop(self, text: str, ok: bool = True, ms: int = 2000):
        # Kept small: it often appears over Premiere while you're editing, so it shouldn't shout.
        col = theme.FG if ok else theme.BAD
        self.setStyleSheet(f"background:#000; color:{col}; border:1px solid {col}; padding:3px 7px;"
                           f"font-family:'{theme.BODY_FONT}'; font-size:{theme.fpx('body', 10)}px;")
        self.setText(("HUNTER › " if ok else "HUNTER ! ") + text)
        self.adjustSize()
        self.move(QCursor.pos() + QPoint(18, 18))
        self.show()
        self.raise_()
        self.timer.start(ms)


class TitleLabel(QLabel):
    """The video's name. Double-click it to rename the file."""
    doubleClicked = Signal()

    def mouseDoubleClickEvent(self, e):
        self.doubleClicked.emit()
        super().mouseDoubleClickEvent(e)


class TitleEdit(QLineEdit):
    """Rename box: Enter keeps it, Escape cancels."""
    cancelled = Signal()

    def keyPressEvent(self, e):
        if e.key() == Qt.Key_Escape:
            self.cancelled.emit()
            return
        super().keyPressEvent(e)


class PreyPopup(QWidget):
    """JDownloader-style corner notification: a copied link Hunter can download. Click it to hunt."""

    clicked = Signal(str)

    def __init__(self):
        super().__init__(None)
        self.setWindowFlags(Qt.Tool | Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint |
                            Qt.WindowDoesNotAcceptFocus)
        self.setAttribute(Qt.WA_ShowWithoutActivating)
        self.setAttribute(Qt.WA_MacAlwaysShowToolWindow)   # Mac hides tool windows of background apps otherwise
        self.setCursor(Qt.PointingHandCursor)
        self.url = ""
        lay = QVBoxLayout(self)
        lay.setContentsMargins(14, 10, 14, 12)
        lay.setSpacing(4)
        self.head = QLabel("Prey Detected!")
        self.body = QLabel("Click for Hunter to track down")
        self.link = QLabel()
        self.link.setWordWrap(True)
        for w in (self.head, self.body, self.link):
            w.setAttribute(Qt.WA_TransparentForMouseEvents)
            lay.addWidget(w)
        self.setFixedWidth(400)
        self.timer = QTimer(self, singleShot=True, interval=9000)
        self.timer.timeout.connect(self.hide)

    def pop(self, url: str, more: int = 0):
        self.url = url
        self.setStyleSheet(f"PreyPopup {{ background: #000; border: 2px solid {theme.FG}; }}")
        self.head.setStyleSheet(f"color: {theme.FG}; font-family: '{theme.HEAD_FONT}'; font-size: {theme.fpx('head', 20)}px;")
        self.body.setStyleSheet(f"color: {theme.TEXT}; font-family: '{theme.BODY_FONT}'; font-size: {theme.fpx('body', 11)}px;")
        self.link.setStyleSheet(f"color: {theme.FG}; font-family: Consolas, Menlo, 'DejaVu Sans Mono', monospace; "
                                "font-size: 12px;")
        shown = url if len(url) <= 90 else url[:60] + "…" + url[-25:]
        extra = f"  (+{more} more)" if more else ""
        self.link.setText(shown.replace("/", "/\u200b") + extra)       # lets long links wrap at slashes
        self.setToolTip(url)
        self.adjustSize()
        scr = (QApplication.screenAt(QCursor.pos()) or QApplication.primaryScreen()).availableGeometry()
        top = scr.top() + 12 if core.IS_MAC else scr.bottom() - self.height() - 12   # Mac: top-right, like macOS
        self.move(scr.right() - self.width() - 12, top)
        self.show()
        if not core.IS_MAC:          # on a Mac, raising a window pulls the whole app to the front
            self.raise_()
        self.timer.start()

    def mousePressEvent(self, e):
        if e.button() == Qt.LeftButton and self.url:
            self.clicked.emit(self.url)
        self.hide()


# ---------------------------------------------------------------- main window

class MainWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        import updater
        self.setWindowTitle(f"HUNTER {updater.current_version()}")
        self.settings = QSettings(APP, APP)
        # Lookups you're waiting on get plenty of threads of their own (they mostly wait on the network,
        # so a 2-core Mac shouldn't limit them to 4). Background chores share a small separate pool, so
        # they can never hold up a lookup.
        self.pool = QThreadPool.globalInstance()
        self.pool.setMaxThreadCount(max(8, QThreadPool.globalInstance().maxThreadCount()))
        self.bg_pool = QThreadPool()
        self._moving = False                     # a background move to another drive is running
        self._tx_win = None                      # TRANSCRIPT pop-out (made the first time it's opened)
        self._tx_for = None
        self._tx_track = None                    # last caption language picked
        self._tx_gen = 0
        self.bg_pool.setMaxThreadCount(3)
        self.job_pool = QThreadPool()
        self.job_pool.setMaxThreadCount(MAX_PARALLEL)
        self.frame_pool = QThreadPool()
        self.frame_pool.setMaxThreadCount(3)
        self.info: core.VideoInfo | None = None
        self._loading = False
        self._loading_url = ""
        self._strip_gen = 0
        self._frame_gen = 0
        self._live_tasks: set = set()
        self._last_action = None            # "fetch" | "download", for retry after a password prompt
        self.open_projects: list[Path] = []
        self.bridge_project: Path | None = None
        self.recent_projects: list[tuple[Path, float]] = []
        self._scanning = False
        self._user_picked = False
        self._dest_locked = False            # once you start hunting, scans only add to the list
        self._last_link_scan = 0.0
        self._clip_jobs: list[Job] = []     # what COPY put on the clipboard
        self.resolve_state: dict = {}       # what Hunter knows about a running DaVinci Resolve
        self.resolve_recent: list[dict] = []
        self.resolve_homes: dict[str, str] = {}   # project name -> folder most of its footage is in
        self.resolve_base = ""                    # your main Resolve folder ("" = automatic)
        self.editor = "premiere"
        self.resolve_dirs: dict[str, str] = {}    # project name -> folder you picked for it
        self._resolve_busy = False
        self._resolve_api_checked = 0.0
        self._last_free_tip = 0.0

        self.toast = Toast()
        self.prey = PreyPopup()
        self.preview_pop = PreviewPopup()
        self.alt_infos: dict = {}           # video on a multi-video page -> its looked-up VideoInfo
        self.alt_pending: set = set()
        self._alt_page = ""
        self._previews_paused = False
        self.prey.clicked.connect(self._hunt_from_popup)
        self.relay = HookRelay()
        self.relay.pasted.connect(self._editor_paste)
        self.hook = link.PasteHook(lambda kind, app: self.relay.pasted.emit(kind, app))
        self.hook.start()
        if core.IS_MAC and link.mac_accessibility_ok() is False:
            QTimer.singleShot(1500, lambda: link.mac_accessibility_ok(prompt=True))   # one-time system prompt

        self.detect_timer = QTimer(self, interval=2500)
        self.detect_timer.timeout.connect(self.detect_open_projects)
        self.recent_timer = QTimer(self, interval=30 * 60 * 1000)
        self.recent_timer.timeout.connect(self.scan_recent_projects)
        self.resolve_timer = QTimer(self, interval=6000)
        self.resolve_timer.timeout.connect(self._poll_resolve)
        self.repaint_timer = QTimer(self, interval=90)        # animate busy bars in the job list
        self.repaint_timer.timeout.connect(self._tick_jobs)

        self._build_ui()
        self._load_settings()
        self._rebuild_targets()
        self.detect_open_projects()
        self.scan_recent_projects()
        self.detect_timer.start()
        self.recent_timer.start()
        self._poll_resolve()
        self.resolve_timer.start()
        self.repaint_timer.start()
        # More downloads at once when each is held back by its site; fewer when they compete for your line.
        self._tune_prev, self._tune_hold = None, 0.0
        self.tune_timer = QTimer(self, interval=8000)
        self.tune_timer.timeout.connect(self._tune_parallel)
        self.tune_timer.start()
        QTimer.singleShot(1200, self._warm_up)
        self._auto_update()
        self._app_update = None                  # a newer Hunter found on GitHub
        QTimer.singleShot(8000, lambda: self.check_app_update(quiet=True))
        self.speed_timer = QTimer(self, interval=500)
        self.speed_timer.timeout.connect(lambda: self.banner.push_speed(core.total_speed()))
        self.speed_timer.start()
        QApplication.clipboard().dataChanged.connect(self._clipboard_changed)
        self._clip_pending = None
        self._clip_timer = QTimer(self, singleShot=True, interval=150)
        self._clip_timer.timeout.connect(self._clipboard_settled)
        QTimer.singleShot(1500, lambda: self._start(Task(core.warm_up_link_check), self.bg_pool))
        if core.IS_MAC:
            # Qt on a Mac only notices clipboard changes when Hunter comes to the front, so copying a
            # link in your browser would go unseen. Watch the Mac clipboard directly instead.
            self._mac_pb_count = None
            self.mac_clip_timer = QTimer(self, interval=250)   # a quarter second: feels instant, costs nothing
            self.mac_clip_timer.timeout.connect(self._poll_mac_clipboard)
            self.mac_clip_timer.start()
        self._grab_seq = 0
        self._last_grabbed_text = None
        QTimer.singleShot(600, self._clipboard_changed)      # a link may already be on the clipboard
        self._update_mode()

    # -------------------------------------------------------------- UI build
    def _build_ui(self):
        root = theme.Backdrop()
        self.backdrop = root
        self.setCentralWidget(root)
        rl = QVBoxLayout(root)
        rl.setContentsMargins(0, 0, 0, 0)
        rl.setSpacing(0)
        self.banner = theme.StormBanner()
        rl.addWidget(self.banner)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.NoFrame)
        body = QWidget(objectName="scrollbody")
        scroll.setWidget(body)
        self.scroll, self.body = scroll, body
        scroll.viewport().setAutoFillBackground(False)
        body.setAutoFillBackground(False)
        rl.addWidget(scroll, 1)
        outer = QVBoxLayout(body)
        outer.setContentsMargins(16, 6, 16, 12)
        outer.setSpacing(6)

        # [01] SOURCE ------------------------------------------------------
        src = QGroupBox("[01] SOURCE")
        sl = QVBoxLayout(src)
        row = QHBoxLayout()
        prompt = QLabel(">", objectName="prompt")
        self.url_edit = QLineEdit(objectName="url")
        self.url_edit.setPlaceholderText("paste a url — youtube / instagram / x / facebook / tiktok / vimeo / reddit …")
        self.url_edit.setClearButtonEnabled(True)
        self.url_edit.returnPressed.connect(self.fetch)
        # Start looking the video up as soon as a link is pasted/typed, so EXECUTE starts instantly.
        self.autoload_timer = QTimer(self, singleShot=True, interval=450)
        self.autoload_timer.timeout.connect(lambda: self.fetch(auto=True))
        self.url_edit.textChanged.connect(lambda _: self.autoload_timer.start())
        self.fetch_btn = QPushButton("HUNT")
        self.fetch_btn.setToolTip("Look the link up: title, thumbnail, qualities. Same as pressing Enter.")
        self.fetch_btn.clicked.connect(self.fetch)
        row.addWidget(prompt)
        row.addWidget(self.url_edit, 1)
        row.addWidget(self.fetch_btn)
        self.sniff_btn = QPushButton("SNIFF")
        self.sniff_btn.setToolTip("Use if Hunting fails")
        self.sniff_btn.clicked.connect(self.open_sniffer)
        self.sniff_btn.setVisible(sniffer.AVAILABLE)
        row.addWidget(self.sniff_btn)
        sl.addLayout(row)
        self.clip_chk = QCheckBox("WATCH CLIPBOARD")
        self.clip_chk.setToolTip("When you copy a video link anywhere, Hunter starts looking it up straight away. "
                                 "If Hunter is in the background, a 'Prey Detected!' notice pops up — click it to hunt.")
        self.clip_chk.setChecked(True)
        self.clip_chk.toggled.connect(lambda on: on and self._clipboard_changed())
        crow = QHBoxLayout()
        crow.addSpacing(26)
        crow.addWidget(self.clip_chk)
        self.grab_lbl = dim("")
        crow.addWidget(self.grab_lbl, 1)
        sl.addLayout(crow)

        info = QHBoxLayout()
        self.thumb = QLabel("NO SIGNAL", objectName="frame")
        self.thumb.setFixedSize(128, 72)
        self.thumb.setAlignment(Qt.AlignCenter)
        meta = QVBoxLayout()
        meta.setSpacing(0)
        self.title_box = QFrame(objectName="titlebox")
        tb = QHBoxLayout(self.title_box)
        tb.setContentsMargins(0, 0, 6, 0)
        tb.setSpacing(6)
        self.title_lbl = TitleLabel("awaiting target…", objectName="titletext")
        self.title_lbl.setWordWrap(True)
        self.title_lbl.doubleClicked.connect(self._start_rename)
        tb.addWidget(self.title_lbl, 1)
        self.title_edit = TitleEdit(objectName="titleedit")
        self.title_edit.setPlaceholderText("file name (leave empty for the video's own title)")
        self.title_edit.setVisible(False)
        self.title_edit.returnPressed.connect(lambda: self._finish_rename(True))
        self.title_edit.editingFinished.connect(lambda: self._finish_rename(True))
        self.title_edit.cancelled.connect(lambda: self._finish_rename(False))
        tb.addWidget(self.title_edit, 1)
        self.custom_name: str | None = None      # what you renamed the file to (None = the video's title)
        self._name_for = None
        self.sub_lbl = dim("")
        meta.addWidget(self.title_box)
        meta.addWidget(self.sub_lbl)
        self.alt_cb = AltCombo()
        self.alt_cb.setToolTip("Other videos found on this page")
        self.alt_cb.activated.connect(self._pick_alternative)
        self.alt_cb.hoverPreview.connect(lambda row, at: self._preview_alt(row, at))
        self.alt_cb.leavePreview.connect(lambda: self.preview_pop.hide_soon())
        self.alt_tag = HoverTag()              # lives at the right end of the title field
        self.alt_tag.entered.connect(self._preview_tag_hover)
        self.alt_tag.left.connect(lambda: self.preview_pop.hide_soon())
        self.alt_tag.setVisible(False)
        tb.addWidget(self.alt_tag, 0, Qt.AlignVCenter)
        self.alt_row = QWidget()
        ar = QHBoxLayout(self.alt_row)
        ar.setContentsMargins(0, 4, 0, 2)
        ar.addWidget(self.alt_cb, 1)
        self.alt_row.setVisible(False)
        meta.addWidget(self.alt_row)
        self.plan_lbl = dim("")
        self.plan_lbl.setWordWrap(True)
        meta.addWidget(self.plan_lbl)
        meta.addStretch(1)
        thumb_col = QVBoxLayout()
        thumb_col.setSpacing(2)
        thumb_col.addWidget(self.thumb)
        self.fresh_lbl = QLabel("Fresh meat!", objectName="freshmeat")
        self.fresh_lbl.setVisible(False)
        _glow = QGraphicsDropShadowEffect(self.fresh_lbl, blurRadius=8, offset=QPointF(0, 0), color=QColor(0, 0, 0, 230))
        self.fresh_lbl.setGraphicsEffect(_glow)                  # keeps the red legible over the photo
        thumb_col.addWidget(self.fresh_lbl)
        thumb_col.addStretch(1)
        info.addLayout(thumb_col)
        info.addSpacing(6)
        info.addLayout(meta, 1)
        sl.addLayout(info)
        outer.addWidget(src)

        # [02] CUT (optional) ------------------------------------------------
        self.cut_btn = QPushButton("[+] [02] CUT — DOWNLOAD ONLY PART OF THE VIDEO", objectName="toggle",
                                   checkable=True)
        self.cut_btn.toggled.connect(self._toggle_cut)
        outer.addSpacing(4)
        outer.addWidget(self.cut_btn)
        self.cut_box = QFrame(objectName="accessbox")
        tl = QVBoxLayout(self.cut_box)
        tl.setContentsMargins(10, 10, 10, 10)
        self.player = PlayerPanel()
        self.player.positionChanged.connect(self._player_moved)
        self.player.frameWanted.connect(self._want_frame)
        self.player.stalled.connect(self._player_stalled)
        self.player.setIn.connect(lambda t: self._set_bound("in", t))
        self.player.setOut.connect(lambda t: self._set_bound("out", t))
        self.player.addSection.connect(self._add_section_at)
        tl.addWidget(self.player)
        self.timeline = RangeTimeline()
        self.timeline.rangesChanged.connect(self._ranges_changed)
        self.timeline.activeChanged.connect(lambda _: self._ranges_changed())
        self.timeline.scrubbed.connect(lambda t, _k: self.player.seek(t))
        self.timeline.seekRequested.connect(self.player.seek)
        self.player.goIn.connect(lambda: self._go_bound("in"))
        self.player.goOut.connect(lambda: self._go_bound("out"))
        tl.addWidget(self.timeline)

        ctl = QHBoxLayout()
        self.start_edit, self.end_edit = QLineEdit(), QLineEdit()
        for e in (self.start_edit, self.end_edit):
            e.setFixedWidth(104)
            e.setAlignment(Qt.AlignCenter)
            e.setToolTip("Type a time like 1:23, 1:23.5 or 1:02:03.250 and press Enter")
        self.start_edit.editingFinished.connect(lambda: self._typed_time("in"))
        self.end_edit.editingFinished.connect(lambda: self._typed_time("out"))
        ctl.addWidget(QLabel("IN"))
        ctl.addWidget(self.start_edit)
        ctl.addSpacing(8)
        ctl.addWidget(QLabel("OUT"))
        ctl.addWidget(self.end_edit)
        ctl.addSpacing(12)
        self.sel_lbl = QLabel("")
        ctl.addWidget(self.sel_lbl, 1)
        self.multi_chk = QCheckBox("MULTIPLE SECTIONS")
        self.multi_chk.setToolTip("Select several separate parts. Each becomes its own clip.")
        self.multi_chk.toggled.connect(self._toggle_multi)
        self.rm_btn = QPushButton("- DEL")
        self.rm_btn.clicked.connect(self.timeline.remove_active)
        self.tx_btn = QPushButton("TRANSCRIPT")
        self.tx_btn.setToolTip("Open the video's captions in a separate window: search what's said, "
                               "and highlight words to cut exactly that part.")
        self.tx_btn.clicked.connect(self._open_transcript)
        ctl.addWidget(self.tx_btn)
        ctl.addSpacing(6)
        ctl.addWidget(self.multi_chk)
        ctl.addWidget(self.rm_btn)
        tl.addLayout(ctl)
        hint = dim("click/drag the strip to scrub · drag handles to trim (the player follows) · "
                   "space play/pause · I / O set in/out · ←/→ frame · shift+←/→ 1 s")
        hint.setWordWrap(True)
        tl.addWidget(hint)
        self.cut_box.setVisible(False)
        outer.addWidget(self.cut_box)

        # [03] OUTPUT + [05] PREMIERE -------------------------------------
        opts_row = self.opts_row = QHBoxLayout()
        opts = QGroupBox("[03] OUTPUT")
        og = QGridLayout(opts)
        og.setVerticalSpacing(6)
        self.mode_video = QRadioButton("VIDEO")
        self.mode_audio = QRadioButton("AUDIO ONLY")
        self.mode_video.setChecked(True)
        grp = QButtonGroup(self)
        grp.addButton(self.mode_video)
        grp.addButton(self.mode_audio)
        self.mode_video.toggled.connect(self._update_mode)
        mode_row = QHBoxLayout()
        mode_row.addWidget(self.mode_video)
        mode_row.addSpacing(12)
        mode_row.addWidget(self.mode_audio)
        mode_row.addStretch(1)
        og.addLayout(mode_row, 0, 0, 1, 2)
        self.quality_cb = QComboBox()
        self.quality_cb.addItems(core.QUALITY_CHOICES)
        self.audio_cb = QComboBox()
        self.audio_cb.addItems(core.AUDIO_CHOICES)
        self.quality_lbl, self.audio_lbl = dim("quality"), dim("format")
        self.quality_cb.currentIndexChanged.connect(self._refresh_plan)
        self.audio_cb.currentIndexChanged.connect(self._refresh_plan)
        og.addWidget(self.quality_lbl, 1, 0)
        og.addWidget(self.quality_cb, 1, 1)
        og.addWidget(self.audio_lbl, 2, 0)
        og.addWidget(self.audio_cb, 2, 1)
        self.convert_cb = QComboBox()
        self.convert_cb.addItems(core.CONVERT_CHOICES)
        self.convert_cb.setToolTip("Premiere 2025 can't open AV1, VP9/WebM, MKV or Opus (what YouTube uses above "
                                   "1080p). When a download is one of those, Hunter converts it while downloading and "
                                   "only the converted file is kept. Files Premiere can already open are never touched.")
        self.convert_cb.currentIndexChanged.connect(self._refresh_plan)
        self.convert_lbl = dim("if premiere\ncan't open it")
        self.accurate_chk = QCheckBox("FRAME-ACCURATE CUTS")
        self.accurate_chk.setToolTip("Cut exactly at your handles (re-encodes the section on your GPU). "
                                     "Off = instant, but the clip may start a few seconds early.")
        self.accurate_chk.setChecked(True)
        og.addWidget(self.convert_lbl, 3, 0)
        og.addWidget(self.convert_cb, 3, 1)
        og.addWidget(self.accurate_chk, 4, 0, 1, 2)
        self.subs_chk = QCheckBox("ALSO SAVE SUBTITLES (.SRT)")
        self.subs_chk.setToolTip("Save the video's captions as an .srt file next to it (Premiere can import these "
                                 "as captions). Uses the language picked in TRANSCRIPT, otherwise the best one the "
                                 "video has. Cut sections get captions timed to the clip.")
        og.addWidget(self.subs_chk, 5, 0, 1, 2)
        self.space_chk = QCheckBox("CHECK FREE SPACE BEFORE DOWNLOADING")
        self.space_chk.setToolTip("Before a download starts, compare its expected size (plus room to convert it "
                                  "for Premiere, and what other downloads still need) with the free space on the "
                                  "drive, and ask first if it won't fit.")
        og.addWidget(self.space_chk, 6, 0, 1, 2)
        self.credits_chk = QCheckBox("KEEP A CREDITS FILE IN THE DOWNLOAD FOLDER")
        self.credits_chk.setToolTip("Add each finished download's source (title, channel, site, date, link and the "
                                    "parts you cut) to \"Hunter credits.txt\" in the folder it lands in. Each "
                                    "folder gets its own list, ready to paste into a description.")
        og.addWidget(self.credits_chk, 7, 0, 1, 2)
        og.setColumnStretch(1, 1)
        opts_row.addWidget(opts, 2)

        prem = QGroupBox("[05] DESTINATION")
        pv = QVBoxLayout(prem)
        pv.setSpacing(6)
        ed_row = QHBoxLayout()
        self.editor_cb = QComboBox()
        self.editor_cb.addItem("PREMIERE PRO", "premiere")
        self.editor_cb.addItem("DAVINCI RESOLVE", "resolve")
        self.editor_cb.setToolTip("Which editor you're cutting in. It decides where downloads go and what SET… offers.")
        self.editor_cb.currentIndexChanged.connect(self._editor_changed)
        ed_row.addWidget(dim("editor"))
        ed_row.addWidget(self.editor_cb, 1)
        pv.addLayout(ed_row)
        pg = QGridLayout()
        pg.setVerticalSpacing(6)
        pv.addLayout(pg)
        self.proj_cb = QComboBox()
        self.proj_cb.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
        self.proj_cb.setMinimumContentsLength(22)
        self.proj_cb.currentIndexChanged.connect(lambda _: self._update_dest_label())
        self.proj_cb.activated.connect(self._user_chose_project)
        pick_btn = QPushButton("BROWSE…")
        pick_btn.setToolTip("Pick a different folder for downloads (until Hunter is closed)")
        pick_btn.clicked.connect(self._pick_folder)
        pr = QHBoxLayout()
        pr.addWidget(self.proj_cb, 1)
        pr.addWidget(pick_btn)
        pg.addWidget(dim("target"), 0, 0)
        pg.addLayout(pr, 0, 1)
        self.folder_edit = QLineEdit()
        self.folder_edit.setPlaceholderText("Downloaded Media")
        self.folder_edit.setToolTip("Name of the folder created next to the .prproj file "
                                    "(Resolve: next to the project's existing media)")
        pg.addWidget(dim("subfolder"), 1, 0)
        pg.addWidget(self.folder_edit, 1, 1)
        self.dest_lbl = dim("")
        self.dest_lbl.setWordWrap(True)
        self.dest_lbl.setTextInteractionFlags(Qt.TextSelectableByMouse)
        pg.addWidget(self.dest_lbl, 2, 0, 1, 2)
        self.auto_chk = QCheckBox("SEND THERE AS SOON AS IT'S DOWNLOADED")
        self.auto_chk.setChecked(True)
        pg.addWidget(self.auto_chk, 3, 0, 1, 2)
        paste_row = QHBoxLayout()
        self.paste_cb = QComboBox()
        self.paste_cb.addItems(["SELECTED BIN", "TIMELINE (RIPPLE INSERT)"])
        self.paste_cb.setToolTip(f"What {core.PASTE_KEY} does in Premiere or Resolve Studio when a Hunter clip is on the "
                                 f"clipboard. {core.ALT_PASTE_KEY} does the other one. In Premiere, timeline pastes ripple: "
                                 "everything after the playhead moves over. Resolve can't ripple from outside, so there the "
                                 "clip goes at the playhead on the first free track and nothing is overwritten.")
        self.paste_cb.currentIndexChanged.connect(self._update_bridge_label)
        paste_row.addWidget(self.paste_cb, 1)
        self.bridge_btn = QPushButton("INSTALL BRIDGE")
        self.bridge_btn.setToolTip("Installs the small Hunter Bridge extension into Premiere so pasting works. "
                                   "Restart Premiere afterwards.")
        self.bridge_btn.clicked.connect(self._install_bridge)
        paste_row.addWidget(self.bridge_btn)
        pg.addWidget(dim(f"{core.PASTE_KEY.lower()} ->"), 4, 0)
        pg.addLayout(paste_row, 4, 1)
        self.bridge_lbl = dim("")
        self.bridge_lbl.setWordWrap(True)
        pg.addWidget(self.bridge_lbl, 5, 0, 1, 2)
        self.folder_edit.textChanged.connect(self._update_dest_label)
        pg.setColumnStretch(1, 1)
        opts_row.addWidget(prem, 3)
        outer.addLayout(opts_row)
        self.opts_box, self.prem_box = opts, prem
        # Drop-downs may shorten long option names (full text shows when opened) instead of forcing width.
        for cb in (self.quality_cb, self.audio_cb, self.convert_cb, self.editor_cb, self.paste_cb, self.proj_cb):
            cb.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
            cb.setMinimumContentsLength(max(cb.minimumContentsLength(), 12))

        # [04] ACCESS (collapsible) -----------------------------------------
        self.access_btn = QPushButton("[+] [04] ACCESS — LOGINS && PASSWORDS", objectName="toggle", checkable=True)
        self.access_btn.toggled.connect(self._toggle_access)
        outer.addSpacing(4)
        outer.addWidget(self.access_btn)
        self.access_box = QFrame(objectName="accessbox")
        ag = QGridLayout(self.access_box)
        ag.setVerticalSpacing(6)
        self.cookies_cb = QComboBox()
        self.cookies_cb.addItems(core.BROWSER_CHOICES)
        detected = core.default_browser()
        self.cookies_cb.setItemText(0, f"Default browser ({detected.title() if detected else 'not detected'})")
        self.cookies_cb.setItemData(0, core.DEFAULT_BROWSER)
        self.cookies_cb.setToolTip("Use the logins you already have in this browser. Easiest option for Instagram, "
                                   "Facebook and private/age-restricted videos. Firefox works best.")
        self.user_edit = QLineEdit()
        self.user_edit.setPlaceholderText("account email / username")
        self.pass_edit = QLineEdit(echoMode=QLineEdit.Password)
        self.pass_edit.setPlaceholderText("account password")
        self.vpass_edit = QLineEdit(echoMode=QLineEdit.Password)
        self.vpass_edit.setPlaceholderText("password set on the video itself (e.g. Vimeo)")
        self.ref_edit = QLineEdit()
        self.ref_edit.setPlaceholderText("https://site-the-video-is-embedded-on.com/page  (private Vimeo embeds)")
        show = QCheckBox("SHOW")
        show.toggled.connect(lambda on: [e.setEchoMode(QLineEdit.Normal if on else QLineEdit.Password)
                                         for e in (self.pass_edit, self.vpass_edit)])
        ag.addWidget(dim("use logins from"), 0, 0)
        ag.addWidget(self.cookies_cb, 0, 1)
        ag.addWidget(dim("video password"), 0, 2)
        ag.addWidget(self.vpass_edit, 0, 3)
        ag.addWidget(dim("username"), 1, 0)
        ag.addWidget(self.user_edit, 1, 1)
        ag.addWidget(dim("password"), 1, 2)
        ag.addWidget(self.pass_edit, 1, 3)
        ag.addWidget(show, 1, 4)
        ag.addWidget(dim("embed page"), 2, 0)
        ag.addWidget(self.ref_edit, 2, 1, 1, 4)
        if core.IS_WINDOWS and (detected or "") in ("chrome", "edge", "brave", "opera", "vivaldi", "chromium"):
            lock = dim(f"heads up: {detected.title()} on Windows locks its saved logins so no downloader can read them. "
                       "if a site needs you logged in, use Firefox here, or log in once inside SNIFF (it remembers).")
            lock.setObjectName("warn")
            lock.setWordWrap(True)
            ag.addWidget(lock, 4, 0, 1, 5)
        elif core.IS_MAC and (detected or "") == "safari":
            lock = dim("heads up: macOS only lets apps read Safari's logins with Full Disk Access. if a site needs you "
                       "logged in: System Settings > Privacy & Security > Full Disk Access > add Hunter. "
                       "or pick another browser here.")
            lock.setObjectName("warn")
            lock.setWordWrap(True)
            ag.addWidget(lock, 4, 0, 1, 5)
        note = dim("passwords are only kept while Hunter is open — never written to disk. "
                   "only the site you're downloading from sees them.")
        note.setWordWrap(True)
        ag.addWidget(note, 3, 0, 1, 5)
        ag.setColumnStretch(1, 1)
        ag.setColumnStretch(3, 1)
        self.access_box.setVisible(False)
        outer.addWidget(self.access_box)

        # GO bar ------------------------------------------------------------
        dl = QHBoxLayout()
        dl.setContentsMargins(0, 8, 0, 4)
        self.dl_btn = QPushButton("Go for the Kill", objectName="primary")
        self.dl_btn.setMinimumHeight(44)
        self.dl_btn.setToolTip("Start downloading. You can start more while others run.")
        self.dl_btn.clicked.connect(self.download)
        self.status_lbl = QLabel("> ready.")
        self.status_lbl.setWordWrap(True)
        dl.addWidget(self.dl_btn)
        dl.addSpacing(10)
        dl.addWidget(self.status_lbl, 1)
        outer.addLayout(dl)

        # [06] JOBS -----------------------------------------------------------
        res_box = QGroupBox(f"[06] DOWNLOADS — DRAG INTO PREMIERE / RESOLVE, OR COPY + {core.PASTE_KEY.upper()}")
        rlay = QVBoxLayout(res_box)
        self.jobs = JobList(self._stage_jobs)
        self.jobs.setMinimumHeight(170)
        self.jobs.itemDoubleClicked.connect(lambda it: self._reveal([it.data(JOB_ROLE)]))
        self.jobs.setContextMenuPolicy(Qt.CustomContextMenu)
        self.jobs.customContextMenuRequested.connect(self._job_menu)
        rlay.addWidget(self.jobs)
        rb = QHBoxLayout()
        self.copy_btn = QPushButton("COPY")                 # (its shortcut is added by apply_keys)
        self.copy_btn.clicked.connect(self.copy_selected)
        reveal_btn = QPushButton("SHOW IN FOLDER")
        reveal_btn.clicked.connect(lambda: self._reveal(self.jobs.jobs(selected_only=True)))
        abort_btn = QPushButton("ABORT", objectName="danger")
        abort_btn.clicked.connect(lambda: self._abort(self.jobs.jobs(selected_only=True)))
        clear_btn = QPushButton("CLEAR FINISHED")
        clear_btn.clicked.connect(self._clear_finished)
        rb.addWidget(self.copy_btn)
        rb.addWidget(reveal_btn)
        rb.addWidget(abort_btn)
        rb.addStretch(1)
        rb.addWidget(clear_btn)
        rlay.addLayout(rb)
        outer.addWidget(res_box, 1)

        # footer
        foot = QHBoxLayout()
        self.lib_lbl = dim("")
        lib_btn = QPushButton("CHANGE")
        lib_btn.clicked.connect(self._pick_library)
        upd_btn = QPushButton("UPDATE SITE SUPPORT")
        upd_btn.setToolTip("Sites change often. If a link stops working, update yt-dlp (the download engine).")
        upd_btn.clicked.connect(self.update_engine)
        foot.addWidget(dim("fallback folder:"))
        foot.addWidget(self.lib_lbl, 1)
        foot.addWidget(lib_btn)
        foot.addSpacing(10)
        set_btn = QPushButton("PREFERENCES")
        set_btn.setToolTip("Background picture, font size, text and display colours")
        set_btn.clicked.connect(self.open_settings)
        foot.addWidget(set_btn)
        foot.addWidget(upd_btn)
        import updater
        self.app_upd_btn = QPushButton("UPDATES")
        self.app_upd_btn.setToolTip(f"Hunter {updater.current_version()} · check for a newer version of Hunter itself")
        self.app_upd_btn.clicked.connect(lambda: self.check_app_update(quiet=False))
        foot.addWidget(self.app_upd_btn)
        outer.addLayout(foot)

        # Keyboard shortcuts (changeable in APPEARANCE → KEYBOARD SHORTCUTS). Player keys only work
        # while the CUT panel is open; text fields keep their own keys.
        cut = lambda fn: (lambda: self.cut_box.isVisible() and self.info and fn())
        actions = {
            "copy_clip": self._copy_key,
            "focus_link": lambda: (self.url_edit.setFocus(), self.url_edit.selectAll()),
            "play": cut(self.player.toggle),
            "set_in": cut(lambda: self._set_bound("in", self.player.position())),
            "set_out": cut(lambda: self._set_bound("out", self.player.position())),
            "go_in": cut(lambda: self._go_bound("in")),
            "go_out": cut(lambda: self._go_bound("out")),
            "frame_back": cut(lambda: self.player.nudge(-1 / 30)),
            "frame_fwd": cut(lambda: self.player.nudge(1 / 30)),
            "sec_back": cut(lambda: self.player.nudge(-1)),
            "sec_fwd": cut(lambda: self.player.nudge(1)),
        }
        self._shortcuts = {}
        for action, fn in actions.items():
            sc = QShortcut(self)
            sc.activated.connect(fn)
            self._shortcuts[action] = sc
        self.apply_keys()

        self._ranges_changed()
        self._toggle_multi(False)

    # ------------------------------------------------------------- settings
    def _load_settings(self):
        s = self.settings
        self.library = Path(s.value("library", str(Path.home() / "Videos" / APP)))
        self.lib_lbl.setText(str(self.library))
        self.folder_edit.setText(s.value("folder", "Downloaded Media"))
        self.quality_cb.setCurrentText(s.value("quality", core.QUALITY_CHOICES[0]))
        self.audio_cb.setCurrentText(s.value("audio", core.AUDIO_CHOICES[0]))
        saved = s.value("cookies_v2", core.DEFAULT_BROWSER)
        idx = self.cookies_cb.findData(saved) if saved == core.DEFAULT_BROWSER else self.cookies_cb.findText(saved)
        self.cookies_cb.setCurrentIndex(max(idx, 0))
        self.user_edit.setText(s.value("username", ""))
        self.convert_cb.setCurrentIndex(int(s.value("convert_to", 0)))
        self.accurate_chk.setChecked(s.value("accurate", True, type=bool))
        self.subs_chk.setChecked(s.value("subtitles", False, type=bool))
        self.space_chk.setChecked(s.value("space_check", True, type=bool))
        self.credits_chk.setChecked(s.value("credits", False, type=bool))
        self.auto_chk.setChecked(s.value("auto_stage", True, type=bool))
        self.paste_cb.setCurrentIndex(int(s.value("paste_mode", 0)))
        self.clip_chk.setChecked(s.value("watch_clipboard", True, type=bool))
        pinned = s.value("pinned", []) or []
        if isinstance(pinned, str):
            pinned = [pinned]
        # Folders you browsed to before stay in the list as options, but Hunter starts on the most
        # recent Premiere project again each time it opens.
        self.pinned = [p for p in pinned if p.startswith("dir|") and Path(p.split("|", 1)[-1]).exists()]
        self.resolve_dirs = {}                # folders picked for Resolve projects last only until Hunter closes
        self.resolve_base = ""
        self.editor = s.value("editor", "premiere") or "premiere"
        self.editor_cb.blockSignals(True)
        self.editor_cb.setCurrentIndex(max(0, self.editor_cb.findData(self.editor)))
        self.editor_cb.blockSignals(False)
        geo = s.value("geometry")
        if geo:
            self.restoreGeometry(geo)
        else:
            self.resize(1180, 1000)

    def closeEvent(self, ev):
        s = self.settings
        s.setValue("library", str(self.library))
        s.setValue("folder", self.folder_edit.text().strip() or "Downloaded Media")
        s.setValue("quality", self.quality_cb.currentText())
        s.setValue("audio", self.audio_cb.currentText())
        s.setValue("cookies_v2", self._browser_choice())
        s.setValue("username", self.user_edit.text().strip())     # never the passwords
        s.setValue("convert_to", self.convert_cb.currentIndex())
        s.setValue("accurate", self.accurate_chk.isChecked())
        s.setValue("subtitles", self.subs_chk.isChecked())
        s.setValue("space_check", self.space_chk.isChecked())
        s.setValue("credits", self.credits_chk.isChecked())
        s.setValue("auto_stage", self.auto_chk.isChecked())
        s.setValue("paste_mode", self.paste_cb.currentIndex())
        s.setValue("watch_clipboard", self.clip_chk.isChecked())
        s.setValue("pinned", self.pinned[-8:])
        s.setValue("editor", self.editor)
        s.setValue("geometry", self.saveGeometry())
        running = [j for j in self.jobs.jobs() if j.active]
        if running and QMessageBox.question(
                self, "HUNTER", f"{len(running)} download(s) still running. Quit and abort them?") != QMessageBox.Yes:
            ev.ignore()
            return
        for j in running:
            j.cancel = True
        if getattr(self, "_installing_update", False):
            self._update_due = False             # the update helper runs pip if needed; never two at once
        # Don't update the download engine while aborted downloads may still be winding down in this
        # process: leave it for the next time Hunter closes quietly.
        if not running:
            self._update_on_exit()
        core.clear_cookie_files()              # copies of browser logins never outlive the session
        self.player.unload()
        self.prey.hide()
        self.preview_pop._hide_now()
        self.hook.stop()
        self.toast.close()
        super().closeEvent(ev)

    def _browser_choice(self) -> str:
        """What to pass as cookies_browser: 'Default browser', 'None', or a browser name."""
        return self.cookies_cb.currentData() or self.cookies_cb.currentText()

    def _auth(self) -> core.Auth:
        return core.Auth(username=self.user_edit.text().strip(), password=self.pass_edit.text(),
                         video_password=self.vpass_edit.text(), referer=self.ref_edit.text().strip())

    def _toggle_access(self, on):
        self.access_box.setVisible(on)
        self.access_btn.setText(("[-]" if on else "[+]") + " [04] ACCESS — LOGINS && PASSWORDS")

    # ------------------------------------------------------------ fetching
    # ------------------------------------------------------- link grabber
    def _poll_mac_clipboard(self):
        try:
            from AppKit import NSPasteboard, NSPasteboardTypeString
        except Exception:  # noqa: BLE001 - pyobjc missing: fall back to Qt's own (front-only) checks
            self.mac_clip_timer.stop()
            return
        pb = NSPasteboard.generalPasteboard()
        count = int(pb.changeCount())
        if count == self._mac_pb_count:
            return
        first = self._mac_pb_count is None
        self._mac_pb_count = count
        if first or count == self.hook.armed_seq:          # what was there at launch / Hunter's own COPY
            return
        text = pb.stringForType_(NSPasteboardTypeString)
        if text:
            self._clipboard_changed(str(text))

    def _clipboard_changed(self, text: str | None = None):
        """Like JDownloader's LinkGrabber: a copied video link is picked up and resolved immediately."""
        if not self.clip_chk.isChecked():
            return
        if text is None:
            md = QApplication.clipboard().mimeData()
            if md is None or md.hasFormat("application/x-slice-clip") or not md.hasText():
                return
            text = md.text()
        if not text or len(text) > 20000 or text == self._last_grabbed_text:
            return
        # Wait a moment for the clipboard to settle: copying several things in quick succession
        # only looks through the last one, instead of starting a search for each.
        self._clip_pending = text
        if not self._clip_timer.isActive():
            self._clip_mark = perf.start("clipboard")
        self._clip_timer.start()

    def _clipboard_settled(self):
        text, self._clip_pending = self._clip_pending, None
        if not text or text == self._last_grabbed_text:
            return
        self._last_grabbed_text = text
        self._grab_seq += 1
        seq = self._grab_seq
        if getattr(self, "_clip_mark", None):
            self._clip_mark.step("settled, looking for links")
        t = Task(core.grab_links, text)
        t.sig.done.connect(lambda urls, seq=seq: self._links_grabbed(seq, urls))
        self._start(t)

    def _links_grabbed(self, seq, urls):
        if seq != self._grab_seq:
            return
        if getattr(self, "_clip_mark", None):
            self._clip_mark.done(f"{len(urls)} link(s)")
            self._clip_mark = None
        if not urls:
            return
        first, rest = urls[0], urls[1:]
        if not self.isActiveWindow():
            # You're elsewhere (browser etc.): look it up quietly and offer it, JDownloader-style.
            for u in urls:
                self._start(Task(core.probe, u, self._browser_choice(), self._auth()), self.bg_pool)
            self.prey.pop(first, len(rest))
            return
        if first != self._norm_url(edit=False):
            self.url_edit.blockSignals(True)
            self.url_edit.setText(first)
            self.url_edit.blockSignals(False)
            self.fetch(auto=True, trusted=True)
        from urllib.parse import urlparse
        host = urlparse(first).netloc.replace("www.", "")
        extra = f" (+{len(rest)} more resolving in the background)" if rest else ""
        self.grab_lbl.setText(f"grabbed from clipboard: {host}{extra}")
        for u in rest:                     # pre-resolve the others so they start instantly too
            self._start(Task(core.probe, u, self._browser_choice(), self._auth()), self.bg_pool)

    def _hunt_from_popup(self, url: str):
        """Clicked 'Prey Detected!': bring Hunter up and hunt that link."""
        if self.isMinimized():
            self.showNormal()
        self.show()
        self.raise_()
        self.activateWindow()
        if core.IS_MAC:
            try:                                  # a Mac only brings a background app forward when asked to
                from AppKit import NSApplication
                NSApplication.sharedApplication().activateIgnoringOtherApps_(True)
            except Exception:  # noqa: BLE001
                pass
        self.url_edit.blockSignals(True)
        self.url_edit.setText(url)
        self.url_edit.blockSignals(False)
        from urllib.parse import urlparse
        self.grab_lbl.setText(f"grabbed from clipboard: {urlparse(url).netloc.replace('www.', '')}")
        self.fetch()

    def _norm_url(self, edit=True) -> str:
        url = self.url_edit.text().strip()
        if url and not url.startswith(("http://", "https://")):
            url = "https://" + url
            if edit:
                self.url_edit.blockSignals(True)
                self.url_edit.setText(url)
                self.url_edit.blockSignals(False)
        return url

    @staticmethod
    def _looks_like_url(text: str) -> bool:
        import re
        return bool(re.match(r"^(https?://)?([\w-]+(\.[\w-]+)+|localhost)(:\d+)?(/\S*)?$", text.strip()))

    def fetch(self, auto=False, trusted=False):
        if auto and not trusted and not self._looks_like_url(self.url_edit.text()):
            return
        url = self._norm_url(edit=not auto)
        if not url or (self._loading and self._loading_url == url):
            return
        self._scan_for_new_link()
        if auto and self.info and self.info.source_url == url:
            return
        self._last_action = "fetch"
        self._loading = True
        self._loading_url = url
        self.fresh_lbl.setVisible(False)
        self.alt_row.setVisible(False)
        self.alt_tag.setVisible(False)
        if not self.info or self.info.source_url != url:
            # A different link: clear the old video off the screen so it's obvious the new one is being hunted.
            if self.title_edit.isVisible():
                self._finish_rename(False)
            self.title_lbl.setText("hunting…")
            self.title_lbl.setToolTip(url)
            self.sub_lbl.setText(url)
            self.plan_lbl.setText("")
            self.thumb.setPixmap(QPixmap())
            self.thumb.setText("…")
        self.status_lbl.setText("> resolving target…")
        self._hunt_mark = perf.start("hunt")
        t = Task(core.probe_any, url, self._browser_choice(), self._auth(), with_progress=False,
                 on_stage=lambda m: None)
        t.sig.done.connect(self._fetched)
        t.sig.failed.connect(lambda msg, auto=auto, url=url: self._fetch_failed(msg, auto, url))
        self._start(t)

    @staticmethod
    def _no_video_found(msg: str) -> bool:
        if core.login_wall(msg):
            return False                 # the video is there, the site just wants a login: sniffing won't help
        m = msg.lower()
        return any(k in m for k in ("unsupported url", "no video", "unable to extract", "no media",
                                    "list index out of range", "no formats", "not a video"))

    def _fetch_failed(self, msg, auto=False, url=""):
        self.fresh_lbl.setVisible(False)
        self.alt_row.setVisible(False)
        self.alt_tag.setVisible(False)
        if url != self._loading_url:
            return                              # an older lookup; a newer one is running
        if self._no_video_found(msg) and sniffer.AVAILABLE and not core.has_own_plugin(url):
            # Last resort, like Cat-Catch: open the page in a hidden browser, press play, catch the stream.
            self.status_lbl.setText("> no plugin for this page — opening it in Hunter's browser to catch the stream…")
            self.sniff_headless(url, on_done=self._fetched,
                                on_fail=lambda m, auto=auto, url=url, orig=msg: self._sniff_failed(orig, auto, url))
            return
        self._loading = False
        if auto and not core.needs_video_password(msg):
            self.title_lbl.setText("couldn't hunt that link")
            self.thumb.setText("NO SIGNAL")
            self.status_lbl.setText("> couldn't look that link up — press HUNT to see why.")
            return
        self._handle_error(msg)

    def _sniff_failed(self, msg, auto, url):
        if url != self._loading_url:
            return
        self._loading = False
        self.status_lbl.setText("> couldn't find a video on that page automatically. press SNIFF to open it, "
                                "play the video yourself, and pick the stream.")
        if not auto:
            QMessageBox.information(self, "HUNTER :: NOTHING FOUND",
                                    "Hunter couldn't find a downloadable video on that page by itself.\n\n"
                                    "Press SNIFF: the page opens in Hunter's browser. Log in if it needs it, press play "
                                    "on the video, then pick the stream from the list.\n\n"
                                    "(Videos with copy protection (DRM), like Netflix or Crave, can't be downloaded.)")

    # ---------------------------------------------------------------- sniffing
    def sniff_headless(self, url, on_done, on_fail, timeout_s=22.0):
        """Load the page invisibly, press play, take the best stream it loads."""
        snf = sniffer.Sniffer(self)
        self._sniffers = getattr(self, "_sniffers", set())
        self._sniffers.add(snf)
        mark = perf.start("sniff (hidden)")
        first = []
        snf.page.loadFinished.connect(lambda ok: mark.step("page loaded" if ok else "page failed to load"))
        snf.candidate.connect(lambda c: first or (first.append(1), mark.step(f"first stream ({c['kind']})")))
        on_done_inner, on_fail_inner = on_done, on_fail
        on_done = lambda info: (mark.done("stream checked ok"), on_done_inner(info))
        on_fail = lambda m: (mark.done(f"failed: {m}"), on_fail_inner(m))

        def finished(results):
            mark.step(f"stopped, {len(results)} stream(s)")
            snf.stop()
            self._sniffers.discard(snf)
            if not results:
                on_fail("nothing found")
                return
            self.status_lbl.setText(f"> caught {len(results)} stream{'s' if len(results) > 1 else ''} — checking…")
            self._try_streams(url, snf.title, results[:4], [snf.headers_for(c) for c in results[:4]],
                              snf.cookie_file(), on_done, on_fail)
        snf.finished.connect(finished)
        snf.start(url, timeout_s=timeout_s)

    def _try_streams(self, page, title, cands, headers, cookiefile, on_done, on_fail,
                     parallel=2, attempt_timeout=20.0, prefer_wait=3.0):
        """Check the caught streams, best first, two at a time. Each is checked with its own Referer/Origin
        (they can come from different frames or player sites). The first that works wins, except that a
        lower-ranked success waits a few seconds in case a better-ranked one is about to work too."""
        alts = [c["url"] for c in cands]
        headers = headers if isinstance(headers, list) else [headers] * len(cands)
        state = {"next": 0, "running": set(), "failed": set(), "won": False, "held": None}
        timers = []

        def finish(info):
            if state["won"]:
                return
            state["won"] = True
            for tm in timers:
                tm.stop()
            on_done(info)

        def better_still_running(i):
            return any(j < i for j in state["running"])

        def succeeded(i, info):
            if state["won"] or i not in state["running"]:
                return
            state["running"].discard(i)
            if better_still_running(i):
                state["held"] = (i, info)                 # wait a moment for the better one
                QTimer.singleShot(int(prefer_wait * 1000), lambda: state["held"] and finish(state["held"][1]))
                return
            finish(info)

        def failed(i):
            if state["won"] or i not in state["running"]:
                return
            state["running"].discard(i)
            state["failed"].add(i)
            if state["held"] and not better_still_running(state["held"][0]):
                finish(state["held"][1])
                return
            launch()

        def launch():
            while not state["won"] and len(state["running"]) < parallel and state["next"] < len(cands):
                i = state["next"]
                state["next"] += 1
                state["running"].add(i)
                t = Task(core.probe_stream, cands[i]["url"], page, title, headers[i], cookiefile, alts)
                t.sig.done.connect(lambda info, i=i: succeeded(i, info))
                t.sig.failed.connect(lambda _m, i=i: failed(i))
                tm = QTimer(self, singleShot=True, interval=int(attempt_timeout * 1000))
                tm.timeout.connect(lambda i=i: failed(i))  # too slow: treat as failed (a late answer is ignored)
                tm.start()
                timers.append(tm)
                self._start(t)
            if not state["won"] and not state["running"] and state["held"] is None \
                    and state["next"] >= len(cands):
                on_fail("streams didn't play")
        launch()

    def open_sniffer(self):
        url = self._norm_url()
        if not url:
            self.status_lbl.setText("> paste the page's address first, then press SNIFF.")
            return
        win = sniffer.SnifferWindow(url, self)
        win.setStyleSheet(self.styleSheet())
        win.chosen.connect(lambda c, h, ck: self._sniffed_choice(url, win.sniffer.title, c, h, ck))
        win.show()

    def _sniffed_choice(self, page, title, cand, headers, cookiefile):
        self.status_lbl.setText("> checking the stream you picked…")
        self._loading, self._loading_url = True, page
        t = Task(core.probe_stream, cand["url"], page, title, headers, cookiefile or None, [cand["url"]])
        t.sig.done.connect(self._fetched)
        t.sig.failed.connect(lambda m: (setattr(self, "_loading", False), self._handle_error(m)))
        self._start(t)

    # ------------------------------------------- pages with several videos
    @staticmethod
    def _alt_key(u: str) -> str:
        """Same video, different address (a CTV id and its Jasper embed) -> same key."""
        import re as _re
        m = (_re.search(r"9c9media:[^:]+:(\d+)", u) or _re.search(r"jasperplayer\.com/.*[?&]contentId=(\d+)", u))
        return f"9c9:{m.group(1)}" if m else u

    def _alt_label(self, i: int, n: int, u: str) -> str:
        inf = self.alt_infos.get(u)
        if inf:
            dur = f"  ·  {core.fmt_time(inf.duration, ms=False)}" if inf.duration else ""
            return f"{i + 1}/{n}  ·  {inf.title}{dur}"
        return f"{i + 1}/{n}  ·  (looking it up…)  {u[:60]}"

    def _resolve_alt(self, u: str) -> "core.VideoInfo":
        sl = (self.info.raw.get("slice") or {}) if self.info else {}
        if sl.get("headers"):
            return core.probe_stream(u, sl.get("page_url") or self._alt_page, "", sl["headers"],
                                     sl.get("cookiefile") or None, sl.get("alternatives"))
        return core.probe(u, self._browser_choice(), self._auth())

    def _prefetch_alt(self, u: str):
        if u in self.alt_infos or u in self.alt_pending:
            return
        self.alt_pending.add(u)
        page = self._alt_page
        t = Task(self._resolve_alt, u)
        t.sig.done.connect(lambda inf, u=u, page=page: self._alt_resolved(u, page, inf))
        t.sig.failed.connect(lambda _m, u=u: (self.alt_pending.discard(u), self._alt_failed(u)))
        self._start(t, self.bg_pool)

    def _alt_resolved(self, u, page, inf):
        self.alt_pending.discard(u)
        if page != self._alt_page:
            return
        self.alt_infos[u] = inf
        n = self.alt_cb.count()
        for i in range(n):
            if self.alt_cb.itemData(i) == u:
                self.alt_cb.setItemText(i, self._alt_label(i, n, u))
                self.preview_pop.update_info(u, inf, self.alt_cb.itemText(i))

    def _alt_failed(self, u):
        n = self.alt_cb.count()
        for i in range(n):
            if self.alt_cb.itemData(i) == u:
                self.alt_cb.setItemText(i, f"{i + 1}/{n}  ·  (not a playable video)  {u[:50]}")
                self.preview_pop.update_info(u, None, self.alt_cb.itemText(i))

    def _downloading_keys(self) -> set:
        """Links (pages and the videos on them) with a download running right now."""
        keys = set()
        for j in self.jobs.jobs():
            if j.state == "RUN":
                keys.add(j.url)
                req = getattr(j, "request", None)
                tgt = (((req.info_raw or {}).get("slice") or {}).get("target_url")) if req else None
                if tgt:
                    keys.add(tgt)
        return keys

    def _info_downloading(self, info) -> bool:
        if not info:
            return False
        keys = self._downloading_keys()
        tgt = (info.raw.get("slice") or {}).get("target_url")
        return (tgt in keys) if tgt else (info.source_url in keys)    # just this video, not its neighbours

    def _downloads_changed(self):
        """A download started or ended: pause previews of what's downloading, resume them after."""
        busy = self._info_downloading(self.info)
        if busy and not self._previews_paused:
            self._previews_paused = True
            self._strip_gen += 1                 # stop fetching filmstrip frames
            self._frame_gen += 1
            if self.cut_box.isVisible():
                self.player.unload()
                self.player.still.setText("PREVIEW PAUSED WHILE THIS VIDEO DOWNLOADS")
                self.player.stack.setCurrentWidget(self.player.still)
        elif not busy and self._previews_paused:
            self._previews_paused = False
            if self.cut_box.isVisible() and self.info:
                self._open_player()

    def _preview_tag_hover(self, at):
        if self.alt_cb.isVisible() and self.alt_cb.count():
            self._preview_alt(self.alt_cb.currentIndex(), at)
        elif self._info_downloading(self.info):
            self.preview_pop.show_paused(self.info.source_url, at, self.info.title)
        elif self.info:
            dur = f"  ·  {core.fmt_time(self.info.duration, ms=False)}" if self.info.duration else ""
            self.preview_pop.show_for(self.info.source_url, self.info, at, f"{self.info.title}{dur}")

    def _preview_alt(self, row: int, at):
        u = self.alt_cb.itemData(row)
        if not u:
            return
        if u in self._downloading_keys():
            self.preview_pop.show_paused(u, at, self.alt_cb.itemText(row))
            return
        self._prefetch_alt(u)
        self.preview_pop.show_for(u, self.alt_infos.get(u), at, self.alt_cb.itemText(row))

    def _pick_alternative(self, idx):
        if not self.info:
            return
        self.preview_pop.hide_soon()
        target = self.alt_cb.itemData(idx)
        page = self._alt_page or self.info.source_url
        sl = self.info.raw.get("slice") or {}
        alts = sl.get("alternatives")
        cached = self.alt_infos.get(target)
        if cached is not None:                       # already looked up in the background: switch instantly
            import dataclasses
            if (cached.raw.get("slice") or {}).get("target_url") == target and cached.source_url == page:
                self._fetched(cached)
            else:
                self._fetched(core._adopt(dataclasses.replace(cached, raw=dict(cached.raw)), page, "",
                                          target_url=target, alternatives=alts))
            return
        self.status_lbl.setText("> loading that video…")

        def resolve(u=target, p=page):
            inf = self._resolve_alt(u)
            if (inf.raw.get("slice") or {}).get("target_url") == u:
                return inf
            return core._adopt(inf, p, "", target_url=u, alternatives=alts)
        t = Task(resolve)
        t.sig.done.connect(self._fetched)
        t.sig.failed.connect(lambda m: self.status_lbl.setText("> that one isn't a playable video."))
        self._start(t)

    def _show_alternatives(self, info):
        import re as _re
        sl = info.raw.get("slice") or {}
        if info.source_url != self._alt_page:
            self._alt_page = info.source_url
            self.alt_infos, self.alt_pending = {}, set()
        target = sl.get("target_url")
        alts, seen = [], set()
        for u in sl.get("alternatives") or []:
            if _re.search(r"(/@|/channel/|/user/|/c/|youtube\.com/[A-Za-z0-9_-]+/?$|placeholder)", u, _re.I):
                continue
            k = self._alt_key(u)
            if k in seen:
                if target and self._alt_key(target) == k and target not in alts:
                    alts[[self._alt_key(x) for x in alts].index(k)] = target    # keep the address in use
                continue
            seen.add(k)
            alts.append(u)
        if target:
            self.alt_infos.setdefault(target, info)
        self.alt_cb.blockSignals(True)
        self.alt_cb.clear()
        for i, u in enumerate(alts):
            self.alt_cb.addItem(self._alt_label(i, len(alts), u), u)
        cur = self.alt_cb.findData(target)
        self.alt_cb.setCurrentIndex(max(cur, 0))
        self.alt_cb.blockSignals(False)
        # Several videos: the list plus the tag. Just one: the tag on its own, previewing that video.
        many = len(alts) > 1
        self.alt_cb.setVisible(many)
        self.alt_row.setVisible(many)
        self.alt_tag.setVisible(bool(info.player_url) and not info.is_live)
        if many:
            for u in alts:                           # look them all up now, so previews and switching are instant
                self._prefetch_alt(u)

    def _fetched(self, info: core.VideoInfo):
        if info.source_url != self._norm_url(edit=False):
            return                              # the link changed while this was loading
        if self._tx_win is not None and self._tx_win.isVisible():
            QTimer.singleShot(0, self._tx_load)  # the transcript window follows the new video
        if getattr(self, "_hunt_mark", None):
            self._hunt_mark.done(info.extractor or "")
            self._hunt_mark = None
        self._loading = False
        verdict, why = self._verdict(info)
        self.fresh_lbl.setText(verdict)
        self.fresh_lbl.setToolTip(why)
        self.fresh_lbl.setVisible(True)
        self.status_lbl.setText("> target locked.")
        self.banner.status = "TARGET LOCKED"
        self.info = info
        key = (info.source_url, (info.raw.get("slice") or {}).get("target_url"))
        if key != self._name_for:                 # a different video: forget the old rename
            self._name_for, self.custom_name = key, None
            if self.title_edit.isVisible():
                self._finish_rename(False)
        self._show_title()
        bits = [info.extractor.lower()]
        if info.duration:
            bits.append(core.fmt_time(info.duration, ms=False))
        if info.heights:
            bits.append(f"max {info.heights[0]}p")
        if info.is_live:
            bits.append("LIVE")
        if info.raw.get("slice"):
            bits.append("found inside the page" if not (info.raw["slice"].get("headers")) else "caught by sniffer")
        self.sub_lbl.setText("  ::  ".join(b for b in bits if b))
        self._show_alternatives(info)
        self.plan_lbl.setText("")
        self._refresh_plan()
        self.thumb.setText("…" if info.thumbnail else "NO THUMB")
        if info.thumbnail:
            t = Task(_fetch_bytes, info.thumbnail)
            t.sig.done.connect(self._set_thumb)
            self._start(t)
        self.timeline.load(info.duration or 0)
        self._ranges_changed()
        if self.cut_box.isVisible():
            self._open_player()
        if info.is_live:
            self.status_lbl.setText("> live streams can't be downloaded here — try again after it ends.")

    def _verdict(self, info: core.VideoInfo) -> tuple[str, str]:
        """A one-line read-out of HOW the video was found — handy when something goes wrong."""
        sl = info.raw.get("slice") or {}
        if not self._found_video(info):
            return ("I've failed you, my liege!",
                    "Hunter found something here, but not a whole video: a fragment, a placeholder, or a live "
                    "stream. Try SNIFF, or if the site needs you logged in, check [04] ACCESS.")
        if sl.get("headers"):
            return ("The wolf must feed!",
                    "Caught the stream while the page played (no plugin for this site and nothing in the page's "
                    "code). Usually fine, but check the preview: caught streams can be partial or silent.")
        if sl:
            return ("I smell blood!",
                    "Found inside the page's own video player. There's no plugin for this site itself, so if "
                    "it's the wrong video, check the list under the title.")
        if info.raw.get("direct"):
            return "Easy prey!", "A direct link to a video file or stream: nothing to dig for."
        return "Fresh meat!", "Found by Hunter's plugin for this site: the most reliable kind of find."

    @staticmethod
    def _found_video(info: core.VideoInfo) -> bool:
        """A real, downloadable video (not a live stream, a placeholder clip, or a page with nothing in it)."""
        if info.is_live:
            return False
        target = ((info.raw.get("slice") or {}).get("target_url") or info.raw.get("url") or "").lower()
        if "placeholder" in target:
            return False
        media = [f for f in info.raw.get("formats") or [] if f.get("url") and f.get("protocol") != "mhtml"
                 and (f.get("vcodec") != "none" or f.get("acodec") != "none")]
        if not media and not (info.raw.get("url") and info.player_url):
            return False
        return not (info.duration is not None and info.duration < 1.5)

    # ------------------------------------------------------------- renaming
    def _show_title(self):
        info = self.info
        if not info:
            return
        if self.custom_name:
            self.title_lbl.setText(f"✎ {self.custom_name}")
            self.title_lbl.setToolTip(f"Will be saved as \"{self.custom_name}\" (the video is \"{info.title}\").\n"
                                      "Double-click to rename again; clear the name to use the video's own title.")
        else:
            self.title_lbl.setText(info.title)
            self.title_lbl.setToolTip("Double-click to rename the file")

    def _start_rename(self):
        if not self.info or self.title_edit.isVisible():
            return
        self._renaming = True
        self.title_edit.setText(self.custom_name or core.safe_file_name(self.info.title))
        self.title_lbl.setVisible(False)
        self.title_edit.setVisible(True)
        self.title_edit.setFocus()
        self.title_edit.selectAll()

    def _finish_rename(self, keep: bool):
        if not getattr(self, "_renaming", False):
            return
        self._renaming = False
        if keep and self.info:
            name = core.safe_file_name(self.title_edit.text())
            self.custom_name = name if name and name != core.safe_file_name(self.info.title) else None
            self.status_lbl.setText(f"> will be saved as \"{self.custom_name}\"." if self.custom_name
                                    else "> using the video's own title for the file.")
        self.title_edit.setVisible(False)
        self.title_lbl.setVisible(True)
        self._show_title()

    def _set_thumb(self, data):
        img = QImage.fromData(data) if data else QImage()
        if img.isNull():
            self.thumb.setText("NO THUMB")
            return
        self.thumb.setPixmap(QPixmap.fromImage(img).scaled(128, 72, Qt.KeepAspectRatioByExpanding,
                                                           Qt.SmoothTransformation).copy(0, 0, 128, 72))

    # ------------------------------------------------------------- cut mode
    def _toggle_cut(self, on):
        self.cut_btn.setText(("[-]" if on else "[+]") + " [02] CUT — DOWNLOAD ONLY PART OF THE VIDEO")
        self.cut_box.setVisible(on)
        if not on:
            self.player.unload()
            return
        if self.info and self.info.source_url == self._norm_url():
            self._open_player()
        elif self._norm_url():
            self.fetch()                       # player opens when it's loaded
        else:
            self.status_lbl.setText("> paste a url, then pick the section in the player.")

    def _open_player(self):
        info = self.info
        if self._info_downloading(info):
            self._previews_paused = True
            self.player.unload()
            self.player.still.setText("PREVIEW PAUSED WHILE THIS VIDEO DOWNLOADS")
            self.player.stack.setCurrentWidget(self.player.still)
            return
        self._previews_paused = False
        if not info or not info.duration:
            self.sel_lbl.setText("length unknown — this one can only download whole.")
            return
        if "youtube" in (info.extractor or "").lower():
            v, a = info.player_url, info.player_audio_url        # YouTube's own links play fine directly
        else:
            v = preview_proxy.wrap(info.player_url, info.player_headers)
            a = preview_proxy.wrap(info.player_audio_url, info.player_audio_headers)
        self.player.load(v, info.duration, a)
        self.timeline.set_playhead(0.0)
        if info.preview_url and not self.timeline.thumbs:
            self._start_filmstrip()

    def _player_stalled(self, pos: float):
        """The cut player's stream stopped answering: look the video up again (fresh stream links)
        and pick up where it stopped. Once per video; after that it falls back to stills."""
        info = self.info
        if not info:
            return
        perf.note("cut player", f"stalled at {pos:.1f}s on {info.extractor or 'site'}: fetching a fresh link")
        self.status_lbl.setText("> stream stalled: getting a fresh link…")
        src = info.source_url
        core.forget_probe(src)

        def fresh():
            return core.probe_any(src, self._browser_choice(), self._auth())

        def got(new):
            if self.info is None or self.info.source_url != src:
                return                                 # moved on to another video meanwhile
            if not new.player_url:
                self.status_lbl.setText("> this stream won't play here: showing stills instead.")
                return
            v = preview_proxy.wrap(new.player_url, new.player_headers)
            a = preview_proxy.wrap(new.player_audio_url, new.player_audio_headers)
            self.info.raw, self.info.player_url = new.raw, new.player_url
            self.info.player_headers, self.info.player_audio_url = new.player_headers, new.player_audio_url
            self.info.player_audio_headers = new.player_audio_headers
            self.player.load(v, self.info.duration, a)
            self.player._stall_said = True             # one retry per video
            self.player.seek(pos)
            QTimer.singleShot(400, self.player.play)
            self.status_lbl.setText("> fresh link: playing.")

        t = Task(fresh)
        t.sig.done.connect(got)
        t.sig.failed.connect(lambda m: self.status_lbl.setText("> couldn't refresh the stream: " + m.splitlines()[0][:80]))
        self._start(t)

    def _player_moved(self, t: float):
        self.timeline.set_playhead(t)
        if self._tx_win is not None:
            self._tx_win.set_position(t)

    # ------------------------------------------------------------- transcript
    # Captions are only looked at when you open the TRANSCRIPT window, so it costs nothing otherwise.

    def _open_transcript(self):
        if self._tx_win is None:
            from transcript_window import TranscriptWindow
            self._tx_win = TranscriptWindow(self)
            self._tx_win.seekRequested.connect(self._tx_seek)
            self._tx_win.sectionChosen.connect(self._tx_cut)
            self._tx_win.trackWanted.connect(self._tx_fetch)
            self._tx_win.sizeChanged.connect(lambda px: self.settings.setValue("tx_px", px))
            g = self.geometry()                      # open beside Hunter rather than on top of it
            scr = self.screen().availableGeometry()
            x = g.right() + 12 if g.right() + 12 + self._tx_win.width() <= scr.right() else \
                max(scr.left(), g.left() - 12 - self._tx_win.width())
            self._tx_win.move(x, g.top())
            self._tx_win.resize(self._tx_win.width(), min(g.height(), scr.height() - 40))
        # Only ever one transcript window: pressing TRANSCRIPT again brings it back to the front
        # (un-minimizing it if needed) instead of opening another.
        if self._tx_win.isMinimized():
            self._tx_win.setWindowState(self._tx_win.windowState() & ~Qt.WindowMinimized)
        self._tx_win.show()
        self._tx_win.raise_()
        self._tx_win.activateWindow()
        self._tx_load()

    def _tx_load(self):
        """Show the caption languages for the current video and fetch the best one."""
        w, info = self._tx_win, self.info
        if w is None:
            return
        key = (info.raw.get("extractor_key"), info.raw.get("id")) if info else None
        if key == self._tx_for and w.cues:
            return                                   # already showing this video
        self._tx_for = key
        if not info:
            w.set_tracks([], None)
            w.clear("paste a link first")
            return
        import captions as cap
        tracks = cap.tracks(info.raw)
        if not tracks:
            w.set_tracks([], None)
            w.clear("no captions on this video")
            return
        keep = next((t for t in tracks if self._tx_track and t.code == self._tx_track.code), None)
        chosen = keep or tracks[0]
        w.set_tracks(tracks, chosen)
        self._tx_fetch(chosen)

    def _tx_fetch(self, track):
        import captions as cap
        info, w = self.info, self._tx_win
        if not info or w is None:
            return
        self._tx_track = track
        self._tx_gen += 1
        gen = self._tx_gen
        w.clear("getting captions…")
        browser = self._browser_choice() if not core.is_youtube(info.source_url) else "None"
        auth = self._auth()
        def work():
            return cap.fetch(info.raw, track, core._base_opts(browser, auth))
        t = Task(work)
        t.sig.done.connect(lambda cues, g=gen: g == self._tx_gen and self._tx_win and self._tx_win.set_cues(cues))
        t.sig.failed.connect(lambda msg, g=gen: g == self._tx_gen and self._tx_win and
                             self._tx_win.clear("couldn't get captions: " + msg.splitlines()[0][:80]))
        self._start(t, self.bg_pool)

    def _tx_seek(self, t: float):
        if self.cut_box.isVisible() and self.info and self.info.duration:
            self.player.seek(t)

    def _tx_cut(self, start: float, end: float):
        """Highlighted words in the transcript become the cut (a new section in MULTIPLE SECTIONS mode)."""
        tl = self.timeline
        if not tl.duration:
            self.status_lbl.setText("> this video's length is unknown, so it can only download whole.")
            return
        if not self.cut_box.isVisible():
            self.cut_btn.setChecked(True)
        pad = 0.15                                   # captions run slightly late: don't clip the first word
        start, end = max(0.0, start - pad), min(tl.duration, end + pad)
        if end - start < 0.5:
            end = min(tl.duration, start + 0.5)
        if self.multi_chk.isChecked() and not tl.is_whole():
            overlaps = [i for i, (s, e) in enumerate(tl.ranges) if s < end and e > start]
            if overlaps:
                tl.active = overlaps[0]
                tl.set_active_bounds(start=start, end=end)
            else:
                tl._insert([start, end])
        else:
            tl.ranges = [[start, end]]
            tl.active = 0
        tl.rangesChanged.emit()
        tl.update()
        self._ranges_changed()
        self.player.seek(start)

    def _want_frame(self, t: float):
        info = self.info
        if not info or not info.preview_url or self._previews_paused:
            return
        self._frame_gen += 1
        gen = self._frame_gen
        task = Task(core.grab_frame, info.preview_url, info.preview_headers,
                    min(t, max(0.0, (info.duration or t) - 0.15)), 960)
        task.sig.done.connect(lambda data, g=gen: g == self._frame_gen and self.player.show_frame(data))
        self._start(task, self.frame_pool)

    def _start_filmstrip(self):
        self._strip_gen += 1
        gen, info, n = self._strip_gen, self.info, self.timeline.thumb_count
        times = [(i + 0.5) / n * info.duration for i in range(n)]
        if storyboard_format(info.raw):
            # YouTube's own preview strips: a couple of small images instead of an ffmpeg run per thumbnail.
            task = Task(storyboard_frames, info.raw, times)
            task.sig.done.connect(lambda imgs, gen=gen: self._strip_from_storyboard(gen, imgs))
            task.sig.failed.connect(lambda _m, gen=gen: gen == self._strip_gen and self._strip_ffmpeg(gen, info, n))
            self._start(task, self.frame_pool)
            return
        self._strip_ffmpeg(gen, info, n)

    def _strip_from_storyboard(self, gen, imgs):
        if gen != self._strip_gen:
            return
        if not imgs or not any(imgs):
            self._strip_ffmpeg(gen, self.info, self.timeline.thumb_count)
            return
        for i, img in enumerate(imgs):
            if img is not None and not img.isNull():
                self.timeline.set_thumb(i, img)

    def _strip_ffmpeg(self, gen, info, n):
        for i in range(n):
            t = (i + 0.5) / n * info.duration
            task = Task(core.grab_frame, info.preview_url, info.preview_headers, t, 200)
            task.sig.done.connect(lambda data, i=i, gen=gen: self._strip_frame(gen, i, data))
            self._start(task, self.frame_pool)

    def _strip_frame(self, gen, i, data):
        if gen != self._strip_gen or not data:
            return
        img = QImage.fromData(data)
        if not img.isNull():
            self.timeline.set_thumb(i, img)

    def _ranges_changed(self):
        tl = self.timeline
        if not tl.ranges:
            for w in (self.start_edit, self.end_edit):
                w.setText("")
                w.setEnabled(False)
            self.sel_lbl.setText("")
            self.rm_btn.setEnabled(False)
            return
        self.start_edit.setEnabled(True)
        self.end_edit.setEnabled(True)
        self.rm_btn.setEnabled(tl.multi and len(tl.ranges) > 1)
        s, e = tl.ranges[tl.active]
        if not self.start_edit.hasFocus():
            self.start_edit.setText(core.fmt_time(s))
        if not self.end_edit.hasFocus():
            self.end_edit.setText(core.fmt_time(e))
        secs = tl.sections()
        if secs is None:
            self.sel_lbl.setText("[ whole video — set IN/OUT to cut ]")
        else:
            total = sum(b - a for a, b in secs)
            n = len(secs)
            self.sel_lbl.setText(f"[ {n} section{'s' if n > 1 else ''} :: {core.fmt_time(total, ms=False)} ]"
                                 + ("  = separate clips" if n > 1 else ""))

    def _go_bound(self, which):
        """Move the playhead to the selected section's start or end (the whole video's, if nothing's cut)."""
        tl = self.timeline
        if not tl.duration:
            return
        if tl.ranges and 0 <= tl.active < len(tl.ranges):
            s, e = tl.ranges[tl.active]
        else:
            s, e = 0.0, tl.duration
        self.player.seek(s if which == "in" else e)

    def _set_bound(self, which, t):
        if not self.timeline.ranges:
            return
        if which == "in":
            self.timeline.set_active_bounds(start=t)
        else:
            self.timeline.set_active_bounds(end=t)
        self._ranges_changed()

    def _typed_time(self, which):
        edit = self.start_edit if which == "in" else self.end_edit
        try:
            t = core.parse_time(edit.text())
        except ValueError:
            self._ranges_changed()
            return
        self._set_bound(which, t)
        s, e = self.timeline.ranges[self.timeline.active]
        self.player.seek(s if which == "in" else e)
        edit.clearFocus()

    def _toggle_multi(self, on):
        self.timeline.set_multi(on)
        self.player.set_multi(on)
        self.rm_btn.setVisible(on)
        self._ranges_changed()

    def _add_section_at(self, t):
        if self.timeline.is_whole():
            # first real section: shrink the whole-video range to start here
            self.timeline.ranges = [[t, min(self.timeline.duration, t + 5.0)]]
            self.timeline.active = 0
            self.timeline.rangesChanged.emit()
            self.timeline.update()
        elif not self.timeline.add_range_at(t):
            self.status_lbl.setText("> the playhead is inside a section (or there's no room) — move it first.")

    # ------------------------------------------------- Premiere destinations
    # Combo data is "proj|<path to .prproj>", "dir|<folder>" or "" (none).

    def detect_open_projects(self):
        st = link.status()
        bp = Path(st["project"]) if st and st.get("project") else None
        found = ([bp] if bp else []) + [p for p in core.find_open_premiere_projects() if p != bp]
        changed = found != self.open_projects or bp != self.bridge_project
        self.bridge_project = bp
        self._bridge_status = st
        if changed:
            self.open_projects = found
            self._rebuild_targets()
        self._update_bridge_label()

    def _update_bridge_label(self):
        st = getattr(self, "_bridge_status", None)
        alt = "TIMELINE (RIPPLE)" if self.paste_cb.currentIndex() == 0 else "SELECTED BIN"
        if not (core.IS_WINDOWS or core.IS_MAC):
            txt = "bridge: windows / mac only"
        elif not link.is_installed():
            txt = "bridge: NOT INSTALLED — click INSTALL BRIDGE, then restart Premiere"
        elif not st:
            txt = ("bridge: installed, not answering — open Premiere (restart it once after installing); "
                   "if it still says this, open Window > Extensions (Legacy) > Hunter Bridge in Premiere")
        else:
            txt = f"bridge: LINKED (premiere {st.get('version', '?')}) · {core.ALT_PASTE_KEY.lower()} -> {alt.lower()}"
        if core.IS_MAC and hasattr(self, "hook") and not self.hook.active:
            self.hook.restart()                        # picks up a freshly granted permission
            if not self.hook.active:
                txt += (" · PASTE KEYS OFF: allow Hunter in System Settings > Privacy & Security > Accessibility "
                        "(then reopen Hunter). until then use the bin/timeline buttons or drag the file in.")
        if self.editor == "resolve":
            txt = self._resolve_line()
            if core.IS_MAC and hasattr(self, "hook") and not self.hook.active:
                txt += " · paste keys off: allow hunter under privacy & security > accessibility"
        self.bridge_lbl.setText(txt)
        self.bridge_btn.setText("REINSTALL" if link.is_installed() else "INSTALL BRIDGE")
        self.bridge_btn.setVisible(self.editor == "premiere")

    def _install_bridge(self):
        try:
            where = link.install()
        except Exception as e:  # noqa: BLE001
            QMessageBox.warning(self, "HUNTER :: BRIDGE", f"Couldn't install the bridge:\n{e}")
            return
        self._update_bridge_label()
        QMessageBox.information(self, "HUNTER :: BRIDGE",
                                f"Installed to:\n{where}\n\nRestart Premiere Pro. After that, copy a clip in Hunter "
                                f"and press {core.PASTE_KEY} in Premiere.\n\nIf pasting doesn't respond, open "
                                "Window > Extensions (Legacy) > Hunter Bridge once in Premiere "
                                "(older versions: Window > Extensions).")

    def _scan_for_new_link(self):
        """A new link: look for newly saved projects too. They're added to the list, but the
        destination you're on stays put."""
        if self.proj_cb.currentData() or self._user_picked:
            self._dest_locked = True
        if time.time() - self._last_link_scan < 20:
            return
        self._last_link_scan = time.time()
        self.detect_open_projects()
        self.scan_recent_projects(quick=True)

    def scan_recent_projects(self, force=False, quick=False):
        if self._scanning or not (core.IS_WINDOWS or core.IS_MAC):
            if force and not (core.IS_WINDOWS or core.IS_MAC):
                self.status_lbl.setText("> project scanning only works on Windows and Mac.")
            return
        self._scanning = True
        self._update_dest_label()
        # quick = only Premiere's own recent-projects list (instant); the full disk walk runs at launch
        # and every 30 minutes.
        t = Task(lambda: (core.find_recent_premiere_projects(scan_seconds=0.0 if quick else 6.0), rlink.recent()))
        t.sig.done.connect(self._recent_found)
        t.sig.failed.connect(lambda _: setattr(self, "_scanning", False))
        self._start(t, self.bg_pool)

    def _recent_found(self, result):
        self._scanning = False
        prem, res = result if isinstance(result, tuple) else (result, [])
        self.recent_projects = prem or []
        self.resolve_recent = res or []
        for r in self.resolve_recent:
            if r.get("home"):
                self.resolve_homes.setdefault(r["project"], r["home"])
        self._rebuild_targets()

    def _rebuild_targets(self):
        current = self.proj_cb.currentData()
        entries = [("", "— none: use fallback folder —")]
        seen = set()

        def add(key, label):
            if key.lower() not in seen:
                seen.add(key.lower())
                entries.append((key, label))

        rs = self.resolve_state
        resolve_mode = self.editor == "resolve"
        if resolve_mode:
            entries[0] = ("", "— no resolve project: use fallback folder —")
            if rs.get("running") and rs.get("project"):
                add(f"resolve|{rs['project']}", f"{'LIVE' if rs.get('mode') == 'api' else 'OPEN'}    {rs['project']}")
            recents = [(r["time"], f"resolve|{r['project']}", f"RECENT  {r['project']}  ({core.ago(r['time'])})")
                       for r in self.resolve_recent]
            for item in reversed(self.pinned):
                add(item, f"FOLDER  {Path(item.split('|', 1)[1]).name}/")
        else:
            for p in self.open_projects:
                add(f"proj|{p}", f"{'LIVE' if p == self.bridge_project else 'OPEN'}    {p.name}")
            for item in reversed(self.pinned):
                kind, path = item.split("|", 1)
                add(item, f"FOLDER  {Path(path).name}/")
            recents = [(t, f"proj|{p}", f"RECENT  {p.name}  ({core.ago(t)})") for p, t in self.recent_projects]
        for _, key, label in sorted(recents, key=lambda x: x[0], reverse=True):
            add(key, label)

        self.proj_cb.blockSignals(True)
        self.proj_cb.clear()
        for key, label in entries:
            self.proj_cb.addItem(label, key)
            tip = str(self._dest_for(key) or "") if key.startswith("resolve|") else key.split("|", 1)[-1]
            self.proj_cb.setItemData(self.proj_cb.count() - 1, tip, Qt.ToolTipRole)
        keep = self._user_picked or (self._dest_locked and current)
        idx = self.proj_cb.findData(current) if (keep and current is not None) else -1
        if idx < 0:
            newest = max(recents, key=lambda x: x[0])[1] if recents else None
            if resolve_mode:
                auto = (f"resolve|{rs['project']}" if rs.get("running") and rs.get("project") else newest or "")
            else:
                auto = f"proj|{self.open_projects[0]}" if self.open_projects else newest or current or ""
            idx = max(0, self.proj_cb.findData(auto))
        self.proj_cb.setCurrentIndex(idx)
        self.proj_cb.blockSignals(False)
        self._update_dest_label()

    def _user_chose_project(self, _):
        self._user_picked = True
        self._update_dest_label()

    def _pin(self, key: str):
        if key in self.pinned:
            self.pinned.remove(key)
        self.pinned.append(key)
        self.pinned = self.pinned[-6:]
        self._user_picked = True
        self._rebuild_targets()
        self.proj_cb.setCurrentIndex(self.proj_cb.findData(key))
        self._update_dest_label()

    def _editor_changed(self, _=None):
        self.editor = self.editor_cb.currentData() or "premiere"
        self.settings.setValue("editor", self.editor)
        self._user_picked = False
        self._rebuild_targets()
        self._update_bridge_label()

    def _forget_resolve_dir(self, name: str):
        self.resolve_dirs.pop(name, None)
        self.settings.setValue("resolve_dirs", json.dumps(self.resolve_dirs))
        self._rebuild_targets()

    def _pick_resolve_base(self):
        start = self.resolve_base or str(rlink.default_base().parent)
        d = QFileDialog.getExistingDirectory(self, "Main Resolve folder — each project gets its own folder in here", start)
        if d:
            self._set_resolve_base(str(Path(d)))

    def _set_resolve_base(self, d: str):
        self.resolve_base = d
        self.settings.setValue("resolve_base", d)
        self._rebuild_targets()

    def _pick_folder(self):
        t = self.target()
        if t and t[0] == "resolve":
            name = str(t[1])
            start = str((self._dest_for(f"resolve|{name}") or Path.home()).parent)
            d = QFileDialog.getExistingDirectory(self, f"Project folder for Resolve project '{name}'", start)
            if d:
                self.resolve_dirs[name] = str(Path(d))           # for this project, until Hunter closes
                self._user_picked = True
                self._rebuild_targets()
            return
        d = QFileDialog.getExistingDirectory(self, "Send downloads to this folder", str(Path.home()))
        if d:
            self._pin(f"dir|{Path(d)}")

    def target(self) -> tuple[str, Path] | None:
        d = self.proj_cb.currentData()
        if not d:
            return None
        kind, path = d.split("|", 1)
        return kind, Path(path)

    def _dest_for(self, key: str) -> Path | None:
        kind, val = key.split("|", 1)
        if kind == "dir":
            return Path(val)
        if kind == "proj":
            return Path(val).parent / self.media_folder_name()
        if kind == "resolve":
            if val in self.resolve_dirs:
                return Path(self.resolve_dirs[val]) / self.media_folder_name()
            return rlink.project_folder(val, self.resolve_homes.get(val), self.resolve_base) / self.media_folder_name()
        return None

    def media_folder_name(self) -> str:
        name = self.folder_edit.text().strip() or "Downloaded Media"
        return "".join(c for c in name if c not in '<>:"/\\|?*').strip() or "Downloaded Media"

    def dest_dir(self) -> Path | None:
        t = self.target()
        if not t:
            return None
        return self._dest_for(self.proj_cb.currentData())

    def _update_dest_label(self):
        t = self.target()
        self.folder_edit.setEnabled(not t or t[0] in ("proj", "resolve"))
        d = self.dest_dir()
        scanning = "  (checking for newer projects…)" if self._scanning else ""
        if not t:
            self.dest_lbl.setText("no target — files stay in the fallback folder until you pick one." + scanning)
        elif t[0] == "resolve":
            name = str(t[1])
            words = self.proj_cb.currentText().split()
            how = words[0] if words else ""
            state = {"LIVE": "open in resolve studio", "OPEN": "open in resolve (the project saved most recently)",
                     "RECENT": "recent resolve project — check it's the right one"}.get(how, "")
            if name in self.resolve_dirs:
                where = "folder you picked (until hunter closes)"
            elif self.resolve_base:
                where = "inside your resolve folder"
            elif self.resolve_homes.get(name):
                where = "its own folder beside the project's footage"
            else:
                where = "no footage yet: default resolve folder"
            self.dest_lbl.setText(f"-> {d}\n   [{state} · {where} · change with BROWSE…]{scanning}")
        else:
            label = self.proj_cb.currentText().split()[0]
            note = {"LIVE": "open in premiere (via bridge)", "OPEN": "open in premiere",
                    "RECENT": "most recently used — check it's the right one",
                    "FOLDER": "folder you picked (until hunter closes)"}.get(label, "")
            self.dest_lbl.setText(f"-> {d}\n   [{note}]{scanning}")

    def _stage_jobs(self, jobs: list[Job], dest: Path | None = None) -> list[Path]:
        """Move each job's files into the destination folder; return their paths."""
        dest = dest or self.dest_dir()
        out = []
        for job in jobs:
            new_files = []
            for p in job.files:
                if not p.exists():
                    continue
                if dest:
                    try:
                        p = core.stage_with_subtitles(p, dest)
                    except OSError as e:
                        self.status_lbl.setText(f"> couldn't move into {dest}: {e}")
                new_files.append(p)
            job.files = new_files
            out += new_files
        self.jobs.viewport().update()
        return out

    def _stage_then(self, jobs: list[Job], dest: Path | None, then):
        """Like _stage_jobs, then call then(paths). Moves within one drive are instant renames and happen
        right away; copies to another drive (a project on an external SSD) run in the background with
        progress, so Hunter never freezes for a big file."""
        dest = dest or self.dest_dir()
        _then = then
        then = lambda paths: (self._credit_jobs(jobs), _then(paths))   # credits follow the file
        files = [p for j in jobs for p in j.files if p.exists()]
        slow = [p for p in files if dest and p.parent.resolve() != Path(dest).resolve()
                and not core.same_drive(p, Path(dest))]
        if not slow:
            then(self._stage_jobs(jobs, dest))
            return
        if self._moving:
            self.toast.pop("STILL MOVING THE LAST FILES — TRY AGAIN IN A MOMENT", ok=False)
            return
        self._moving = True
        total = sum(p.stat().st_size for p in slow) or 1
        done = [0]
        mark = perf.start("move to other drive")

        def work(on_progress):
            out = {}
            for j in jobs:
                new = []
                for p in list(j.files):
                    if not p.exists():
                        continue
                    def counted(n):
                        done[0] += n
                        on_progress(done[0] / total, f"moving to {Path(dest).name}…")
                    new.append(core.stage_with_subtitles(p, Path(dest), counted))
                out[id(j)] = new
            return out

        def finished(result):
            self._moving = False
            mark.done(f"{total // 1_000_000} MB")
            paths = []
            for j in jobs:
                if id(j) in result:
                    j.files = result[id(j)]
                    paths += j.files
            self.jobs.viewport().update()
            self.status_lbl.setText(f"> moved {len(paths)} file{'s' if len(paths) != 1 else ''} to {dest}.")
            then(paths)

        def failed(msg):
            self._moving = False
            self.status_lbl.setText(f"> couldn't move into {dest}: {msg}")
            self.toast.pop("COULDN'T MOVE THE FILE: " + msg.upper()[:90], ok=False, ms=5000)

        t = Task(work, with_progress=True)
        t.sig.progress.connect(lambda f, m: self.status_lbl.setText(f"> {m} {int((f or 0) * 100)}%"))
        t.sig.done.connect(finished)
        t.sig.failed.connect(failed)
        self.status_lbl.setText(f"> moving {total // 1_000_000} MB to {dest}…")
        self._start(t)

    # ------------------------------------------------------------ copy/paste
    def apply_keys(self):
        """Set every shortcut from your settings (called at start and after APPEARANCE changes)."""
        import keybinds
        for action, sc in self._shortcuts.items():
            sc.setKey(QKeySequence(keybinds.key_for(self.settings, action)))
        # Show the current keys on the buttons, so they never mention a shortcut you've changed.
        shown = {a: (keybinds.pretty(keybinds.key_for(self.settings, a))
                     if keybinds.key_for(self.settings, a) else "") for a, _l, _d in keybinds.ACTIONS}
        self.copy_btn.setText("COPY" + (f"  [{shown['copy_clip'].upper()}]" if shown["copy_clip"] else ""))
        self.copy_btn.setToolTip("Copy the selected download, then paste it into Premiere or Resolve"
                                 + (f"  [{shown['copy_clip']}]" if shown["copy_clip"] else ""))
        self.player.show_keys(shown)

    def _copy_key(self):
        """The COPY CLIP key (Ctrl+C / ⌘C by default). If text is selected anywhere, that text is copied as
        usual; a clip is only copied when it's selected in the download list and no text is."""
        fw = QApplication.focusWidget()
        if isinstance(fw, QLineEdit) and fw.hasSelectedText():
            fw.copy()
            return
        if isinstance(fw, (QTextEdit, QPlainTextEdit)) and fw.textCursor().hasSelection():
            fw.copy()
            return
        if isinstance(fw, QComboBox) and fw.lineEdit() and fw.lineEdit().hasSelectedText():
            fw.lineEdit().copy()
            return
        if isinstance(fw, QLabel) and fw.hasSelectedText():
            QApplication.clipboard().setText(fw.selectedText())
            return
        jobs = [j for j in self.jobs.jobs(selected_only=True) if j.state == "DONE"]
        if not jobs:
            if self.jobs.jobs(selected_only=True):
                self.status_lbl.setText("> that download isn't finished yet.")
            return                                   # nothing selected: the key does nothing
        self._flash_jobs(jobs)
        self.copy_selected()

    def _flash_jobs(self, jobs):
        """Blink the copied rows' highlight twice, to show the copy happened."""
        steps = [True, False, True, False]
        def step(i=0):
            for j in jobs:
                j._flash = steps[i]
            self.jobs.viewport().update()
            if i + 1 < len(steps):
                QTimer.singleShot(90, lambda: step(i + 1))
        step()

    def copy_selected(self):
        jobs = [j for j in self.jobs.jobs(selected_only=True) if j.state == "DONE"]
        if not jobs:
            jobs = [j for j in self.jobs.jobs() if j.state == "DONE"][:1]
        if not jobs:
            self.status_lbl.setText("> nothing finished to copy yet.")
            return
        mark = perf.start("copy")
        self._stage_then(jobs, None, lambda paths: self._copy_ready(jobs, paths, mark))

    def _copy_ready(self, jobs, paths, mark):
        if not paths:
            self.status_lbl.setText("> those files no longer exist.")
            return
        self._clip_jobs = jobs
        QApplication.clipboard().setMimeData(file_mime(paths))
        mark.done(f"{len(paths)} file(s)")
        QTimer.singleShot(150, self.hook.arm)            # remember *this* clipboard contents
        where = "selected bin" if self.paste_cb.currentIndex() == 0 else "timeline (ripple insert)"
        self.status_lbl.setText(f"> copied {len(paths)} file{'s' if len(paths) > 1 else ''}. in premiere / resolve studio: "
                                f"{core.PASTE_KEY.lower()} -> {where}, {core.ALT_PASTE_KEY.lower()} -> the other.")

    def _editor_paste(self, kind: str, app: str):
        if app == "premiere":
            self._premiere_paste(kind)
        elif app == "resolve":
            self._resolve_paste(kind)
        elif app == "resolve-free" and time.time() - self._last_free_tip > 20:
            self._last_free_tip = time.time()
            self.toast.pop("RESOLVE ISN'T LETTING HUNTER IN (FREE VERSION, OR EXTERNAL SCRIPTING OFF) — "
                           "DRAG THE CLIP FROM HUNTER'S LIST INTO RESOLVE INSTEAD", ok=False, ms=6000)

    # --------------------------------------------------------------- resolve
    def _resolve_line(self) -> str:
        rs = self.resolve_state
        if not rs.get("running"):
            return "resolve: not running"
        if rs.get("mode") == "api":
            return (f"resolve: LINKED ({(rs.get('product') or 'resolve').lower()} {rs.get('version', '')}) · "
                    f"{core.PASTE_KEY.lower()} works there too · timeline = at playhead on a free track")
        return ("resolve: open, but it isn't letting other apps in — folders still work; drag clips in from [06]. "
                "(resolve studio: preferences > system > general > external scripting using: local)")

    def _poll_resolve(self):
        if self._resolve_busy:
            return
        self._resolve_busy = True
        recheck = time.time() - self._resolve_api_checked > 60
        prev = dict(self.resolve_state)

        api_fresh = time.time() - getattr(self, "_resolve_api_at", 0) < 20

        def probe():
            if not rlink.running():
                return {"running": False}
            if prev.get("mode") == "api" and api_fresh:
                return {**prev, "checked": False}     # asked Resolve recently: don't start a helper every 6 s
            if prev.get("mode") != "free" or recheck:
                st = rlink.status()
                if st.get("ok"):
                    home = rlink.media_home(st.get("media") or [])
                    return {"running": True, "mode": "api", "project": st.get("project", ""),
                            "product": st.get("product", ""), "version": st.get("version", ""),
                            "home": str(home or ""), "checked": True}
            d = rlink.describe()
            return {"running": True, "mode": "free", "checked": recheck or prev.get("mode") != "free", **d}

        t = Task(probe)
        t.sig.done.connect(self._resolve_polled)
        t.sig.failed.connect(lambda _: setattr(self, "_resolve_busy", False))
        self._start(t, self.bg_pool)

    def _resolve_polled(self, st: dict):
        self._resolve_busy = False
        if st.get("checked"):
            self._resolve_api_checked = time.time()
        if st.get("mode") == "api" and st.get("checked") is not False:
            self._resolve_api_at = time.time()
        old = (self.resolve_state.get("running"), self.resolve_state.get("mode"),
               self.resolve_state.get("project"), self.resolve_state.get("home"))
        self.resolve_state = st
        self.hook.catch_resolve = st.get("mode") == "api"
        if st.get("project") and st.get("home"):
            self.resolve_homes[st["project"]] = st["home"]
        if old != (st.get("running"), st.get("mode"), st.get("project"), st.get("home")):
            self._rebuild_targets()
        self._update_bridge_label()

    def _resolve_paste(self, kind: str):
        primary = "bin" if self.paste_cb.currentIndex() == 0 else "timeline"
        action = primary if kind == "primary" else ("timeline" if primary == "bin" else "bin")
        rs = self.resolve_state
        t = self.target()
        if t and t[0] == "dir":
            dest = t[1]
        elif rs.get("project"):
            dest = self._dest_for(f"resolve|{rs['project']}")
        else:
            dest = self.dest_dir()
        self._stage_then(self._clip_jobs, dest, lambda paths: self._resolve_send(action, paths))

    def _resolve_send(self, action, paths):
        if not paths:
            self.toast.pop("THE COPIED FILE IS GONE", ok=False)
            return
        self.toast.pop("PASTING INTO RESOLVE…")
        mark = perf.start("paste into resolve")

        def work():
            files = []
            for p in paths:
                f = core.media_facts(p)                    # one ffprobe run per file, remembered
                v, a = f["video"], f["audio"]
                files.append({"path": str(p), "seconds": f["duration"] or 0,
                              "video": bool(v) and v not in ("mjpeg", "png"), "audio": bool(a)})
            return rlink.paste(action, files)

        task = Task(work)
        task.sig.done.connect(lambda r: (mark.done(r.get("message", "")[:60]),
                                         self.toast.pop(r.get("message", "done").upper()[:140], ok=bool(r.get("ok")),
                                                        ms=4000)))
        task.sig.failed.connect(lambda m: self.toast.pop(m.upper()[:120], ok=False, ms=5000))
        self._start(task)

    def _premiere_paste(self, kind: str):
        primary = "bin" if self.paste_cb.currentIndex() == 0 else "timeline"
        action = primary if kind == "primary" else ("timeline" if primary == "bin" else "bin")
        st = link.status()
        if not st:
            if not link.is_installed():
                self.toast.pop("PREMIERE BRIDGE NOT INSTALLED — CLICK INSTALL BRIDGE IN HUNTER, RESTART PREMIERE",
                               ok=False, ms=5000)
            else:
                self.toast.pop("PREMIERE BRIDGE ISN'T ANSWERING — IN PREMIERE OPEN "
                               "WINDOW > EXTENSIONS (LEGACY) > HUNTER BRIDGE", ok=False, ms=6000)
            return
        t = self.target()
        if t and t[0] == "dir":
            dest = t[1]
        elif st.get("project"):
            dest = Path(st["project"]).parent / self.media_folder_name()
        else:
            dest = self.dest_dir()
        self._stage_then(self._clip_jobs, dest, lambda paths: self._premiere_send(action, paths))

    def _premiere_send(self, action, paths):
        if not paths:
            self.toast.pop("THE COPIED FILE IS GONE", ok=False)
            return
        self.toast.pop("PASTING…")
        mark = perf.start("paste into premiere")
        task = Task(link.send, action, [str(p) for p in paths])
        task.sig.done.connect(lambda r: (mark.done(r.get("message", "")[:60]),
                                         self.toast.pop(r.get("message", "done").upper(), ok=bool(r.get("ok")))))
        task.sig.failed.connect(lambda m: self.toast.pop(m.upper()[:120], ok=False, ms=5000))
        self._start(task)

    def _reveal(self, jobs):
        for job in jobs[:1]:
            if not job or not job.files:
                continue
            p = job.files[0]
            if core.IS_WINDOWS and p.exists():
                subprocess.Popen(["explorer", "/select,", str(p)])
            elif core.IS_MAC and p.exists():
                subprocess.Popen(["open", "-R", str(p)])
            else:
                QDesktopServices.openUrl(QUrl.fromLocalFile(str(p.parent)))

    def resizeEvent(self, e):
        super().resizeEvent(e)
        self._reflow()

    def _reflow(self):
        """Side-by-side panels stack when the window gets too narrow for both."""
        if not hasattr(self, "opts_row"):
            return
        need = (self.opts_box.minimumSizeHint().width() + self.prem_box.minimumSizeHint().width()
                + self.opts_row.spacing() + 40)
        want = QBoxLayout.TopToBottom if self.scroll.viewport().width() < need else QBoxLayout.LeftToRight
        if self.opts_row.direction() != want:
            self.opts_row.setDirection(want)

    def open_settings(self):
        settings_dialog.SettingsDialog(self, self.settings, self.reskin).exec()

    def reskin(self):
        """Re-apply colours and font size everywhere after a settings change."""
        import timeline as tl_mod
        apply_theme(QApplication.instance())
        tl_mod.ACCENT = QColor(theme.FG)
        tl_mod.ACCENT_DIM = QColor(theme.FG_DIM)
        if getattr(self, "_shortcuts", None):
            self.apply_keys()
        if self._tx_win is not None:
            self._tx_win.restyle()
        self.jobs.relayout()
        for w in QApplication.allWidgets():
            w.update()
        # Bigger text needs a wider window: grow to fit (up to the screen) instead of cutting things off.
        QTimer.singleShot(0, self._fit_width)
        QTimer.singleShot(0, self._reflow)

    def _fit_width(self):
        self.body.adjustSize()
        need = self.body.minimumSizeHint().width() + self.scroll.verticalScrollBar().sizeHint().width() + 24
        scr = self.screen().availableGeometry() if self.screen() else None
        if scr is not None:
            need = min(need, scr.width())
        if need > self.width():
            self.resize(need, self.height())

    def _reset_header(self):
        theme.reset_header_image()
        self.backdrop.reload_header()

    def _pick_library(self):
        d = QFileDialog.getExistingDirectory(self, "Fallback download folder", str(self.library))
        if d:
            self.library = Path(d)
            self.lib_lbl.setText(d)

    # ------------------------------------------------------------- download
    def _update_mode(self):
        video = self.mode_video.isChecked()
        for w in (self.quality_cb, self.quality_lbl):
            w.setVisible(video)
        for w in (self.audio_cb, self.audio_lbl):
            w.setVisible(not video)
        self._refresh_plan()

    def _convert_key(self) -> str:
        return core.CONVERT_KEYS[self.convert_cb.currentIndex()]

    def _request(self, url, info, sections) -> core.DownloadRequest:
        target = self._convert_key()
        # Save straight into the destination folder, so big files never get copied
        # across drives (e.g. to a project on an external SSD) after downloading.
        out_dir = self.dest_dir() if (self.auto_chk.isChecked() and self.dest_dir()) else self.library
        return core.DownloadRequest(
            url=url, out_dir=out_dir, audio_only=self.mode_audio.isChecked(),
            quality=self.quality_cb.currentText(), audio_format=self.audio_cb.currentText(),
            sections=sections, accurate_cuts=self.accurate_chk.isChecked(),
            premiere_compatible=target != "keep", convert_to=target,
            cookies_browser=self._browser_choice(), auth=self._auth(), info_raw=info.raw if info else None,
            file_name=(self.custom_name or "") if (info is not None and info is self.info) else "",
            subtitles=self.subs_chk.isChecked(),
            subtitle_lang=self._tx_track.code if (self._tx_track and info is not None and info is self.info) else "")

    def _refresh_plan(self, *_):
        """Tell the user up front whether Premiere 2025 can open what will be downloaded."""
        info = self.info
        if not info or not info.raw or not hasattr(self, "plan_lbl"):
            return
        req = self._request(info.source_url, info, None)
        t = Task(core.plan, info.raw, req)
        t.sig.done.connect(lambda p, src=info.source_url: self._show_plan(p, src))
        t.sig.failed.connect(lambda _m: self.plan_lbl.setText(""))
        self._start(t)

    def _show_plan(self, p: dict, src: str):
        if not self.info or self.info.source_url != src:
            return
        names = {"h264": "H.264", "hevc": "HEVC", "vp9": "VP9", "av1": "AV1", "aac": "AAC", "opus": "Opus",
                 "mp3": "MP3", "vorbis": "Vorbis", "flac": "FLAC"}
        what = " + ".join(names.get(x, x.upper()) for x in (p["video"], p["audio"]) if x)
        res = f"{p['height']}p " if p.get("height") and not self.mode_audio.isChecked() else ""
        size = f"  (~{p['size'] / 1e6:.0f} MB)" if p.get("size") else ""
        if p.get("unknown"):
            self.plan_lbl.setObjectName("dim")
            tname = self.convert_cb.currentText().split(" —")[0]
            after = ("converted to " + tname + " if Premiere 2025 can't open it") if self._convert_key() != "keep" \
                else "converting is off"
            self.plan_lbl.setText(f"? this site doesn't say which format it is — checked after download; {after}{size}")
        elif p["ok"]:
            self.plan_lbl.setObjectName("dim")
            self.plan_lbl.setText(f"✓ {res}{what} — opens in Premiere 2025 as is{size}")
        else:
            target = self._convert_key()
            tip = ""
            if p.get("h264_max") and p.get("height") and p["h264_max"] < p["height"] and not self.mode_audio.isChecked():
                tip = f"  tip: pick {p['h264_max']}p for an H.264 version that needs no converting."
            if target == "keep":
                msg = f"!! {res}{what} — Premiere 2025 can't open this, and converting is off.{tip}"
            else:
                tname = self.convert_cb.currentText().split(" —")[0]
                msg = f"!! {res}{what} — Premiere 2025 can't open this: converts to {tname} while downloading.{tip}"
            self.plan_lbl.setObjectName("warn")
            self.plan_lbl.setText(msg + size)
        self.plan_lbl.style().unpolish(self.plan_lbl)
        self.plan_lbl.style().polish(self.plan_lbl)

    def download(self):
        url = self._norm_url()
        if not url:
            self.status_lbl.setText("> paste a url first.")
            return
        info = self.info if (self.info and self.info.source_url == url) else None
        sections = self.timeline.sections() if (info and self.cut_box.isVisible()) else None
        self.player.pause()
        req = self._request(url, info, sections)
        detail = []
        if sections:
            detail.append(f"{len(sections)} section{'s' if len(sections) > 1 else ''}")
        detail.append("audio" if req.audio_only else self.quality_cb.currentText().split()[0].lower())
        if self.title_edit.isVisible():
            self._finish_rename(True)            # pressed Go mid-rename: keep what was typed
        req.file_name = (self.custom_name or "") if info is self.info and info is not None else ""
        job = Job(title=(req.file_name or info.title) if info else url, url=url, detail=" · ".join(detail))
        pl = {}
        if info:
            try:
                pl = core.plan(info.raw, req)
                job.size = int(pl.get("size") or 0)     # the site's own estimate
            except Exception:  # noqa: BLE001
                job.size = 0
        if self.space_chk.isChecked() and not self._room_for(req, job.size, info, pl):
            self.status_lbl.setText("> download cancelled: not enough free space.")
            return
        item = QListWidgetItem()
        item.setData(JOB_ROLE, job)
        self.jobs.insertItem(0, item)
        self._last_action = "download"
        self._run_job(job, req)
        self.status_lbl.setText(f"> job #{job.id} queued. you can start another.")

    def _room_for(self, req, size: int, info, pl: dict) -> bool:
        """Free-space check before a download. True = go ahead (there's room, or you said so)."""
        drive = core.drive_label(req.out_dir)
        queued = sum(max(0, j.size - j.done_bytes) for j in self.jobs.jobs()
                     if j.active and j.dest and core.drive_label(j.dest) == drive)
        converting = bool(req.premiere_compatible and req.convert_to != "keep" and pl and not pl.get("ok", True))
        chk = core.space_check(req.out_dir, size, sections=req.sections,
                               duration=(info.duration if info else None), converting=converting,
                               already_queued=queued)
        if chk["ok"]:
            return True
        gb = lambda n: f"{n / 1e9:.1f} GB"
        if chk["known"]:
            why = [f"This download needs about {gb(chk['need'])}"]
            extras = []
            if converting:
                extras.append("room to convert it for Premiere")
            if queued:
                extras.append(f"{gb(queued)} still to come from other downloads")
            if extras:
                why[0] += " (including " + " and ".join(extras) + ")"
            msg = f"{why[0]}, but {chk['drive']} has {gb(chk['free'])} free."
        else:
            msg = (f"{chk['drive']} only has {gb(chk['free'])} free, and this site doesn't say how big the "
                   f"download will be.")
        msg = msg[:1].upper() + msg[1:]
        box = QMessageBox(self)
        box.setWindowTitle("NOT ENOUGH SPACE?")
        box.setIcon(QMessageBox.Warning)
        box.setText(msg)
        box.setInformativeText("If the drive fills up, the download will fail part-way. Free up space, pick a "
                               "lower quality or a shorter section, or download anyway.")
        go = box.addButton("DOWNLOAD ANYWAY", QMessageBox.AcceptRole)
        box.addButton("CANCEL", QMessageBox.RejectRole)
        box.exec()
        return box.clickedButton() is go

    # ------------------------------------------------------------- credits
    def _credit_jobs(self, jobs):
        """Add finished downloads to the credits file in whichever folder each file is now in."""
        if not self.credits_chk.isChecked():
            return
        import credits
        for job in jobs:
            req = getattr(job, "request", None)
            files = [f for f in job.files if f.exists()]
            if req is None or not files:
                continue
            by_folder = {}
            for f in files:
                by_folder.setdefault(f.parent, []).append(f)
            for folder, fs in by_folder.items():
                try:
                    credits.add(folder, credits.entry_from(req.info_raw, req.url, req.sections, fs))
                except Exception as e:  # noqa: BLE001 - never let the credits file break a download
                    perf.note("credits", f"couldn't update credits file: {e.__class__.__name__}")

    def _run_job(self, job: Job, req: core.DownloadRequest):
        job.state, job.cancel, job.progress, job.message = "WAIT", False, None, "waiting for a free slot"
        job.request = req
        job.dest, job.finished, job.eta, job.done_bytes = req.out_dir, 0.0, None, 0
        job._phase = None
        t = Task(core.download, req, with_progress=True, is_cancelled=lambda: job.cancel,
                 on_title=lambda title: None if req.file_name else setattr(job, "title", title))

        def progress(frac, msg):
            if job.state != "RUN":
                job.state, job.started = "RUN", time.time()
                self._downloads_changed()
            job.progress = frac
            if msg:
                job.message = msg.lower()
            self._update_job_stats(job, req, frac)

        t.sig.progress.connect(progress)
        t.sig.done.connect(lambda paths: self._job_done(job, paths))
        t.sig.failed.connect(lambda msg: self._job_failed(job, msg))
        self._start(t, self.job_pool)

    def _update_job_stats(self, job: Job, req, frac):
        """Size and time left for the row's SIZE and ETA columns."""
        st = req.stats
        now = time.time()
        if st.get("total"):
            job.size = max(job.size, int(st["total"]))
        job.done_bytes = int(st.get("done") or 0)
        eta = None
        if st.get("eta") is not None and now - st.get("t", 0) < 3:
            eta = float(st["eta"])
        elif st.get("total") and st.get("speed") and now - st.get("t", 0) < 3:
            eta = max(0.0, (st["total"] - st.get("done", 0)) / max(1.0, st["speed"]))
        elif frac is not None:
            # No byte counts (cutting / converting): judge from how fast the bar is moving.
            ph = job._phase
            if ph is None or frac < ph[1] - 0.02:
                job._phase = ph = (now, frac)
            dt, df = now - ph[0], frac - ph[1]
            if dt > 1.5 and df > 0.01:
                eta = (1.0 - frac) * dt / df
        if eta is not None:
            job.eta = eta if job.eta is None else 0.7 * job.eta + 0.3 * eta     # smooth out the jitter
        elif frac is None:
            job.eta = None

    def _job_done(self, job: Job, paths: list[Path]):
        job.files = list(paths)
        job.finished = time.time()
        QTimer.singleShot(0, self._downloads_changed)
        if not paths:
            job.state, job.message = "FAIL", "finished, but no file was produced"
            return
        job.state, job.progress = "DONE", 1.0
        try:
            job.size = sum(p.stat().st_size for p in paths if p.exists())
        except OSError:
            pass
        if self.auto_chk.isChecked() and self.dest_dir():
            self._stage_then([job], None, lambda _paths: None)     # records credits once it's in place
        else:
            self._credit_jobs([job])
        note = ""
        req = getattr(job, "request", None)
        if req is not None and req.subtitles:
            subs = req.stats.get("subtitles") or []
            note = (f" + {len(subs)} subtitle file{'s' if len(subs) != 1 else ''}" if subs
                    else f" (no subtitles: {req.stats.get('subtitles_error', 'none in that part')})")
        self.status_lbl.setText(f"> job #{job.id} done: {len(paths)} file{'s' if len(paths) > 1 else ''}{note}.")

    def _job_failed(self, job: Job, msg: str):
        job.finished = time.time()
        QTimer.singleShot(0, self._downloads_changed)
        if msg == "__cancelled__":
            job.state, job.message, job.progress = "ABORT", "aborted", 0.0
            return
        req = getattr(job, "request", None)
        if (req and not req.info_raw and self._no_video_found(msg) and sniffer.AVAILABLE
                and not core.has_own_plugin(req.url)
                and not getattr(job, "sniffed", False)):
            job.sniffed = True
            job.state, job.message, job.progress = "RUN", "no plugin for this page — catching the stream in the browser", None

            def got(info, job=job, req=req):
                req.info_raw = info.raw
                job.title = info.title
                self._run_job(job, req)
            self.sniff_headless(req.url, on_done=got,
                                on_fail=lambda m, job=job: self._job_failed(job, "Couldn't find a video on that page. "
                                                                             "Try SNIFF to pick it by hand."))
            return
        job.state, job.message, job.progress = "FAIL", msg.splitlines()[0][:200].lower(), 0.0
        self._handle_error(msg, job)

    def _handle_error(self, msg: str, job: Job | None = None):
        self.banner.status = "ACCESS DENIED" if (core.needs_video_password(msg) or core.login_wall(msg)) else "FAULT"
        if core.needs_video_password(msg):
            self.access_btn.setChecked(True)
            wrong = "wrong" in msg.lower() or "incorrect" in msg.lower()
            pwd, ok = QInputDialog.getText(self, "HUNTER :: PASSWORD",
                                           ("That password didn't work. " if wrong else "")
                                           + "This video is password-protected.\nEnter the video's password:",
                                           QLineEdit.Password, self.vpass_edit.text())
            if ok and pwd:
                self.vpass_edit.setText(pwd)
                if job is not None:
                    job.request.auth = self._auth()
                    self._run_job(job, job.request)
                else:
                    self.fetch()
            else:
                self.status_lbl.setText("> needs the video's password — enter it under [04] ACCESS.")
            return
        low = msg.lower()
        if core.login_wall(msg):
            self.access_btn.setChecked(True)
            site = "Instagram" if "instagram" in low else "This site"
            hint = (f"\n\n{site} only shows this to logged-in visitors right now (it does this on and off). Hunter "
                    "already tried the logins of every browser on this computer it could read.\n\nTo fix it: log in "
                    f"to {site.replace('This site', 'the site')} in Firefox (or the browser picked under [04] ACCESS → "
                    "'use logins from'), then try again. Chrome and Edge on Windows lock their logins away from "
                    "other apps, so Firefox is the reliable choice there.")
        elif "[youtube]" in low:
            hint = ("\n\nYouTube changes often, and Hunter's site support has to keep up. Press UPDATE SITE SUPPORT "
                    "(try nightly if stable doesn't help), then close and reopen Hunter. If it mentions signing in or "
                    "bots, log in to YouTube in the browser picked under [04] ACCESS.")
        elif "unsupported url" in low:
            hint = "\n\nThat site isn't supported (or the link isn't a video page)."
        elif "unable to extract" in low or "please report this issue" in low:
            # The site's plugin in yt-dlp couldn't read the page: usually the site changed, or it's
            # broken for a while (Bloomberg's has been on and off for years).
            hint = ("\n\nThe part of Hunter that knows this site couldn't read the page. Press UPDATE SITE SUPPORT "
                    "first (try nightly too). If it still fails, the site's support is probably broken for now: open "
                    "the page in your own browser, copy the video's stream link (an address ending in .m3u8 or "
                    ".mp4) with an extension like cat-catch, and paste that link into Hunter instead.")
        else:
            hint = "\n\nIf a site that used to work has stopped, hit UPDATE SITE SUPPORT."
        self.status_lbl.setText("> fault — see details.")
        box = QMessageBox(self)
        box.setIcon(QMessageBox.Warning)
        box.setWindowTitle("HUNTER :: FAULT")
        box.setText(msg[:1500] + hint)
        copy = box.addButton("COPY", QMessageBox.ActionRole)
        copy.setToolTip("Copy the whole error message (to paste into a message or search)")
        box.addButton(QMessageBox.Ok)
        # COPY shouldn't close the box: copy, say so, and stay open.
        copy.clicked.disconnect()
        copy.clicked.connect(lambda: (QApplication.clipboard().setText(msg + hint), copy.setText("COPIED ✓")))
        box.exec()

    def _abort(self, jobs):
        for j in jobs:
            if j.active:
                j.cancel = True
                j.message = "aborting…"

    def _clear_finished(self):
        for i in reversed(range(self.jobs.count())):
            if not self.jobs.item(i).data(JOB_ROLE).active:
                self.jobs.takeItem(i)

    def _job_menu(self, pos):
        item = self.jobs.itemAt(pos)
        if not item:
            return
        job: Job = item.data(JOB_ROLE)
        m = QMenu(self)
        if job.state == "DONE":
            m.addAction(f"Copy (then {core.PASTE_KEY} in Premiere)", self.copy_selected)
            m.addAction("Show in folder", lambda: self._reveal([job]))
        if job.active:
            m.addAction("Abort", lambda: self._abort([job]))
        if job.state in ("FAIL", "ABORT") and getattr(job, "request", None):
            m.addAction("Retry", lambda: self._run_job(job, job.request))
        if not job.active:
            m.addAction("Remove from list", lambda: self.jobs.takeItem(self.jobs.row(item)))
        m.exec(self.jobs.viewport().mapToGlobal(pos))

    def _tune_parallel(self):
        jobs = self.jobs.jobs()
        running = [j for j in jobs if j.state == "RUN"]
        waiting = [j for j in jobs if j.state == "WAIT"]
        cur = self.job_pool.maxThreadCount()
        if not running and not waiting:
            if cur != MAX_PARALLEL:
                self.job_pool.setMaxThreadCount(MAX_PARALLEL)
            self._tune_prev = None
            return
        if not waiting or len(running) < cur or time.time() < self._tune_hold:
            return
        total = core.total_speed()
        if self._tune_prev is None:
            if cur < MAX_PARALLEL_CAP:
                self._tune_prev = (cur, total)
                self.job_pool.setMaxThreadCount(cur + 1)        # try one more
            return
        _, before = self._tune_prev
        if total > before * 1.12 and cur < MAX_PARALLEL_CAP:   # that helped: try another
            self._tune_prev = (cur, total)
            self.job_pool.setMaxThreadCount(cur + 1)
        elif total < before * 1.05:                             # it didn't: step back and leave it a while
            self.job_pool.setMaxThreadCount(max(2, cur - 1))
            self._tune_prev = None
            self._tune_hold = time.time() + 90

    def _warm_up(self):
        """Get the slow first-time work (site list, reading browser logins) done while you're still pasting."""
        browser = core.resolve_browser(self._browser_choice())

        def warm():
            core._site_extractors()
            if browser:
                core._browser_cookie_file(browser)
        self._start(Task(warm), self.bg_pool)

    def _auto_update(self):
        """Every few days Hunter fetches the latest site fixes. It does that as you close it, never
        while it's running: replacing the download engine mid-session can confuse lookups until a restart."""
        last = float(self.settings.value("last_auto_update", 0) or 0)
        self._update_due = time.time() - last >= 3 * 86400

    # ------------------------------------------------------- Hunter updates
    def check_app_update(self, quiet: bool):
        """Look for a newer Hunter on GitHub. Quiet = the automatic daily check: no messages unless
        there's something new."""
        import updater
        if quiet:
            if not updater.source():
                return
            last = float(self.settings.value("last_app_update_check", 0) or 0)
            if time.time() - last < 20 * 3600 and not self.settings.value("app_update_seen", ""):
                return
            self.settings.setValue("last_app_update_check", time.time())
        else:
            self.app_upd_btn.setText("CHECKING…")
        t = Task(updater.check)
        t.sig.done.connect(lambda info: self._app_update_checked(info, quiet))
        t.sig.failed.connect(lambda msg: self._app_update_failed(msg, quiet))
        self._start(t, self.bg_pool)

    def _app_update_failed(self, msg, quiet):
        import updater
        self.app_upd_btn.setText("UPDATES")
        if not quiet:
            QMessageBox.information(self, "HUNTER UPDATES",
                                    f"Couldn't check for updates: {msg}.\n\nThis copy is Hunter "
                                    f"{updater.current_version()}.")

    def _app_update_checked(self, info, quiet):
        import updater
        self._app_update = info
        if not info:
            self.app_upd_btn.setText("UPDATES")
            self.settings.setValue("app_update_seen", "")
            if not quiet:
                QMessageBox.information(self, "HUNTER UPDATES",
                                        f"You have the latest Hunter ({updater.current_version()}).")
            return
        self.app_upd_btn.setText(f"UPDATE → {info['version']}")
        self.app_upd_btn.setToolTip(f"Hunter {info['version']} is out (you have {updater.current_version()}). "
                                    "Click to see what's new and install it.")
        if quiet:
            if self.settings.value("app_update_seen", "") != info["version"]:
                self.settings.setValue("app_update_seen", info["version"])
                self.toast.pop(f"HUNTER {info['version']} IS OUT — CLICK UPDATE AT THE BOTTOM", ms=6000)
            return
        self._offer_app_update(info)

    def _offer_app_update(self, info):
        import updater
        notes = info["notes"][:1500] or "(no notes)"
        box = QMessageBox(self)
        box.setWindowTitle("HUNTER UPDATE")
        box.setText(f"Hunter {info['version']} is available (you have {updater.current_version()}).")
        box.setInformativeText("Hunter will download it, close, swap in the new files and reopen. Your settings, "
                               "downloads and logins are kept, and if anything goes wrong the old version is "
                               "put back.")
        box.setDetailedText(notes)
        install = box.addButton("INSTALL AND RESTART", QMessageBox.AcceptRole)
        box.addButton("LATER", QMessageBox.RejectRole)
        box.exec()
        if box.clickedButton() is not install:
            return
        running = [j for j in self.jobs.jobs() if j.active]
        if running:
            QMessageBox.information(self, "HUNTER UPDATE", f"{len(running)} download(s) are still running. "
                                    "Install the update once they've finished.")
            return
        self._download_app_update(info)

    def _download_app_update(self, info):
        import updater
        dlg = QProgressDialog(f"Downloading Hunter {info['version']}…", "CANCEL", 0, 100, self)
        dlg.setWindowTitle("HUNTER UPDATE")
        dlg.setWindowModality(Qt.WindowModal)
        dlg.setMinimumDuration(0)
        dlg.setValue(0)
        stop = []
        dlg.canceled.connect(lambda: stop.append(1))
        t = Task(lambda on_progress: updater.download(info, lambda f: on_progress(f, ""), lambda: bool(stop)),
                 with_progress=True)
        t.sig.progress.connect(lambda f, _m: dlg.setValue(int((f or 0) * 100)))
        t.sig.done.connect(lambda new_dir: (dlg.close(), self._install_app_update(new_dir)))
        t.sig.failed.connect(lambda msg: (dlg.close(), msg != "cancelled" and QMessageBox.warning(
            self, "HUNTER UPDATE", f"The update didn't download: {msg}\n\nNothing was changed.")))
        self._start(t)

    def _install_app_update(self, new_dir):
        import updater
        bridge = link.ext_dest() if link.is_installed() else None
        try:
            updater.apply_and_restart(Path(new_dir), hunter_boot.lock_file(),
                                      hunter_boot.data_dir() / "hunter-update.log", bridge)
        except OSError as e:
            QMessageBox.warning(self, "HUNTER UPDATE", f"Couldn't start the installer: {e}\n\nNothing was changed.")
            return
        self._installing_update = True
        self.close()

    def _update_on_exit(self):
        if not getattr(self, "_update_due", False):
            return
        self.settings.setValue("last_auto_update", time.time())
        lock = hunter_boot.lock_file()
        lock.write_text(str(time.time()))
        # Removes the lock when pip finishes, so a Hunter opened meanwhile waits for it (hunter_boot).
        script = ("import subprocess, sys, os\n"
                  f"subprocess.call([sys.executable, '-m', 'pip', 'install', '-U', '--quiet', "
                  f"'yt-dlp[default,curl-cffi]'])\n"
                  f"os.remove({str(lock)!r})\n")
        cmd = [core.console_python(), "-c", script]
        try:
            if core.IS_WINDOWS:
                # Hidden console (not "detached"): pip and anything it starts share it, so no window
                # appears. It keeps running after Hunter closes.
                subprocess.Popen(cmd, creationflags=0x08000000 | 0x00000200,     # no window, own group
                                 stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                 stderr=subprocess.DEVNULL, close_fds=True)
            else:
                subprocess.Popen(cmd, start_new_session=True, stdin=subprocess.DEVNULL,
                                 stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        except OSError:
            pass

    def _tick_jobs(self):
        running = [j for j in self.jobs.jobs() if j.active]
        busy = [j for j in running if j.state == "RUN" and j.progress is None]
        # The list only needs ~11 redraws a second while a "busy" bar is animating; otherwise twice is plenty.
        want = 90 if busy else 500
        if self.repaint_timer.interval() != want:
            self.repaint_timer.setInterval(want)
        if running:
            self.jobs.viewport().update()
            self.banner.status = f"{len(running)} JOB{'S' if len(running) > 1 else ''} RUNNING"
        elif self.banner.status.endswith("RUNNING"):
            self.banner.status = "ALL JOBS COMPLETE"

    # ------------------------------------------------------------- plumbing
    def _start(self, task: Task, pool: QThreadPool | None = None):
        """Start a task, holding a reference until it reports back (PySide drops
        queued signals from objects that get garbage-collected)."""
        self._live_tasks.add(task)
        release = lambda *_: self._live_tasks.discard(task)  # noqa: E731
        task.sig.done.connect(release)
        task.sig.failed.connect(release)
        task.setAutoDelete(False)
        (pool or self.pool).start(task)

    def update_engine(self):
        self.status_lbl.setText("> updating yt-dlp…")
        nightly = QMessageBox.question(
            self, "HUNTER :: UPDATE", "Get NIGHTLY site fixes?\n\nYes = newest fixes (what Stacher calls nightly; "
            "best when a site just broke)\nNo = stable release") == QMessageBox.Yes
        t = Task(core.update_ytdlp, nightly)
        t.sig.done.connect(lambda m: self.status_lbl.setText("> updated. close and reopen hunter now — lookups can "
                                                             "misbehave until you do."))
        t.sig.failed.connect(self._handle_error)
        self._start(t)


def storyboard_format(raw: dict) -> dict | None:
    """The best of YouTube's preview-strip formats for a filmstrip (tiles around 160 px wide)."""
    sbs = [f for f in (raw or {}).get("formats") or []
           if str(f.get("format_id", "")).startswith("sb") and f.get("fragments") and f.get("columns")
           and f.get("rows") and f.get("fps") and f.get("width")]
    if not sbs:
        return None
    return min(sbs, key=lambda f: (f["width"] < 80, abs(f["width"] - 160)))


def storyboard_frames(raw: dict, times: list[float]) -> list:
    """Cut filmstrip frames out of YouTube's preview strips (runs on a worker thread)."""
    sb = storyboard_format(raw)
    cols, rows, fps = int(sb["columns"]), int(sb["rows"]), float(sb["fps"])
    tw, th = int(sb["width"]), int(sb.get("height") or 90)
    per = cols * rows
    sheets: dict[int, QImage] = {}
    out = []
    for t in times:
        idx = max(0, int(t * fps))
        frag = min(idx // per, len(sb["fragments"]) - 1)
        cell = idx - frag * per if idx // per <= frag else per - 1
        if frag not in sheets:
            data = _fetch_bytes(sb["fragments"][frag]["url"])
            sheets[frag] = QImage.fromData(data) if data else QImage()
        sheet = sheets[frag]
        if sheet.isNull():
            out.append(None)
            continue
        x, y = (cell % cols) * tw, (cell // cols) * th
        if x + tw > sheet.width() or y + th > sheet.height():     # last sheet can be partly empty
            out.append(None)
            continue
        out.append(sheet.copy(x, y, tw, th))
    return out


def _fetch_bytes(url: str) -> bytes | None:
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
        with urllib.request.urlopen(req, timeout=15) as r:
            return r.read()
    except Exception:  # noqa: BLE001
        return None


class WheelGuard(QObject):
    """The scroll wheel never changes a drop-down, slider or number box: it scrolls the page instead,
    so scrolling past the settings can't change them by accident. (Click to change them.)"""

    def eventFilter(self, obj, ev):
        from PySide6.QtCore import QEvent
        if ev.type() != QEvent.Wheel:
            return False
        from PySide6.QtWidgets import QAbstractScrollArea, QAbstractSlider, QAbstractSpinBox, QScrollBar
        if isinstance(obj, QScrollBar) or not isinstance(obj, (QComboBox, QAbstractSlider, QAbstractSpinBox)):
            return False
        p = obj.parentWidget()
        while p is not None and not isinstance(p, QAbstractScrollArea):
            p = p.parentWidget()
        if p is not None:                       # hand the scroll to the page around it
            QApplication.sendEvent(p.verticalScrollBar(), ev)
        return True                             # the setting itself stays as it was


def apply_theme(app: QApplication):
    theme.load_fonts()
    app.setStyle("Fusion")
    p = QPalette()
    for role, col in [(QPalette.Window, theme.BG), (QPalette.Base, "#000000"), (QPalette.AlternateBase, theme.PANEL),
                      (QPalette.WindowText, theme.FG), (QPalette.Text, theme.FG), (QPalette.Button, "#000000"),
                      (QPalette.ButtonText, theme.FG), (QPalette.Highlight, theme.FG),
                      (QPalette.HighlightedText, "#000000"), (QPalette.ToolTipBase, "#000000"),
                      (QPalette.ToolTipText, theme.FG), (QPalette.PlaceholderText, theme.FG_FAINT),
                      (QPalette.Mid, theme.FG_DIM)]:
        p.setColor(role, QColor(col))
    app.setPalette(p)
    app.setStyleSheet(theme.stylesheet())


class _SelectableMessages(QObject):
    """Every message box in Hunter gets selectable text, so errors can be copied and pasted."""

    def eventFilter(self, obj, ev):
        if ev.type() == QEvent.Show and isinstance(obj, QMessageBox):
            obj.setTextInteractionFlags(Qt.TextSelectableByMouse | Qt.TextSelectableByKeyboard)
        return False


def main():
    core.hide_own_console()
    core.clear_cookie_files()                  # in case Hunter didn't get to tidy up last time (crash, power cut)
    if core.IS_WINDOWS:
        import ctypes
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("Slice.VideoDownloader")
    import os
    # The page sniffer presses play on videos it can't see; let them start without a click.
    flags = os.environ.get("QTWEBENGINE_CHROMIUM_FLAGS", "")
    if "autoplay-policy" not in flags:
        os.environ["QTWEBENGINE_CHROMIUM_FLAGS"] = (flags + " --autoplay-policy=no-user-gesture-required").strip()
    if core.IS_MAC:
        # Qt on a Mac activates the whole app whenever any of its windows is raised, so the
        # "Prey Detected!" notice (and paste messages) would yank Hunter in front of your browser.
        os.environ.setdefault("QT_MAC_SET_RAISE_PROCESS", "0")
    QApplication.setAttribute(Qt.AA_ShareOpenGLContexts)   # lets the web browser load later, on first use
    app = QApplication.instance() or QApplication(sys.argv)   # may exist already (update-wait window)
    app.setApplicationName(APP)
    settings_dialog.load_look(QSettings(APP, APP))
    apply_theme(app)
    app._selectable_messages = _SelectableMessages(app)
    app.installEventFilter(app._selectable_messages)
    app._wheel_guard = WheelGuard(app)
    app.installEventFilter(app._wheel_guard)
    icon = HERE / "assets" / "logo.png"
    if not icon.exists():
        icon = HERE / "slice.ico"
    if icon.exists():
        app.setWindowIcon(QIcon(str(icon)))
    try:
        w = MainWindow()
    except Exception as e:  # noqa: BLE001
        hunter_boot.startup_failed(e)
        raise SystemExit(1)
    w.show()
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
