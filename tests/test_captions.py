"""Captions: reading the formats sites use, searching, saving SRT, and fetching through yt-dlp."""
import json
import unittest

from helpers import Server, temp_dir  # (first: puts Hunter's folder on the import path)
import captions as cap

# YouTube's automatic captions as VTT: each cue repeats the line before it ("rolling" captions)
ROLLING_VTT = """WEBVTT
Kind: captions
Language: en

00:00:00.000 --> 00:00:02.000 align:start position:0%
the<00:00:00.500><c> wolf</c><00:00:01.000><c> must</c>

00:00:02.000 --> 00:00:02.010 align:start position:0%
the wolf must

00:00:02.010 --> 00:00:04.000 align:start position:0%
the wolf must
feed<00:00:02.500><c> tonight</c><00:00:03.000><c> in</c><00:00:03.500><c> the</c>

00:00:04.000 --> 00:00:06.000 align:start position:0%
feed tonight in the
forest near Caf&eacute; Nord
"""

SRT = """1
00:00:01,000 --> 00:00:03,500
Hello <i>there</i>

2
00:00:04,000 --> 00:00:06,000
General Kenobi
"""

JSON3 = json.dumps({"events": [
    {"tStartMs": 0, "dDurationMs": 1500, "segs": [{"utf8": "Data centers"}]},
    {"tStartMs": 1500, "dDurationMs": 20, "segs": [{"utf8": "\n"}]},
    {"tStartMs": 1600, "dDurationMs": 2000, "segs": [{"utf8": "use "}, {"utf8": "enormous power"}]},
    {"tStartMs": 4000, "dDurationMs": 1000},
]})

SRV3 = '<?xml version="1.0" encoding="utf-8" ?><timedtext format="3"><body>' \
       '<p t="1000" d="2000">first line</p><p t="3500" d="1500">second &amp; last</p></body></timedtext>'


class Reading(unittest.TestCase):
    def test_rolling_youtube_vtt_has_no_repeats(self):
        cues = cap.parse(ROLLING_VTT, "vtt")
        self.assertEqual([c.text for c in cues],
                         ["the wolf must", "feed tonight in the", "forest near Café Nord"])

    def test_srt(self):
        cues = cap.parse(SRT, "srt")
        self.assertEqual(cues[0], cap.Cue(1.0, 3.5, "Hello there"))
        self.assertEqual(len(cues), 2)

    def test_json3(self):
        self.assertEqual([c.text for c in cap.parse(JSON3, "json3")], ["Data centers", "use enormous power"])

    def test_srv3(self):
        cues = cap.parse(SRV3, "srv3")
        self.assertEqual([(c.start, c.text) for c in cues], [(1.0, "first line"), (3.5, "second & last")])

    def test_overlapping_lines_are_trimmed(self):
        cues = cap.parse("WEBVTT\n\n00:00:00.000 --> 00:00:05.000\none\n\n00:00:02.000 --> 00:00:04.000\ntwo\n", "vtt")
        self.assertLessEqual(cues[0].end, cues[1].start)

    def test_garbage_gives_nothing_rather_than_crashing(self):
        for ext in ("vtt", "json3", "srv3"):
            self.assertEqual(cap.parse("{]]<<not captions", ext), [])


class Searching(unittest.TestCase):
    def setUp(self):
        self.cues = cap.parse(ROLLING_VTT, "vtt")

    def test_finds_a_word(self):
        hits = cap.search(self.cues, "tonight")
        self.assertEqual(len(hits), 1)
        self.assertEqual(hits[0].start, self.cues[1].start)
        self.assertEqual(hits[0].match.lower(), "tonight")

    def test_phrase_across_two_lines(self):
        hits = cap.search(self.cues, "must feed")
        self.assertEqual(len(hits), 1)
        self.assertEqual((hits[0].start, hits[0].end), (self.cues[0].start, self.cues[1].end))

    def test_ignores_case_and_accents(self):
        self.assertEqual(len(cap.search(self.cues, "CAFE nord")), 1)

    def test_every_occurrence(self):
        cues = [cap.Cue(i, i + 1, "the wolf") for i in range(5)]
        self.assertEqual(len(cap.search(cues, "wolf")), 5)

    def test_empty_query(self):
        self.assertEqual(cap.search(self.cues, "   "), [])


class Saving(unittest.TestCase):
    def test_full_srt(self):
        srt = cap.to_srt(cap.parse(SRT, "srt"))
        self.assertIn("00:00:01,000 --> 00:00:03,500\nHello there", srt)
        self.assertEqual(cap.parse(srt, "srt"), cap.parse(SRT, "srt"))       # round trip

    def test_section_srt_starts_at_zero(self):
        srt = cap.to_srt(cap.parse(SRT, "srt"), (3.0, 5.0))
        cues = cap.parse(srt, "srt")
        self.assertEqual([(c.start, c.end, c.text) for c in cues],
                         [(0.0, 0.5, "Hello there"), (1.0, 2.0, "General Kenobi")])

    def test_save_next_to_video(self):
        d = temp_dir(self)
        out = cap.save_srt(cap.parse(SRT, "srt"), d / "Clip.mp4", lang="en")
        self.assertEqual(out.name, "Clip.en.srt")
        self.assertTrue(out.read_text(encoding="utf-8").startswith("1\n"))

    def test_nothing_in_section_writes_nothing(self):
        d = temp_dir(self)
        self.assertIsNone(cap.save_srt(cap.parse(SRT, "srt"), d / "Clip.mp4", (100, 200)))


class Tracks(unittest.TestCase):
    RAW = {
        "language": "fr",
        "subtitles": {"en": [{"ext": "vtt", "url": "u", "name": "English"}],
                      "live_chat": [{"ext": "json", "url": "u"}]},
        "automatic_captions": {c: [{"ext": "json3", "url": "u"}, {"ext": "vtt", "url": "u"}]
                               for c in ("fr-orig", "fr", "en", "de", "ja", "es", "zh-Hans")},
    }

    def test_listing(self):
        t = cap.tracks(self.RAW)
        self.assertEqual([(x.code, x.auto) for x in t], [("en", False), ("fr-orig", True)])
        self.assertEqual(t[1].label, "French (automatic)")

    def test_no_captions(self):
        self.assertEqual(cap.tracks({}), [])
        self.assertEqual(cap.tracks(None), [])

    def test_prefers_json3(self):
        e = cap._pick_entry(self.RAW, cap.Track("fr-orig", "", True))
        self.assertEqual(e["ext"], "json3")


class Fetching(unittest.TestCase):
    def test_fetch_through_ytdlp(self):
        d = temp_dir(self)
        (d / "c.vtt").write_text(ROLLING_VTT, encoding="utf-8")
        srv = Server(d)
        self.addCleanup(srv.close)
        raw = {"id": "local1", "extractor_key": "Test",
               "subtitles": {"en": [{"ext": "vtt", "url": srv.url("ok", "c.vtt")}]}}
        cues = cap.fetch(raw, cap.tracks(raw)[0])
        self.assertEqual(cues[-1].text, "forest near Café Nord")


class SubtitlesWithDownloads(unittest.TestCase):
    """The ALSO SAVE SUBTITLES option, end to end through download()."""

    def setUp(self):
        from helpers import isolate_app_data, media
        import shutil
        isolate_app_data(self)
        self.web = temp_dir(self)
        lines = ["one two", "three four", "five six", "seven eight", "nine ten", "the end"]
        vtt = ["WEBVTT", ""]
        for i, l in enumerate(lines):                      # a line every 2 s, over a 12 s video
            vtt += [f"00:00:{i*2:02}.000 --> 00:00:{i*2+1:02}.900", l, ""]
        (self.web / "v.en.vtt").write_text("\n".join(vtt), encoding="utf-8")
        import subprocess
        from helpers import FFMPEG
        subprocess.run([FFMPEG, "-hide_banner", "-loglevel", "error", "-y", "-f", "lavfi", "-i",
                        "testsrc2=size=320x240:rate=25:duration=12", "-f", "lavfi", "-i", "sine=duration=12",
                        "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p", "-c:a", "aac",
                        "-shortest", str(self.web / "v.mp4")], check=True)
        self.srv = Server(self.web)
        self.addCleanup(self.srv.close)
        self.out = temp_dir(self)

    def request(self, **kw):
        import slice_core as core
        url = self.srv.url("ok", "v.mp4")
        info = core.probe(url, "None", None)
        info.raw["subtitles"] = {"en": [{"ext": "vtt", "url": self.srv.url("ok", "v.en.vtt")}]}
        return core.DownloadRequest(url=url, out_dir=self.out, info_raw=info.raw, premiere_compatible=False,
                                    subtitles=True, **kw)

    def run_dl(self, req):
        import slice_core as core
        return core.download(req, lambda *a: None, lambda: False)

    def test_whole_video_gets_a_matching_srt(self):
        req = self.request(file_name="Talk")
        self.run_dl(req)
        srt = self.out / "Talk.en.srt"
        self.assertTrue(srt.exists(), sorted(p.name for p in self.out.iterdir()))
        self.assertEqual(len(cap.parse(srt.read_text(encoding="utf-8"), "srt")), 6)

    def test_each_section_gets_captions_starting_at_zero(self):
        req = self.request(sections=[(2.0, 6.0), (8.0, 12.0)], accurate_cuts=False)
        paths = self.run_dl(req)
        self.assertEqual(len(paths), 2)
        first = cap.parse((paths[0].with_name(paths[0].stem + ".en.srt")).read_text(encoding="utf-8"), "srt")
        second = cap.parse((paths[1].with_name(paths[1].stem + ".en.srt")).read_text(encoding="utf-8"), "srt")
        self.assertEqual([c.text for c in first], ["three four", "five six"])
        self.assertEqual(first[0].start, 0.0)
        self.assertEqual([c.text for c in second], ["nine ten", "the end"])

    def test_no_captions_never_breaks_the_download(self):
        req = self.request()
        req.info_raw["subtitles"] = {}
        paths = self.run_dl(req)
        self.assertTrue(paths and paths[0].exists())
        self.assertIn("no captions", req.stats.get("subtitles_error", ""))

    def test_off_by_default(self):
        import slice_core as core
        self.assertFalse(core.DownloadRequest(url="x", out_dir=self.out).subtitles)


if __name__ == "__main__":
    unittest.main()
