"""When to send your browser's logins: sites that refuse them (TikTok) and following the lookup's choice."""
import unittest
from pathlib import Path
from unittest import mock

from helpers import isolate_app_data, temp_dir  # (first: puts Hunter's folder on the import path)
import slice_core as core

FORBIDDEN = "ERROR: [TikTok] 7232399405310037253: Unable to download webpage: HTTP Error 403: Forbidden"


class FakeSite:
    """Answers 403 to any request carrying logins (or, if strict, to everything not 'Chrome')."""

    def __init__(self, refuse_logins=True, refuse_plain=False):
        self.refuse_logins, self.refuse_plain, self.calls = refuse_logins, refuse_plain, []

    def __call__(self, opts):
        logins, chrome = bool(opts.get("cookiefile")), bool(opts.get("impersonate"))
        self.calls.append(("logins" if logins else "plain") + ("+chrome" if chrome else ""))
        if (logins and self.refuse_logins and not chrome) or (self.refuse_plain and not chrome):
            raise RuntimeError(FORBIDDEN)
        return {"id": "1", "title": "ok", "logins": logins}


def fake_opts(browser, auth=None):
    return {"cookiefile": "/tmp/firefox.txt"} if browser != "None" else {}


class Retrying(unittest.TestCase):
    def setUp(self):
        for name, val in (("_base_opts", fake_opts), ("resolve_browser", lambda b: None if b == "None" else b),
                          ("_impersonation_available", lambda: True),
                          ("_impersonate", lambda o: {**o, "impersonate": "chrome"})):
            p = mock.patch.object(core, name, val)
            p.start()
            self.addCleanup(p.stop)

    def test_403_with_logins_retries_without_them_first(self):
        site = FakeSite()
        self.assertEqual(core._with_cookie_fallback(site, "Firefox")["logins"], False)
        self.assertEqual(site.calls, ["logins", "plain"])          # never needed to pretend to be Chrome

    def test_still_blocked_then_pretends_to_be_chrome(self):
        site = FakeSite(refuse_plain=True)
        core._with_cookie_fallback(site, "Firefox")
        self.assertEqual(site.calls, ["logins", "plain", "plain+chrome"])

    def test_no_logins_chosen_goes_straight_to_chrome(self):
        site = FakeSite(refuse_plain=True)
        core._with_cookie_fallback(site, "None")
        self.assertEqual(site.calls, ["plain", "plain+chrome"])

    def test_gives_up_with_the_original_error(self):
        def always(opts):
            raise RuntimeError(FORBIDDEN)
        with self.assertRaisesRegex(RuntimeError, "403"):
            core._with_cookie_fallback(always, "Firefox")


class WhichSites(unittest.TestCase):
    def test_sites(self):
        yes = ("https://www.tiktok.com/@a/video/1", "https://vm.tiktok.com/ZSx/", "https://youtu.be/x",
               "https://m.youtube.com/watch?v=1")
        no = ("https://www.notatiktok.com/x", "https://vimeo.com/1", "https://tiktok.com.evil.example/x")
        for u in yes:
            self.assertTrue(core.lookup_without_logins_first(u), u)
        for u in no:
            self.assertFalse(core.lookup_without_logins_first(u), u)


class LookupThenDownload(unittest.TestCase):
    def setUp(self):
        isolate_app_data(self)
        for name, val in (("_base_opts", fake_opts), ("resolve_browser", lambda b: None if b == "None" else b)):
            p = mock.patch.object(core, name, val)
            p.start()
            self.addCleanup(p.stop)

    def probe_with(self, site_refuses_logins):
        class YDL:
            def __init__(self, opts): self.opts = opts
            def __enter__(self): return self
            def __exit__(self, *a): pass
            def sanitize_info(self, x): return x
            def extract_info(self, url, download=False, **kw):
                if self.opts.get("cookiefile") and site_refuses_logins:
                    raise RuntimeError(FORBIDDEN)
                return {"id": "1", "title": "clip", "extractor_key": "TikTok", "webpage_url": url, "formats": []}
        with mock.patch.object(core.yt_dlp, "YoutubeDL", YDL):
            return core._probe_uncached("https://www.tiktok.com/@a/video/1", "Firefox")

    def test_tiktok_lookup_skips_logins_and_records_it(self):
        self.assertIs(self.probe_with(True).raw["_hunter_logins"], False)

    def test_download_follows_the_lookup(self):
        info = self.probe_with(True)
        seen = []
        req = core.DownloadRequest(url=info.source_url, out_dir=temp_dir(self), info_raw=info.raw,
                                   cookies_browser="Firefox")
        with mock.patch.object(core, "_download", lambda r, *a: (seen.append(r.cookies_browser), [])[1]):
            core.download(req, lambda *a: None, lambda: False)
        self.assertEqual(seen, ["None"])

    def test_other_sites_still_use_logins(self):
        req = core.DownloadRequest(url="https://vimeo.com/1", out_dir=temp_dir(self),
                                   info_raw={"id": "1", "_hunter_logins": True}, cookies_browser="Firefox")
        seen = []
        with mock.patch.object(core, "_download", lambda r, *a: (seen.append(r.cookies_browser), [])[1]):
            core.download(req, lambda *a: None, lambda: False)
        self.assertEqual(seen, ["Firefox"])


if __name__ == "__main__":
    unittest.main()
