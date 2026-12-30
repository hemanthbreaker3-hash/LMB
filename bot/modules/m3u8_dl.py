"""Dedicated /m3u8 & /m3u8dl command: m3u8-player.net + m3u8player.online style Player & Multi-Threaded HLS Downloader."""

from __future__ import annotations

import asyncio
import json
import os
import re
import shutil
from asyncio import create_subprocess_exec, sleep
from asyncio.subprocess import PIPE
from contextlib import suppress
from html import escape as _hesc
from secrets import token_hex
from time import monotonic, time
from urllib.parse import urljoin, urlparse

import aiohttp
from pyrogram import StopPropagation, filters
from pyrogram.handlers import MessageHandler

from .. import DOWNLOAD_DIR, LOGGER, bot_loop, task_dict, task_dict_lock
from ..core.config_manager import BinConfig, Config
from ..helper.ext_utils.bot_utils import arg_parser, new_task
from ..helper.ext_utils.hls_extractor import (
    DEFAULT_HLS_UA,
    expand_url_ranges,
    extract_hls_batch,
    format_bytes,
)
from ..helper.ext_utils.status_utils import (
    MirrorStatus,
    get_readable_file_size,
    get_readable_time,
)
from ..helper.ext_utils.task_manager import check_running_tasks, pre_task_check
from ..helper.mirror_leech_utils.status_utils.queue_status import QueueStatus
from ..helper.telegram_helper.button_build import ButtonMaker
from ..helper.telegram_helper.message_utils import (
    delete_message,
    edit_message,
    send_message,
    send_status_message,
)
from .hls_dl import (
    HlsDownloadHelper,
    HlsLeech,
    _cleanup_hls_session_files,
    _ffmpeg_headers_str,
    _read_hls_session,
    _safe_filename,
    _sweep_stale_hls_sessions,
    _write_hls_session,
)

_ACTIVE_M3U8_SESSIONS: dict[str, dict] = {}
_ATTR_URI_RE = re.compile(r'URI="([^"]+)"')


def _m3u8_web_url(mid: str | int, token: str) -> str:
    candidates = [
        str(getattr(Config, "BASE_URL", "") or "").strip(),
        str(os.environ.get("BASE_URL", "") or "").strip(),
    ]
    tunnel_file = os.environ.get("TUNNEL_URL_FILE", "/data/tunnel_url.txt")
    if tunnel_file and os.path.isfile(tunnel_file):
        with suppress(Exception):
            candidates.append(open(tunnel_file, "r", encoding="utf-8").read().strip())
    for raw in candidates:
        base = raw.rstrip("/")
        if base.startswith(("http://", "https://")):
            return f"{base}/app/m3u8?mid={mid}&token={token}"
    return ""


def _build_custom_headers(referer: str = "", origin: str = "", ua: str = "", raw_headers: str = "") -> dict[str, str]:
    headers: dict[str, str] = {"User-Agent": (ua or "").strip() or DEFAULT_HLS_UA}
    ref = (referer or "").strip()
    if ref:
        if not ref.startswith(("http://", "https://")):
            ref = f"https://{ref.lstrip('/')}"
        headers["Referer"] = ref
        if not origin:
            p = urlparse(ref)
            if p.scheme and p.netloc:
                headers["Origin"] = f"{p.scheme}://{p.netloc}"
    if origin and origin.strip():
        org = origin.strip()
        if not org.startswith(("http://", "https://")):
            org = f"https://{org.lstrip('/')}"
        headers["Origin"] = org.rstrip("/")
    if raw_headers:
        for chunk in re.split(r"[|\n]+", raw_headers):
            chunk = chunk.strip()
            if ":" in chunk:
                k, v = chunk.split(":", 1)
                k, v = k.strip(), v.strip()
                if k and v:
                    headers[k] = v
    return headers


class M3U8Status:
    """Live /status adapter for fast multi-threaded M3U8 segment downloads."""

    def __init__(self, listener, helper, gid: str):
        self.listener = listener
        self._helper = helper
        self._gid = gid
        self.engine = f"M3U8 Fast ({helper.workers}T)"

    def gid(self):
        return self._gid

    def name(self):
        return self.listener.name or "M3U8 Stream"

    def progress(self):
        return f"{round(self._helper.progress_pct, 2)}%"

    def processed_bytes(self):
        done = self._helper.done_segments
        tot = self._helper.total_segments
        sz = get_readable_file_size(self._helper.downloaded_bytes)
        return f"{sz} ({done}/{tot} segs)" if tot > 0 else sz

    def size(self):
        est = self._helper.total_bytes or self.listener.size
        return get_readable_file_size(est) if est > 0 else "Unknown"

    def speed(self):
        return f"{get_readable_file_size(self._helper.speed)}/s"

    def eta(self):
        spd = self._helper.speed
        est = self._helper.total_bytes
        if spd > 0 and est > self._helper.downloaded_bytes:
            return get_readable_time((est - self._helper.downloaded_bytes) / spd)
        return "-"

    def status(self):
        return MirrorStatus.STATUS_DOWNLOAD

    def task(self):
        return self._helper


class FastM3U8DownloadHelper:
    """Multi-threaded M3U8 segment downloader + lossless FFmpeg MP4/MKV muxer with automatic FFmpeg fallback."""

    def __init__(self, listener: HlsLeech, items: list[dict], workers: int = 16):
        self._listener = listener
        self._items = items
        self.workers = max(1, min(32, int(workers or 16)))
        self._proc = None
        self._start_ts = monotonic()
        self.downloaded_bytes = 0
        self.total_bytes = sum(int((it.get("variant") or {}).get("est_bytes") or 0) for it in items)
        self.progress_pct = 0.0
        self.speed = 0.0
        self.done_segments = 0
        self.total_segments = 0
        self._gid = token_hex(5)
        self._fallback = HlsDownloadHelper(listener, items)

    async def cancel_task(self):
        self._listener.is_cancelled = True
        if self._proc and self._proc.returncode is None:
            with suppress(Exception):
                self._proc.kill()
        if self._fallback._proc and self._fallback._proc.returncode is None:
            with suppress(Exception):
                self._fallback._proc.kill()
        await self._listener.on_download_error("M3U8 download cancelled by user!")

    async def _fetch_bytes(self, session: aiohttp.ClientSession, url: str, headers: dict, retries: int = 4) -> bytes:
        last_err = None
        for attempt in range(retries):
            if self._listener.is_cancelled:
                raise asyncio.CancelledError("Cancelled")
            try:
                async with session.get(url, headers=headers, timeout=aiohttp.ClientTimeout(total=45)) as resp:
                    if resp.status == 200:
                        return await resp.read()
                    last_err = f"HTTP {resp.status}"
            except Exception as exc:
                last_err = str(exc)
            if attempt < retries - 1:
                await sleep(0.6 * (attempt + 1))
        raise RuntimeError(f"Failed fetching segment {url}: {last_err}")

    async def _download_single_fast(self, item: dict, out_path: str) -> bool:
        """Download VOD M3U8 segments in parallel and remux losslessly via FFmpeg.
        Returns True on success, False if caller should fall back to direct FFmpeg.
        """
        variant = item.get("variant") or {}
        playlist_url = variant.get("url") or item.get("url") or ""
        audios = [a for a in (item.get("audios") or []) if a.get("uri")]
        subs = [s for s in (item.get("subtitles") or []) if s.get("uri")]
        if not playlist_url or audios or subs:
            # Multi-track separate audio/subtitle muxing is handled cleanly by FFmpeg fallback
            return False

        headers = {"User-Agent": DEFAULT_HLS_UA}
        if isinstance(item.get("headers"), dict):
            for k, v in item["headers"].items():
                if k and v:
                    headers[str(k).strip()] = str(v).strip()

        connector = aiohttp.TCPConnector(limit=self.workers + 8, ssl=False)
        async with aiohttp.ClientSession(connector=connector) as session:
            try:
                raw_pl = (await self._fetch_bytes(session, playlist_url, headers, retries=3)).decode("utf-8", errors="replace")
            except Exception:
                return False

            if "#EXTM3U" not in raw_pl or "#EXT-X-STREAM-INF" in raw_pl:
                return False
            if "#EXT-X-ENDLIST" not in raw_pl:
                # Live stream — let FFmpeg handle continuous HLS
                return False
            if "SAMPLE-AES" in raw_pl.upper():
                return False

            work_dir = f"{out_path}.m3u8_segs"
            os.makedirs(work_dir, exist_ok=True)
            try:
                lines = raw_pl.splitlines()
                local_lines: list[str] = []
                download_jobs: list[tuple[str, str]] = []  # (remote_url, local_path)
                key_cache: dict[str, str] = {}
                seg_idx = 0

                for ln in lines:
                    s = ln.strip()
                    if not s:
                        local_lines.append(ln)
                        continue
                    if s.startswith("#EXT-X-KEY:") or s.startswith("#EXT-X-MAP:"):
                        m_uri = _ATTR_URI_RE.search(s)
                        if m_uri:
                            abs_u = urljoin(playlist_url, m_uri.group(1))
                            if abs_u not in key_cache:
                                prefix = "key" if s.startswith("#EXT-X-KEY:") else "init"
                                ext = ".key" if prefix == "key" else ".mp4"
                                fname = f"{prefix}_{len(key_cache)}{ext}"
                                key_cache[abs_u] = fname
                                download_jobs.append((abs_u, os.path.join(work_dir, fname)))
                            local_lines.append(_ATTR_URI_RE.sub(f'URI="{key_cache[abs_u]}"', ln, count=1))
                        else:
                            local_lines.append(ln)
                    elif s.startswith("#"):
                        local_lines.append(ln)
                    else:
                        abs_u = urljoin(playlist_url, s)
                        ext = os.path.splitext(urlparse(abs_u).path)[1].lower()
                        if not ext or len(ext) > 6:
                            ext = ".ts"
                        fname = f"seg_{seg_idx:06d}{ext}"
                        seg_idx += 1
                        download_jobs.append((abs_u, os.path.join(work_dir, fname)))
                        local_lines.append(fname)

                if seg_idx == 0:
                    return False

                self.total_segments = len(download_jobs)
                self.done_segments = 0
                sem = asyncio.Semaphore(self.workers)

                async def _worker(remote_url: str, local_path: str):
                    async with sem:
                        data = await self._fetch_bytes(session, remote_url, headers)
                        with open(local_path, "wb") as fh:
                            fh.write(data)
                        self.downloaded_bytes += len(data)
                        self.done_segments += 1
                        elapsed = max(0.05, monotonic() - self._start_ts)
                        self.speed = self.downloaded_bytes / elapsed
                        if self.total_segments > 0:
                            self.progress_pct = min(98.0, (self.done_segments / self.total_segments) * 98.0)
                            avg_seg = self.downloaded_bytes / max(1, self.done_segments)
                            self.total_bytes = max(self.downloaded_bytes, int(avg_seg * self.total_segments))

                await asyncio.gather(*(_worker(u, p) for u, p in download_jobs))

                if self._listener.is_cancelled:
                    return True

                local_m3u8 = os.path.join(work_dir, "local.m3u8")
                with open(local_m3u8, "w", encoding="utf-8") as fh:
                    fh.write("\n".join(local_lines) + "\n")

                container = (item.get("container") or "mp4").lower()
                cmd = [
                    BinConfig.FFMPEG_NAME,
                    "-hide_banner",
                    "-loglevel", "error",
                    "-y",
                    "-allowed_extensions", "ALL",
                    "-protocol_whitelist", "file,crypto,data",
                    "-i", local_m3u8,
                    "-c", "copy",
                ]
                if container == "mp4":
                    cmd.extend(["-bsf:a", "aac_adtstoasc", "-movflags", "+faststart"])
                cmd.append(out_path)

                self._proc = await create_subprocess_exec(*cmd, stdout=PIPE, stderr=PIPE)
                _, stderr_bytes = await self._proc.communicate()
                if self._proc.returncode != 0 or not os.path.isfile(out_path) or os.path.getsize(out_path) == 0:
                    # Retry mp4 without aac_adtstoasc in case audio is not ADTS AAC (e.g. mp3/ac3/fmp4)
                    if container == "mp4":
                        cmd_retry = [
                            BinConfig.FFMPEG_NAME,
                            "-hide_banner",
                            "-loglevel", "error",
                            "-y",
                            "-allowed_extensions", "ALL",
                            "-protocol_whitelist", "file,crypto,data",
                            "-i", local_m3u8,
                            "-c", "copy",
                            "-movflags", "+faststart",
                            out_path,
                        ]
                        self._proc = await create_subprocess_exec(*cmd_retry, stdout=PIPE, stderr=PIPE)
                        await self._proc.communicate()
                    if self._proc.returncode != 0 or not os.path.isfile(out_path) or os.path.getsize(out_path) == 0:
                        LOGGER.warning("Fast M3U8 local remux failed: %s", stderr_bytes.decode("utf-8", errors="ignore")[:300])
                        return False
                self.progress_pct = 100.0
                return True
            finally:
                with suppress(Exception):
                    shutil.rmtree(work_dir, ignore_errors=True)

    async def start(self):
        listener = self._listener
        first_title = _safe_filename(self._items[0].get("title") or "m3u8_video")
        if not listener.name:
            listener.name = first_title if len(self._items) == 1 else f"{first_title}_batch_{len(self._items)}"
        if self.total_bytes > 0:
            listener.size = self.total_bytes

        add_to_queue, event = await check_running_tasks(listener)
        if add_to_queue:
            async with task_dict_lock:
                task_dict[listener.mid] = QueueStatus(listener, self._gid, "dl")
            await send_status_message(listener.message)
            await event.wait()
            if listener.is_cancelled:
                return

        async with task_dict_lock:
            task_dict[listener.mid] = M3U8Status(listener, self, self._gid)
        if not add_to_queue:
            await listener.on_download_start()
            await send_status_message(listener.message)

        os.makedirs(listener.dir, exist_ok=True)
        try:
            total = len(self._items)
            for idx, item in enumerate(self._items):
                if listener.is_cancelled:
                    return
                container = (item.get("container") or "mp4").lower()
                if container not in ("mp4", "mkv"):
                    container = "mp4"
                base_name = _safe_filename(
                    listener.name if total == 1 and listener.name else (item.get("title") or f"m3u8_{idx + 1}")
                )
                if not base_name.lower().endswith(f".{container}"):
                    base_name = f"{base_name}.{container}"
                out_path = os.path.join(listener.dir, base_name)

                ok = await self._download_single_fast(item, out_path)
                if not ok and not listener.is_cancelled:
                    LOGGER.info("M3U8 Fast falling back to FFmpeg for item %d/%d", idx + 1, total)
                    await self._fallback._download_item_ffmpeg(item, out_path, idx, total)

            if listener.is_cancelled:
                return
            self.progress_pct = 100.0
            if total == 1:
                files = [f for f in os.listdir(listener.dir) if not f.startswith(".")]
                if files:
                    listener.name = files[0]
            listener.is_yt = False
            listener.is_uphoster = False
            listener.is_leech = True
            await listener.on_download_complete()
        except Exception as exc:
            if not listener.is_cancelled:
                LOGGER.error("M3U8 download failed: %s", exc, exc_info=True)
                await listener.on_download_error(f"M3U8 download failed: {exc}")


def _format_m3u8_card(session_obj: dict) -> str:
    streams = session_obj.get("streams") or []
    active_idx = session_obj.get("active_idx", 0)
    v_idx = session_obj.get("v_idx", 0)
    a_idxs = session_obj.get("a_idxs", set())
    s_idxs = session_obj.get("s_idxs", set())
    container = session_obj.get("container", "mp4")
    workers = session_obj.get("workers", 16)
    headers = session_obj.get("headers") or {}

    st = streams[active_idx]
    variants = st.get("variants") or []
    audios = st.get("audio_tracks") or []
    subs = st.get("subtitles") or []
    var = variants[v_idx] if variants and v_idx < len(variants) else (variants[0] if variants else {})

    audio_names = (
        ", ".join(audios[i]["label"] for i in sorted(a_idxs) if i < len(audios))
        if audios
        else "Embedded Default"
    )
    if audios and not a_idxs:
        audio_names = "None selected"
    sub_names = (
        ", ".join(subs[i]["label"] for i in sorted(s_idxs) if i < len(subs))
        if subs
        else "None"
    )
    if subs and not s_idxs:
        sub_names = "None selected"

    lines = [
        "<b>🎬 LAMBU M3U8 Player &amp; Fast Downloader</b>",
        f"<b>📄 Title:</b> <code>{_hesc(st.get('title') or 'M3U8 Stream')}</code>",
    ]
    if len(streams) > 1:
        lines.append(f"<b>📡 Playlists:</b> <code>{len(streams)}</code> (Viewing #{active_idx + 1})")
    lines.extend([
        f"<b>📺 Quality:</b> <code>{_hesc(var.get('quality', 'Best'))}</code> ({_hesc(var.get('resolution', 'Auto'))} · {_hesc(var.get('bitrate_text', 'Auto'))})",
        f"<b>🔊 Audio ({len(a_idxs) if audios else 1}):</b> <code>{_hesc(audio_names[:180])}</code>",
        f"<b>💬 Subtitles ({len(s_idxs)}):</b> <code>{_hesc(sub_names[:180])}</code>",
        f"<b>⏱ Duration:</b> <code>{_hesc(st.get('duration_text', 'Unknown'))}</code> | <b>🧩 Segments:</b> <code>{st.get('segments') or 'Auto'}</code>",
        f"<b>📦 Est. Size:</b> <code>{_hesc(var.get('est_size', 'Unknown'))}</code> | <b>🔐 Enc:</b> <code>{_hesc(st.get('encryption', 'None'))}</code>",
        f"<b>📁 Format:</b> <code>{container.upper()}</code> | <b>⚡ Threads:</b> <code>{workers}</code>",
    ])
    if headers.get("Referer"):
        lines.append(f"<b>🔗 Referer:</b> <code>{_hesc(headers['Referer'][:80])}</code>")
    return "\n".join(lines)


def _build_m3u8_buttons(mid: int, token: str, session_obj: dict):
    streams = session_obj.get("streams") or []
    active_idx = session_obj.get("active_idx", 0)
    v_idx = session_obj.get("v_idx", 0)
    a_idxs = session_obj.get("a_idxs", set())
    s_idxs = session_obj.get("s_idxs", set())
    container = session_obj.get("container", "mp4")
    workers = session_obj.get("workers", 16)
    st = streams[active_idx] if streams else {}
    variants = st.get("variants") or []
    audios = st.get("audio_tracks") or []
    subs = st.get("subtitles") or []

    buttons = ButtonMaker()
    web_url = _m3u8_web_url(mid, token)
    if web_url:
        buttons.url_button("▶️ Open M3U8 Player & Downloader", web_url, "header")

    for i, v in enumerate(variants[:6]):
        mark = "✅ " if i == v_idx else ""
        buttons.data_button(f"{mark}{v.get('quality', 'Auto')}", f"m3u8cb q {mid} {i}")

    for i, a in enumerate(audios[:6]):
        mark = "🔊 " if i in a_idxs else "🔇 "
        buttons.data_button(f"{mark}{a.get('label', 'Audio')[:18]}", f"m3u8cb a {mid} {i}")

    for i, s in enumerate(subs[:4]):
        mark = "💬 " if i in s_idxs else "▫️ "
        buttons.data_button(f"{mark}{s.get('label', 'Sub')[:16]}", f"m3u8cb s {mid} {i}")

    if len(streams) > 1:
        buttons.data_button("⬅️ Prev", f"m3u8cb st {mid} -1")
        buttons.data_button("Next ➡️", f"m3u8cb st {mid} 1")

    buttons.data_button(f"📁 {container.upper()}", f"m3u8cb fmt {mid}", "footer")
    buttons.data_button(f"⚡ {workers}T", f"m3u8cb thr {mid}", "footer")
    buttons.data_button("🔗 Referer", f"m3u8cb ref {mid}", "footer")
    buttons.data_button("⬇️ Download", f"m3u8cb go {mid}", "footer")
    buttons.data_button("✖ Cancel", f"m3u8cb cancel {mid}", "footer")
    return buttons.build_menu(2)


async def _launch_m3u8_download(session_obj: dict, items: list[dict]):
    listener: HlsLeech = session_obj["listener"]
    msg = session_obj.get("msg")
    workers = int(session_obj.get("workers") or 16)
    first = items[0]
    var = first.get("variant") or {}
    auds = ", ".join(a.get("label", "") for a in (first.get("audios") or [])) or "Embedded Default"
    subs = ", ".join(s.get("label", "") for s in (first.get("subtitles") or [])) or "None"
    summary = (
        f"<b>🚀 Starting Fast M3U8 Download ({workers} Threads)</b>\n"
        f"<b>📄 Title:</b> <code>{_hesc(first.get('title') or 'M3U8 Video')}</code>\n"
        f"<b>📺 Quality:</b> <code>{_hesc(var.get('quality', 'Best'))}</code> | <b>📁 Format:</b> <code>{(first.get('container') or 'mp4').upper()}</code>\n"
        f"<b>🔊 Audio:</b> <code>{_hesc(auds[:150])}</code> | <b>💬 Subs:</b> <code>{_hesc(subs[:120])}</code>\n"
        f"<b>⏱ Duration:</b> <code>{_hesc(first.get('duration_text', 'Unknown'))}</code> | <b>📦 Est. Size:</b> <code>{_hesc(var.get('est_size', 'Unknown'))}</code>"
    )
    if msg:
        await edit_message(msg, summary)
    helper = FastM3U8DownloadHelper(listener, items, workers=workers)
    await helper.start()


class _M3U8BrowserRelayTask:
    def __init__(self, listener, mid: int, token: str):
        self._listener = listener
        self._mid = mid
        self._token = token

    async def cancel_task(self):
        self._listener.is_cancelled = True
        _ACTIVE_M3U8_SESSIONS.pop(str(self._mid), None)
        _cleanup_hls_session_files(self._mid, self._token)
        await self._listener.on_download_error("M3U8 download cancelled by user!")


class M3U8BrowserRelayStatus:
    """Live /status adapter showing Downloaded / Total while streaming M3U8 to VPS."""

    def __init__(self, listener, task_obj, gid: str):
        self.listener = listener
        self._task = task_obj
        self._gid = gid
        self.engine = "M3U8 Relay → VPS"
        self.downloaded_bytes = 0
        self.total_bytes = 0
        self.done_segs = 0
        self.total_segs = 0
        self.speed_bps = 0.0
        self.pct = 0.0
        self.stage = "Downloading"

    def update(self, prog: dict):
        if prog.get("title") and not self.listener.name:
            self.listener.name = _safe_filename(prog["title"])
        self.downloaded_bytes = max(self.downloaded_bytes, int(prog.get("downloaded_bytes") or 0))
        tot = int(prog.get("total_bytes") or 0)
        if tot > 0:
            self.total_bytes = max(tot, self.downloaded_bytes)
            self.listener.size = self.total_bytes
        self.done_segs = max(self.done_segs, int(prog.get("done_segs") or 0))
        if int(prog.get("total_segs") or 0) > 0:
            self.total_segs = int(prog["total_segs"])
        self.speed_bps = float(prog.get("speed_bps") or self.speed_bps or 0.0)
        if float(prog.get("pct") or 0.0) > 0:
            self.pct = min(99.5, float(prog["pct"]))
        elif self.total_bytes > 0:
            self.pct = min(99.5, (self.downloaded_bytes / self.total_bytes) * 100.0)
        self.stage = str(prog.get("stage") or self.stage)
        self.engine = f"M3U8 ({self.stage})"

    def gid(self):
        return self._gid

    def name(self):
        return self.listener.name or "M3U8 Stream"

    def progress(self):
        return f"{round(self.pct, 2)}%"

    def processed_bytes(self):
        sz = get_readable_file_size(self.downloaded_bytes)
        if self.total_segs > 0:
            return f"{sz} ({self.done_segs}/{self.total_segs})"
        return sz

    def size(self):
        est = self.total_bytes or self.listener.size
        return get_readable_file_size(est) if est > 0 else "Estimating..."

    def speed(self):
        return f"{get_readable_file_size(self.speed_bps)}/s" if self.speed_bps > 0 else "-"

    def eta(self):
        if self.speed_bps > 0 and self.total_bytes > self.downloaded_bytes:
            return get_readable_time((self.total_bytes - self.downloaded_bytes) / self.speed_bps)
        return "-"

    def status(self):
        return MirrorStatus.STATUS_DOWNLOAD

    def task(self):
        return self._task


class _BrowserRemuxTask:
    def __init__(self, listener):
        self._listener = listener
        self.proc = None

    async def cancel_task(self):
        self._listener.is_cancelled = True
        if self.proc and self.proc.returncode is None:
            with suppress(Exception):
                self.proc.kill()
        await self._listener.on_download_error("M3U8 processing cancelled by user!")


class _BrowserRemuxStatus:
    def __init__(self, listener, task_obj, gid: str):
        self.listener = listener
        self._task = task_obj
        self._gid = gid
        self.engine = "M3U8 VPS Remux"

    def gid(self):
        return self._gid

    def name(self):
        return self.listener.name or "M3U8 Video"

    def progress(self):
        return "Processing..."

    def processed_bytes(self):
        return get_readable_file_size(self.listener.size)

    def size(self):
        return get_readable_file_size(self.listener.size)

    def speed(self):
        return "-"

    def eta(self):
        return "-"

    def status(self):
        return MirrorStatus.STATUS_CONVERT

    def task(self):
        return self._task


async def _launch_browser_uploaded_m3u8(session_obj: dict, data: dict):
    listener: HlsLeech = session_obj["listener"]
    msg = session_obj.get("msg")
    mid = session_obj.get("mid", listener.mid)
    token = session_obj.get("token", "")
    src_bin = str(data.get("uploaded_path") or "")
    container = str(data.get("container") or "mp4").lower()
    if container not in ("mp4", "mkv"):
        container = "mp4"
    title = _safe_filename(listener.name or data.get("uploaded_title") or "m3u8_video")
    base_name = title if title.lower().endswith(f".{container}") else f"{title}.{container}"

    if msg:
        await edit_message(
            msg,
            f"<b>📦 Saved to VPS — Processing &amp; Uploading to Telegram...</b>\n"
            f"<b>📄 File:</b> <code>{_hesc(base_name)}</code>\n"
            f"<i>Temporary VPS files will be cleaned automatically after upload.</i>",
        )

    os.makedirs(listener.dir, exist_ok=True)
    out_path = os.path.join(listener.dir, base_name)
    remux_task = _BrowserRemuxTask(listener)
    gid = token_hex(5)
    try:
        listener.name = base_name
        listener.size = os.path.getsize(src_bin) if os.path.isfile(src_bin) else 0
        async with task_dict_lock:
            task_dict[listener.mid] = _BrowserRemuxStatus(listener, remux_task, gid)
        if not session_obj.get("dl_started"):
            session_obj["dl_started"] = True
            await listener.on_download_start()
            await send_status_message(listener.message)

        cmd = [
            BinConfig.FFMPEG_NAME,
            "-hide_banner",
            "-loglevel", "error",
            "-y",
            "-i", src_bin,
            "-c", "copy",
        ]
        if container == "mp4":
            cmd.extend(["-bsf:a", "aac_adtstoasc", "-movflags", "+faststart"])
        cmd.append(out_path)
        remux_task.proc = await create_subprocess_exec(*cmd, stdout=PIPE, stderr=PIPE)
        await remux_task.proc.communicate()

        if listener.is_cancelled:
            return

        if remux_task.proc.returncode != 0 or not os.path.isfile(out_path) or os.path.getsize(out_path) == 0:
            if container == "mp4":
                cmd2 = [
                    BinConfig.FFMPEG_NAME,
                    "-hide_banner",
                    "-loglevel", "error",
                    "-y",
                    "-i", src_bin,
                    "-c", "copy",
                    "-movflags", "+faststart",
                    out_path,
                ]
                remux_task.proc = await create_subprocess_exec(*cmd2, stdout=PIPE, stderr=PIPE)
                await remux_task.proc.communicate()

        if listener.is_cancelled:
            return

        if remux_task.proc.returncode != 0 or not os.path.isfile(out_path) or os.path.getsize(out_path) == 0:
            shutil.move(src_bin, out_path)
        else:
            with suppress(Exception):
                os.remove(src_bin)

        # Clean raw upload & session metadata from VPS immediately before Telegram upload
        _cleanup_hls_session_files(mid, token)

        listener.name = base_name
        listener.size = os.path.getsize(out_path) if os.path.isfile(out_path) else listener.size
        listener.is_yt = False
        listener.is_uphoster = False
        listener.is_leech = True
        # Runs bot post-processing (-tm/-te/-am/-mv/-trim/thumb watermark), uploads to Telegram,
        # and deletes listener.dir from VPS in on_upload_complete / on_upload_error.
        await listener.on_download_complete()
    except Exception as exc:
        LOGGER.error("Browser-uploaded M3U8 upload failed: %s", exc, exc_info=True)
        if not listener.is_cancelled:
            await listener.on_download_error(f"M3U8 Telegram upload failed: {exc}")
    finally:
        with suppress(Exception):
            if src_bin and os.path.isfile(src_bin):
                os.remove(src_bin)
        _cleanup_hls_session_files(mid, token)


async def _poll_web_m3u8_session(mid: int, token: str, session_obj: dict, timeout: int = 1800):
    deadline = monotonic() + timeout
    relay_status = None
    while monotonic() < deadline:
        if session_obj.get("done"):
            return
        data = _read_hls_session(mid, token)
        if data:
            st = data.get("status")
            if st == "browser_downloading":
                prog = data.get("relay_progress") or {}
                listener: HlsLeech = session_obj["listener"]
                if relay_status is None:
                    gid = token_hex(5)
                    relay_status = M3U8BrowserRelayStatus(listener, _M3U8BrowserRelayTask(listener, mid, token), gid)
                    relay_status.update(prog)
                    async with task_dict_lock:
                        task_dict[listener.mid] = relay_status
                    if not session_obj.get("dl_started"):
                        session_obj["dl_started"] = True
                        await listener.on_download_start()
                        await send_status_message(listener.message)
                else:
                    relay_status.update(prog)
                await sleep(0.8)
                continue
            if st == "browser_ready" and data.get("uploaded_path"):
                session_obj["done"] = True
                _ACTIVE_M3U8_SESSIONS.pop(str(mid), None)
                await _launch_browser_uploaded_m3u8(session_obj, data)
                return
            if st == "start" and data.get("selected_items"):
                session_obj["done"] = True
                _ACTIVE_M3U8_SESSIONS.pop(str(mid), None)
                _cleanup_hls_session_files(mid, token)
                if data.get("workers"):
                    session_obj["workers"] = int(data["workers"])
                await _launch_m3u8_download(session_obj, data["selected_items"])
                return
            if st == "cancelled":
                session_obj["done"] = True
                _ACTIVE_M3U8_SESSIONS.pop(str(mid), None)
                _cleanup_hls_session_files(mid, token)
                if session_obj.get("msg"):
                    await edit_message(session_obj["msg"], "✖ M3U8 session cancelled.")
                return
        await sleep(1.0)
    if not session_obj.get("done"):
        session_obj["done"] = True
        _ACTIVE_M3U8_SESSIONS.pop(str(mid), None)
        _cleanup_hls_session_files(mid, token)
        if session_obj.get("msg"):
            await edit_message(session_obj["msg"], "⏱ M3U8 session timed out.")


def _parse_m3u8_extra_args(raw_text: str) -> dict:
    parts = raw_text.split()[1:]
    extra = {
        "link": "",
        "-ref": "",
        "-referer": "",
        "-origin": "",
        "-ua": "",
        "-h": "",
        "-c": "",
        "-mp4": False,
        "-mkv": False,
        "-best": False,
        "-fast": False,
    }
    arg_parser(parts, extra)
    return extra


@new_task
async def m3u8_leech(client, message):
    """Authorized /m3u8 and /m3u8dl command (supports CMD_SUFFIX)."""
    raw_text = message.text or message.caption or ""
    listener = HlsLeech(client, message)
    listener.parse_args(raw_text)
    listener.is_leech = True
    await listener.before_start()
    listener.is_leech = True
    extra = _parse_m3u8_extra_args(raw_text)

    check_msg, check_button = await pre_task_check(message)
    if check_msg:
        await send_message(message, check_msg, check_button)
        return

    ref = extra["-ref"] or extra["-referer"]
    headers = _build_custom_headers(
        referer=ref,
        origin=extra["-origin"],
        ua=extra["-ua"],
        raw_headers=extra["-h"],
    )
    container = "mkv" if extra["-mkv"] else "mp4"
    try:
        workers = max(1, min(32, int(extra["-c"]))) if extra["-c"] else 16
    except ValueError:
        workers = 16
    auto_best = bool(extra["-best"] or extra["-fast"])

    mid = message.id
    token = token_hex(8)
    web_url = _m3u8_web_url(mid, token)
    initial_url = (listener.link or "").strip()

    payload = {
        "mid": str(mid),
        "user_id": str(listener.user_id),
        "token": token,
        "initial_url": initial_url,
        "referer": headers.get("Referer", ""),
        "headers": headers,
        "streams": [],
        "selected_items": [],
        "container": container,
        "workers": workers,
        "status": "open",
        "created_at": time(),
    }
    _sweep_stale_hls_sessions()
    _write_hls_session(mid, token, payload)

    session_obj = {
        "mid": mid,
        "token": token,
        "user_id": listener.user_id,
        "listener": listener,
        "initial_url": initial_url,
        "headers": headers,
        "streams": [],
        "active_idx": 0,
        "v_idx": 0,
        "a_idxs": set(),
        "s_idxs": set(),
        "container": container,
        "workers": workers,
        "msg": None,
        "done": False,
    }
    _ACTIVE_M3U8_SESSIONS[str(mid)] = session_obj

    if not initial_url:
        buttons = ButtonMaker()
        if web_url:
            buttons.url_button("▶️ Open M3U8 Player & Downloader", web_url)
        buttons.data_button("✖ Cancel", f"m3u8cb cancel {mid}")
        text = (
            "<b>🎬 LAMBU M3U8 Online Player &amp; Fast Downloader</b>\n\n"
            "• <b>Direct:</b> <code>/m3u8 https://example.com/master.m3u8</code>\n"
            "• <b>With Referer:</b> <code>/m3u8 https://.../index.m3u8 -ref https://site.com/</code>\n"
            "• <b>Auto Best MP4:</b> <code>/m3u8 https://.../master.m3u8 -best -mp4 -c 16</code>\n"
            "• <b>Flags:</b> <code>-ref</code>, <code>-origin</code>, <code>-ua</code>, <code>-h</code>, <code>-mp4</code>/<code>-mkv</code>, <code>-best</code>, <code>-c 16</code>, <code>-n</code>, <code>-tm</code>, <code>-te</code>, <code>-trim</code>, <code>-nodump</code>\n\n"
            + (
                "Or tap <b>Open M3U8 Player &amp; Downloader</b> below to play, inspect qualities, and download to Telegram!"
                if web_url
                else "Reply to any <code>.m3u8</code> URL with <code>/m3u8</code> to inspect and download!"
            )
        )
        session_obj["msg"] = await send_message(message, text, buttons.build_menu(1))
        bot_loop.create_task(_poll_web_m3u8_session(mid, token, session_obj))
        return

    status_msg = await send_message(
        message,
        "<b>🔍 Parsing M3U8 playlist, qualities, audio tracks &amp; segments...</b>",
    )
    session_obj["msg"] = status_msg
    bot_loop.create_task(_poll_web_m3u8_session(mid, token, session_obj))

    res = await extract_hls_batch(initial_url, extra_headers=headers)
    streams = res.get("streams") or []
    if not streams:
        buttons = ButtonMaker()
        if web_url:
            buttons.url_button("▶️ Open M3U8 Player (Custom Headers)", web_url)
        buttons.data_button("🔗 Set Referer & Retry", f"m3u8cb ref {mid}")
        buttons.data_button("✖ Cancel", f"m3u8cb cancel {mid}")
        await edit_message(
            status_msg,
            f"<b>⚠️ Could not parse M3U8 stream.</b>\n"
            f"<code>{_hesc(res.get('error') or 'Check the .m3u8 link or tap Set Referer to add a Referer header.')}</code>",
            buttons.build_menu(1),
        )
        return

    for st in streams:
        st_hdrs = dict(st.get("headers") or {})
        st_hdrs.update(headers)
        st["headers"] = st_hdrs

    session_obj["streams"] = streams
    session_obj["a_idxs"] = set(range(len(streams[0].get("audio_tracks") or [])))
    session_obj["s_idxs"] = set(range(len(streams[0].get("subtitles") or [])))
    payload["streams"] = streams
    _write_hls_session(mid, token, payload)

    if auto_best:
        session_obj["done"] = True
        _ACTIVE_M3U8_SESSIONS.pop(str(mid), None)
        _cleanup_hls_session_files(mid, token)
        items = _build_download_items(session_obj)
        await _launch_m3u8_download(session_obj, items)
        return

    await edit_message(status_msg, _format_m3u8_card(session_obj), _build_m3u8_buttons(mid, token, session_obj))


def _build_download_items(session_obj: dict) -> list[dict]:
    streams = session_obj.get("streams") or []
    active_idx = session_obj.get("active_idx", 0)
    items = []
    for s_idx, st in enumerate(streams):
        variants = st.get("variants") or []
        v_i = session_obj["v_idx"] if s_idx == active_idx else 0
        variant = variants[v_i] if variants and v_i < len(variants) else (variants[0] if variants else {})
        audios = (
            [a for i, a in enumerate(st.get("audio_tracks") or []) if i in session_obj["a_idxs"]]
            if s_idx == active_idx
            else (st.get("audio_tracks") or [])
        )
        subs = (
            [s for i, s in enumerate(st.get("subtitles") or []) if i in session_obj["s_idxs"]]
            if s_idx == active_idx
            else (st.get("subtitles") or [])
        )
        items.append({
            "title": st.get("title") or f"m3u8_{s_idx + 1}",
            "url": st.get("url"),
            "source_page": st.get("source_page") or st.get("url"),
            "via_ytdlp": bool(st.get("via_ytdlp")),
            "variant": variant,
            "audios": audios,
            "subtitles": subs,
            "duration": st.get("duration", 0),
            "duration_text": st.get("duration_text", "Unknown"),
            "segments": st.get("segments", 0),
            "encryption": st.get("encryption", "None"),
            "headers": st.get("headers") or session_obj.get("headers") or {},
            "container": session_obj["container"],
        })
    return items


@new_task
async def m3u8_callback(client, query):
    data = query.data.split()
    if len(data) < 3:
        await query.answer()
        return
    action = data[1]
    mid_str = data[2]
    session_obj = _ACTIVE_M3U8_SESSIONS.get(mid_str)
    if not session_obj or session_obj.get("done"):
        await query.answer("M3U8 session expired.", show_alert=True)
        return
    if query.from_user.id != session_obj["user_id"]:
        await query.answer("This M3U8 menu belongs to another user.", show_alert=True)
        return

    mid = session_obj["mid"]
    token = session_obj["token"]
    streams = session_obj.get("streams") or []

    if action == "cancel":
        session_obj["done"] = True
        _ACTIVE_M3U8_SESSIONS.pop(mid_str, None)
        _cleanup_hls_session_files(mid, token)
        await query.answer("Cancelled")
        await edit_message(query.message, "✖ M3U8 session cancelled.")
        return

    if action == "ref":
        await query.answer("Send Referer URL or domain in chat")
        prompt_msg = await send_message(
            query.message,
            "<b>🔗 Set Custom Referer</b>\n\n"
            "Send the Referer URL or domain (e.g. <code>https://example.com/</code>).\n"
            "Send <code>clear</code> to remove Referer, or <code>cancel</code> to abort.\n"
            "⏱ <i>Timeout: 45s</i>",
        )
        fut = bot_loop.create_future()
        user_id = session_obj["user_id"]
        chat_id = query.message.chat.id

        async def _ref_filter(_, __, ev):
            u = ev.from_user or ev.sender_chat
            return bool(u and u.id == user_id and ev.chat and ev.chat.id in (chat_id, user_id) and ev.text)

        async def _ref_handler(_, msg):
            raw = (msg.text or "").strip()
            with suppress(Exception):
                await delete_message(msg)
            if not fut.done():
                fut.set_result(raw)
            raise StopPropagation

        h = client.add_handler(MessageHandler(_ref_handler, filters=filters.create(_ref_filter)), group=-5)
        try:
            raw_ref = await asyncio.wait_for(fut, timeout=45)
        except Exception:
            raw_ref = "cancel"
        finally:
            with suppress(Exception):
                client.remove_handler(*h)
            with suppress(Exception):
                await delete_message(prompt_msg)

        if raw_ref.lower().split("@", 1)[0] in ("cancel", "/cancel"):
            return
        if raw_ref.lower() in ("clear", "none", "-"):
            session_obj["headers"].pop("Referer", None)
            session_obj["headers"].pop("Origin", None)
        else:
            session_obj["headers"] = _build_custom_headers(
                referer=raw_ref,
                ua=session_obj["headers"].get("User-Agent", DEFAULT_HLS_UA),
            )
        if session_obj.get("initial_url"):
            res = await extract_hls_batch(session_obj["initial_url"], extra_headers=session_obj["headers"])
            new_streams = res.get("streams") or []
            if new_streams:
                for st in new_streams:
                    st_hdrs = dict(st.get("headers") or {})
                    st_hdrs.update(session_obj["headers"])
                    st["headers"] = st_hdrs
                session_obj["streams"] = new_streams
                session_obj["active_idx"] = 0
                session_obj["v_idx"] = 0
                session_obj["a_idxs"] = set(range(len(new_streams[0].get("audio_tracks") or [])))
                session_obj["s_idxs"] = set(range(len(new_streams[0].get("subtitles") or [])))
                await edit_message(query.message, _format_m3u8_card(session_obj), _build_m3u8_buttons(mid, token, session_obj))
        return

    if not streams:
        await query.answer("No M3U8 stream loaded yet. Use the Web Player or Set Referer!", show_alert=True)
        return

    if action == "q" and len(data) >= 4:
        session_obj["v_idx"] = int(data[3])
        await query.answer("Quality updated")
    elif action == "a" and len(data) >= 4:
        idx = int(data[3])
        if idx in session_obj["a_idxs"]:
            session_obj["a_idxs"].discard(idx)
        else:
            session_obj["a_idxs"].add(idx)
        await query.answer("Audio updated")
    elif action == "s" and len(data) >= 4:
        idx = int(data[3])
        if idx in session_obj["s_idxs"]:
            session_obj["s_idxs"].discard(idx)
        else:
            session_obj["s_idxs"].add(idx)
        await query.answer("Subtitles updated")
    elif action == "st" and len(data) >= 4:
        delta = int(data[3])
        new_idx = (session_obj["active_idx"] + delta) % len(streams)
        session_obj["active_idx"] = new_idx
        session_obj["v_idx"] = 0
        session_obj["a_idxs"] = set(range(len(streams[new_idx].get("audio_tracks") or [])))
        session_obj["s_idxs"] = set(range(len(streams[new_idx].get("subtitles") or [])))
        await query.answer(f"Stream #{new_idx + 1}")
    elif action == "fmt":
        session_obj["container"] = "mkv" if session_obj["container"] == "mp4" else "mp4"
        await query.answer(f"Format: {session_obj['container'].upper()}")
    elif action == "thr":
        cycle = [8, 16, 24, 32]
        cur = session_obj.get("workers", 16)
        session_obj["workers"] = cycle[(cycle.index(cur) + 1) % len(cycle)] if cur in cycle else 16
        await query.answer(f"Threads: {session_obj['workers']}")
    elif action == "go":
        session_obj["done"] = True
        _ACTIVE_M3U8_SESSIONS.pop(mid_str, None)
        _cleanup_hls_session_files(mid, token)
        await query.answer("Starting fast M3U8 download...")
        items = _build_download_items(session_obj)
        await _launch_m3u8_download(session_obj, items)
        return

    await edit_message(query.message, _format_m3u8_card(session_obj), _build_m3u8_buttons(mid, token, session_obj))
