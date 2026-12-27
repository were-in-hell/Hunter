"""Keyboard shortcuts: every action, its default keys, and your choices (set in APPEARANCE).

Keys are written the Qt way ("Ctrl+C"). On a Mac, Qt reads "Ctrl" as the Command key, so the same
setting means Ctrl+C on Windows and ⌘C on a Mac. An empty setting means "no shortcut".
"""
from __future__ import annotations

from PySide6.QtGui import QKeySequence

# (id, what it's called in APPEARANCE, default keys)
ACTIONS = (
    ("copy_clip", "COPY CLIP", "Ctrl+C"),
    ("focus_link", "GO TO LINK BOX", "Ctrl+L"),
    ("play", "PLAY / PAUSE (CUT)", "Space"),
    ("set_in", "SET START (CUT)", "I"),
    ("set_out", "SET END (CUT)", "O"),
    ("go_in", "GO TO START (CUT)", "Shift+I"),
    ("go_out", "GO TO END (CUT)", "Shift+O"),
    ("frame_back", "BACK ONE FRAME (CUT)", "Left"),
    ("frame_fwd", "FORWARD ONE FRAME (CUT)", "Right"),
    ("sec_back", "BACK ONE SECOND (CUT)", "Shift+Left"),
    ("sec_fwd", "FORWARD ONE SECOND (CUT)", "Shift+Right"),
)
DEFAULTS = {a: d for a, _l, d in ACTIONS}
LABELS = {a: l for a, l, _d in ACTIONS}


def key_for(settings, action: str) -> str:
    """The keys for an action: your choice if you made one ("" = none), else the default."""
    v = settings.value(f"key_{action}", None)
    return DEFAULTS[action] if v is None else str(v)


def pretty(keys: str) -> str:
    """How to show keys to a person on this computer (⌘C on a Mac, Ctrl+C on Windows)."""
    return QKeySequence(keys).toString(QKeySequence.NativeText) if keys else "none"


def clash(settings, action: str, keys: str) -> str | None:
    """Which other action already uses these keys, if any."""
    if not keys:
        return None
    want = QKeySequence(keys).toString(QKeySequence.PortableText)
    for other, label, _d in ACTIONS:
        if other != action and QKeySequence(key_for(settings, other)).toString(QKeySequence.PortableText) == want:
            return label
    return None
