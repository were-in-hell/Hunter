"""Copies a downloaded Hunter update into place after Hunter has closed, then reopens it.

Run by updater.apply_and_restart (from a temporary copy, since this file gets replaced too). Standard
library only. If anything goes wrong part-way, every replaced file is put back, so Hunter is never left
half-updated.
"""
import argparse
import filecmp
import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

SKIP = {".venv", ".hunter-backup", "__pycache__", "tools", ".git"}


def log(msg):
    try:
        with open(ARGS.log, "a", encoding="utf-8") as f:
            f.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')}  {msg}\n")
    except OSError:
        pass


def alive(pid: int) -> bool:
    if sys.platform == "win32":
        import ctypes
        h = ctypes.windll.kernel32.OpenProcess(0x100000, False, pid)          # SYNCHRONIZE
        if not h:
            return False
        try:
            return ctypes.windll.kernel32.WaitForSingleObject(h, 0) == 0x102  # WAIT_TIMEOUT = still running
        finally:
            ctypes.windll.kernel32.CloseHandle(h)
    try:
        os.kill(pid, 0)
    except OSError:
        return False
    try:                                   # finished but not yet cleared away ("zombie") counts as closed
        st = subprocess.run(["ps", "-o", "stat=", "-p", str(pid)], capture_output=True, text=True, timeout=5)
        return not st.stdout.strip().startswith("Z")
    except (OSError, subprocess.SubprocessError):
        return True


def files_in(root: Path):
    for d, dirs, files in os.walk(root):
        dirs[:] = [x for x in dirs if x not in SKIP]
        for f in files:
            p = Path(d) / f
            yield p.relative_to(root)


def copy_over(src: Path, dst: Path, backup: Path) -> list:
    """Copy every new file in; back up each one it replaces. Returns what changed."""
    changed = []
    for rel in files_in(src):
        new, old = src / rel, dst / rel
        if old.exists() and filecmp.cmp(new, old, shallow=False):
            continue
        if old.exists():
            (backup / rel).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(old, backup / rel)
        old.parent.mkdir(parents=True, exist_ok=True)
        tmp = old.with_name(old.name + ".hunter-new")
        shutil.copy2(new, tmp)
        os.replace(tmp, old)
        changed.append(str(rel).replace("\\", "/"))
    return changed


def roll_back(dst: Path, backup: Path, changed: list):
    for rel in changed:
        b = backup / rel
        try:
            if b.exists():
                shutil.copy2(b, dst / rel)
            else:
                (dst / rel).unlink(missing_ok=True)        # a brand-new file: just remove it
        except OSError as e:
            log(f"couldn't restore {rel}: {e}")


def relaunch():
    cmd = json.loads(ARGS.relaunch)
    try:
        if sys.platform == "win32":
            subprocess.Popen(cmd, creationflags=0x00000008 | 0x00000200, close_fds=True,   # detached
                             cwd=ARGS.dst)
        else:
            subprocess.Popen(cmd, start_new_session=True, cwd=ARGS.dst, stdin=subprocess.DEVNULL,
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except OSError as e:
        log(f"couldn't reopen Hunter: {e}")


def main():
    src, dst = Path(ARGS.src), Path(ARGS.dst)
    lock = Path(ARGS.lock)
    deadline = time.time() + 90
    while alive(ARGS.pid) and time.time() < deadline:      # wait for Hunter to finish closing
        time.sleep(0.3)
    lock.parent.mkdir(parents=True, exist_ok=True)
    lock.write_text(str(time.time()))                      # a Hunter opened meanwhile waits (hunter_boot)
    backup = dst / ".hunter-backup"
    shutil.rmtree(backup, ignore_errors=True)
    backup.mkdir(parents=True, exist_ok=True)
    changed = []
    try:
        old_req = (dst / "requirements.txt").read_bytes() if (dst / "requirements.txt").exists() else b""
        changed = copy_over(src, dst, backup)
        log(f"updated {len(changed)} files: {', '.join(changed[:30])}")
        new_req = (dst / "requirements.txt").read_bytes()
        if new_req != old_req:
            py = dst / ".venv" / ("Scripts/python.exe" if sys.platform == "win32" else "bin/python3")
            log("requirements changed: installing")
            r = subprocess.run([str(py), "-m", "pip", "install", "--quiet", "-r", str(dst / "requirements.txt")],
                               capture_output=True, text=True, timeout=1800,
                               creationflags=0x08000000 if sys.platform == "win32" else 0)
            if r.returncode != 0:
                raise RuntimeError("pip failed: " + (r.stderr or "")[-400:])
        if ARGS.bridge and any(c.startswith("premiere_bridge/") for c in changed):
            b = Path(ARGS.bridge)
            if b.exists():                                 # keep the installed Premiere bridge current
                shutil.rmtree(b, ignore_errors=True)
                shutil.copytree(dst / "premiere_bridge", b)
                log("Premiere bridge refreshed (restart Premiere to load it)")
    except Exception as e:  # noqa: BLE001
        log(f"UPDATE FAILED, putting the old files back: {e}")
        roll_back(dst, backup, changed)
    finally:
        lock.unlink(missing_ok=True)
        work = src.parent.parent                           # the hunter-update-… temp folder
        if work.name.startswith("hunter-update-"):
            shutil.rmtree(work, ignore_errors=True)
    relaunch()


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    for a in ("--src", "--dst", "--lock", "--log", "--relaunch"):
        ap.add_argument(a, required=True)
    ap.add_argument("--pid", type=int, required=True)
    ap.add_argument("--bridge", default="")
    ARGS = ap.parse_args()
    main()
