"""Sign the Premiere bridge (run by the GitHub release automation, not part of Hunter itself).

Premiere 2026 (26.5+) and 2027 refuse unsigned extensions even with Adobe's PlayerDebugMode switch on, so
each release signs the bridge with Adobe's own tool (ZXPSignCmd) and a self-signed certificate made for
that release. Adobe's notes say to sign on the system the extension will run on, so the automation runs
this once on Windows and once on a Mac, and each zip gets its own signed copy.

    python sign_bridge.py <ZXPSignCmd> <output folder>

The output folder is premiere_bridge plus Adobe's signature files (META-INF/signatures.xml, mimetype).
"""
import os
import secrets
import shutil
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent
SRC = ROOT / "premiere_bridge"


def run(*cmd):
    print("+", " ".join(str(c) if "pass" not in str(c).lower() else "***" for c in cmd), flush=True)
    r = subprocess.run([str(c) for c in cmd], capture_output=True, text=True)
    print(r.stdout.strip(), r.stderr.strip(), sep="\n", flush=True)
    if r.returncode != 0:
        sys.exit(f"{cmd[1]} failed (exit {r.returncode})")
    return r.stdout + r.stderr


def main(tool: str, out: str):
    tool, out = Path(tool), Path(out)
    work = Path(tempfile.mkdtemp(prefix="hunter-sign-"))
    clean = work / "premiere_bridge"
    # A clean copy: no OS clutter (Adobe asks for no .DS_Store / __MACOSX) and no links.
    shutil.copytree(SRC, clean, symlinks=False,
                    ignore=shutil.ignore_patterns(".DS_Store", "__MACOSX", "Thumbs.db", "*.pyc", "META-INF", "mimetype"))
    password = secrets.token_urlsafe(24)                 # used once, for this release's certificate only
    cert = work / "hunter.p12"
    run(tool, "-selfSignedCert", "CA", "ON", "Hunter", "Hunter Bridge", password, cert, "-validityDays", "7300")
    zxp = work / "bridge.zxp"
    run(tool, "-sign", clean, zxp, cert, password)      # no -tsa: timestamp servers are often down in CI
    run(tool, "-verify", zxp)
    if out.exists():
        shutil.rmtree(out)
    out.mkdir(parents=True)
    with zipfile.ZipFile(zxp) as z:
        z.extractall(out)
    if not (out / "META-INF" / "signatures.xml").exists():
        sys.exit("signing produced no signature file")
    run(tool, "-verify", out)                           # the folder exactly as Hunter will install it
    cert.unlink()
    print(f"signed bridge ready in {out}")


if __name__ == "__main__":
    if len(sys.argv) != 3:
        sys.exit(__doc__)
    main(sys.argv[1], sys.argv[2])
