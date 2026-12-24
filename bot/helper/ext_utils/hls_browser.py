"""Real Chromium (Playwright) interactive 1DM-style browser + network-layer HLS sniffer."""

from __future__ import annotations

import asyncio
import base64
import time
from typing import Any, Callable, Coroutine
from urllib.parse import urljoin, urlparse

from ... import LOGGER
from .hls_extractor import DEFAULT_HLS_UA

try:
    from playwright.async_api import async_playwright
    PLAYWRIGHT_AVAILABLE = True
except Exception:
    async_playwright = None
    PLAYWRIGHT_AVAILABLE = False

_MEDIA_EXT_HINTS = (
    ".m3u8",
    ".mpd",
    "/hls/",
    "playlist.m3u",
    "master.m3u",
    "index.m3u",
    "chunklist",
    ".mp4",
    ".webm",
)
_MEDIA_CT_HINTS = (
    "application/vnd.apple.mpegurl",
    "application/x-mpegurl",
    "audio/mpegurl",
    "application/dash+xml",
    "video/mp4",
    "video/webm",
    "video/mp2t",
)
_SKIP_MEDIA_HINTS = (
    ".ts",
    ".m4s",
    ".vtt",
    ".srt",
    ".jpg",
    ".jpeg",
    ".png",
    ".webp",
    ".gif",
    ".css",
    ".js",
    ".woff",
    ".svg",
    "favicon",
    "analytics",
    "doubleclick",
    "googlesyndication",
)


def _is_media_url(url: str, content_type: str = "") -> bool:
    if not url or not url.startswith(("http://", "https://")):
        return False
    low = url.lower()
    path_only = low.split("?", 1)[0]
    if any(path_only.endswith(ext) for ext in (".ts", ".m4s", ".jpg", ".jpeg", ".png", ".webp", ".gif", ".css", ".js", ".woff", ".woff2", ".svg", ".ico")):
        return False
    ct = (content_type or "").lower()
    if any(h in ct for h in ("mpegurl", "dash+xml")):
        return True
    if any(h in low for h in (".m3u8", ".mpd", "playlist.m3u", "master.m3u", "index.m3u")):
        return True
    if ("video/mp4" in ct or "video/webm" in ct) and not any(s in low for s in _SKIP_MEDIA_HINTS):
        return True
    return False


class ChromiumHlsSession:
    """Single user's live Chromium tab + CDP screencast + 1DM network sniffer."""

    def __init__(self, key: str, browser: Any, width: int = 1280, height: int = 720):
        self.key = key
        self._browser = browser
        self.width = max(360, min(1440, int(width)))
        self.height = max(480, min(1080, int(height)))
        self.context = None
        self.page = None
        self.cdp = None
        self.last_active = time.monotonic()
        self.closed = False
        self.current_url = ""
        self.current_title = ""
        self.custom_referer = ""
        self._seen_urls: set[str] = set()
        self.sniffed: list[dict] = []
        self._send_cb: Callable[[dict], Coroutine[Any, Any, None]] | None = None
        self._screencast_running = False
        self._lock = asyncio.Lock()

    async def start(self):
        self.context = await self._browser.new_context(
            viewport={"width": self.width, "height": self.height},
            user_agent=DEFAULT_HLS_UA,
            ignore_https_errors=True,
            java_script_enabled=True,
            bypass_csp=True,
        )
        self.page = await self.context.new_page()
        self.page.set_default_timeout(25000)

        # Hook ALL requests & responses across main page AND every nested cross-origin iframe
        self.page.on("request", self._on_request)
        self.page.on("response", self._on_response)
        self.page.on("framenavigated", self._on_frame_navigated)
        self.page.on("popup", self._on_popup)

        self.cdp = await self.context.new_cdp_session(self.page)
        self.cdp.on("Page.screencastFrame", self._on_screencast_frame)

    def set_sender(self, cb: Callable[[dict], Coroutine[Any, Any, None]] | None):
        self._send_cb = cb

    async def _emit(self, payload: dict):
        cb = self._send_cb
        if cb and not self.closed:
            try:
                await cb(payload)
            except Exception:
                pass

    def _on_popup(self, popup_page):
        # Keep popups inside the same tab or close ad popups cleanly
        async def _handle():
            try:
                await popup_page.close()
            except Exception:
                pass
        asyncio.create_task(_handle())

    def _on_frame_navigated(self, frame):
        if frame == self.page.main_frame:
            self.current_url = frame.url or self.current_url
            async def _push():
                try:
                    self.current_title = await self.page.title()
                except Exception:
                    pass
                await self._emit({
                    "type": "nav",
                    "url": self.current_url,
                    "title": self.current_title,
                })
            asyncio.create_task(_push())

    def _record_sniff(self, url: str, headers: dict, content_type: str = ""):
        if not _is_media_url(url, content_type):
            return
        if url in self._seen_urls:
            return
        self._seen_urls.add(url)

        async def _collect_and_emit():
            hdrs = {}
            for k, v in (headers or {}).items():
                kl = str(k).lower()
                if kl in ("referer", "origin", "user-agent", "cookie", "authorization"):
                    hdrs[k.title() if kl != "user-agent" else "User-Agent"] = str(v)
            if self.custom_referer:
                hdrs["Referer"] = self.custom_referer
                try:
                    _rp = urlparse(self.custom_referer)
                    if _rp.scheme and _rp.netloc:
                        hdrs.setdefault("Origin", f"{_rp.scheme}://{_rp.netloc}")
                except Exception:
                    pass
            elif "Referer" not in hdrs and self.current_url.startswith(("http://", "https://")):
                hdrs["Referer"] = self.current_url
            if "User-Agent" not in hdrs:
                hdrs["User-Agent"] = DEFAULT_HLS_UA
            # Attach live Chromium cookies for the domain so FFmpeg never gets 403
            if "Cookie" not in hdrs and self.context:
                try:
                    cookies = await self.context.cookies([url, self.current_url] if self.current_url.startswith("http") else [url])
                    if cookies:
                        hdrs["Cookie"] = "; ".join(f"{c['name']}={c['value']}" for c in cookies if c.get("name"))
                except Exception:
                    pass
            item = {
                "url": url,
                "referer": hdrs.get("Referer", self.current_url),
                "headers": hdrs,
                "content_type": content_type,
                "title": self.current_title or urlparse(url).netloc,
            }
            self.sniffed.append(item)
            await self._emit({"type": "sniff", **item})

        asyncio.create_task(_collect_and_emit())

    def _on_request(self, request):
        try:
            url = request.url
            if _is_media_url(url):
                self._record_sniff(url, request.headers)
        except Exception:
            pass

    def _on_response(self, response):
        try:
            url = response.url
            ct = response.headers.get("content-type", "")
            if _is_media_url(url, ct):
                req_hdrs = {}
                try:
                    req_hdrs = response.request.headers or {}
                except Exception:
                    pass
                self._record_sniff(url, req_hdrs, ct)
        except Exception:
            pass

    def _on_screencast_frame(self, params: dict):
        data = params.get("data")
        sid = params.get("sessionId")
        async def _ack_and_send():
            if self.cdp and sid is not None and not self.closed:
                try:
                    await self.cdp.send("Page.screencastFrameAck", {"sessionId": sid})
                except Exception:
                    pass
            if data and not self.closed:
                await self._emit({"type": "frame", "data": data})
        asyncio.create_task(_ack_and_send())

    async def start_screencast(self):
        if self.cdp and not self._screencast_running and not self.closed:
            self._screencast_running = True
            try:
                await self.cdp.send(
                    "Page.startScreencast",
                    {
                        "format": "jpeg",
                        "quality": 70,
                        "maxWidth": self.width,
                        "maxHeight": self.height,
                        "everyNthFrame": 1,
                    },
                )
            except Exception as exc:
                self._screencast_running = False
                LOGGER.debug("CDP startScreencast failed: %s", exc)

    async def stop_screencast(self):
        if self.cdp and self._screencast_running and not self.closed:
            self._screencast_running = False
            try:
                await self.cdp.send("Page.stopScreencast")
            except Exception:
                pass

    async def send_snapshot(self):
        if not self.page or self.closed:
            return
        try:
            raw = await self.page.screenshot(type="jpeg", quality=70)
            await self._emit({"type": "frame", "data": base64.b64encode(raw).decode("ascii")})
        except Exception:
            pass

    @staticmethod
    def _normalize_referer(ref: str) -> str:
        r = str(ref or "").strip()
        if not r:
            return ""
        if not r.startswith(("http://", "https://")):
            r = "https://" + r
        p = urlparse(r)
        if not p.path:
            r = r.rstrip("/") + "/"
        return r

    async def goto(self, url: str, referer: str = ""):
        self.last_active = time.monotonic()
        target = str(url or "").strip()
        norm_ref = self._normalize_referer(referer)
        self.custom_referer = norm_ref
        if not target and norm_ref:
            target = norm_ref
        if not target:
            return
        if target.startswith("/") and norm_ref:
            target = urljoin(norm_ref, target)
        elif not target.startswith(("http://", "https://")):
            if norm_ref and "." not in target.split("/")[0]:
                target = urljoin(norm_ref, target)
            else:
                target = "https://" + target
        self.current_url = target
        if self.context:
            try:
                # Set Referer only (never inject Origin onto GET document navigations)
                await self.context.set_extra_http_headers({"Referer": norm_ref} if norm_ref else {})
            except Exception:
                pass
        await self._emit({"type": "status", "text": "Loading page in Chromium..."})
        try:
            goto_kwargs = {"wait_until": "domcontentloaded", "timeout": 25000}
            if norm_ref:
                goto_kwargs["referer"] = norm_ref
            await self.page.goto(target, **goto_kwargs)
            self.current_url = self.page.url or target
            try:
                self.current_title = await self.page.title()
            except Exception:
                self.current_title = ""
            await self._emit({
                "type": "nav",
                "url": self.current_url,
                "title": self.current_title,
            })
            await self.send_snapshot()
        except Exception as exc:
            await self._emit({"type": "error", "text": f"Page load error: {exc}"})
            await self.send_snapshot()

    async def handle_action(self, msg: dict):
        self.last_active = time.monotonic()
        if not self.page or self.closed:
            return
        act = msg.get("action")
        try:
            if act == "goto":
                await self.goto(msg.get("url", ""), msg.get("referer", ""))
            elif act == "back":
                await self.page.go_back(wait_until="domcontentloaded", timeout=15000)
                await self.send_snapshot()
            elif act == "forward":
                await self.page.go_forward(wait_until="domcontentloaded", timeout=15000)
                await self.send_snapshot()
            elif act == "reload":
                await self.page.reload(wait_until="domcontentloaded", timeout=20000)
                await self.send_snapshot()
            elif act == "click":
                x = float(msg.get("x", 0)) * self.width
                y = float(msg.get("y", 0)) * self.height
                await self.page.mouse.click(x, y)
            elif act == "dblclick":
                x = float(msg.get("x", 0)) * self.width
                y = float(msg.get("y", 0)) * self.height
                await self.page.mouse.dblclick(x, y)
            elif act == "scroll":
                dx = float(msg.get("dx", 0))
                dy = float(msg.get("dy", 0))
                await self.page.mouse.wheel(dx, dy)
            elif act == "type":
                txt = str(msg.get("text", ""))
                if txt:
                    await self.page.keyboard.type(txt, delay=10)
            elif act == "key":
                key = str(msg.get("key", ""))
                if key:
                    await self.page.keyboard.press(key)
            elif act == "resize":
                w = max(360, min(1440, int(msg.get("width", self.width))))
                h = max(480, min(1080, int(msg.get("height", self.height))))
                if w != self.width or h != self.height:
                    self.width, self.height = w, h
                    await self.page.set_viewport_size({"width": w, "height": h})
                    await self.stop_screencast()
                    await self.start_screencast()
                    await self.send_snapshot()
        except Exception as exc:
            LOGGER.debug("Chromium action %s failed: %s", act, exc)

    async def close(self):
        if self.closed:
            return
        self.closed = True
        self._send_cb = None
        try:
            await self.stop_screencast()
        except Exception:
            pass
        for obj in (self.cdp, self.page, self.context):
            if obj:
                try:
                    if hasattr(obj, "detach"):
                        await obj.detach()
                    else:
                        await obj.close()
                except Exception:
                    pass


class ChromiumHlsManager:
    """Manages shared Playwright Chromium instance and per-session isolated browser tabs."""

    def __init__(self, max_sessions: int = 2, idle_ttl: int = 600):
        self._pw = None
        self._browser = None
        self._sessions: dict[str, ChromiumHlsSession] = {}
        self._lock = asyncio.Lock()
        self._max_sessions = max_sessions
        self._idle_ttl = idle_ttl

    async def is_ready(self) -> bool:
        if not PLAYWRIGHT_AVAILABLE:
            return False
        try:
            await self._ensure_browser()
            return self._browser is not None
        except Exception as exc:
            LOGGER.warning("Playwright Chromium unavailable: %s", exc)
            return False

    async def _ensure_browser(self):
        async with self._lock:
            if self._browser and self._browser.is_connected():
                return self._browser
            if not PLAYWRIGHT_AVAILABLE:
                return None
            if self._pw is None:
                self._pw = await async_playwright().start()
            self._browser = await self._pw.chromium.launch(
                headless=True,
                args=[
                    "--no-sandbox",
                    "--disable-setuid-sandbox",
                    "--disable-dev-shm-usage",
                    "--disable-gpu",
                    "--disable-blink-features=AutomationControlled",
                    "--autoplay-policy=no-user-gesture-required",
                    "--mute-audio",
                ],
            )
            return self._browser

    async def get_or_create(self, key: str, width: int = 1280, height: int = 720) -> ChromiumHlsSession | None:
        await self._reap_idle()
        if key in self._sessions and not self._sessions[key].closed:
            self._sessions[key].last_active = time.monotonic()
            return self._sessions[key]

        browser = await self._ensure_browser()
        if browser is None:
            return None

        # Evict oldest session if at cap
        while len(self._sessions) >= self._max_sessions:
            oldest_key = min(self._sessions, key=lambda k: self._sessions[k].last_active)
            old = self._sessions.pop(oldest_key, None)
            if old:
                await old.close()

        sess = ChromiumHlsSession(key, browser, width=width, height=height)
        await sess.start()
        self._sessions[key] = sess
        return sess

    async def close_session(self, key: str):
        sess = self._sessions.pop(key, None)
        if sess:
            await sess.close()

    async def _reap_idle(self):
        now = time.monotonic()
        stale = [k for k, s in self._sessions.items() if s.closed or (now - s.last_active) > self._idle_ttl]
        for k in stale:
            sess = self._sessions.pop(k, None)
            if sess:
                await sess.close()


chromium_hls_manager = ChromiumHlsManager()
