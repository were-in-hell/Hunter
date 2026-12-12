"""Multi-connection downloader for plain web files (the JDownloader trick).

Many sites cap how fast one connection can go. This fetches a file as many chunks over several
connections at once, writes each chunk where it belongs, and can pick up where it left off:
progress is kept in a small "<file>.hunter-part.json" beside the partial file until it's done.

Used for the direct video/audio files of YouTube, Vimeo, X, Reddit, Facebook, direct links and the
like. Streams split into pieces (HLS/DASH playlists) are left to yt-dlp, which already fetches
those pieces in parallel.
"""
from __future__ import annotations

import http.cookiejar
import json
import os
import threading
import time
import urllib.request
from pathlib import Path
from typing import Callable

import urllib3

CHUNK = 8 * 1024 * 1024          # YouTube throttles single requests over ~10 MB, so stay under that
PIECE = 1024 * 1024             # bigger pieces = less Python overhead per MB (matters on older Macs)
MIN_SPLIT = 4 * 1024 * 1024      # small files: one connection is already as fast as it gets


class Cancelled(Exception):
    pass


class NotRangeable(Exception):
    """The server can't send parts of the file; let the regular downloader handle it."""


def cookie_header(cookiefile: str | None, url: str) -> str | None:
    if not cookiefile:
        return None
    try:
        jar = http.cookiejar.MozillaCookieJar(cookiefile)
        jar.load(ignore_discard=True, ignore_expires=True)
        req = urllib.request.Request(url)
        jar.add_cookie_header(req)
        return req.get_header("Cookie")
    except (OSError, http.cookiejar.LoadError):
        return None


def connections_for(url: str) -> int:
    """How many connections to use: fewer for YouTube, which dislikes crowds."""
    host = url.split("/")[2].lower() if "://" in url else ""
    if "googlevideo.com" in host or "youtube" in host:
        return 4
    return 8


def cleanup(dest: Path):
    """Drop a partial multi-connection download (when the regular downloader takes over instead)."""
    dest.with_name(dest.name + ".hunter-part").unlink(missing_ok=True)
    dest.with_name(dest.name + ".hunter-part.json").unlink(missing_ok=True)


def _done(resp):
    """Give a connection back for reuse only if its reply was read to the end; otherwise drop it,
    so a half-read reply can't garble the next request sent on the same connection."""
    try:
        if resp.status >= 400 and (resp.length_remaining or 0) < 64 * 1024:
            resp.drain_conn()                   # short error page: finish reading, keep the connection
            resp.release_conn()
        elif resp.length_remaining in (0, None) and resp.isclosed():
            resp.release_conn()
        else:
            resp.close()
    except Exception:  # noqa: BLE001
        try:
            resp.close()
        except Exception:  # noqa: BLE001
            pass


def _cut_off(active: set, lock):
    """Close the connections workers are reading from, so a cancelled download stops right away."""
    with lock:
        live = list(active)
    for resp in live:
        try:
            if hasattr(resp, "shutdown"):
                resp.shutdown()
            else:
                resp.close()
        except Exception:  # noqa: BLE001
            pass


def download(url: str, dest: Path, headers: dict | None, on_progress: Callable[[int, int, float], None],
             is_cancelled: Callable[[], bool], connections: int | None = None, cookiefile: str | None = None,
             size_hint: int | None = None, identity: str | None = None) -> Path:
    """Fetch url to dest. on_progress(done_bytes, total_bytes, bytes_per_second).

    identity names what's being downloaded (e.g. "<video id>:<format>"). Resuming only happens when it,
    the size and the server's version markers all match, so a replaced video is never spliced into an
    old partial download. (Not the URL: YouTube's links change every session.)"""
    hdrs = {k: v for k, v in (headers or {}).items() if k.lower() not in ("range", "accept-encoding", "host")}
    hdrs["Accept-Encoding"] = "identity"
    ck = cookie_header(cookiefile, url)
    if ck:
        hdrs["Cookie"] = ck
    n_conn = max(1, connections or connections_for(url))
    pool = urllib3.PoolManager(maxsize=n_conn + 2, retries=False,
                               timeout=urllib3.Timeout(connect=15, read=30))

    # How big is it, and can we ask for pieces of it?
    for attempt in range(4):                     # a busy/rate-limited server gets a few polite retries
        r = pool.request("GET", url, headers={**hdrs, "Range": "bytes=0-0"}, preload_content=False, redirect=True)
        if r.status not in (429, 503) or attempt == 3:
            break
        _done(r)
        if is_cancelled():
            raise Cancelled()
        time.sleep(0.6 * 2 ** attempt)
    try:
        if r.status == 206 and "/" in (r.headers.get("Content-Range") or ""):
            total = int(r.headers["Content-Range"].rsplit("/", 1)[1])
            etag = r.headers.get("ETag") or ""
            modified = r.headers.get("Last-Modified") or ""
        elif r.status == 200:
            raise NotRangeable("server doesn't do partial requests")
        else:
            raise RuntimeError(f"HTTP {r.status}")
    finally:
        _done(r)
    if total < MIN_SPLIT:
        n_conn = 1

    part = dest.with_name(dest.name + ".hunter-part")        # own name: never confused with yt-dlp's .part
    state_f = dest.with_name(dest.name + ".hunter-part.json")
    chunks = [(s, min(s + CHUNK, total) - 1) for s in range(0, total, CHUNK)]
    done_set: set[int] = set()
    me = {"total": total, "chunk": CHUNK, "id": identity or "", "etag": etag, "modified": modified}
    try:                                         # resume a previous attempt at the same file
        st = json.loads(state_f.read_text())
        same = (st.get("total") == total and st.get("chunk") == CHUNK and st.get("id", "") == me["id"]
                and (not etag or not st.get("etag") or st["etag"] == etag)
                and (not modified or not st.get("modified") or st["modified"] == modified))
        if same and part.exists() and part.stat().st_size == total:
            done_set = {i for i in st.get("done", []) if isinstance(i, int) and 0 <= i < len(chunks)}
    except (OSError, ValueError):
        pass
    if not done_set:
        with open(part, "wb") as f:
            f.truncate(total)

    lock = threading.Lock()
    todo = [i for i in range(len(chunks)) if i not in done_set]
    done_bytes = [sum(chunks[i][1] - chunks[i][0] + 1 for i in done_set)]
    errors: list[BaseException] = []
    stop = threading.Event()
    limit = threading.Semaphore(n_conn)          # shrinks if the site starts refusing
    shrink = [0]
    fh = open(part, "r+b")
    active: set = set()                          # responses being read right now (closed on cancel)

    def save_state():
        with lock:
            data = json.dumps({**me, "done": sorted(done_set)})
        try:                                     # write-then-swap: never a half-written progress file
            tmp = state_f.with_name(state_f.name + ".tmp")
            tmp.write_text(data)
            os.replace(tmp, state_f)
        except OSError:
            pass

    def range_ok(resp, want_start: int) -> bool:
        """The server sent the piece we asked for (some ignore or mangle ranges)."""
        cr = resp.headers.get("Content-Range") or ""
        try:
            unit_span, _, size = cr.partition("/")
            first = int(unit_span.split()[-1].split("-")[0])
            return first == want_start and (size == "*" or int(size) == total)
        except (ValueError, IndexError):
            return False

    def fetch(i):
        start, end = chunks[i]
        pos = start
        tries = 0
        while pos <= end:
            if stop.is_set() or is_cancelled():
                raise Cancelled()
            try:
                resp = pool.request("GET", url, headers={**hdrs, "Range": f"bytes={pos}-{end}"},
                                    preload_content=False, redirect=True)
                with lock:
                    active.add(resp)
                try:
                    if resp.status in (403, 429, 503):
                        raise urllib3.exceptions.HTTPError(f"HTTP {resp.status}")
                    if resp.status != 206:
                        raise RuntimeError(f"HTTP {resp.status} for a part of the file")
                    if not range_ok(resp, pos):     # not a hiccup: hand over to the regular downloader now
                        raise RuntimeError("server sent the wrong part of the file")
                    for data in resp.stream(PIECE):
                        if stop.is_set() or is_cancelled():
                            raise Cancelled()
                        with lock:
                            fh.seek(pos)
                            fh.write(data)
                            done_bytes[0] += len(data)
                        pos += len(data)
                finally:
                    with lock:
                        active.discard(resp)
                    _done(resp)
            except Cancelled:
                raise
            except (urllib3.exceptions.HTTPError, OSError) as e:
                tries += 1
                if "429" in str(e) or "403" in str(e):
                    with lock:                    # the site wants fewer connections: back off
                        if shrink[0] < n_conn - 1:
                            shrink[0] += 1
                            limit.acquire(blocking=False)
                if tries > 6:
                    raise
                time.sleep(min(8.0, 0.6 * 2 ** tries))
        with lock:
            done_set.add(i)

    def worker():
        while not stop.is_set():
            with lock:
                if not todo:
                    return
                i = todo.pop(0)
            with limit:
                try:
                    fetch(i)
                except BaseException as e:  # noqa: BLE001
                    errors.append(e)
                    stop.set()
                    return

    threads = [threading.Thread(target=worker, daemon=True) for _ in range(n_conn)]
    for t in threads:
        t.start()
    last_t, last_b, speed, last_save = time.time(), done_bytes[0], 0.0, time.time()
    try:
        while any(t.is_alive() for t in threads):
            time.sleep(0.25)
            now = time.time()
            b = done_bytes[0]
            if now - last_t >= 0.5:
                inst = (b - last_b) / (now - last_t)
                speed = inst if not speed else 0.6 * speed + 0.4 * inst
                last_t, last_b = now, b
                on_progress(b, total, speed)
            if now - last_save > 2:
                save_state()
                last_save = now
            if is_cancelled():
                stop.set()
            if stop.is_set():
                _cut_off(active, lock)           # unblock workers stuck waiting on the network
    finally:
        stop.set() if (errors or is_cancelled()) else None
        _cut_off(active, lock)
        # Every worker must really be finished before the shared file is closed. Reads time out after
        # 30 s at most, and cut-off connections end at once, so this doesn't hang.
        deadline = time.time() + 45
        for t in threads:
            t.join(timeout=max(0.1, deadline - time.time()))
        if not any(t.is_alive() for t in threads):
            fh.close()
        pool.clear()
    if errors or is_cancelled():
        real = [e for e in errors if not isinstance(e, Cancelled)]
        if not real or is_cancelled():           # you aborted: tidy up
            part.unlink(missing_ok=True)
            state_f.unlink(missing_ok=True)
            raise Cancelled()
        save_state()                             # it failed: keep what we have, so a retry resumes
        raise real[0]
    on_progress(total, total, speed)
    os.replace(part, dest)
    state_f.unlink(missing_ok=True)
    return dest
