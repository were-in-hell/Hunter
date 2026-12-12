"""Whole downloads through Hunter's own download(): naming, reuse, simultaneous jobs."""
import threading
import unittest

from helpers import Server, isolate_app_data, media, temp_dir  # (first: puts Hunter's folder on the import path)
import slice_core as core

noop = lambda *a: None


class Downloads(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.srv = Server(media())

    @classmethod
    def tearDownClass(cls):
        cls.srv.close()

    def setUp(self):
        isolate_app_data(self)
        self.out = temp_dir(self)

    def dl(self, name, file_name="", **kw):
        req = core.DownloadRequest(url=self.srv.url("ok", name), out_dir=self.out, file_name=file_name,
                                   premiere_compatible=False, **kw)
        return [p.name for p in core.download(req, noop, lambda: False)]

    def files(self):
        return sorted(p.name for p in self.out.iterdir())

    def test_plain_download(self):
        got = self.dl("h264.mp4")
        self.assertEqual(len(got), 1)
        self.assertEqual((self.out / got[0]).read_bytes(), (media() / "h264.mp4").read_bytes())

    def test_your_name_is_used(self):
        self.assertEqual(self.dl("h264.mp4", "Wolf pack: B-roll 3/4"), ["Wolf pack - B-roll 3-4.mp4"])

    def test_same_name_different_video_gets_a_number(self):
        self.dl("h264.mp4", "Clip")
        self.assertEqual(self.dl("video_only.mp4", "Clip"), ["Clip (2).mp4"])

    def test_same_video_again_is_reused_not_duplicated(self):
        self.dl("h264.mp4", "Clip")
        self.assertEqual(self.dl("h264.mp4", "Clip"), ["Clip.mp4"])
        self.assertEqual(self.files(), ["Clip.mp4"])

    def test_someone_elses_file_is_never_overwritten(self):
        (self.out / "Mine.mp4").write_bytes(b"precious")
        self.assertEqual(self.dl("h264.mp4", "Mine"), ["Mine (2).mp4"])
        self.assertEqual((self.out / "Mine.mp4").read_bytes(), b"precious")

    def test_simultaneous_jobs_with_one_name_get_separate_files(self):
        res = []
        ts = [threading.Thread(target=lambda n=n: res.extend(self.dl(n, "Twin")))
              for n in ("h264.mp4", "video_only.mp4")]
        [t.start() for t in ts]
        [t.join() for t in ts]
        self.assertEqual(sorted(res), ["Twin (2).mp4", "Twin.mp4"])

    def test_identical_download_twice_at_once_is_refused(self):
        errors, gate = [], threading.Event()
        real = core._download
        def slow(*a, **k):
            gate.wait(5)
            return real(*a, **k)
        core._download = slow
        self.addCleanup(setattr, core, "_download", real)
        t = threading.Thread(target=lambda: self.dl("h264.mp4"))
        t.start()
        import time; time.sleep(0.3)
        try:
            self.dl("h264.mp4")
        except RuntimeError as e:
            errors.append(e)
        gate.set()
        t.join()
        self.assertTrue(errors, "second identical download wasn't refused")

    def test_missing_file_reports_an_error(self):
        with self.assertRaises(Exception):
            self.dl("nope.mp4")


class Names(unittest.TestCase):
    def test_windows_reserved_names(self):
        self.assertEqual([core.safe_file_name(n) for n in ("CON", "nul.txt", "com1", "Console")],
                         ["CON_", "nul_.txt", "com1_", "Console"])

    def test_forbidden_characters(self):
        self.assertNotRegex(core.safe_file_name('a<b>c:d"e/f\\g|h?i*j'), r'[<>:"/\\|?*]')

    def test_times(self):
        self.assertEqual(core.parse_time(core.fmt_time(3723.5)), 3723.5)

    def test_url_checks(self):
        self.assertTrue(core.valid_url("https://www.youtube.com/watch?v=abc"))
        self.assertFalse(core.valid_url("http://[broken"))
        self.assertEqual(core.find_urls("see https://a.com/x and http://[bad junk"), ["https://a.com/x"])


if __name__ == "__main__":
    unittest.main()
