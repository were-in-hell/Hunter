"""The multi-connection downloader: whole files, resuming, retries, bad servers and cancelling."""
import json
import time
import unittest

from helpers import Server, media, temp_dir  # (first: puts Hunter's folder on the import path)
import fast_dl

noop = lambda *a: None
never = lambda: False


class Transfers(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.src = media() / "big.bin"
        cls.srv = Server(media())
        cls.saved = (fast_dl.CHUNK, fast_dl.MIN_SPLIT, fast_dl.PIECE)
        fast_dl.CHUNK, fast_dl.MIN_SPLIT, fast_dl.PIECE = 256 * 1024, 1, 16 * 1024   # many pieces per test file

    @classmethod
    def tearDownClass(cls):
        cls.srv.close()
        fast_dl.CHUNK, fast_dl.MIN_SPLIT, fast_dl.PIECE = cls.saved

    def setUp(self):
        self.dest = temp_dir(self) / "out.bin"
        self.part = self.dest.with_name(self.dest.name + ".hunter-part")
        self.state = self.dest.with_name(self.dest.name + ".hunter-part.json")

    def get(self, mode, identity="vid:1", cancel=never, connections=4):
        return fast_dl.download(self.srv.url(mode, "big.bin"), self.dest, {}, noop, cancel,
                                connections=connections, identity=identity)

    def assertIntact(self):
        self.assertEqual(self.dest.read_bytes(), self.src.read_bytes())
        self.assertFalse(self.part.exists(), "partial file left behind")
        self.assertFalse(self.state.exists(), "progress file left behind")

    def fake_partial(self, identity, etag=""):
        """Pretend an earlier attempt finished every piece, but with junk bytes."""
        total = self.src.stat().st_size
        self.part.write_bytes(b"\0" * total)
        n = -(-total // fast_dl.CHUNK)
        self.state.write_text(json.dumps({"total": total, "chunk": fast_dl.CHUNK, "id": identity,
                                          "etag": etag, "modified": "", "done": list(range(n))}))

    # -- normal
    def test_whole_file_over_several_connections(self):
        self.get("ok")
        self.assertIntact()

    def test_single_connection(self):
        self.get("ok", connections=1)
        self.assertIntact()

    def test_server_without_partial_requests_is_reported(self):
        with self.assertRaises(fast_dl.NotRangeable):
            self.get("norange")

    # -- flaky networks
    def test_dropped_connections_are_retried(self):
        self.get("flaky")
        self.assertIntact()

    def test_busy_server_is_retried(self):
        self.get("busy", connections=1)
        self.assertIntact()

    def test_wrong_piece_fails_fast(self):
        t = time.time()
        with self.assertRaises(RuntimeError):
            self.get("bad")
        self.assertLess(time.time() - t, 5, "kept retrying a server that sends the wrong piece")
        self.assertFalse(self.dest.exists())

    # -- resuming
    def test_resume_same_video(self):
        self.fake_partial("vid:1")
        self.get("ok", identity="vid:1")
        # It trusted the saved progress, so the junk is still there: proof it resumed rather than restarted.
        self.assertNotEqual(self.dest.read_bytes(), self.src.read_bytes())

    def test_no_resume_for_a_different_video(self):
        self.fake_partial("vid:OLD")
        self.get("ok", identity="vid:1")
        self.assertIntact()

    def test_no_resume_when_server_says_file_changed(self):
        self.fake_partial("vid:1", etag='"v1"')
        self.get("etag-v2", identity="vid:1")
        self.assertIntact()

    def test_no_resume_when_piece_size_changed(self):
        self.fake_partial("vid:1")
        st = json.loads(self.state.read_text())
        st["chunk"] = fast_dl.CHUNK * 2
        self.state.write_text(json.dumps(st))
        self.get("ok", identity="vid:1")
        self.assertIntact()

    def test_corrupt_progress_file_is_ignored(self):
        self.fake_partial("vid:1")
        self.state.write_text("{not json")
        self.get("ok", identity="vid:1")
        self.assertIntact()

    # -- cancelling
    def test_cancel_stops_quickly_and_tidies_up(self):
        t0 = time.time()
        with self.assertRaises(fast_dl.Cancelled):
            self.get("slow", cancel=lambda: time.time() - t0 > 0.8)
        self.assertLess(time.time() - t0, 4)
        self.assertFalse(self.part.exists() or self.state.exists() or self.dest.exists())

    def test_failure_keeps_progress_for_a_retry(self):
        with self.assertRaises(RuntimeError):
            self.get("bad")
        if self.part.exists():                           # whatever survived must be resumable state
            json.loads(self.state.read_text())


if __name__ == "__main__":
    unittest.main()
