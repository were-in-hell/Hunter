"""Build Hunter-Windows.zip and Hunter-Mac.zip into dist/ (what a GitHub release attaches).

    python make_release.py            # uses the version in VERSION
    python make_release.py --check v1.2.0   # also fail unless VERSION says 1.2.0 (used by the GitHub Action)
"""
import argparse
import os
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent
SKIP_DIRS = {"__pycache__", ".venv", "tools", "dist", ".git", ".github", ".hunter-backup", ".idea", ".vscode"}
SKIP_FILES = {"make_hunter_exe.py", ".gitignore", ".DS_Store"}
ONLY_WINDOWS = {"setup.bat", "Hunter.bat", "make_shortcut.ps1", "slice.ico", "run_tests.bat"}
ONLY_MAC = {"setup.command", "Hunter.command", "make_mac_app.py", "run_tests.command"}


def build(out_dir: Path) -> list[Path]:
    out_dir.mkdir(parents=True, exist_ok=True)
    made = []
    for name, leave_out in (("Hunter-Windows.zip", ONLY_MAC), ("Hunter-Mac.zip", ONLY_WINDOWS)):
        dest = out_dir / name
        with zipfile.ZipFile(dest, "w", zipfile.ZIP_DEFLATED) as z:
            for d, dirs, files in os.walk(ROOT):
                dirs[:] = sorted(x for x in dirs if x not in SKIP_DIRS)
                for f in sorted(files):
                    if f in SKIP_FILES or f in leave_out or f.endswith((".whl", ".pyc")):
                        continue
                    full = Path(d) / f
                    info = zipfile.ZipInfo.from_file(full, "Hunter/" + full.relative_to(ROOT).as_posix())
                    info.compress_type = zipfile.ZIP_DEFLATED
                    if f.endswith(".command"):
                        info.external_attr = 0o100755 << 16          # Mac: double-clickable
                    z.writestr(info, full.read_bytes())
        made.append(dest)
    return made


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--check", help="release tag that VERSION must match, e.g. v1.2.0")
    ap.add_argument("--out", default=str(ROOT / "dist"))
    a = ap.parse_args()
    version = (ROOT / "VERSION").read_text().strip()
    if a.check and a.check.lstrip("vV") != version:
        sys.exit(f"Tag {a.check} doesn't match VERSION ({version}). Update VERSION, commit, and tag again.")
    for z in build(Path(a.out)):
        print(f"{z.name}: {z.stat().st_size // 1024} KB")
    print(f"Hunter {version}")
