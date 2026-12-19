"""Updating Hunter from GitHub releases: checking, downloading safely, swapping files, rolling back."""
import hashlib
import json
import subprocess
import sys
import time
import unittest
import zipfile
from pathlib import Path
from unittest import mock

from helpers import ROOT, Server, temp_dir  # (first: puts Hunter's folder on the import path)
import updater


def make_app(d: Path, version: str, extra: dict | None = None, req: str = "yt-dlp\n") -> Path:
    """A tiny stand-in for a Hunter folder."""
    files = {"VERSION": version + "\n", "slice_app.py": f"# hunter {version}\n", "requirements.txt": req,
             "premiere_bridge/index.js": f"// bridge {version}\n",
             "update_apply.py": (ROOT / "update_apply.py").read_text(encoding="utf-8"), **(extra or {})}
    for rel, text in files.items():
        (d / rel).parent.mkdir(parents=True, exist_ok=True)
        (d / rel).write_text(text, encoding="utf-8")
    return d


def make_zip(app: Path, dest: Path, bad_name: str = "") -> Path:
    with zipfile.ZipFile(dest, "w") as z:
        for p in sorted(app.rglob("*")):
            if p.is_file():
                z.write(p, "Hunter/" + p.relative_to(app).as_posix())
        if bad_name:
            z.writestr(bad_name, "x")
    return dest


class Versions(unittest.TestCase):
    def test_comparisons(self):
        self.assertTrue(updater.is_newer("v1.10.0", "1.9.3"))
        self.assertTrue(updater.is_newer("1.0.1", "1.0"))
        self.assertFalse(updater.is_newer("1.0.0", "v1.0.0"))
        self.assertFalse(updater.is_newer("0.9", "1.0.0"))

    def test_repo_setting(self):
        d = temp_dir(self)
        with mock.patch.object(updater, "APP_DIR", d):
            self.assertEqual(updater.source(), "")
            (d / "update_source.json").write_text('{"repo": "https://github.com/sam/hunter/"}')
            self.assertEqual(updater.source(), "sam/hunter")
            (d / "update_source.json").write_text('{"repo": "not a repo"}')
            self.assertEqual(updater.source(), "")
            with self.assertRaises(updater.UpdateError):
                updater.check()


class Releases(unittest.TestCase):
    """A fake GitHub on a local server."""

    def setUp(self):
        self.web = temp_dir(self)
        self.srv = Server(self.web)
        self.addCleanup(self.srv.close)
        self.installed = make_app(temp_dir(self), "1.0.0")
        p = mock.patch.object(updater, "APP_DIR", self.installed)
        p.start()
        self.addCleanup(p.stop)
        p2 = mock.patch.object(updater, "API", self.srv.url("ok", "latest.json") + "?{repo}")
        p2.start()
        self.addCleanup(p2.stop)

    def publish(self, version, *, inside=None, sha=None, bad_name="", req="yt-dlp\n", extra=None):
        new = make_app(temp_dir(self), inside or version, extra or {"new_feature.py": "# new\n"}, req=req)
        z = make_zip(new, self.web / updater.ASSET, bad_name)
        digest = sha or hashlib.sha256(z.read_bytes()).hexdigest()
        (self.web / "latest.json").write_text(json.dumps({
            "tag_name": f"v{version}", "body": "What's new: things.", "html_url": "https://github.com/x/y",
            "assets": [{"name": updater.ASSET, "browser_download_url": self.srv.url("ok", updater.ASSET),
                        "size": z.stat().st_size, "digest": f"sha256:{digest}"}]}))

    def apply(self, new_dir, bridge=None):
        """Run the real helper against the fake install, as Hunter would after closing."""
        dummy = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(0.5)"])   # "Hunter", closing
        marker = self.installed / "relaunched.txt"
        relaunch = [sys.executable, "-c", f"open({str(marker)!r}, 'w').write('yes')"]
        lock, log = self.installed.parent / "updating.lock", self.installed.parent / "update.log"
        cmd = [sys.executable, str(ROOT / "update_apply.py"), "--src", str(new_dir), "--dst", str(self.installed),
               "--pid", str(dummy.pid), "--lock", str(lock), "--log", str(log), "--relaunch", json.dumps(relaunch)]
        if bridge:
            cmd += ["--bridge", str(bridge)]
        subprocess.run(cmd, timeout=120, check=True)
        dummy.wait()
        for _ in range(50):                      # the relaunch is detached: give it a moment
            if marker.exists():
                break
            time.sleep(0.1)
        return marker, lock, log

    def test_no_update_when_current(self):
        self.publish("1.0.0")
        self.assertIsNone(updater.check("x/y"))

    def test_full_update(self):
        self.publish("1.1.0")
        info = updater.check("x/y")
        self.assertEqual(info["version"], "1.1.0")
        self.assertIn("things", info["notes"])
        bridge = temp_dir(self) / "installed_bridge"
        bridge.mkdir()
        (bridge / "index.js").write_text("// old bridge")
        new_dir = updater.download(info)
        marker, lock, log = self.apply(new_dir, bridge)
        self.assertEqual((self.installed / "VERSION").read_text().strip(), "1.1.0")
        self.assertTrue((self.installed / "new_feature.py").exists())
        self.assertEqual((self.installed / ".hunter-backup" / "VERSION").read_text().strip(), "1.0.0")
        self.assertIn("bridge 1.1.0", (bridge / "index.js").read_text())          # Premiere bridge refreshed
        self.assertTrue(marker.exists(), "Hunter wasn't reopened")
        self.assertFalse(lock.exists(), "lock left behind: Hunter would wait on next launch")
        self.assertFalse(new_dir.exists(), "downloaded copy not cleaned up")

    def test_failed_install_puts_everything_back(self):
        # A new requirement with no working Python setup to install it into: pip fails part-way.
        self.publish("1.2.0", req="yt-dlp\nsomething-new\n")
        new_dir = updater.download(updater.check("x/y"))
        marker, lock, log = self.apply(new_dir)
        self.assertEqual((self.installed / "VERSION").read_text().strip(), "1.0.0")
        self.assertEqual((self.installed / "requirements.txt").read_text(), "yt-dlp\n")
        self.assertFalse((self.installed / "new_feature.py").exists())
        self.assertIn("UPDATE FAILED", log.read_text())
        self.assertTrue(marker.exists(), "the old Hunter should still be reopened")

    def test_damaged_download_is_refused(self):
        self.publish("1.1.0", sha="0" * 64)
        with self.assertRaisesRegex(updater.UpdateError, "checksum"):
            updater.download(updater.check("x/y"))

    def test_mislabelled_release_is_refused(self):
        self.publish("1.1.0", inside="1.0.5")
        with self.assertRaisesRegex(updater.UpdateError, "says it's version"):
            updater.download(updater.check("x/y"))

    def test_zip_escaping_its_folder_is_refused(self):
        self.publish("1.1.0", bad_name="Hunter/../../evil.py")
        with self.assertRaisesRegex(updater.UpdateError, "unexpected file"):
            updater.download(updater.check("x/y"))

    def test_private_or_missing_repo_explains(self):
        (self.web / "latest.json").unlink(missing_ok=True)
        with self.assertRaisesRegex(updater.UpdateError, "private"):
            updater.check("x/y")


class Packaging(unittest.TestCase):
    def test_release_zips_contain_the_right_files(self):
        import make_release
        out = temp_dir(self)
        win, mac = make_release.build(out)
        wn, mn = set(zipfile.ZipFile(win).namelist()), set(zipfile.ZipFile(mac).namelist())
        for n in ("Hunter/VERSION", "Hunter/slice_app.py", "Hunter/update_apply.py", "Hunter/updater.py"):
            self.assertIn(n, wn)
            self.assertIn(n, mn)
        self.assertIn("Hunter/setup.bat", wn)
        self.assertNotIn("Hunter/setup.bat", mn)
        self.assertIn("Hunter/setup.command", mn)
        self.assertFalse(any(".venv" in n or "__pycache__" in n or ".github" in n for n in wn | mn))
        info = zipfile.ZipFile(mac).getinfo("Hunter/setup.command")
        self.assertEqual(info.external_attr >> 16 & 0o111, 0o111)       # still double-clickable on a Mac


    def test_signed_bridge_goes_into_its_own_zip(self):
        import shutil
        import make_release
        t = temp_dir(self)
        for name in ("win", "mac"):
            b = t / name
            shutil.copytree(make_release.ROOT / "premiere_bridge", b)
            (b / "META-INF").mkdir()
            (b / "META-INF" / "signatures.xml").write_text(name)
        win, mac = make_release.build(t / "out", t / "win", t / "mac")
        for z, name in ((win, "win"), (mac, "mac")):
            zf = zipfile.ZipFile(z)
            self.assertEqual(zf.read("Hunter/premiere_bridge/META-INF/signatures.xml").decode(), name)
            names = zf.namelist()
            self.assertEqual(len(names), len(set(names)))                       # no doubled-up files
            self.assertNotIn("Hunter/sign_bridge.py", names)
            self.assertIn("Hunter/premiere_bridge/CSXS/manifest.xml", names)


if __name__ == "__main__":
    unittest.main()
