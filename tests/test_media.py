"""The ffmpeg finishing step: merging, converting for Premiere, and failing safely."""
import shutil
import unittest

from helpers import media, temp_dir  # (first: puts Hunter's folder on the import path)
import slice_core as core

noop = lambda *a: None
never = lambda: False


class Finishing(unittest.TestCase):
    def setUp(self):
        self.d = temp_dir(self)

    def copy(self, name, as_name=None):
        if not (media() / name).exists():
            self.skipTest(f"this ffmpeg can't make the {name} sample")
        p = self.d / (as_name or name)
        shutil.copy(media() / name, p)
        return p

    def codecs(self, p):
        return core.ffprobe_codecs(p)[:2]

    def leftovers(self):
        return [p.name for p in self.d.iterdir() if ".hunter-" in p.name]

    def test_premiere_ready_file_is_left_alone(self):
        src = self.copy("h264.mp4")
        before = src.read_bytes()
        out = core.finalize_media([src], "h264", noop, never)
        self.assertEqual(out, src)
        self.assertEqual(out.read_bytes(), before)

    def test_vp9_opus_is_converted_for_premiere(self):
        out = core.finalize_media([self.copy("vp9.webm")], "h264", noop, never)
        v, a = self.codecs(out)
        self.assertIn(v, core.PREMIERE_OK_VIDEO)
        self.assertIn(a, core.PREMIERE_OK_AUDIO)
        self.assertFalse((self.d / "vp9.webm").exists(), "original should be replaced by the converted file")
        self.assertEqual(self.leftovers(), [])

    def test_separate_video_and_audio_are_merged(self):
        v, a = self.copy("video_only.mp4", "clip.f1.mp4"), self.copy("audio_only.m4a", "clip.f2.m4a")
        out = core.finalize_media([v, a], "h264", noop, never, out_stem=self.d / "clip")
        self.assertEqual(self.codecs(out), ("h264", "aac"))
        self.assertEqual(sorted(p.name for p in self.d.iterdir()), [out.name])

    def test_keep_original_still_merges(self):
        v, a = self.copy("vp9.webm", "x.f1.webm"), self.copy("audio_only.m4a", "x.f2.m4a")
        out = core.finalize_media([v, a], "keep", noop, never, out_stem=self.d / "x")
        self.assertEqual(self.codecs(out)[0], "vp9")

    def test_broken_input_fails_without_losing_anything(self):
        v, a = self.copy("junk.mp4", "j.f1.mp4"), self.copy("audio_only.m4a", "j.f2.m4a")
        with self.assertRaises(RuntimeError):
            core.finalize_media([v, a], "h264", noop, never, out_stem=self.d / "j")
        self.assertTrue(v.exists() and a.exists(), "inputs must survive a failed conversion")
        self.assertEqual(self.leftovers(), [])

    def test_ffmpeg_crashing_midway_leaves_inputs(self):
        src = self.copy("vp9.webm")
        real = core._ffmpeg
        core._ffmpeg = lambda: real() if False else _crashing_ffmpeg(self.d)
        self.addCleanup(setattr, core, "_ffmpeg", real)
        with self.assertRaises(RuntimeError):
            core.finalize_media([src], "h264", noop, never)
        self.assertTrue(src.exists())
        self.assertEqual(self.leftovers(), [])

    def test_cancel_cleans_up(self):
        src = self.copy("vp9.webm")
        with self.assertRaises(core.Cancelled):
            core.finalize_media([src], "h264", noop, lambda: True)
        self.assertTrue(src.exists())
        self.assertEqual(self.leftovers(), [])


def _crashing_ffmpeg(d):
    """A stand-in ffmpeg that writes half a file, complains and exits with an error."""
    import sys
    script = d / "fake_ffmpeg.py"
    script.write_text("import sys\nopen(sys.argv[-1],'wb').write(b'half')\n"
                      "sys.stderr.write('simulated crash\\n')\nsys.exit(1)\n")
    if sys.platform == "win32":
        bat = d / "fake_ffmpeg.bat"
        bat.write_text(f'@"{sys.executable}" "{script}" %*\n')
        return str(bat)
    sh = d / "fake_ffmpeg"
    sh.write_text(f'#!/bin/sh\nexec "{sys.executable}" "{script}" "$@"\n')
    sh.chmod(0o755)
    return str(sh)


class Privacy(unittest.TestCase):
    def test_login_copies_are_private_and_wiped(self):
        import os, stat
        from helpers import isolate_app_data
        isolate_app_data(self)
        p = core.cookie_dir() / "chrome.txt"
        core.write_private(p, "# Netscape HTTP Cookie File\n")
        if os.name != "nt":
            self.assertEqual(stat.S_IMODE(p.stat().st_mode), 0o600)
        core.clear_cookie_files()
        self.assertFalse(p.exists())


if __name__ == "__main__":
    unittest.main()
