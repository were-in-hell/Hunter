"""Temp-file cleanup that never fails a job, and keyboard shortcut rules."""
import os
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from helpers import temp_dir  # (first: puts Hunter's folder on the import path)
import slice_core as core


class TempCleanup(unittest.TestCase):
    def test_waits_for_the_reader_then_deletes(self):
        f = temp_dir(self) / "slice-progress-x.txt"
        f.write_text("out_time_us=1")
        stop = threading.Event()
        def reader():                      # like the progress reader: keeps reading until told to stop
            while not stop.wait(0.05):
                f.read_text()
        t = threading.Thread(target=reader)
        t.start()
        stop.set()
        core._drop_temp(f, t)
        self.assertFalse(t.is_alive())
        self.assertFalse(f.exists())

    def test_file_in_use_briefly_is_retried(self):
        f = temp_dir(self) / "busy.txt"
        f.write_text("x")
        real, tries = Path.unlink, []
        def flaky(self_, missing_ok=False):
            tries.append(1)
            if len(tries) < 3:
                raise PermissionError(32, "The process cannot access the file because it is being used by another process")
            return real(self_, missing_ok=missing_ok)
        with mock.patch.object(Path, "unlink", flaky):
            core._drop_temp(f)
        self.assertFalse(f.exists())

    def test_file_stuck_in_use_never_fails_the_job(self):
        f = temp_dir(self) / "stuck.txt"
        f.write_text("x")
        with mock.patch.object(Path, "unlink", side_effect=PermissionError(32, "in use")):
            t = time.time()
            core._drop_temp(f)                     # no exception
        self.assertLess(time.time() - t, 3)


try:
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    import keybinds
    from PySide6.QtCore import QSettings
except ImportError:                                # pragma: no cover - no Qt on GitHub's test machine
    keybinds = None


@unittest.skipIf(keybinds is None, "Qt isn't installed here")
class Shortcuts(unittest.TestCase):
    def setUp(self):
        self.s = QSettings(str(temp_dir(self) / "k.ini"), QSettings.IniFormat)

    def test_defaults(self):
        self.assertEqual(keybinds.key_for(self.s, "copy_clip"), "Ctrl+C")
        self.assertEqual(keybinds.key_for(self.s, "play"), "Space")

    def test_your_choice_and_none(self):
        self.s.setValue("key_copy_clip", "Ctrl+K")
        self.assertEqual(keybinds.key_for(self.s, "copy_clip"), "Ctrl+K")
        self.s.setValue("key_play", "")
        self.assertEqual(keybinds.key_for(self.s, "play"), "")

    def test_clash(self):
        self.assertEqual(keybinds.clash(self.s, "copy_clip", "Ctrl+L"), "GO TO LINK BOX")
        self.assertIsNone(keybinds.clash(self.s, "copy_clip", "Ctrl+K"))
        self.assertIsNone(keybinds.clash(self.s, "copy_clip", ""))       # "none" never clashes

    def test_every_default_is_unique(self):
        keys = [d for _a, _l, d in keybinds.ACTIONS]
        self.assertEqual(len(keys), len(set(keys)))


if __name__ == "__main__":
    unittest.main()
