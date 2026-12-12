"""Moving finished files into a project folder, and reading facts about media files."""
import os
import unittest
from unittest import mock

from helpers import media, temp_dir  # (first: puts Hunter's folder on the import path)
import shutil
import slice_core as core
import perf


class Moving(unittest.TestCase):
    def setUp(self):
        self.src, self.dst = temp_dir(self), temp_dir(self)
        self.f = self.src / "Clip.mp4"
        self.f.write_bytes(os.urandom(3 * 1024 * 1024))
        (self.src / "Clip.en.srt").write_text("1")
        (self.src / "Clip 2.en.srt").write_text("not mine")

    def names(self, d):
        return sorted(p.name for p in d.iterdir())

    def test_same_drive_is_an_instant_rename(self):
        data = self.f.read_bytes()
        new = core.stage_with_subtitles(self.f, self.dst)
        self.assertEqual(new.read_bytes(), data)
        self.assertEqual(self.names(self.dst), ["Clip.en.srt", "Clip.mp4"])
        self.assertEqual(self.names(self.src), ["Clip 2.en.srt"])

    def test_other_drive_copies_with_progress(self):
        data, seen = self.f.read_bytes(), []
        with mock.patch.object(core, "same_drive", lambda a, b: False):
            new = core.stage_with_subtitles(self.f, self.dst, seen.append)
        self.assertEqual(new.read_bytes(), data)
        self.assertEqual(sum(seen), len(data))
        self.assertFalse(self.f.exists())
        self.assertNotIn(".hunter-moving", " ".join(self.names(self.dst)))

    def test_failed_copy_leaves_original_and_no_half_file(self):
        def boom(n):
            raise OSError("disk unplugged")
        with mock.patch.object(core, "same_drive", lambda a, b: False):
            with self.assertRaises(OSError):
                core.stage_with_subtitles(self.f, self.dst, boom)
        self.assertTrue(self.f.exists())
        self.assertEqual(self.names(self.dst), [])

    def test_name_taken_by_a_different_file(self):
        (self.dst / "Clip.mp4").write_bytes(b"someone else's")
        new = core.stage_with_subtitles(self.f, self.dst)
        self.assertEqual(new.name, "Clip (2).mp4")
        self.assertIn("Clip (2).en.srt", self.names(self.dst))
        self.assertEqual((self.dst / "Clip.mp4").read_bytes(), b"someone else's")

    def test_already_in_place(self):
        self.assertEqual(core.stage_with_subtitles(self.f, self.src), self.f)


class Facts(unittest.TestCase):
    def test_one_probe_gives_everything(self):
        f = core.media_facts(media() / "h264.mp4")
        self.assertEqual((f["video"], f["audio"], f["width"]), ("h264", "aac", 320))
        self.assertAlmostEqual(f["duration"], 3.0, delta=0.2)

    def test_remembered_until_the_file_changes(self):
        p = temp_dir(self) / "a.mp4"
        shutil.copy(media() / "h264.mp4", p)
        core.media_facts(p)
        with mock.patch.object(core.subprocess, "run", side_effect=AssertionError("probed again")):
            core.media_facts(p)                       # cached: no second ffprobe
        shutil.copy(media() / "audio_only.m4a", p)
        os.utime(p, ns=(1, 1))
        self.assertIsNone(core.media_facts(p)["video"])   # changed file: probed afresh

    def test_hung_ffprobe_gives_up(self):
        p = temp_dir(self) / "b.mp4"
        shutil.copy(media() / "h264.mp4", p)
        with mock.patch.object(core.subprocess, "run",
                               side_effect=core.subprocess.TimeoutExpired("ffprobe", 30)):
            self.assertEqual(core.media_facts(p)["video"], None)

    def test_junk_file(self):
        self.assertIsNone(core.media_facts(media() / "junk.mp4")["video"])

    def test_missing_file(self):
        self.assertIsNone(core.media_facts(media() / "nope.mp4")["duration"])


class Timing(unittest.TestCase):
    def test_log_lines_and_size_cap(self):
        d = temp_dir(self)
        with mock.patch.object(perf, "log_file", lambda: d / "t.log"), mock.patch.object(perf, "_MAX", 2000):
            for _ in range(40):
                m = perf.start("hunt")
                m.step("page loaded")
                m.done("ok")
            m.done("again")                            # a second done() is ignored
            text = (d / "t.log").read_text()
        self.assertIn("hunt", text)
        self.assertNotIn("again", text)
        self.assertLess((d / "t.log").stat().st_size, 4000)
        self.assertTrue((d / "t.old.log").exists())


class LinkCheck(unittest.TestCase):
    def test_warm_up_then_fast(self):
        import time
        core.warm_up_link_check()
        t = time.perf_counter()
        self.assertTrue(core.is_supported_url("https://vimeo.com/76979871"))
        self.assertLess(time.perf_counter() - t, 0.1)


if __name__ == "__main__":
    unittest.main()
