"""Shared pieces for Hunter's tests: throwaway media files and a local web server that can misbehave on purpose.

Nothing here touches your real settings, downloads or the internet.
"""
import http.server
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import slice_core as core  # noqa: E402

FFMPEG = shutil.which("ffmpeg")
_media_dir = None


def isolate_app_data(testcase):
    """Point Hunter's app-data folder at a temp folder for the length of one test."""
    tmp = Path(tempfile.mkdtemp(prefix="hunter-appdata-"))
    old = core.app_data_root
    core.app_data_root = lambda: tmp
    testcase.addCleanup(setattr, core, "app_data_root", old)
    testcase.addCleanup(shutil.rmtree, tmp, True)
    return tmp


def temp_dir(testcase) -> Path:
    d = Path(tempfile.mkdtemp(prefix="hunter-test-"))
    testcase.addCleanup(shutil.rmtree, d, True)
    return d


def media() -> Path:
    """Make the sample files once per run: H.264/AAC, VP9/Opus, video-only, audio-only, junk."""
    global _media_dir
    if _media_dir:
        return _media_dir
    d = Path(tempfile.mkdtemp(prefix="hunter-media-"))
    src = ["-f", "lavfi", "-i", "testsrc2=size=320x240:rate=25:duration=3",
           "-f", "lavfi", "-i", "sine=frequency=440:duration=3"]
    def make(name, args):
        subprocess.run([FFMPEG, "-hide_banner", "-loglevel", "error", "-y", *src, *args, str(d / name)],
                       check=True)
    make("h264.mp4", ["-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest"])
    try:                                               # some ffmpeg builds lack VP9/Opus: those tests skip
        make("vp9.webm", ["-c:v", "libvpx-vp9", "-deadline", "realtime", "-cpu-used", "8", "-b:v", "300k",
                          "-c:a", "libopus", "-shortest"])
    except subprocess.CalledProcessError:
        pass
    make("video_only.mp4", ["-map", "0:v", "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p"])
    make("audio_only.m4a", ["-map", "1:a", "-c:a", "aac"])
    (d / "junk.mp4").write_bytes(os.urandom(50_000))
    big = bytearray()                                  # ~3 MB of known bytes for transfer tests
    for i in range(3 * 1024):
        big += (i % 251).to_bytes(1, "big") * 1024
    (d / "big.bin").write_bytes(bytes(big))
    _media_dir = d
    return d


class Server:
    """Serves files from a folder. The first part of the path picks a behaviour:

    /ok/<file>      normal, with partial-download (range) support
    /norange/<file> ignores ranges, always sends the whole file
    /slow/<file>    trickles data (for cancel tests)
    /bad/<file>     answers every piece after the first with the wrong part of the file
    /flaky/<file>   cuts the connection halfway through the first reply for each piece
    /busy/<file>    "503 busy" for the first two requests, then fine
    /etag-X/<file>  normal, but labels the file version X (to fake a changed file)
    """

    def __init__(self, folder: Path):
        self.folder = Path(folder)
        self.hits: dict[str, int] = {}
        self.lock = threading.Lock()
        outer = self

        class H(http.server.BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *a):
                pass

            def handle(self):
                try:
                    super().handle()
                except (BrokenPipeError, ConnectionResetError):
                    pass                                    # the downloader hung up on purpose

            def do_GET(self):
                outer._serve(self)

        self.httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.httpd.daemon_threads = True
        self.port = self.httpd.server_address[1]
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def url(self, mode: str, name: str) -> str:
        return f"http://127.0.0.1:{self.port}/{mode}/{name}"

    def close(self):
        self.httpd.shutdown()
        self.httpd.server_close()

    def _count(self, key) -> int:
        with self.lock:
            self.hits[key] = self.hits.get(key, 0) + 1
            return self.hits[key]

    def _serve(self, h):
        parts = h.path.split("?", 1)[0].strip("/").split("/", 1)
        if len(parts) != 2:
            return h.send_error(404)
        mode, name = parts
        path = self.folder / name
        if not path.is_file():
            return h.send_error(404)
        if mode == "busy" and self._count("busy") <= 2:
            h.send_response(503)
            h.send_header("Content-Length", "0")
            h.end_headers()
            return
        data = path.read_bytes()
        size = len(data)
        m = re.match(r"bytes=(\d*)-(\d*)", h.headers.get("Range") or "")
        if m and mode != "norange":
            start = int(m.group(1) or 0)
            end = min(size - 1, int(m.group(2))) if m.group(2) else size - 1
            claimed = 0 if (mode == "bad" and start > 0) else start
            h.send_response(206)
            h.send_header("Content-Range", f"bytes {claimed}-{end}/{size}")
        else:
            start, end = 0, size - 1
            h.send_response(200)
        h.send_header("Content-Type", "video/mp4" if name.endswith(".mp4") else "application/octet-stream")
        h.send_header("Accept-Ranges", "bytes")
        h.send_header("Content-Length", str(end - start + 1))
        if mode.startswith("etag-"):
            h.send_header("ETag", f'"{mode[5:]}"')
        h.end_headers()
        body = data[start:end + 1]
        cut = mode == "flaky" and start > 0 and self._count(f"flaky{start}") == 1
        step = 8192
        for i in range(0, len(body), step):
            if cut and i >= len(body) // 2:
                h.close_connection = True
                h.connection.shutdown(2)                    # drop the line mid-reply
                return
            h.wfile.write(body[i:i + step])
            if mode == "slow":
                time.sleep(0.02)
