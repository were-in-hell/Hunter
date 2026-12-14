"""The credits file: one plain-text list of sources per download folder.

When "KEEP A CREDITS FILE" is on, every finished download adds its source to "Hunter credits.txt" in
the folder the file landed in. A different folder gets its own credits file, so each project keeps a
list of just what it used. Downloading the same video again (another section, say) adds to its existing
entry instead of repeating it. Each entry is a self-contained block, ready to paste into a description
or a sources document, and you can edit the file freely: Hunter finds entries by their link.
"""
from __future__ import annotations

import os
import re
import threading
import time
from datetime import date
from pathlib import Path
from urllib.parse import urlsplit

FILE_NAME = "Hunter credits.txt"
RULE = "─" * 44
HEADER = ("HUNTER CREDITS\n"
          "Sources downloaded into this folder. Hunter adds each new download here (or adds to its entry if\n"
          "the video is already listed). Edit freely: entries are found by their link.\n")
_lock = threading.Lock()


def _clock(t: float) -> str:
    t = int(round(t))
    h, m, s = t // 3600, t // 60 % 60, t % 60
    return f"{h}:{m:02}:{s:02}" if h else f"{m}:{s:02}"


def _nice_date(yyyymmdd: str | None) -> str:
    if not yyyymmdd or not re.fullmatch(r"\d{8}", str(yyyymmdd)):
        return ""
    d = date(int(yyyymmdd[:4]), int(yyyymmdd[4:6]), int(yyyymmdd[6:]))
    return f"{d.day} {d.strftime('%B')} {d.year}"


def entry_from(info_raw: dict | None, source_url: str, sections, files: list[Path]) -> dict:
    """What to record about one download."""
    raw = info_raw or {}
    site = raw.get("extractor_key") or ""
    if not site or site.lower() == "generic":
        site = (urlsplit(raw.get("webpage_url") or source_url).hostname or "").removeprefix("www.")
    who = raw.get("channel") or raw.get("uploader") or raw.get("creator") or raw.get("artist") or ""
    link = raw.get("webpage_url") or raw.get("original_url") or source_url
    used = ([f"{_clock(a)}–{_clock(b)}" for a, b in sorted(sections)] if sections else ["whole video"])
    return {
        "title": (raw.get("title") or raw.get("fulltitle") or "").strip() or link,
        "who": who.strip(), "site": site,
        "published": _nice_date(raw.get("upload_date") or raw.get("release_date")),
        "link": link, "used": used, "files": [Path(f).name for f in files],
    }


def _block(e: dict) -> str:
    head = f"\"{e['title']}\""
    by = " — ".join(x for x in (e["who"], e["site"]) if x)
    if e["who"] and e["site"]:
        by = f"{e['who']} ({e['site']})"
    if by:
        head += f" — {by}"
    if e["published"]:
        head += f", {e['published']}"
    today = date.today()
    lines = [head, e["link"], "Used: " + ", ".join(e["used"]), "Files: " + ", ".join(e["files"]),
             f"Added: {today.day} {today.strftime('%B')} {today.year}"]
    return "\n".join(lines)


def _merge_list(block: str, label: str, new: list[str]) -> str:
    """Add items to a "Label: a, b" line of an existing entry (no repeats; "whole video" stays first)."""
    m = re.search(rf"^{label}: ?(.*)$", block, flags=re.M)
    if not m:
        return block.rstrip("\n") + f"\n{label}: " + ", ".join(new)
    have = [x.strip() for x in m.group(1).split(",") if x.strip()]
    for item in new:
        if item not in have:
            have.append(item)
    return block[:m.start()] + f"{label}: " + ", ".join(have) + block[m.end():]


def add(folder: Path, entry: dict) -> Path | None:
    """Record entry in folder's credits file. Returns the file, or None if nothing needed changing."""
    folder = Path(folder)
    path = folder / FILE_NAME
    with _lock:
        try:
            text = path.read_text(encoding="utf-8-sig")
        except FileNotFoundError:
            text = ""
        except OSError:
            return None
        if not text.strip():
            text = HEADER
        parts = re.split(rf"\n?^{RULE}$\n?", text, flags=re.M)
        head, blocks = parts[0], parts[1:]
        link_line = re.compile(rf"^{re.escape(entry['link'])}\s*$", re.M)
        for i, b in enumerate(blocks):
            if link_line.search(b):
                merged = _merge_list(_merge_list(b, "Used", entry["used"]), "Files", entry["files"])
                if merged == b:
                    return None                       # already recorded exactly like this
                blocks[i] = merged
                break
        else:
            blocks.append(_block(entry))
        out = head.rstrip("\n") + "\n"
        for b in blocks:
            out += f"\n{RULE}\n{b.strip(chr(10))}\n"
        tmp = path.with_name(path.name + ".tmp")
        try:
            folder.mkdir(parents=True, exist_ok=True)
            tmp.write_text(out, encoding="utf-8")
            os.replace(tmp, path)
        except OSError:
            tmp.unlink(missing_ok=True)
            return None
    return path
