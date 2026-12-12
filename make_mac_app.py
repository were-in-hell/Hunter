"""Builds ~/Applications/Hunter.app: a tiny bundle that starts Hunter from this folder."""
from __future__ import annotations

import os
import plistlib
import shutil
import stat
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent


def make_icns(png: Path, out: Path) -> bool:
    try:
        from PIL import Image
    except ImportError:
        subprocess.run([sys.executable, "-m", "pip", "install", "--quiet", "pillow"], check=False)
        try:
            from PIL import Image
        except ImportError:
            return False
    img = Image.open(png).convert("RGBA")
    side = max(img.size)
    sq = Image.new("RGBA", (side, side), (0, 0, 0, 0))
    sq.paste(img, ((side - img.width) // 2, (side - img.height) // 2), img)
    sizes = [(16, 16), (32, 32), (64, 64), (128, 128), (256, 256), (512, 512), (1024, 1024)]
    try:
        sq.save(out, format="ICNS", sizes=sizes)
        return True
    except Exception:  # noqa: BLE001
        return False


def main():
    apps = Path.home() / "Applications"
    apps.mkdir(parents=True, exist_ok=True)
    app = apps / "Hunter.app"
    if app.exists():
        shutil.rmtree(app)
    macos = app / "Contents" / "MacOS"
    res = app / "Contents" / "Resources"
    macos.mkdir(parents=True)
    res.mkdir(parents=True)

    py = HERE / ".venv" / "bin" / "python3"
    launcher = macos / "Hunter"
    launcher.write_text(
        "#!/bin/bash\n"
        'export PATH="/opt/homebrew/bin:/usr/local/bin:$PATH"\n'
        f'cd "{HERE}"\n'
        f'exec "{py}" "{HERE / "slice_app.py"}" "$@"\n',
        encoding="utf-8")
    launcher.chmod(launcher.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)

    has_icon = make_icns(HERE / "assets" / "logo.png", res / "Hunter.icns")
    info = {
        "CFBundleName": "Hunter",
        "CFBundleDisplayName": "Hunter",
        "CFBundleIdentifier": "com.hunter.downloader",
        "CFBundleExecutable": "Hunter",
        "CFBundlePackageType": "APPL",
        "CFBundleShortVersionString": "1.0",
        "CFBundleVersion": "1",
        "LSMinimumSystemVersion": "11.0",
        "NSHighResolutionCapable": True,
        "NSAppleEventsUsageDescription": "Hunter talks to Premiere Pro to paste clips.",
    }
    if has_icon:
        info["CFBundleIconFile"] = "Hunter.icns"
    with open(app / "Contents" / "Info.plist", "wb") as f:
        plistlib.dump(info, f)
    subprocess.run(["touch", str(app)], check=False)       # make Finder pick up the icon
    print(f"  -> {app}")


if __name__ == "__main__":
    main()
