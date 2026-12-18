from logging import getLogger
from os import path as ospath, listdir
from re import search as re_search
from contextlib import suppress
from secrets import token_hex
from yt_dlp import YoutubeDL, DownloadError

from .... import task_dict_lock, task_dict
from ....core.config_manager import BinConfig
from ...ext_utils.bot_utils import sync_to_async, async_to_sync
from ...ext_utils.cookie_utils import (
    ensure_cookie_file, describe_cookie_report, social_cookie_path,
    add_youtube_cookie_error_hint, apply_youtube_client_fallbacks,
)
from ...ext_utils.task_manager import (
    check_running_tasks,
    stop_duplicate_check,
    limit_checker,
)
from ...mirror_leech_utils.status_utils.queue_status import QueueStatus
from ...telegram_helper.message_utils import send_status_message
from ..status_utils.yt_dlp_status import YtDlpStatus

LOGGER = getLogger(__name__)

from datetime import datetime, timezone
from urllib.parse import urlparse, parse_qs

_DEFAULT_HLS_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
)


def is_hls_url(url: str) -> bool:
    """Return True when the URL points to an HLS (.m3u8) manifest."""
    if not url:
        return False
    low = str(url).lower().split("#", 1)[0]
    path = urlparse(low).path
    return path.endswith(".m3u8") or ".m3u8" in low or "/hls/" in path


def inspect_signed_hls_token(url: str) -> dict:
    """Inspect common signed/tokenized HLS URL patterns without modifying the URL."""
    info = {"expiry_ts": None, "expiry_iso": None, "is_expired": False, "bound_ip": None}
    if not url:
        return info
    now_ts = int(datetime.now(timezone.utc).timestamp())
    # Pattern: ...:<unix_ts>:<ipv4>:<hex_sig>...
    m = re_search(r":(\d{10}):(\d{1,3}(?:\.\d{1,3}){3}):([0-9a-fA-F]{32,128})", str(url))
    if m:
        exp_ts = int(m.group(1))
        info["expiry_ts"] = exp_ts
        info["expiry_iso"] = datetime.fromtimestamp(exp_ts, tz=timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")
        info["is_expired"] = now_ts > exp_ts
        info["bound_ip"] = m.group(2)
        return info
    # Fallback: query params like exp= / expires=
    qs = parse_qs(urlparse(str(url)).query)
    for key in ("exp", "expires", "expiry"):
        vals = qs.get(key)
        if vals and vals[0].isdigit() and len(vals[0]) == 10:
            exp_ts = int(vals[0])
            info["expiry_ts"] = exp_ts
            info["expiry_iso"] = datetime.fromtimestamp(exp_ts, tz=timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")
            info["is_expired"] = now_ts > exp_ts
            break
    return info


def apply_hls_compatibility_opts(opts: dict, url: str) -> dict:
    """Apply HLS-specific compatibility options strictly for .m3u8 URLs."""
    if not is_hls_url(url):
        return opts
    opts = dict(opts or {})
    # Many HLS CDNs reject or stall on large Range chunk requests on manifests/segments.
    opts.pop("http_chunk_size", None)
    opts["hls_prefer_native"] = True
    opts["hls_use_mpegts"] = False
    opts["concurrent_fragment_downloads"] = min(int(opts.get("concurrent_fragment_downloads") or 8), 8)
    opts["fragment_retries"] = max(int(opts.get("fragment_retries") or 10), 10)
    opts["retries"] = max(int(opts.get("retries") or 10), 10)

    # Merge headers cleanly while preserving any user-supplied values.
    headers = dict(opts.get("http_headers") or {})
    has_ua = any(k.lower() == "user-agent" for k in headers)
    if not has_ua:
        headers["User-Agent"] = _DEFAULT_HLS_UA
    has_accept = any(k.lower() == "accept" for k in headers)
    if not has_accept:
        headers["Accept"] = "*/*"
    referer = next((v for k, v in headers.items() if k.lower() == "referer" and v), None)
    if referer and not any(k.lower() == "origin" for k in headers):
        parsed_ref = urlparse(str(referer))
        if parsed_ref.scheme and parsed_ref.netloc:
            headers["Origin"] = f"{parsed_ref.scheme}://{parsed_ref.netloc}"
    opts["http_headers"] = headers
    return opts


def add_hls_error_hint(error: str, url: str) -> str:
    """Append clear diagnostics when a tokenized/header-checked HLS URL fails."""
    if not is_hls_url(url):
        return error
    err_str = str(error or "")
    if not any(tok in err_str for tok in ("404", "403", "Not Found", "Forbidden", "HTTP Error")):
        return error
    tok = inspect_signed_hls_token(url)
    hints = []
    if tok.get("is_expired") and tok.get("expiry_iso"):
        hints.append(f"• Token expired at {tok['expiry_iso']}. Generate a fresh .m3u8 URL.")
    elif tok.get("expiry_iso"):
        hints.append(f"• Signed token expires at {tok['expiry_iso']}.")
    if tok.get("bound_ip"):
        hints.append(
            f"• Token is IP-bound to {tok['bound_ip']}. A different server IP will receive HTTP 403/404."
        )
    hints.append(
        "• If this link is still valid, pass the original page URL or matching headers "
        "(Referer / User-Agent) via yt-dlp options."
    )
    return f"{err_str}\n\nHLS Diagnostics:\n" + "\n".join(hints)



def get_cookie_file(user_dict, user_id=None):
    """Choose the most relevant cookie jar and normalize it before yt-dlp reads it."""
    user_dict = user_dict or {}
    user_cookie = user_dict.get("USER_COOKIE_FILE", "")
    per_user_cookie = f"cookies/{user_id}/cookies.txt" if user_id else ""
    youtube_cookie = social_cookie_path(user_id, "youtube") if user_id else ""
    generic_social_cookie = social_cookie_path(user_id, "generic") if user_id else ""
    candidates = (["cookies.txt"] if user_dict.get("USE_DEFAULT_COOKIE", False) else [])
    candidates += [user_cookie, per_user_cookie, youtube_cookie, generic_social_cookie]
    if not user_dict.get("USE_DEFAULT_COOKIE", False):
        candidates.append("cookies.txt")
    seen = set()
    for candidate in candidates:
        if not candidate or candidate in seen:
            continue
        seen.add(candidate)
        if ospath.isfile(candidate):
            report = ensure_cookie_file(candidate)
            if report:
                LOGGER.info("Cookie file check: %s | %s", candidate, describe_cookie_report(report))
                if report.get("dropped"):
                    LOGGER.warning(
                        "Cookie compatibility copy omitted %s malformed row(s); re-upload the original export if YouTube auth still fails",
                        report["dropped"],
                    )
                return report.get("path", candidate)
            return candidate
    return "cookies.txt"


class MyLogger:
    def __init__(self, obj, listener):
        self._obj = obj
        self._listener = listener

    def debug(self, msg):
        # Hack to fix changing extension
        if not self._obj.is_playlist:
            if match := re_search(
                r".Merger..Merging formats into..(.*?).$", msg
            ) or re_search(r".ExtractAudio..Destination..(.*?)$", msg):
                LOGGER.info(msg)
                newname = match.group(1)
                newname = newname.rsplit("/", 1)[-1]
                self._listener.name = newname

    @staticmethod
    def warning(msg):
        LOGGER.warning(msg)

    @staticmethod
    def error(msg):
        if msg != "ERROR: Cancelling...":
            LOGGER.error(msg)


class YoutubeDLHelper:
    def __init__(self, listener):
        self._last_downloaded = 0
        self._progress = 0
        self._downloaded_bytes = 0
        self._download_speed = 0
        self._eta = "-"
        self._listener = listener
        self._gid = ""
        self._ext = ""
        self.is_playlist = False
        self.keep_thumb = False
        self.playlist_count = 0
        self.opts = {
            "progress_hooks": [self._on_download_progress],
            "logger": MyLogger(self, self._listener),
            "usenetrc": True,
            "allow_multiple_video_streams": True,
            "allow_multiple_audio_streams": True,
            "noprogress": True,
            "allow_playlist_files": True,
            "overwrites": True,
            "writethumbnail": True,
            "trim_file_name": 220,
            "ffmpeg_location": f"/bin/{BinConfig.FFMPEG_NAME}",
            "fragment_retries": 15,
            "retries": 15,
            # Max concurrent fragments from the first segment (no slow ramp).
            "concurrent_fragment_downloads": 24,
            "http_chunk_size": 16_777_216,  # 10 MiB chunks when supported
            "buffersize": 2 * 1024 * 1024,
            "socket_timeout": 30,
            "retry_sleep_functions": {
                "http": lambda n: 2,
                "fragment": lambda n: 2,
                "file_access": lambda n: 2,
                "extractor": lambda n: 2,
            },
        }
        cookie_to_use = get_cookie_file(self._listener.user_dict, self._listener.user_id)
        self.opts["cookiefile"] = cookie_to_use
        self.opts = apply_youtube_client_fallbacks(self.opts, self._listener.link)
        self.opts = apply_hls_compatibility_opts(self.opts, self._listener.link)
        LOGGER.info(
            f"Using cookies.txt file: {cookie_to_use} | User ID : {self._listener.user_id}"
        )

    @property
    def download_speed(self):
        return self._download_speed

    @property
    def downloaded_bytes(self):
        return self._downloaded_bytes

    @property
    def size(self):
        return self._listener.size

    @property
    def progress(self):
        return self._progress

    @property
    def eta(self):
        return self._eta

    def _on_download_progress(self, d):
        if self._listener.is_cancelled:
            raise ValueError("Cancelling...")
        if d["status"] == "finished":
            if self.is_playlist:
                self._last_downloaded = 0
        elif d["status"] == "downloading":
            self._download_speed = d["speed"] or 0
            if self.is_playlist:
                downloadedBytes = d["downloaded_bytes"] or 0
                chunk_size = downloadedBytes - self._last_downloaded
                self._last_downloaded = downloadedBytes
                self._downloaded_bytes += chunk_size
            else:
                if d.get("total_bytes"):
                    self._listener.size = d["total_bytes"] or 0
                elif d.get("total_bytes_estimate"):
                    self._listener.size = d["total_bytes_estimate"] or 0
                self._downloaded_bytes = d["downloaded_bytes"] or 0
                self._eta = d.get("eta", "-") or "-"
            try:
                self._progress = (self._downloaded_bytes / self._listener.size) * 100
            except ZeroDivisionError:
                pass

    async def _on_download_start(self, from_queue=False):
        async with task_dict_lock:
            task_dict[self._listener.mid] = YtDlpStatus(self._listener, self, self._gid)
        if not from_queue:
            await self._listener.on_download_start()
            if self._listener.multi <= 1 and not self._listener.is_rss:
                await send_status_message(self._listener.message)

    def _on_download_error(self, error):
        cookie_file = self.opts.get("cookiefile")
        error = add_youtube_cookie_error_hint(error, self._listener.link, cookie_file)
        error = add_hls_error_hint(error, self._listener.link)
        self._listener.is_cancelled = True
        async_to_sync(self._listener.on_download_error, error)

    def _extract_meta_data(self):
        with YoutubeDL(self.opts) as ydl:
            try:
                result = ydl.extract_info(self._listener.link, download=False)
                if result is None:
                    raise ValueError("Info result is None")
            except Exception as e:
                return self._on_download_error(str(e))
            if self.is_playlist:
                self.playlist_count = result.get("playlist_count", 0)
            if "entries" in result:
                for entry in result["entries"]:
                    if not entry:
                        continue
                    if entry.get("ext") == "unknown_video":
                        entry["ext"] = "mp4"
                    if "filesize_approx" in entry:
                        self._listener.size += entry.get("filesize_approx", 0) or 0
                    elif "filesize" in entry:
                        self._listener.size += entry.get("filesize", 0) or 0
                    if not self._listener.name:
                        outtmpl_ = "%(series,playlist_title,channel)s%(season_number& |)s%(season_number&S|)s%(season_number|)02d.%(ext)s"
                        self._listener.name, ext = ospath.splitext(
                            ydl.prepare_filename(entry, outtmpl=outtmpl_)
                        )
                        if not self._ext:
                            self._ext = ext
            else:
                if result.get("ext") == "unknown_video":
                    result["ext"] = "mp4"
                outtmpl_ = "%(title,fulltitle,alt_title)s%(season_number& |)s%(season_number&S|)s%(season_number|)02d%(episode_number&E|)s%(episode_number|)02d%(height& |)s%(height|)s%(height&p|)s%(fps|)s%(fps&fps|)s%(tbr& |)s%(tbr|)d.%(ext)s"
                realName = ydl.prepare_filename(result, outtmpl=outtmpl_)
                ext = ospath.splitext(realName)[-1]
                self._listener.name = (
                    f"{self._listener.name}{ext}" if self._listener.name else realName
                )
                if not self._ext:
                    self._ext = ext

    def _download(self, path):
        with suppress(Exception):
            with YoutubeDL(self.opts) as ydl:
                try:
                    ydl.download([self._listener.link])
                except DownloadError as e:
                    if not self._listener.is_cancelled:
                        self._on_download_error(str(e))
                    return
            if self.is_playlist and (
                not ospath.exists(path) or len(listdir(path)) == 0
            ):
                self._on_download_error(
                    "No video available to download from this playlist. Check logs for more details"
                )
                return
            if self._listener.is_cancelled:
                return
            async_to_sync(self._listener.on_download_complete)
        return

    async def add_download(self, path, qual, playlist, options):
        if playlist:
            self.opts["ignoreerrors"] = True
            self.is_playlist = True

        self._gid = token_hex(5)

        await self._on_download_start()

        self.opts["postprocessors"] = [
            {
                "add_chapters": True,
                "add_infojson": "if_exists",
                "add_metadata": True,
                "key": "FFmpegMetadata",
            }
        ]

        if qual.startswith("ba/b-"):
            audio_info = qual.split("-")
            qual = audio_info[0]
            audio_format = audio_info[1]
            rate = audio_info[2]
            self.opts["postprocessors"].append(
                {
                    "key": "FFmpegExtractAudio",
                    "preferredcodec": audio_format,
                    "preferredquality": rate,
                }
            )
            if audio_format == "vorbis":
                self._ext = ".ogg"
            elif audio_format == "alac":
                self._ext = ".m4a"
            else:
                self._ext = f".{audio_format}"

        if not self._listener.is_leech or self._listener.thumbnail_layout:
            self.opts["writethumbnail"] = False

        if options:
            self._set_options(options)

        # Keep the cookie path selected for this user; custom options must not
        # accidentally replace it with an old or nonexistent cookiefile path.
        self.opts["cookiefile"] = get_cookie_file(
            self._listener.user_dict, self._listener.user_id
        )
        self.opts = apply_youtube_client_fallbacks(self.opts, self._listener.link)
        self.opts = apply_hls_compatibility_opts(self.opts, self._listener.link)
        if is_hls_url(self._listener.link):
            tok = inspect_signed_hls_token(self._listener.link)
            if tok.get("is_expired"):
                msg = (
                    f"HLS token expired at {tok['expiry_iso']}"
                    + (f" (IP-bound to {tok['bound_ip']})" if tok.get("bound_ip") else "")
                    + ". Provide a fresh .m3u8 URL generated for this server."
                )
                self._on_download_error(msg)
                return
        self.opts["format"] = qual

        await sync_to_async(self._extract_meta_data)
        if self._listener.is_cancelled:
            return

        base_name, ext = ospath.splitext(self._listener.name)
        trim_name = self._listener.name if self.is_playlist else base_name
        if len(trim_name.encode()) > 200:
            self._listener.name = (
                self._listener.name[:200]
                if self.is_playlist
                else f"{base_name[:200]}{ext}"
            )
            base_name = ospath.splitext(self._listener.name)[0]

        start_path = path if self.keep_thumb else f"{path}/yt-dlp-thumb"
        if self.is_playlist:
            self.opts["outtmpl"] = {
                "default": f"{path}/{self._listener.name}/%(title,fulltitle,alt_title)s%(season_number& |)s%(season_number&S|)s%(season_number|)02d%(episode_number&E|)s%(episode_number|)02d%(height& |)s%(height|)s%(height&p|)s%(fps|)s%(fps&fps|)s%(tbr& |)s%(tbr|)d.%(ext)s",
                "thumbnail": f"{start_path}/%(title,fulltitle,alt_title)s%(season_number& |)s%(season_number&S|)s%(season_number|)02d%(episode_number&E|)s%(episode_number|)02d%(height& |)s%(height|)s%(height&p|)s%(fps|)s%(fps&fps|)s%(tbr& |)s%(tbr|)d.%(ext)s",
            }
        elif "download_ranges" in options:
            self.opts["outtmpl"] = {
                "default": f"{path}/{base_name}/%(section_number|)s%(section_number&.|)s%(section_title|)s%(section_title&-|)s%(title,fulltitle,alt_title)s %(section_start)s to %(section_end)s.%(ext)s",
                "thumbnail": f"{start_path}/%(section_number|)s%(section_number&.|)s%(section_title|)s%(section_title&-|)s%(title,fulltitle,alt_title)s %(section_start)s to %(section_end)s.%(ext)s",
            }
        elif any(
            key in options
            for key in [
                "writedescription",
                "writeinfojson",
                "writeannotations",
                "writedesktoplink",
                "writewebloclink",
                "writelink",
                "writeurllink",
                "writesubtitles",
                "write_all_thumbnails",
            ]
        ):
            self.opts["outtmpl"] = {
                "default": f"{path}/{base_name}/{self._listener.name}",
                "thumbnail": f"{start_path}/{base_name}.%(ext)s",
            }
        else:
            self.opts["outtmpl"] = {
                "default": f"{path}/{self._listener.name}",
                "thumbnail": f"{start_path}/{base_name}.%(ext)s",
            }

        if qual.startswith("ba/b"):
            self._listener.name = f"{base_name}{self._ext}"

        if self.opts["writethumbnail"]:
            self.opts["postprocessors"].append(
                {
                    "format": "jpg",
                    "key": "FFmpegThumbnailsConvertor",
                    "when": "before_dl",
                }
            )
        if self._ext in [
            ".mp3",
            ".mkv",
            ".mka",
            ".ogg",
            ".opus",
            ".flac",
            ".m4a",
            ".mp4",
            ".mov",
            ".m4v",
        ]:
            self.opts["postprocessors"].append(
                {
                    "already_have_thumbnail": self.opts["writethumbnail"],
                    "key": "EmbedThumbnail",
                }
            )

        msg, button = await stop_duplicate_check(self._listener)
        if msg:
            await self._listener.on_download_error(msg, button)
            return

        if limit_exceeded := await limit_checker(self._listener, self.playlist_count):
            await self._listener.on_download_error(limit_exceeded, is_limit=True)
            return

        add_to_queue, event = await check_running_tasks(self._listener)
        if add_to_queue:
            LOGGER.info(f"Added to Queue/Download: {self._listener.name}")
            async with task_dict_lock:
                task_dict[self._listener.mid] = QueueStatus(
                    self._listener, self._gid, "dl"
                )
            await event.wait()
            if self._listener.is_cancelled:
                return
            LOGGER.info(f"Start Queued Download from YT_DLP: {self._listener.name}")
            await self._on_download_start(True)

        if not add_to_queue:
            LOGGER.info(f"Download with YT_DLP: {self._listener.name}")

        await sync_to_async(self._download, path)

    async def cancel_task(self):
        self._listener.is_cancelled = True
        LOGGER.info(f"Cancelling Download: {self._listener.name}")
        await self._listener.on_download_error("Stopped by User!")

    def _set_options(self, options):
        for key, value in options.items():
            if key == "postprocessors":
                if isinstance(value, list):
                    self.opts[key].extend(tuple(value))
                elif isinstance(value, dict):
                    self.opts[key].append(value)
            elif key == "download_ranges":
                if isinstance(value, list):
                    self.opts[key] = lambda info, ytdl: value
            else:
                if key == "writethumbnail" and value is True:
                    self.keep_thumb = True
                self.opts[key] = value
