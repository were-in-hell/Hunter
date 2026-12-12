"""Captions: which languages a video has, fetching them, searching them, and saving them as SRT.

Works from the info yt-dlp already looked up, so nothing extra is fetched until you open the transcript
or ask for a subtitle file. Fetching goes through yt-dlp itself, so a site's logins and quirks are
handled exactly as they are for the video.
"""
from __future__ import annotations

import html
import json
import re
import threading
import unicodedata
from dataclasses import dataclass
from pathlib import Path

# What we can read, best first. json3 is YouTube's own format: clean lines without the rolling
# repeats that YouTube's automatic-caption VTT files have.
_PREFERRED = ("json3", "vtt", "srt", "srv3", "srv2", "srv1", "ttml")


@dataclass(frozen=True)
class Track:
    code: str          # the site's language code ("en", "fr-CA", "en-orig"…)
    label: str         # shown in the menu
    auto: bool         # made by the site's speech recognition rather than a person


@dataclass(frozen=True)
class Cue:
    start: float
    end: float
    text: str


@dataclass(frozen=True)
class Hit:
    start: float       # where the matching words start being spoken
    end: float         # end of the line they finish in
    before: str        # a little context, for the results list
    match: str
    after: str


# ------------------------------------------------------------------ which languages

def _lang_name(code: str, given: str | None) -> str:
    if given:
        return given
    base = code.split("-")[0].lower()
    names = {"en": "English", "fr": "French", "es": "Spanish", "de": "German", "it": "Italian",
             "pt": "Portuguese", "ru": "Russian", "ja": "Japanese", "ko": "Korean", "zh": "Chinese",
             "ar": "Arabic", "hi": "Hindi", "nl": "Dutch", "pl": "Polish", "tr": "Turkish",
             "uk": "Ukrainian", "sv": "Swedish", "he": "Hebrew", "fa": "Persian", "id": "Indonesian"}
    return names.get(base, code)


def tracks(raw: dict | None) -> list[Track]:
    """The caption tracks worth offering, best first.

    Captions written by people come first. Of the automatic ones, only the video's original language
    (plus English and French) is listed: YouTube offers machine translations into 100+ languages,
    which would bury the useful entries.
    """
    raw = raw or {}
    out: list[Track] = []
    spoken = (raw.get("language") or "").split("-")[0].lower()

    def readable(entries) -> bool:
        return any((e.get("ext") in _PREFERRED) and e.get("url") for e in entries or [])

    manual = {c: e for c, e in (raw.get("subtitles") or {}).items() if c != "live_chat" and readable(e)}
    for code, entries in manual.items():
        name = _lang_name(code, (entries[0] or {}).get("name"))
        out.append(Track(code, name, False))

    auto = {c: e for c, e in (raw.get("automatic_captions") or {}).items() if readable(e)}
    have = {t.code.split("-")[0].lower() for t in out}
    wanted = []
    for code in auto:
        base = code.split("-")[0].lower()
        if code.endswith("-orig"):
            wanted.insert(0, code)                       # the language actually spoken in the video
    for code in auto:
        base = code.split("-")[0].lower()
        if code in wanted or code.endswith("-orig"):
            continue
        if base == spoken and not any(w.startswith(base) for w in wanted):
            wanted.insert(0, code)
        elif base in ("en", "fr") and code in (base, f"{base}-{base.upper()}"):
            wanted.append(code)
    seen = set()
    for code in wanted:
        base = code.split("-")[0].lower()
        if base in seen:
            continue
        seen.add(base)
        name = _lang_name(code.replace("-orig", ""), None)
        if base in have:
            continue                                     # a person-made track in this language beats auto
        out.append(Track(code, f"{name} (automatic)", True))

    def rank(t: Track):
        base = t.code.split("-")[0].lower()
        return (t.auto, base != spoken if spoken else base != "en", base != "en", t.label)
    out.sort(key=rank)
    return out


# ------------------------------------------------------------------ fetching

_cache: dict[tuple, list[Cue]] = {}
_cache_lock = threading.Lock()


def _pick_entry(raw: dict, track: Track) -> dict | None:
    pool = (raw.get("automatic_captions") if track.auto else raw.get("subtitles")) or {}
    entries = [e for e in pool.get(track.code) or [] if e.get("url")]
    for ext in _PREFERRED:
        for e in entries:
            if e.get("ext") == ext:
                return e
    return None


def fetch(raw: dict, track: Track, ydl_opts: dict | None = None) -> list[Cue]:
    """Download and read one caption track (remembered for the rest of the session)."""
    key = (raw.get("extractor_key"), raw.get("id") or raw.get("webpage_url"), track.code, track.auto)
    with _cache_lock:
        if key in _cache:
            return _cache[key]
    entry = _pick_entry(raw, track)
    if not entry:
        raise RuntimeError("That caption track isn't in a format Hunter can read.")
    import yt_dlp
    opts = {"quiet": True, "no_warnings": True, **(ydl_opts or {})}
    from yt_dlp.networking import Request
    headers = {**(raw.get("http_headers") or {}), **(entry.get("http_headers") or {})}
    with yt_dlp.YoutubeDL(opts) as ydl:
        with ydl.urlopen(Request(entry["url"], headers=headers)) as resp:
            data = resp.read()
    cues = parse(data.decode("utf-8-sig", errors="replace"), entry.get("ext") or "")
    if not cues:
        raise RuntimeError("That caption track is empty.")
    with _cache_lock:
        _cache[key] = cues
        while len(_cache) > 40:
            _cache.pop(next(iter(_cache)))
    return cues


# ------------------------------------------------------------------ reading caption formats

def parse(text: str, ext: str) -> list[Cue]:
    ext = ext.lower()
    stripped = text.lstrip()
    if ext == "json3" or stripped.startswith("{"):
        return _tidy(_parse_json3(text))
    if ext in ("srv1", "srv2", "srv3", "ttml") or stripped.startswith("<"):
        return _tidy(_parse_xml(text))
    return _tidy(_parse_vtt_srt(text))


def _clock(s: str) -> float:
    s = s.strip().replace(",", ".")
    parts = s.split(":")
    try:
        nums = [float(p) for p in parts]
    except ValueError:
        return 0.0
    while len(nums) < 3:
        nums.insert(0, 0.0)
    h, m, sec = nums[-3:]
    return h * 3600 + m * 60 + sec


_TAG = re.compile(r"<[^>]+>")


def _clean(t: str) -> str:
    t = _TAG.sub("", t)                    # <c>, <i>, <00:00:01.000> timing tags, voice tags
    t = html.unescape(t).replace("​", "")
    return re.sub(r"\s+", " ", t).strip()


def _parse_vtt_srt(text: str) -> list[Cue]:
    cues = []
    blocks = re.split(r"\r?\n\s*\r?\n", text.replace("\r\n", "\n"))
    arrow = re.compile(r"([\d:.,]+)\s*-->\s*([\d:.,]+)")
    for b in blocks:
        lines = b.strip().split("\n")
        for i, line in enumerate(lines):
            m = arrow.search(line)
            if m:
                body = "\n".join(lines[i + 1:])
                cues.append(Cue(_clock(m.group(1)), _clock(m.group(2)), body))
                break
    return _unroll(cues)


def _unroll(cues: list[Cue]) -> list[Cue]:
    """YouTube's automatic VTT repeats the previous line at the top of each cue ("rolling" captions),
    with tiny 10 ms cues in between that only repeat it. Keep only the new lines, so search results
    and SRT files don't stutter."""
    out: list[Cue] = []
    shown: list[str] = []                    # the lines currently on screen
    for c in cues:
        lines = [x for x in (_clean(l) for l in c.text.split("\n")) if x]
        new = list(lines)
        while new and new[0] in shown:       # drop lines already on screen from the cue before
            new.pop(0)
        shown = lines
        if new:
            out.append(Cue(c.start, c.end, " ".join(new)))
    return out


def _parse_json3(text: str) -> list[Cue]:
    try:
        data = json.loads(text)
    except ValueError:
        return []
    cues = []
    for ev in data.get("events") or []:
        segs = ev.get("segs")
        if not segs or "tStartMs" not in ev:
            continue
        t = "".join(s.get("utf8", "") for s in segs)
        start = ev["tStartMs"] / 1000
        end = start + (ev.get("dDurationMs") or 0) / 1000
        cues.append(Cue(start, end, t))
    return cues


def _parse_xml(text: str) -> list[Cue]:
    import xml.etree.ElementTree as ET
    try:
        root = ET.fromstring(text)
    except ET.ParseError:
        return []
    cues = []
    for el in root.iter():
        tag = el.tag.split("}")[-1]
        a = el.attrib
        if tag in ("text", "p") and ("start" in a or "t" in a or "begin" in a):
            words = "".join(el.itertext())
            if "start" in a:                                       # srv1
                s = float(a["start"]); e = s + float(a.get("dur", 0))
            elif "t" in a:                                         # srv3 (milliseconds)
                s = int(a["t"]) / 1000; e = s + int(a.get("d", 0)) / 1000
            else:                                                  # ttml
                s = _clock(a["begin"].rstrip("s")); e = _clock(a.get("end", a["begin"]).rstrip("s"))
            cues.append(Cue(s, e, words))
    return cues


def _tidy(cues: list[Cue]) -> list[Cue]:
    out = []
    for c in sorted(cues, key=lambda c: c.start):
        t = _clean(c.text)
        if not t or t in ("[Music]", "[Applause]") and out and out[-1].text == t:
            continue
        end = c.end if c.end > c.start else c.start + 2.0
        out.append(Cue(c.start, end, t))
    for i in range(len(out) - 1):                  # automatic captions often overlap: end each line
        if out[i].end > out[i + 1].start:          # where the next begins, for clean SRT files
            out[i] = Cue(out[i].start, max(out[i].start + 0.3, out[i + 1].start), out[i].text)
    return out


# ------------------------------------------------------------------ searching

def _fold(s: str) -> str:
    """Lower-case and drop accents, so "cafe" finds "Café"."""
    s = unicodedata.normalize("NFKD", s.casefold())
    return "".join(ch for ch in s if not unicodedata.combining(ch))


def search(cues: list[Cue], query: str, limit: int = 300) -> list[Hit]:
    """Every place the words are said, even when a phrase runs across two caption lines."""
    q = re.sub(r"\s+", " ", _fold(query)).strip()
    if not q or not cues:
        return []
    joined, owner = [], []                         # one long text, with a note of which line each char is from
    for i, c in enumerate(cues):
        piece = _fold(c.text) + " "
        joined.append(piece)
        owner.extend([i] * len(piece))
    full = "".join(joined)
    # folding can change lengths for odd characters; fall back to per-line search if it did
    if len(full) != len(owner):
        return [Hit(c.start, c.end, "", c.text, "") for c in cues if q in _fold(c.text)][:limit]
    hits, pos = [], 0
    while len(hits) < limit:
        at = full.find(q, pos)
        if at < 0:
            break
        first, last = owner[at], owner[min(at + len(q) - 1, len(owner) - 1)]
        line = " ".join(cues[k].text for k in range(first, last + 1))
        k = _fold(line).find(q)
        if k >= 0 and len(_fold(line)) == len(line):
            before, match, after = line[:k], line[k:k + len(q)], line[k + len(q):]
        else:
            before, match, after = "", line, ""
        if first > 0 and len(before) < 25:
            before = cues[first - 1].text[-(40 - len(before)):] + " " + before
        hits.append(Hit(cues[first].start, cues[last].end, before[-60:], match, after[:60]))
        pos = at + max(1, len(q))
    return hits


# ------------------------------------------------------------------ saving

def _srt_time(t: float) -> str:
    ms = int(round(max(0.0, t) * 1000))
    h, ms = divmod(ms, 3_600_000)
    m, ms = divmod(ms, 60_000)
    s, ms = divmod(ms, 1000)
    return f"{h:02}:{m:02}:{s:02},{ms:03}"


def to_srt(cues: list[Cue], section: tuple[float, float] | None = None) -> str:
    """SRT text. With a section, only the lines inside it, re-timed so 0:00 is the section's start,
    which is what lines up with a clip that was cut from the video."""
    out, n = [], 0
    a, b = section if section else (0.0, float("inf"))
    for c in cues:
        if c.end <= a or c.start >= b:
            continue
        n += 1
        s, e = max(c.start, a) - a, min(c.end, b) - a
        out.append(f"{n}\n{_srt_time(s)} --> {_srt_time(e)}\n{c.text}\n")
    return "\n".join(out)


def save_srt(cues: list[Cue], media_file: Path, section: tuple[float, float] | None = None,
             lang: str = "") -> Path | None:
    """Write "<video name>.<lang>.srt" next to the video (Premiere imports these as captions)."""
    text = to_srt(cues, section)
    if not text.strip():
        return None
    tag = f".{lang}" if lang else ""
    dest = media_file.with_name(f"{media_file.stem}{tag}.srt")
    tmp = dest.with_name(dest.name + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    tmp.replace(dest)
    return dest
