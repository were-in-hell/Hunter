"""Streams caught by SNIFF: always read with yt-dlp's general-purpose handler, never a site plugin."""
import subprocess
import unittest
from unittest import mock

from helpers import FFMPEG, Server, isolate_app_data, temp_dir  # (first: puts Hunter's folder on the import path)
import slice_core as core
import yt_dlp


class CaughtStreams(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import tempfile
        from pathlib import Path
        cls.web = Path(tempfile.mkdtemp(prefix="hunter-hls-"))
        subprocess.run([FFMPEG, "-hide_banner", "-loglevel", "error", "-y", "-f", "lavfi", "-i",
                        "testsrc2=size=320x240:rate=25:duration=6", "-f", "lavfi", "-i", "sine=duration=6",
                        "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest",
                        "-f", "hls", "-hls_time", "2", "-hls_playlist_type", "vod",
                        str(cls.web / "5746bd90-af62-4509-9c4e-9a15de13c5af.m3u8")], check=True)
        cls.srv = Server(cls.web)

    @classmethod
    def tearDownClass(cls):
        cls.srv.close()

    def setUp(self):
        isolate_app_data(self)
        self.url = self.srv.url("ok", "5746bd90-af62-4509-9c4e-9a15de13c5af.m3u8")

    def test_lookup_uses_the_general_handler(self):
        seen = []
        Real = yt_dlp.YoutubeDL
        class Spy(Real):
            def __init__(self, params=None, *a, **k):
                seen.append(dict(params or {}))
                super().__init__(params, *a, **k)
        with mock.patch.object(core.yt_dlp, "YoutubeDL", Spy):
            info = core.probe_stream(self.url, "https://www.bloomberg.com/news/videos/x", "Markets wrap", {})
        self.assertTrue(seen and all(p.get("force_generic_extractor") for p in seen))
        self.assertTrue(info.raw["slice"]["stream"])
        self.assertTrue(info.raw.get("formats"))
        self.assertEqual(info.title, "Markets wrap")

    def test_a_site_plugin_claiming_the_address_is_bypassed(self):
        # Like Bloomberg's plugin: claims the stream's address but can't read a stream file.
        from yt_dlp.extractor.common import InfoExtractor
        class GreedySite(InfoExtractor):
            _VALID_URL = r"https?://127\.0\.0\.1:\d+/.+"
            IE_NAME = "GreedySite"
            def _real_extract(self, url):
                raise core.yt_dlp.utils.ExtractorError("Unable to extract id")
        Real = yt_dlp.YoutubeDL
        class WithGreedy(Real):
            def __init__(self, params=None, *a, **k):
                super().__init__(params, *a, **k)
                self._ies = {"GreedySite": GreedySite, **self._ies}         # gets first pick
                self._ies_instances = {}
        with mock.patch.object(core.yt_dlp, "YoutubeDL", WithGreedy):
            with self.assertRaises(Exception):                            # the plugin, given the choice, fails
                with WithGreedy({"quiet": True}) as y:
                    y.extract_info(self.url, download=False)
            info = core.probe_stream(self.url, "https://site.example/article", "Clip", {})
        self.assertTrue(info.raw.get("formats"))

    def test_download_of_a_caught_stream(self):
        info = core.probe_stream(self.url, "https://www.bloomberg.com/news/videos/x", "Markets wrap", {})
        req = core.DownloadRequest(url=info.source_url, out_dir=temp_dir(self), info_raw=info.raw,
                                   premiere_compatible=False)
        paths = core.download(req, lambda *a: None, lambda: False)
        self.assertTrue(paths and paths[0].stat().st_size > 10_000, paths)
        self.assertEqual(core.ffprobe_codecs(paths[0])[0], "h264")

    def _greedy(self):
        from yt_dlp.extractor.common import InfoExtractor
        class GreedySite(InfoExtractor):
            _VALID_URL = r"https?://127\.0\.0\.1:\d+/.+"
            IE_NAME = "GreedySite"
            def _real_extract(self, url):
                raise core.yt_dlp.utils.ExtractorError("Unable to extract id")
        Real = yt_dlp.YoutubeDL
        class WithGreedy(Real):
            def __init__(self, params=None, *a, **k):
                super().__init__(params, *a, **k)
                self._ies = {"GreedySite": GreedySite, **self._ies}
                self._ies_instances = {}
        return mock.patch.object(core.yt_dlp, "YoutubeDL", WithGreedy)

    def test_pasted_stream_link_is_read_directly(self):
        # Like a link copied from cat-catch: pasted into Hunter, not caught by SNIFF.
        core.forget_probe(self.url)
        with self._greedy():
            info = core.probe(self.url, "None", None)
            self.assertTrue(info.raw.get("formats"))
            req = core.DownloadRequest(url=self.url, out_dir=temp_dir(self), info_raw=info.raw,
                                       premiere_compatible=False)
            paths = core.download(req, lambda *a: None, lambda: False)
        self.assertTrue(paths and paths[0].stat().st_size > 10_000)

    def test_page_links_still_use_site_plugins(self):
        self.assertFalse(core.is_media_file_link("https://www.bloomberg.com/news/videos/2026-12-24/markets-wrap"))
        self.assertTrue(core.is_media_file_link("https://www.bloomberg.com/media-manifest/streams/abc.m3u8"))
        self.assertTrue(core.is_media_file_link("https://cdn.example.com/v/master.m3u8?token=abc"))
        self.assertNotIn("force_generic_extractor", core.slice_extras({"id": "1"}))
        self.assertTrue(core.slice_extras({"_hunter_direct": True}).get("force_generic_extractor"))

    def test_only_streams_get_the_general_handler(self):
        self.assertTrue(core.slice_extras({"slice": {"stream": True}}).get("force_generic_extractor"))
        self.assertNotIn("force_generic_extractor", core.slice_extras({"slice": {"target_url": "https://player.example/embed/1"}}))
        self.assertNotIn("force_generic_extractor", core.slice_extras({}))


if __name__ == "__main__":
    unittest.main()
