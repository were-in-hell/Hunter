"""A tiny local relay for the cut player and hover previews.

Qt's media player can't send the headers some sites insist on (browser User-Agent, Referer,
cookies), so previews of those streams fail or play silent. The player asks this relay on
127.0.0.1 instead; the relay fetches from the site with the right headers and passes the data
straight through. Seeking works (Range requests are forwarded), and HLS playlists are rewritten
so every segment, key and sub-playlist also goes through the relay.
Only listens on this computer.
"""
from __future__ import annotations

import base64
import re
import threading
import urllib.error
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

_server: ThreadingHTTPServer | None = None
_lock = threading.Lock()
_headers: dict[str, dict] = {}            # token -> headers to send upstream
_SKIP = {"host", "accept-encoding", "connection", "range"}
_PASS = ("content-type", "content-length", "content-range", "accept-ranges", "last-modified", "etag")


def _b64(s: str) -> str:
    return base64.urlsafe_b64encode(s.encode()).decode().rstrip("=")


def _unb64(s: str) -> str:
    return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4)).decode()


def _local(url: str, token: str) -> str:
    port = _server.server_address[1]
    tail = re.sub(r"[^A-Za-z0-9._-]", "", urllib.parse.urlsplit(url).path.rsplit("/", 1)[-1])[-40:] or "x"
    return f"http://127.0.0.1:{port}/{token}/{_b64(url)}/{tail}"


def _is_playlist(url: str, ctype: str, head: bytes) -> bool:
    return ("mpegurl" in ctype.lower() or urllib.parse.urlsplit(url).path.lower().endswith(".m3u8")
            or head.lstrip().startswith(b"#EXTM3U"))


def _rewrite(text: str, base: str, token: str) -> str:
    out = []
    for line in text.splitlines():
        s = line.strip()
        if s and not s.startswith("#"):
            out.append(_local(urllib.parse.urljoin(base, s), token))
        elif 'URI="' in line:
            out.append(re.sub(r'URI="([^"]+)"',
                              lambda m: f'URI="{_local(urllib.parse.urljoin(base, m.group(1)), token)}"', line))
        else:
            out.append(line)
    return "\n".join(out) + "\n"


class _Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *a):          # quiet
        pass

    def do_GET(self):
        parts = self.path.split("/")
        if len(parts) < 3 or parts[1] not in _headers:
            self.send_error(404)
            return
        token = parts[1]
        try:
            url = _unb64(parts[2])
        except Exception:  # noqa: BLE001
            self.send_error(400)
            return
        hdrs = {k: v for k, v in _headers[token].items() if k.lower() not in _SKIP}
        if self.headers.get("Range"):
            hdrs["Range"] = self.headers["Range"]
        req = urllib.request.Request(url, headers=hdrs)
        try:
            up = urllib.request.urlopen(req, timeout=30)
        except urllib.error.HTTPError as e:
            up = e
        except Exception:  # noqa: BLE001
            self.send_error(502)
            return
        try:
            status = up.status if hasattr(up, "status") else up.code
            if status >= 400:
                try:                       # leave evidence: which site refused, and how (no full links)
                    import perf
                    perf.note("preview relay", f"{urllib.parse.urlsplit(url).hostname} answered {status}"
                                               f"{' (range ' + self.headers['Range'] + ')' if self.headers.get('Range') else ''}")
                except Exception:  # noqa: BLE001
                    pass
            ctype = up.headers.get("Content-Type", "")
            head = up.read(512) if status < 400 else b""
            if status < 400 and _is_playlist(url, ctype, head):
                body = _rewrite((head + up.read()).decode("utf-8", "replace"), up.geturl(), token).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/vnd.apple.mpegurl")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return
            self.send_response(status)
            for k in _PASS:
                if up.headers.get(k):
                    self.send_header(k, up.headers[k])
            if not up.headers.get("content-length"):
                self.send_header("Connection", "close")
                self.close_connection = True
            self.end_headers()
            if head:
                self.wfile.write(head)
            while True:
                chunk = up.read(64 * 1024)
                if not chunk:
                    break
                self.wfile.write(chunk)
        except (BrokenPipeError, ConnectionResetError, OSError):
            pass                         # the player seeked or closed: fine
        finally:
            try:
                up.close()
            except Exception:  # noqa: BLE001
                pass


def _ensure():
    global _server
    with _lock:
        if _server is None:
            _server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
            _server.daemon_threads = True
            threading.Thread(target=_server.serve_forever, name="hunter-preview-relay", daemon=True).start()


def wrap(url: str | None, headers: dict | None) -> str | None:
    """A local address the player can open for url, sending headers to the site."""
    if not url or not url.startswith(("http://", "https://")):
        return url
    try:
        _ensure()
    except OSError:
        return url                       # couldn't start the relay: let the player try directly
    hdrs = dict(headers or {})
    hdrs.setdefault("User-Agent", "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
                                  "Chrome/131.0 Safari/537.36")
    import hashlib
    token = hashlib.sha1(repr(sorted(hdrs.items())).encode()).hexdigest()[:12]
    _headers.pop(token, None)
    _headers[token] = hdrs                   # newest last
    while len(_headers) > 100:               # forget the oldest previews' details
        _headers.pop(next(iter(_headers)))
    return _local(url, token)
