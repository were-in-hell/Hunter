"""Fonts and text sizes from APPEARANCE. (Needs Qt; skipped where Qt isn't installed, e.g. on GitHub.)"""
import os
import unittest

from helpers import temp_dir  # (first: puts Hunter's folder on the import path)

try:
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication
    import theme
    APP = QApplication.instance() or QApplication([])
except ImportError:                                    # pragma: no cover
    theme = None


@unittest.skipIf(theme is None, "Qt isn't installed here")
class Look(unittest.TestCase):
    def setUp(self):
        theme.load_fonts()
        self.addCleanup(self.reset)

    def reset(self):
        theme.configure(scale=1.0)
        theme.configure_fonts({}, {})
        theme.FONT_SCALE = 1.0

    def rule(self, css, selector):
        return next(b for b in css.split("}") if b.strip().startswith(selector))

    def test_defaults_are_the_bundled_fonts(self):
        self.assertEqual((theme.HEAD_FONT, theme.BODY_FONT, theme.LCD_FONT), ("Audiowide", "Silkscreen", "Press Start 2P"))
        self.assertNotIn(theme.TX_FONT, ("Press Start 2P", "Silkscreen"))     # the transcript is readable by default

    def test_each_kind_has_its_own_size(self):
        theme.configure_fonts({}, {"lcd": 1.5, "head": 0.8})
        css = theme.stylesheet()
        self.assertIn("font-size: 18px", self.rule(css, "QLabel#titletext"))          # lcd 12 × 1.5
        self.assertIn("font-size: 14px", self.rule(css, "QLabel#prompt"))            # head 18 × 0.8
        self.assertIn("font-size: 10px", self.rule(css, "*"))                         # labels unchanged

    def test_overall_size_multiplies_with_each_kind(self):
        theme.configure(scale=1.2)
        theme.configure_fonts({}, {"lcd": 1.5})
        self.assertIn("font-size: 22px", self.rule(theme.stylesheet(), "QLabel#titletext"))   # 12 × 1.2 × 1.5

    def test_chosen_fonts_are_used_and_survive_a_reload(self):
        theme.configure_fonts({"lcd": "DejaVu Sans Mono", "tx": "DejaVu Serif"}, {}, tx_px=22, tx_line=1.6)
        theme.load_fonts()                                   # what every re-skin does
        self.assertEqual(theme.LCD_FONT, "DejaVu Sans Mono")
        self.assertIn('"DejaVu Sans Mono"', theme.stylesheet())
        self.assertIn('font-family: "DejaVu Serif"; font-size: 22px', theme.transcript_css())
        self.assertEqual(theme.TX_LINE, 1.6)

    def test_unknown_font_falls_back(self):
        theme.configure_fonts({"head": "No Such Font 123"}, {})
        self.assertEqual(theme.HEAD_FONT, "Audiowide")

    def test_limits(self):
        theme.configure_fonts({}, {"body": 99}, tx_px=500, tx_line=9)
        self.assertEqual((theme.ROLE_SCALE["body"], theme.TX_PX, theme.TX_LINE), (3.0, 60, 2.5))

    def test_adding_a_font_file(self):
        import shutil
        from pathlib import Path
        src = next(Path(theme.ASSETS).glob("*.ttf"))
        tmp = temp_dir(self)
        copy = tmp / "MyFont.ttf"
        shutil.copy(src, copy)
        old = theme.user_font_dir
        theme.user_font_dir = lambda: tmp / "fonts"
        (tmp / "fonts").mkdir()
        self.addCleanup(setattr, theme, "user_font_dir", old)
        self.assertTrue(theme.add_font_file(str(copy)))
        self.assertTrue((tmp / "fonts" / "MyFont.ttf").exists())
        (tmp / "bad.ttf").write_bytes(b"not a font")
        self.assertEqual(theme.add_font_file(str(tmp / "bad.ttf")), [])


if __name__ == "__main__":
    unittest.main()
