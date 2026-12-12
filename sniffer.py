"""Page sniffer: finds the video stream behind any web player.

When no site plugin understands a page (typical for news sites with their own
player), Hunter opens the page in a browser engine, mutes it, presses play, and
watches what the page loads — the same idea browser extensions like Cat-Catch
use. Anything that looks like a stream (HLS .m3u8, DASH .mpd, MP4/WebM files,
or an API response whose body is a playlist) is collected, ads are filtered
out, and the best candidate is handed to the downloader with the same
Referer/cookies the page used.

Two modes:
  * headless: runs invisibly for a few seconds (automatic fallback)
  * SnifferWindow: a visible browser where you can log in, click play, and pick
"""
from __future__ import annotations


def core_app_data_root():
    from pathlib import Path as _P
    import os as _os, sys as _sys
    if _sys.platform == "darwin":
        return _P.home() / "Library" / "Application Support"
    return _P(_os.environ.get("APPDATA") or (_P.home() / ".config"))

import json
import os
import re
import time
from pathlib import Path
from urllib.parse import urlparse, urlunparse, parse_qsl, urlencode

from PySide6.QtCore import QObject, Qt, QTimer, QUrl, Signal
from PySide6.QtWidgets import (QHBoxLayout, QLabel, QListWidget, QListWidgetItem, QPushButton, QSplitter,
                               QVBoxLayout, QWidget)

try:
    from PySide6.QtWebEngineCore import (QWebEnginePage, QWebEngineProfile, QWebEngineScript, QWebEngineSettings,
                                         QWebEngineUrlRequestInterceptor)
    from PySide6.QtWebEngineWidgets import QWebEngineView
    AVAILABLE = True
except Exception:  # noqa: BLE001 - Hunter still works without it
    AVAILABLE = False

CHROME_UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
             "Chrome/140.0.0.0 Safari/537.36")

_MEDIA_EXT = re.compile(r"\.(m3u8|m3u|mpd|mp4|m4v|webm|mov|flv|f4v|mkv|m4a|mp3|aac|ogg|oga|opus)$", re.I)
_SEGMENT_HINT = re.compile(r"(seg(ment)?[-_]?\d+|chunk[-_]?\d+|frag(ment)?[-_]?\d+|/\d+\.(ts|m4s)$|init\.mp4$)", re.I)
_AD_HINT = re.compile(r"(doubleclick|googlesyndication|imasdk|googleads|adservice|adnxs|amazon-adsystem|"
                      r"springserve|fwmrm|freewheel|moatads|teads|taboola|outbrain|spotx|smartadserver|"
                      r"pubmatic|rubiconproject|criteo|/ads?/|[/_-]ad[sv]?[/_-]|preroll|pre-roll|vast|vpaid)", re.I)
_FB_RANGE = re.compile(r"^(https://(scontent[a-z0-9-]*\.cdninstagram\.com|[^/]*\.fbcdn\.net)/.*?)&bytestart=", re.I)

# Injected into every page and frame before the page's own scripts run.
_INJECT = r"""
(() => {
  if (window.__sliceSniff) return; window.__sliceSniff = true;
  const report = (url, kind, how) => {
    try {
      if (!url || typeof url !== 'string') return;
      if (url.startsWith('blob:') || url.startsWith('data:')) return;
      const abs = new URL(url, location.href).href;
      console.log('__SLICE__' + JSON.stringify({url: abs, kind: kind || '', how: how || '', page: location.href,
                                                 title: document.title}));
    } catch (e) {}
  };
  // 1) Say yes to H.264/AAC/HEVC so players don't give up before requesting the stream
  //    (this browser engine can't decode them itself, but we only need the addresses).
  try {
    const ok = t => /mp4|avc1|mp4a|hev1|hvc1|mpegurl|m3u8|webm|vp9|opus|aac/i.test(String(t));
    if (window.MediaSource) { const o = MediaSource.isTypeSupported.bind(MediaSource);
      MediaSource.isTypeSupported = t => ok(t) || o(t); }
    const cpt = HTMLMediaElement.prototype.canPlayType;
    HTMLMediaElement.prototype.canPlayType = function (t) { return ok(t) ? 'probably' : cpt.call(this, t); };
  } catch (e) {}
  // 2) Watch API responses for playlists hiding behind addresses with no file extension.
  const LIMIT = 512 * 1024;            // look at most this much of any response: links sit near the top
  const sniffText = (url, text) => {
    if (typeof text !== 'string') return;
    if (text.length > LIMIT) text = text.slice(0, LIMIT);
    const head = text.slice(0, 600);
    if (head.includes('#EXTM3U')) report(url, 'm3u8', 'response');
    else if (/<MPD[\s>]/.test(head)) report(url, 'mpd', 'response');
    else {
      const re = /https?:\\?\/\\?\/[^"'\s<>]+?\.(m3u8|mpd|mp4)(\?[^"'\s<>]*)?/gi; let m, n = 0;
      while ((m = re.exec(text)) && n++ < 40) report(m[0].replace(/\\\//g, '/'), m[1].toLowerCase(), 'json');
    }
  };
  try {
    const of = window.fetch;
    window.fetch = async function (input, init) {
      const res = await of.apply(this, arguments);
      try {
        const ct = (res.headers.get('content-type') || '').toLowerCase();
        const len = parseInt(res.headers.get('content-length') || '0', 10);
        if (/mpegurl|dash|json|text|xml/.test(ct) && !(len > 8 * LIMIT) && res.body) {
          // Read only the first LIMIT bytes of a copy, then hang up on it (never the whole response).
          (async () => {
            const rd = res.clone().body.getReader(), dec = new TextDecoder(); let txt = '';
            try {
              while (txt.length < LIMIT) { const {done, value} = await rd.read(); if (done) break;
                txt += dec.decode(value, {stream: true}); }
            } finally { try { rd.cancel(); } catch (e) {} }
            sniffText(res.url, txt);
          })().catch(() => {});
        }
        else if (/video|audio/.test(ct)) report(res.url, ct.split('/')[1], 'fetch');
      } catch (e) {}
      return res;
    };
  } catch (e) {}
  try {
    const oo = XMLHttpRequest.prototype.open, os = XMLHttpRequest.prototype.send;
    XMLHttpRequest.prototype.open = function (m, u) { this.__sliceUrl = u; return oo.apply(this, arguments); };
    XMLHttpRequest.prototype.send = function () {
      this.addEventListener('load', () => {
        try {
          const ct = (this.getResponseHeader('content-type') || '').toLowerCase();
          if ((this.responseType === '' || this.responseType === 'text') && /mpegurl|dash|json|text|xml/.test(ct))
            sniffText(this.responseURL || this.__sliceUrl, this.responseText);
          else if (/video|audio/.test(ct)) report(this.responseURL, ct.split('/')[1], 'xhr');
        } catch (e) {}
      });
      return os.apply(this, arguments);
    };
  } catch (e) {}
  // 3) Press play: unmuted autoplay is blocked, so mute every <video>, play it, and click play buttons.
  const kick = () => {
    document.querySelectorAll('video, audio').forEach(v => {
      try {
        v.muted = true; v.play && v.play().catch(() => {});
        if (v.currentSrc && /^https?:/.test(v.currentSrc)) report(v.currentSrc, '', 'element');
        v.querySelectorAll && v.querySelectorAll('source[src]').forEach(s => report(s.src, '', 'element'));
      } catch (e) {}
    });
    const sel = ['.vjs-big-play-button', '.jw-icon-display', '.jw-display-icon-container', '.bmpui-ui-hugeplaybacktogglebutton',
      '.ytp-large-play-button', '[class*="play-button"]', '[class*="PlayButton"]', '[class*="playButton"]',
      '[class*="btn-play"]', 'button[aria-label*="Play" i]', 'button[title*="Play" i]', '[data-testid*="play" i]',
      '.play', '.play-icon', '.video-play', '.player-play'];
    for (const s of sel) {
      document.querySelectorAll(s).forEach(b => {
        try { if (!b.__sliceClicked && b.offsetParent !== null) { b.__sliceClicked = true; b.click(); } } catch (e) {}
      });
    }
  };
  let n = 0; const iv = setInterval(() => { kick(); if (++n > 25) clearInterval(iv); }, 800);
  // Hunter calls this once it has the stream's address: stop pressing play and stop playing,
  // so this hidden page doesn't keep downloading the video alongside the real download.
  window.__slicePause = () => { try { clearInterval(iv);
    document.querySelectorAll('video, audio').forEach(v => { try { v.pause(); v.preload = 'none'; } catch (e) {} });
  } catch (e) {} };
  document.addEventListener('DOMContentLoaded', () => { try { const v = document.querySelector('video');
    v && v.scrollIntoView({block: 'center'}); } catch (e) {} kick(); });
})();
"""


def classify(url: str) -> str | None:
    """'m3u8' | 'mpd' | 'file' for media-looking addresses, else None."""
    try:
        p = urlparse(url)
    except ValueError:
        return None
    if p.scheme not in ("http", "https"):
        return None
    path = p.path.lower()
    m = _MEDIA_EXT.search(path)
    if m:
        ext = m.group(1)
        if ext in ("m3u8", "m3u"):
            return "m3u8"
        if ext == "mpd":
            return "mpd"
        return "file"
    if _FB_RANGE.match(url):
        return "file"
    q = p.query.lower()
    if "m3u8" in q or "format=m3u8" in q or "mime=video" in q:
        return "m3u8" if "m3u8" in q else "file"
    return None


def clean_url(url: str) -> str:
    """Strip byte-range parameters (Facebook/Instagram CDNs) so the whole file is fetched."""
    m = _FB_RANGE.match(url)
    if m:
        p = urlparse(url)
        q = [(k, v) for k, v in parse_qsl(p.query, keep_blank_values=True) if k not in ("bytestart", "byteend")]
        return urlunparse(p._replace(query=urlencode(q)))
    return url


def is_ad(url: str) -> bool:
    return bool(_AD_HINT.search(url))


def score(c: dict) -> int:
    """Higher is better: master playlists beat variants beat plain files; ads and segments lose."""
    url, kind = c["url"], c["kind"]
    s = {"m3u8": 60, "mpd": 55, "file": 30}.get(kind, 10)
    low = url.lower()
    if "master" in low or "index" in low or "playlist" in low or "manifest" in low:
        s += 15
    if re.search(r"(_|/)(\d{3,4})p?(\.|_|/)", low) and kind == "m3u8":
        s -= 5                                   # probably one quality level of a master
    if _SEGMENT_HINT.search(urlparse(low).path):
        s -= 50
    if is_ad(url):
        s -= 200
    if any(k in low for k in ("preview", "thumb", "teaser", "sprite", "trailer")):
        s -= 20
    if c.get("how") == "response":
        s += 5
    return s


if AVAILABLE:
    class _Interceptor(QWebEngineUrlRequestInterceptor):
        def __init__(self, sink):
            super().__init__()
            self.sink = sink

        def interceptRequest(self, info):
            url = info.requestUrl().toString()
            kind = classify(url)
            if kind:
                self.sink(url, kind, "network", info.firstPartyUrl().toString())

    class _Page(QWebEnginePage):
        def __init__(self, profile, sink, parent=None):
            super().__init__(profile, parent)
            self.sink = sink

        def javaScriptConsoleMessage(self, level, message, line, source):
            if message.startswith("__SLICE__"):
                try:
                    d = json.loads(message[9:])
                except ValueError:
                    return
                kind = d.get("kind") or classify(d.get("url", "")) or "file"
                kind = "m3u8" if kind in ("m3u8", "mpegurl", "x-mpegurl", "vnd.apple.mpegurl") else \
                    "mpd" if kind in ("mpd", "dash+xml") else "file"
                self.sink(d["url"], kind, d.get("how", ""), d.get("page", ""), d.get("title", ""))

        # Keep pop-ups and new windows inside this page instead of opening anything.
        def createWindow(self, _type):
            return self


def _profile_dir() -> Path:
    base = core_app_data_root() / "Slice" / "browser"
    base.mkdir(parents=True, exist_ok=True)
    return base


_PROFILE = None


def shared_profile():
    """One persistent browser profile, so logins made in the sniffer window are remembered."""
    global _PROFILE
    if _PROFILE is None:
        _PROFILE = QWebEngineProfile("slice-sniffer")
        d = _profile_dir()
        _PROFILE.setPersistentStoragePath(str(d / "storage"))
        _PROFILE.setCachePath(str(d / "cache"))
        _PROFILE.setPersistentCookiesPolicy(QWebEngineProfile.ForcePersistentCookies)
        _PROFILE.setHttpUserAgent(CHROME_UA)
        script = QWebEngineScript()
        script.setName("slice-sniff")
        script.setSourceCode(_INJECT)
        script.setInjectionPoint(QWebEngineScript.DocumentCreation)
        script.setWorldId(QWebEngineScript.MainWorld)
        script.setRunsOnSubFrames(True)
        _PROFILE.scripts().insert(script)
    return _PROFILE


class Sniffer(QObject):
    """Collects media candidates from a page. Use start(); listen to candidate / finished."""

    candidate = Signal(dict)
    finished = Signal(list)          # sorted best-first

    def __init__(self, parent=None, view: "QWebEngineView | None" = None):
        super().__init__(parent)
        if not AVAILABLE:
            raise RuntimeError("The built-in browser (QtWebEngine) isn't available.")
        self.profile = shared_profile()
        self.cands: dict[str, dict] = {}
        self.page_url = ""
        self.title = ""
        self.cookies: dict[tuple, object] = {}
        self._done = False
        self.interceptor = _Interceptor(self._add)
        self.page = _Page(self.profile, self._add, self)
        self.page.setUrlRequestInterceptor(self.interceptor)
        self.page.setAudioMuted(True)
        s = self.page.settings()
        s.setAttribute(QWebEngineSettings.PlaybackRequiresUserGesture, False)
        s.setAttribute(QWebEngineSettings.ShowScrollBars, True)
        self.page.titleChanged.connect(lambda t: setattr(self, "title", t))
        store = self.profile.cookieStore()
        store.cookieAdded.connect(self._cookie)
        store.loadAllCookies()
        if view is not None:
            view.setPage(self.page)
        self.timer = QTimer(self, singleShot=True)
        self.timer.timeout.connect(self.finish)
        self.grace = QTimer(self, singleShot=True)
        self.grace.timeout.connect(self.finish)

    def start(self, url: str, timeout_s: float = 22.0, auto_finish: bool = True):
        self.page_url = url
        self._done = False
        self.cands.clear()
        self.auto_finish = auto_finish
        self.page.setUrl(QUrl(url))
        if auto_finish:
            self.timer.start(int(timeout_s * 1000))

    def _cookie(self, c):
        key = (bytes(c.name()).decode(errors="ignore"), c.domain(), c.path())
        self.cookies[key] = c

    def _add(self, url, kind, how="", page="", title=""):
        url = clean_url(url)
        if url in self.cands or url.startswith(("blob:", "data:")):
            return
        if kind == "file" and _SEGMENT_HINT.search(urlparse(url.lower()).path):
            return
        c = {"url": url, "kind": kind, "how": how, "page": page or self.page_url, "title": title or self.title,
             "ad": is_ad(url), "t": time.time()}
        c["score"] = score(c)
        self.cands[url] = c
        if not c["ad"]:
            self.candidate.emit(c)
            # Headless only (the visible SNIFF window keeps playing as you'd expect):
            if self.auto_finish and not self.grace.isActive():
                if kind in ("m3u8", "mpd") and c["score"] > 30:
                    # A real playlist: give the page a moment for the master/variants, then stop.
                    self.grace.start(3500)
                    one_quality = re.search(r"(_|/)(\d{3,4})p?(\.|_|/)", url.lower())
                    if c["score"] >= 70 and not one_quality:  # the master list: yt-dlp gets every quality from it
                        self._pause_page()
                elif kind == "file" and c["score"] >= 30:
                    # A plain video file: one address is all yt-dlp needs. Stop the page playing it
                    # now (it would otherwise keep downloading for the full 22 s) and finish shortly.
                    self._pause_page()
                    self.grace.start(1500)

    def _pause_page(self):
        try:
            self.page.runJavaScript("window.__slicePause && window.__slicePause()")
        except RuntimeError:
            pass

    def results(self) -> list[dict]:
        good = [c for c in self.cands.values() if not c["ad"] and c["score"] > 0]
        return sorted(good, key=lambda c: (-c["score"], c["t"]))

    def finish(self):
        if self._done:
            return
        self._done = True
        self.timer.stop()
        self.grace.stop()
        self.finished.emit(self.results())

    def stop(self):
        self.timer.stop()
        self.grace.stop()
        self.page.setUrl(QUrl("about:blank"))

    def headers_for(self, cand: dict) -> dict:
        page = cand.get("page") or self.page_url
        p = urlparse(page)
        return {"User-Agent": CHROME_UA, "Referer": page, "Origin": f"{p.scheme}://{p.netloc}"}

    def cookie_file(self) -> str | None:
        """The page's cookies in the Netscape format yt-dlp reads (for logged-in/paywalled players)."""
        if not self.cookies:
            return None
        lines = ["# Netscape HTTP Cookie File"]
        for c in self.cookies.values():
            dom = c.domain() or urlparse(self.page_url).netloc
            exp = int(c.expirationDate().toSecsSinceEpoch()) if c.expirationDate().isValid() else 0
            lines.append("\t".join([dom, "TRUE" if dom.startswith(".") else "FALSE", c.path() or "/",
                                    "TRUE" if c.isSecure() else "FALSE", str(max(exp, 0)),
                                    bytes(c.name()).decode(errors="ignore"),
                                    bytes(c.value()).decode(errors="ignore")]))
        import slice_core
        path = slice_core.cookie_dir() / "page-catcher.txt"     # private, wiped when Hunter opens/closes
        slice_core.write_private(path, "\n".join(lines) + "\n")
        return str(path)


class SnifferWindow(QWidget):
    """A visible browser: log in, press play, then pick the stream it found."""

    chosen = Signal(dict, dict, str)     # candidate, headers, cookie file

    def __init__(self, url: str, parent=None):
        super().__init__(parent, Qt.Window)
        self.setWindowTitle("HUNTER :: SNIFF PAGE")
        self.resize(1300, 820)
        self.view = QWebEngineView()
        self.sniffer = Sniffer(self, view=self.view)
        self.sniffer.page.setAudioMuted(False)
        self.list = QListWidget()
        self.list.itemDoubleClicked.connect(lambda _: self._use())
        self.sniffer.candidate.connect(self._add)
        use = QPushButton("USE SELECTED STREAM", objectName="primary")
        use.setMinimumHeight(40)
        use.clicked.connect(self._use)
        hint = QLabel("Log in if the site needs it, then press play on the video. Streams the page loads appear "
                      "here (ads are hidden). The top one is usually right.")
        hint.setWordWrap(True)
        hint.setObjectName("dim")
        side = QWidget()
        sl = QVBoxLayout(side)
        sl.addWidget(QLabel("STREAMS FOUND"))
        sl.addWidget(self.list, 1)
        sl.addWidget(hint)
        sl.addWidget(use)
        split = QSplitter()
        split.addWidget(self.view)
        split.addWidget(side)
        split.setSizes([900, 400])
        lay = QVBoxLayout(self)
        lay.setContentsMargins(6, 6, 6, 6)
        lay.addWidget(split)
        self.sniffer.start(url, auto_finish=False)

    def _add(self, c: dict):
        label = f"[{c['kind'].upper()}] {urlparse(c['url']).netloc}  {Path(urlparse(c['url']).path).name[:60]}"
        it = QListWidgetItem(label)
        it.setToolTip(c["url"])
        it.setData(Qt.UserRole, c)
        # keep best-scoring first
        row = 0
        while row < self.list.count() and self.list.item(row).data(Qt.UserRole)["score"] >= c["score"]:
            row += 1
        self.list.insertItem(row, it)
        if self.list.currentRow() < 0:
            self.list.setCurrentRow(0)

    def _use(self):
        it = self.list.currentItem() or (self.list.item(0) if self.list.count() else None)
        if not it:
            return
        c = it.data(Qt.UserRole)
        self.chosen.emit(c, self.sniffer.headers_for(c), self.sniffer.cookie_file() or "")
        self.close()

    def closeEvent(self, e):
        self.sniffer.stop()
        super().closeEvent(e)
