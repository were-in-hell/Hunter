"""The credits file and the free-space check."""
import unittest
from collections import namedtuple
from pathlib import Path
from unittest import mock

from helpers import temp_dir  # (first: puts Hunter's folder on the import path)
import credits
import slice_core as core

YT = {"title": "Inside a Data Center", "channel": "Wolf Docs", "extractor_key": "Youtube",
      "upload_date": "20240512", "webpage_url": "https://www.youtube.com/watch?v=abc123"}


def entry(raw=YT, sections=None, files=("Clip.mp4",), url="https://youtu.be/abc123"):
    return credits.entry_from(raw, url, sections, [Path(f) for f in files])


class CreditsFile(unittest.TestCase):
    def setUp(self):
        self.d = temp_dir(self)
        self.f = self.d / credits.FILE_NAME

    def test_first_download_makes_the_file(self):
        credits.add(self.d, entry(sections=[(83, 165)]))
        t = self.f.read_text(encoding="utf-8")
        self.assertTrue(t.startswith("HUNTER CREDITS"))
        self.assertIn('"Inside a Data Center" — Wolf Docs (Youtube), 12 May 2024', t)
        self.assertIn("https://www.youtube.com/watch?v=abc123", t)   # the site's own link, not the short one
        self.assertIn("Used: 1:23–2:45", t)
        self.assertIn("Files: Clip.mp4", t)

    def test_new_video_adds_an_entry(self):
        credits.add(self.d, entry())
        credits.add(self.d, entry({**YT, "title": "Undersea Cables", "webpage_url": "https://www.youtube.com/watch?v=zzz"}))
        t = self.f.read_text(encoding="utf-8")
        self.assertEqual(t.count(credits.RULE), 2)
        self.assertLess(t.index("Inside a Data Center"), t.index("Undersea Cables"))   # in the order added

    def test_same_video_again_adds_to_its_entry(self):
        credits.add(self.d, entry(sections=[(10, 20)], files=["A.mp4"]))
        credits.add(self.d, entry(sections=[(3700, 3725)], files=["B.mp4"]))
        t = self.f.read_text(encoding="utf-8")
        self.assertEqual(t.count(credits.RULE), 1)
        self.assertIn("Used: 0:10–0:20, 1:01:40–1:02:05", t)
        self.assertIn("Files: A.mp4, B.mp4", t)

    def test_exact_repeat_changes_nothing(self):
        credits.add(self.d, entry())
        self.assertIsNone(credits.add(self.d, entry()))

    def test_each_folder_gets_its_own_file(self):
        other = temp_dir(self)
        credits.add(self.d, entry())
        credits.add(other, entry({**YT, "title": "Other project clip", "webpage_url": "https://vimeo.com/1"}))
        self.assertNotIn("Other project clip", self.f.read_text(encoding="utf-8"))
        self.assertIn("Other project clip", (other / credits.FILE_NAME).read_text(encoding="utf-8"))

    def test_your_edits_are_kept(self):
        credits.add(self.d, entry(sections=[(10, 20)]))
        t = self.f.read_text(encoding="utf-8").replace("Wolf Docs", "Wolf Docs (CC BY 4.0)") + "\nMy own note\n"
        self.f.write_text(t, encoding="utf-8")
        credits.add(self.d, entry(sections=[(30, 40)], files=["Clip 2.mp4"]))
        t = self.f.read_text(encoding="utf-8")
        self.assertIn("CC BY 4.0", t)
        self.assertIn("My own note", t)
        self.assertIn("Used: 0:10–0:20, 0:30–0:40", t)

    def test_site_without_its_own_name_or_date(self):
        e = entry({"title": "Clip", "webpage_url": "https://www.cbc.ca/news/x"}, url="https://www.cbc.ca/news/x")
        self.assertEqual((e["site"], e["who"], e["published"], e["used"]), ("cbc.ca", "", "", ["whole video"]))
        credits.add(self.d, e)
        self.assertIn('"Clip" — cbc.ca\n', self.f.read_text(encoding="utf-8"))

    def test_unwritable_folder_doesnt_crash(self):
        with mock.patch.object(credits.os, "replace", side_effect=PermissionError("read-only")):
            self.assertIsNone(credits.add(self.d, entry()))
        self.assertFalse(any(p.name.endswith(".tmp") for p in self.d.iterdir()))


GB = 1_000_000_000
Usage = namedtuple("Usage", "total used free")


class Space(unittest.TestCase):
    def check(self, free, size, **kw):
        with mock.patch.object(core.shutil, "disk_usage", return_value=Usage(0, 0, free)):
            return core.space_check(temp_dir(self), size, **kw)

    def test_plenty_of_room(self):
        self.assertTrue(self.check(50 * GB, 2 * GB)["ok"])

    def test_not_enough_room(self):
        r = self.check(2 * GB, 3 * GB)
        self.assertFalse(r["ok"])
        self.assertAlmostEqual(r["need"] / GB, 3.3, places=1)

    def test_keeps_a_margin(self):
        self.assertFalse(self.check(int(2.5 * GB), 2 * GB)["ok"])     # fits, but would leave under 1 GB

    def test_sections_only_need_their_share(self):
        r = self.check(3 * GB, 20 * GB, sections=[(0, 60)], duration=3600)
        self.assertTrue(r["ok"])
        self.assertLess(r["need"], 1 * GB)

    def test_converting_needs_room_for_both_copies(self):
        self.assertTrue(self.check(5 * GB, 3 * GB)["ok"])
        self.assertFalse(self.check(5 * GB, 3 * GB, converting=True)["ok"])

    def test_other_downloads_count(self):
        self.assertFalse(self.check(10 * GB, 2 * GB, already_queued=8 * GB)["ok"])

    def test_unknown_size_only_warns_when_nearly_full(self):
        self.assertTrue(self.check(10 * GB, 0)["ok"])
        r = self.check(int(1.5 * GB), 0)
        self.assertFalse(r["ok"])
        self.assertFalse(r["known"])

    def test_folder_not_made_yet(self):
        r = core.space_check(temp_dir(self) / "new" / "project", 1000)
        self.assertTrue(r["ok"])


if __name__ == "__main__":
    unittest.main()
