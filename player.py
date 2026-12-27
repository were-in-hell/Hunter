"""Embedded video player for picking sections."""
from __future__ import annotations

from PySide6.QtCore import QSize, Qt, QTimer, QUrl, Signal
from PySide6.QtGui import QImage, QPixmap
from PySide6.QtMultimedia import QAudioOutput, QMediaPlayer
from PySide6.QtMultimediaWidgets import QVideoWidget
from PySide6.QtWidgets import QHBoxLayout, QLabel, QPushButton, QSizePolicy, QStackedWidget, QVBoxLayout, QWidget

from slice_core import fmt_time
import theme

FRAME = 1 / 30


class PlayerPanel(QWidget):
    """Streams the video so you can scrub it while placing the in/out handles.

    If a site's stream won't play in Qt's player, it falls back to still
    frames fetched with ffmpeg (frameWanted is emitted; call show_frame()).
    """

    positionChanged = Signal(float)      # seconds
    frameWanted = Signal(float)          # fallback mode: please fetch a still at t
    setIn = Signal(float)
    setOut = Signal(float)
    addSection = Signal(float)
    stalled = Signal(float)
    goIn = Signal()                      # jump to the selected section's start / end (the app knows where)
    goOut = Signal()              # PLAY was pressed but the picture hasn't moved for a while

    def __init__(self, parent=None):
        super().__init__(parent)
        self.duration = 0.0
        self.fallback = False
        self._pending_seek: float | None = None
        self._pos = 0.0

        self.player = QMediaPlayer(self)
        self.audio = QAudioOutput(self)
        self.audio.setVolume(0.8)
        self.player.setAudioOutput(self.audio)
        self.video = QVideoWidget()
        self.video.setStyleSheet("background:#000;")
        self.player.setVideoOutput(self.video)
        self.still = QLabel("", objectName="frame")
        self.still.setAlignment(Qt.AlignCenter)
        self.stack = QStackedWidget()
        self.stack.addWidget(self.video)
        self.stack.addWidget(self.still)
        self.stack.setMinimumHeight(300)
        self.stack.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        self.stack.setStyleSheet(f"border:1px solid {theme.LINE}; background:#000;")

        self.player.positionChanged.connect(self._on_pos)
        self.player.durationChanged.connect(lambda ms: setattr(self, "duration", self.duration or ms / 1000))
        self.player.errorOccurred.connect(self._on_error)
        self.player.playbackStateChanged.connect(self._sync_play_btn)

        # Sites like Instagram send picture and sound as separate streams: play the sound alongside.
        self.aplayer = QMediaPlayer(self)
        self.aout = QAudioOutput(self)
        self.aout.setVolume(0.8)
        self.aplayer.setAudioOutput(self.aout)
        self._has_sep_audio = False
        self.player.playbackStateChanged.connect(self._follow_state)
        self.drift_timer = QTimer(self, interval=1000)
        self.drift_timer.timeout.connect(self._fix_drift)

        # Watchdog: a stream link can stop answering after the first frame (YouTube does this now and
        # then). The player shows no error, it just sits there. If PLAY was pressed and the position
        # hasn't moved for STALL_SECONDS, say so once, so a fresh link can be fetched.
        self._want_play = False
        self._stall_ticks = 0
        self._stall_said = False
        self._last_ms = -1
        self.stall_timer = QTimer(self, interval=1000)
        self.stall_timer.timeout.connect(self._check_stall)

        self.seek_timer = QTimer(self, singleShot=True, interval=45)   # coalesce scrubbing
        self.seek_timer.timeout.connect(self._do_seek)

        # Transport
        self.play_btn = QPushButton("PLAY")
        self.play_btn.setToolTip("Play / pause  [Space]")
        self.play_btn.clicked.connect(self.toggle)
        back = QPushButton("<<")
        back.setToolTip("Back 1 s  [Shift+Left]   (Left = one frame)")
        back.clicked.connect(lambda: self.nudge(-1.0))
        fwd = QPushButton(">>")
        fwd.setToolTip("Forward 1 s  [Shift+Right]   (Right = one frame)")
        fwd.clicked.connect(lambda: self.nudge(1.0))
        to_in = QPushButton("|< IN")
        to_in.setToolTip("Jump to the start of the selected section  [Shift+I]")
        to_in.clicked.connect(self.goIn.emit)
        to_out = QPushButton("OUT >|")
        to_out.setToolTip("Jump to the end of the selected section  [Shift+O]")
        to_out.clicked.connect(self.goOut.emit)
        self.time_lbl = QLabel("0:00.000 / 0:00")
        self.time_lbl.setStyleSheet(f"font-family:'{theme.HEAD_FONT}'; font-size:{theme.fpx('head', 22)}px;")
        self.in_btn = QPushButton("SET IN  [I]")
        self.in_btn.clicked.connect(lambda: self.setIn.emit(self._pos))
        self.out_btn = QPushButton("SET OUT  [O]")
        self.out_btn.clicked.connect(lambda: self.setOut.emit(self._pos))
        self.add_btn = QPushButton("+ SECTION HERE")
        self.add_btn.clicked.connect(lambda: self.addSection.emit(self._pos))
        self.mute_btn = QPushButton("SND ON")
        self.mute_btn.setCheckable(True)
        self.mute_btn.toggled.connect(self._mute)
        self._key_btns = {"back": back, "fwd": fwd, "go_in": to_in, "go_out": to_out}
        row = QHBoxLayout()
        row.setSpacing(6)
        for w in (self.play_btn, to_in, back, fwd, to_out):
            row.addWidget(w)
        row.addSpacing(8)
        row.addWidget(self.time_lbl)
        row.addStretch(1)
        for w in (self.in_btn, self.out_btn, self.add_btn, self.mute_btn):
            row.addWidget(w)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(6)
        lay.addWidget(self.stack, 1)
        lay.addLayout(row)
        self.set_multi(False)

    # --------------------------------------------------------------- API
    def load(self, url: str | None, duration: float, audio_url: str | None = None):
        self.duration = duration or 0.0
        self.fallback = not url
        self._pos = 0.0
        self.stack.setCurrentWidget(self.still if self.fallback else self.video)
        self.still.clear()
        self.still.setText("LOADING STREAM…" if url else "NO PLAYABLE STREAM — SHOWING STILLS")
        self._arm_watchdog(False)
        self._stall_said = False
        self.player.stop()                     # let go of the old stream first: switching videos is quicker
        self.aplayer.stop()
        self._has_sep_audio = bool(url and audio_url)
        self.aplayer.setSource(QUrl(audio_url) if self._has_sep_audio else QUrl())
        if self._has_sep_audio:
            self.aplayer.pause()
        if url:
            if self.player.source() == QUrl(url):
                self.player.setSource(QUrl())    # the same link again (a retry): drop the old connection first
            self.player.setSource(QUrl(url))
            self.player.pause()          # buffer + show first frame without playing
        else:
            self.player.setSource(QUrl())
            self.frameWanted.emit(0.0)
        self._update_label()

    def unload(self):
        self._arm_watchdog(False)
        self.player.stop()
        self.player.setSource(QUrl())
        self.aplayer.stop()
        self.aplayer.setSource(QUrl())
        self._has_sep_audio = False

    def set_multi(self, on: bool):
        self.add_btn.setVisible(on)

    def seek(self, t: float):
        t = max(0.0, min(self.duration or t, t))
        self._pos = t
        self._update_label()
        self.positionChanged.emit(t)
        self._pending_seek = t
        if not self.seek_timer.isActive():
            self.seek_timer.start()

    def show_keys(self, keys: dict):
        """Label the buttons with the current shortcuts (from PREFERENCES → KEYBOARD SHORTCUTS).
        keys: action -> how to show its keys ("" = no shortcut)."""
        def tag(action):
            k = keys.get(action, "")
            return f"  [{k}]" if k else ""
        self.play_btn.setToolTip("Play / pause" + tag("play"))
        self.in_btn.setText("SET IN" + tag("set_in").upper())
        self.out_btn.setText("SET OUT" + tag("set_out").upper())
        b = self._key_btns
        b["back"].setToolTip("Back 1 s" + tag("sec_back") + ("   (one frame:" + tag("frame_back") + ")" if keys.get("frame_back") else ""))
        b["fwd"].setToolTip("Forward 1 s" + tag("sec_fwd") + ("   (one frame:" + tag("frame_fwd") + ")" if keys.get("frame_fwd") else ""))
        b["go_in"].setToolTip("Jump to the start of the selected section" + tag("go_in"))
        b["go_out"].setToolTip("Jump to the end of the selected section" + tag("go_out"))

    def nudge(self, secs: float):
        self.seek(self._pos + secs)

    def toggle(self):
        if self.fallback:
            return
        if self.player.playbackState() == QMediaPlayer.PlayingState:
            self.player.pause()
            self._arm_watchdog(False)
        else:
            self.play()

    def play(self):
        if not self.fallback:
            self.player.play()
            self._arm_watchdog(True)

    def pause(self):
        if not self.fallback:
            self.player.pause()
            self._arm_watchdog(False)

    def position(self) -> float:
        return self._pos

    def show_frame(self, data: bytes | None):
        if not data:
            return
        img = QImage.fromData(data)
        if img.isNull():
            return
        self.still.setPixmap(QPixmap.fromImage(img).scaled(self.still.size() - QSize(4, 4), Qt.KeepAspectRatio,
                                                           Qt.SmoothTransformation))

    # --------------------------------------------------------- internals
    def _do_seek(self):
        if self._pending_seek is None:
            return
        t, self._pending_seek = self._pending_seek, None
        if self.fallback:
            self.frameWanted.emit(t)
        else:
            self.player.setPosition(int(t * 1000))
            if self._has_sep_audio:
                self.aplayer.setPosition(int(t * 1000))

    def _on_pos(self, ms: int):
        if self._pending_seek is not None or self.seek_timer.isActive():
            return
        self._pos = ms / 1000
        self._update_label()
        self.positionChanged.emit(self._pos)

    STALL_SECONDS = 6

    def _arm_watchdog(self, on: bool):
        self._want_play = on
        self._stall_ticks = 0
        self._last_ms = self.player.position()
        if on:
            self.stall_timer.start()
        else:
            self.stall_timer.stop()

    def _check_stall(self):
        if not self._want_play or self.fallback:
            self.stall_timer.stop()
            return
        if self.player.mediaStatus() == QMediaPlayer.EndOfMedia:
            self._arm_watchdog(False)
            return
        ms = self.player.position()
        if ms != self._last_ms:
            self._last_ms, self._stall_ticks = ms, 0
            return
        self._stall_ticks += 1
        if self._stall_ticks >= self.STALL_SECONDS and not self._stall_said:
            self._stall_said = True
            self._arm_watchdog(False)
            self.still.setText("STREAM STALLED — GETTING A FRESH LINK…")
            self.stalled.emit(self._pos)

    def _on_error(self, err, msg):
        if err == QMediaPlayer.NoError:
            return
        self._arm_watchdog(False)
        self.fallback = True
        self.stack.setCurrentWidget(self.still)
        self.still.setText("STREAM WON'T PLAY HERE — SHOWING STILLS")
        self.frameWanted.emit(self._pos)

    def _sync_play_btn(self, state):
        self.play_btn.setText("PAUSE" if state == QMediaPlayer.PlayingState else "PLAY")

    def _follow_state(self, state):
        if not self._has_sep_audio:
            return
        if state == QMediaPlayer.PlayingState:
            self.aplayer.setPosition(self.player.position())
            self.aplayer.play()
            self.drift_timer.start()
        else:
            self.aplayer.pause()
            self.drift_timer.stop()
            self.aplayer.setPosition(self.player.position())

    def _fix_drift(self):
        if self._has_sep_audio and abs(self.aplayer.position() - self.player.position()) > 250:
            self.aplayer.setPosition(self.player.position())

    def _mute(self, on):
        self.audio.setMuted(on)
        self.aout.setMuted(on)
        self.mute_btn.setText("SND OFF" if on else "SND ON")

    def _update_label(self):
        self.time_lbl.setText(f"{fmt_time(self._pos)} / {fmt_time(self.duration, ms=False)}")
