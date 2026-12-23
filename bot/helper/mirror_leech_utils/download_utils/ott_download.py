import json
import os
import re
from contextlib import suppress
from logging import getLogger
from secrets import token_hex
from urllib.parse import urlparse

import requests
from yt_dlp import DownloadError, YoutubeDL

from .... import task_dict, task_dict_lock
from ....core.config_manager import BinConfig
from ...ext_utils.bot_utils import async_to_sync, sync_to_async
from ...ext_utils.cookie_utils import ensure_cookie_file, social_cookie_path
from ...ext_utils.task_manager import (
    check_running_tasks,
    limit_checker,
    stop_duplicate_check,
)
from ...mirror_leech_utils.status_utils.queue_status import QueueStatus
from ...telegram_helper.message_utils import send_status_message
from ..status_utils.ott_status import OTTStatus

LOGGER = getLogger(__name__)

OTT_LABELS = {
    "jiohotstar": "JioHotstar",
    "primevideo": "Prime Video",
    "mxplayer": "MX Player OTT",
    "vootkids": "Voot Kids",
    "netflix": "Netflix",
}

OTT_HEADERS = {
    "jiohotstar": {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
        "Referer": "https://www.hotstar.com/",
        "Origin": "https://www.hotstar.com",
    },
    "primevideo": {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
        "Referer": "https://www.primevideo.com/",
        "Origin": "https://www.primevideo.com",
    },
    "mxplayer": {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
        "Referer": "https://www.mxplayer.in/",
        "Origin": "https://www.mxplayer.in",
    },
    "vootkids": {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
        "Referer": "https://www.vootkids.com/",
        "Origin": "https://www.vootkids.com",
    },
    "netflix": {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
        "Referer": "https://www.netflix.com/",
        "Origin": "https://www.netflix.com",
    },
}


def get_ott_cookie_file(user_id: int, platform: str) -> str:
    candidates = [
        social_cookie_path(user_id, platform) if user_id else "",
        f"cookies/{user_id}/cookies.txt" if user_id else "",
        "cookies.txt",
    ]
    for path in candidates:
        if path and os.path.isfile(path):
            report = ensure_cookie_file(path)
            if report and report.get("path"):
                return report["path"]
            return path
    return ""


def _extract_mxplayer_fallback(url: str):
    """Fallback HTML/state extractor for MX Player OTT URLs when yt-dlp needs direct stream URL."""
    headers = dict(OTT_HEADERS["mxplayer"])
    resp = requests.get(url, headers=headers, timeout=20)
    resp.raise_for_status()
    html = resp.text

    title = ""
    if m := re.search(r"<title>(.*?)</title>", html, re.IGNORECASE | re.DOTALL):
        title = re.sub(r"\s*[-|]\s*MX Player.*$", "", m.group(1).strip(), flags=re.IGNORECASE)

    # Look for HLS (.m3u8) or DASH (.mpd) URLs in state JSON
    stream_url = ""
    for pat in (
        r'"hls"\s*:\s*\{[^}]*"high"\s*:\s*"([^"]+\.m3u8[^"]*)"',
        r'"hls"\s*:\s*\{[^}]*"base"\s*:\s*"([^"]+\.m3u8[^"]*)"',
        r'"dash"\s*:\s*\{[^}]*"high"\s*:\s*"([^"]+\.mpd[^"]*)"',
        r'(https?://[^"\'\s<>]+\.m3u8[^"\'\s<>]*)',
    ):
        m2 = re.search(pat, html)
        if m2:
            raw = m2.group(1).replace("\\u002F", "/").replace("\\/", "/")
            if raw.startswith("//"):
                raw = "https:" + raw
            elif raw.startswith("/"):
                raw = "https://llvod.mxplay.com" + raw
            stream_url = raw
            break

    return title or "MX Player Video", stream_url


class OTTHelper:
    def __init__(self, listener, platform: str):
        self._listener = listener
        self.platform = platform
        self.platform_label = OTT_LABELS.get(platform, "OTT")
        self._gid = ""
        self.downloaded_bytes = 0
        self.total_bytes = 0
        self.download_speed = 0
        self.progress = 0.0
        self.stage = "Preparing"
        self._cancelled = False

    def _on_progress(self, d):
        if self._cancelled:
            raise DownloadError("Cancelled by user")
        status = d.get("status")
        if status == "downloading":
            self.stage = "Downloading"
            self.downloaded_bytes = int(d.get("downloaded_bytes") or 0)
            self.total_bytes = int(d.get("total_bytes") or d.get("total_bytes_estimate") or 0)
            self.download_speed = float(d.get("speed") or 0)
            if self.total_bytes > 0:
                self.progress = min(99.5, (self.downloaded_bytes / self.total_bytes) * 100.0)
        elif status == "finished":
            self.stage = "Merging"
            self.progress = 99.5

    def _build_ydl_opts(self, out_dir: str, quality: str, cookie_file: str):
        q_str = str(quality or "1080").lower().strip()
        if q_str in ("best", "max", ""):
            fmt = "bv*+ba/b"
        else:
            q_num = re.sub(r"\D", "", q_str) or "1080"
            fmt = f"bv*[height<={q_num}]+ba/b[height<={q_num}]/bv*+ba/b"

        opts = {
            "format": fmt,
            "outtmpl": os.path.join(out_dir, "%(title).180B.%(ext)s"),
            "merge_output_format": "mkv",
            "ffmpeg_location": f"/bin/{BinConfig.FFMPEG_NAME}",
            "concurrent_fragment_downloads": 24,
            "http_chunk_size": 16_777_216,
            "buffersize": 2 * 1024 * 1024,
            "socket_timeout": 30,
            "fragment_retries": 15,
            "retries": 15,
            "retry_sleep_functions": {"http": lambda n: 2, "fragment": lambda n: 2, "file_access": lambda n: 2},
            "noprogress": True,
            "quiet": True,
            "no_warnings": True,
            "overwrites": True,
            "writesubtitles": True,
            "allsubtitles": True,
            "embedsubtitles": True,
            "http_headers": dict(OTT_HEADERS.get(self.platform, {})),
            "progress_hooks": [self._on_progress],
        }
        if cookie_file:
            opts["cookiefile"] = cookie_file
        return opts

    def _download_sync(self, url: str, out_dir: str, quality: str):
        os.makedirs(out_dir, exist_ok=True)
        cookie_file = get_ott_cookie_file(self._listener.user_id, self.platform)
        opts = self._build_ydl_opts(out_dir, quality, cookie_file)

        try:
            with YoutubeDL(opts) as ydl:
                info = ydl.extract_info(url, download=True)
                if info and not self._listener.name:
                    self._listener.name = str(info.get("title") or self.platform_label)
                return True, ""
        except Exception as exc:
            err_text = str(exc)
            # MX Player direct stream fallback if yt-dlp couldn't parse page directly
            if self.platform == "mxplayer" and not self._cancelled:
                with suppress(Exception):
                    title, stream_url = _extract_mxplayer_fallback(url)
                    if stream_url:
                        if title and not self._listener.name:
                            self._listener.name = title
                        opts_fb = self._build_ydl_opts(out_dir, quality, cookie_file)
                        safe_title = re.sub(r"\s+", " ", re.sub(r'[\\/:*?"<>|]', " ", title)).strip(" .")
                        opts_fb["outtmpl"] = os.path.join(out_dir, f"{safe_title}.%(ext)s")
                        with YoutubeDL(opts_fb) as ydl:
                            ydl.download([stream_url])
                        return True, ""

            low = err_text.lower()
            if any(k in low for k in ("drm", "widevine", "encrypted", "license")):
                return False, (
                    f"{self.platform_label} stream is Widevine DRM-protected. "
                    f"Only unencrypted/clear streams or user-authenticated clear feeds can be downloaded here."
                )
            if any(k in low for k in ("login", "sign in", "401", "403", "premium", "subscription", "cookie")):
                return False, (
                    f"{self.platform_label} authentication/subscription required. "
                    f"Upload your {self.platform_label} cookies.txt via /cookiesettings and retry."
                )
            return False, f"{self.platform_label} download failed: {err_text[:300]}"

    async def add_download(self, url: str, path: str, quality: str = "1080"):
        self._gid = token_hex(6)
        self.stage = "Queued"
        if not self._listener.name:
            slug = urlparse(url).path.strip("/").split("/")[-1] or self.platform_label
            self._listener.name = f"{self.platform_label} - {slug[:60]}"

        added_to_queue, event = await check_running_tasks(self._listener)
        if added_to_queue:
            LOGGER.info(f"Added {self.platform_label} task to Queue: {self._listener.name}")
            async with task_dict_lock:
                task_dict[self._listener.mid] = QueueStatus(self._listener, self._gid, "dl")
            await self._listener.on_download_start()
            if self._listener.multi <= 1:
                await send_status_message(self._listener.message)
            await event.wait()
            if self._listener.is_cancelled:
                return
            async with task_dict_lock:
                task_dict.pop(self._listener.mid, None)

        async with task_dict_lock:
            task_dict[self._listener.mid] = OTTStatus(self._listener, self, self._gid, self.platform_label)
        if not added_to_queue:
            await self._listener.on_download_start()
            if self._listener.multi <= 1:
                await send_status_message(self._listener.message)

        ok, err_msg = await sync_to_async(self._download_sync, url, path, quality)
        if self._cancelled or self._listener.is_cancelled:
            return
        if not ok:
            await self._listener.on_download_error(err_msg)
            return

        files = [f for f in os.listdir(path) if not f.endswith((".part", ".ytdl"))] if os.path.isdir(path) else []
        if not files:
            await self._listener.on_download_error(f"No media file was downloaded from {self.platform_label}.")
            return

        if len(files) == 1:
            self._listener.name = files[0]
        self.stage = "Done"
        self.progress = 100.0
        await self._listener.on_download_complete()

    async def cancel_task(self):
        self._cancelled = True
        self._listener.is_cancelled = True
        LOGGER.info(f"Cancelling {self.platform_label} task: {self._listener.name}")
        await self._listener.on_download_error(f"{self.platform_label} download cancelled by user.")
