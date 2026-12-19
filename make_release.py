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
SKIP_FILES = {"make_hunter_exe.py", "sign_bridge.py", ".gitignore", ".DS_Store"}
ONLY_WINDOWS = {"setup.bat", "Hunter.bat", "make_shortcut.ps1", "slice.ico", "run_tests.bat"}
ONLY_MAC = {"setup.command", "Hunter.command", "make_mac_app.py", "run_tests.command"}


def _files(bridge: Path | None):
    """(file on disk, path inside Hunter/) for everything that goes in a zip. A signed bridge folder,
    when given, stands in for premiere_bridge (the signature must match those exact files)."""
    for d, dirs, files in os.walk(ROOT):
        dirs[:] = sorted(x for x in dirs if x not in SKIP_DIRS and not (bridge and Path(d) == ROOT and x == "premiere_bridge"))
        for f in sorted(files):
            yield Path(d) / f, (Path(d) / f).relative_to(ROOT).as_posix()
    if bridge:
        for d, dirs, files in os.walk(bridge):
            dirs.sort()
            for f in sorted(files):
                full = Path(d) / f
                yield full, "premiere_bridge/" + full.relative_to(bridge).as_posix()


def build(out_dir: Path, bridge_win: Path | None = None, bridge_mac: Path | None = None) -> list[Path]:
    out_dir.mkdir(parents=True, exist_ok=True)
    made = []
    for name, leave_out, bridge in (("Hunter-Windows.zip", ONLY_MAC, bridge_win),
                                    ("Hunter-Mac.zip", ONLY_WINDOWS, bridge_mac)):
        dest = out_dir / name
        with zipfile.ZipFile(dest, "w", zipfile.ZIP_DEFLATED) as z:
            for full, rel in _files(bridge):
                f = full.name
                if not rel.startswith("premiere_bridge/") and (f in SKIP_FILES or f in leave_out or
                                                               f.endswith((".whl", ".pyc"))):
                    continue
                info = zipfile.ZipInfo.from_file(full, "Hunter/" + rel)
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
    ap.add_argument("--bridge-win", help="signed premiere_bridge folder for the Windows zip")
    ap.add_argument("--bridge-mac", help="signed premiere_bridge folder for the Mac zip")
    a = ap.parse_args()
    version = (ROOT / "VERSION").read_text().strip()
    if a.check and a.check.lstrip("vV") != version:
        sys.exit(f"Tag {a.check} doesn't match VERSION ({version}). Update VERSION, commit, and tag again.")
    bw, bm = (Path(x) if x else None for x in (a.bridge_win, a.bridge_mac))
    for b in (bw, bm):
        if b and not (b / "META-INF" / "signatures.xml").exists():
            sys.exit(f"{b} isn't a signed bridge (no META-INF/signatures.xml)")
    for z in build(Path(a.out), bw, bm):
        print(f"{z.name}: {z.stat().st_size // 1024} KB")
    print(f"Hunter {version}")
