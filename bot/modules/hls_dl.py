"""1DM-style /hls command: Web Address-Bar Sniffer + Range HLS Extractor + Download/Process/Upload."""

from __future__ import annotations

import asyncio
import json
import os
import re
from asyncio import create_subprocess_exec, sleep
from asyncio.subprocess import PIPE
from html import escape as _hesc
from secrets import token_hex
from time import monotonic, time

from .. import DOWNLOAD_DIR, LOGGER, bot_loop, task_dict, task_dict_lock
from ..core.config_manager import BinConfig, Config
from ..helper.ext_utils.bot_utils import arg_parser, new_task, parse_yt_opt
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
from ..helper.listeners.task_listener import TaskListener
from ..helper.mirror_leech_utils.status_utils.queue_status import QueueStatus
from ..helper.telegram_helper.button_build import ButtonMaker
from ..helper.telegram_helper.message_utils import (
    delete_message,
    edit_message,
    send_message,
    send_status_message,
)

_HLS_SESSION_DIR = "downloads/.hls_sessions"
_ACTIVE_HLS_SESSIONS: dict[str, dict] = {}


def _hls_session_path(mid: str | int, token: str) -> str:
    s_mid = "".join(ch for ch in str(mid or "") if ch.isalnum() or ch in ("_", "-"))
    s_tok = "".join(ch for ch in str(token or "") if ch.isalnum() or ch in ("_", "-"))
    os.makedirs(_HLS_SESSION_DIR, exist_ok=True)
    return os.path.join(_HLS_SESSION_DIR, f"{s_mid}_{s_tok}.json")


def _write_hls_session(mid: str | int, token: str, payload: dict) -> str:
    path = _hls_session_path(mid, token)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(payload, fh)
    os.replace(tmp, path)
    return path


def _read_hls_session(mid: str | int, token: str) -> dict | None:
    path = _hls_session_path(mid, token)
    if not os.path.isfile(path):
        return None
    try:
        with open(path, "r", encoding="utf-8") as fh:
            return json.load(fh)
    except Exception:
        return None


def _cleanup_hls_session_files(mid: str | int, token: str) -> None:
    """Delete temporary session JSON, .tmp, and browser-uploaded .bin files from VPS."""
    path = _hls_session_path(mid, token)
    for target in (path, path + ".tmp", path[:-5] + "_browser.bin"):
        try:
            if os.path.isfile(target):
                os.remove(target)
        except Exception:
            pass


def _sweep_stale_hls_sessions(max_age_sec: int = 7200) -> None:
    """Remove abandoned HLS/M3U8 session files older than max_age_sec from VPS."""
    try:
        if not os.path.isdir(_HLS_SESSION_DIR):
            return
        now = time()
        for fn in os.listdir(_HLS_SESSION_DIR):
            fp = os.path.join(_HLS_SESSION_DIR, fn)
            try:
                if os.path.isfile(fp) and (now - os.path.getmtime(fp)) > max_age_sec:
                    os.remove(fp)
            except Exception:
                pass
    except Exception:
        pass


def _hls_web_url(mid: str | int, token: str) -> str:
    candidates = [
        str(getattr(Config, "BASE_URL", "") or "").strip(),
        str(os.environ.get("BASE_URL", "") or "").strip(),
    ]
    tunnel_file = os.environ.get("TUNNEL_URL_FILE", "/data/tunnel_url.txt")
    if tunnel_file and os.path.isfile(tunnel_file):
        try:
            candidates.append(open(tunnel_file, "r", encoding="utf-8").read().strip())
        except Exception:
            pass
    for raw in candidates:
        base = raw.rstrip("/")
        if base.startswith(("http://", "https://")):
            return f"{base}/app/hls?mid={mid}&token={token}"
    return ""


def _safe_filename(name: str, fallback: str = "hls_video") -> str:
    cleaned = re.sub(r'[\\/:*?"<>|]+', "", str(name or "")).strip()
    cleaned = re.sub(r"\s+", " ", cleaned).strip(". ")
    return (cleaned or fallback)[:150]


def _ffmpeg_headers_str(headers: dict | None) -> str:
    merged = {"User-Agent": DEFAULT_HLS_UA}
    if isinstance(headers, dict):
        for k, v in headers.items():
            if k and v:
                merged[str(k).strip()] = str(v).strip()
    return "".join(f"{k}: {v}\r\n" for k, v in merged.items())


def _format_1dm_details_card(streams: list[dict], active_idx: int, v_idx: int, a_idxs: set[int], s_idxs: set[int], container: str) -> str:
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
        "<b>🌐 HLS 1DM+ Media Details</b>",
        f"<b>📄 Title:</b> <code>{_hesc(st.get('title') or 'HLS Video')}</code>",
    ]
    if len(streams) > 1:
        lines.append(f"<b>📡 Streams Extracted:</b> <code>{len(streams)}</code> (Viewing #{active_idx + 1})")
    lines.extend([
        f"<b>📺 Quality:</b> <code>{_hesc(var.get('quality', 'Best'))}</code> ({_hesc(var.get('resolution', 'Auto'))} · {_hesc(var.get('bitrate_text', 'Auto'))})",
        f"<b>🔊 Audio ({len(a_idxs) if audios else 1}):</b> <code>{_hesc(audio_names[:180])}</code>",
        f"<b>💬 Subtitles ({len(s_idxs)}):</b> <code>{_hesc(sub_names[:180])}</code>",
        f"<b>⏱ Duration:</b> <code>{_hesc(st.get('duration_text', 'Unknown'))}</code> | <b>🧩 Segments:</b> <code>{st.get('segments') or 'Auto'}</code>",
        f"<b>📦 Est. Size:</b> <code>{_hesc(var.get('est_size', 'Unknown'))}</code> | <b>🔐 Enc:</b> <code>{_hesc(st.get('encryption', 'None'))}</code> | <b>📁 Format:</b> <code>{container.upper()}</code>",
    ])
    return "\n".join(lines)


class HlsStatus:
    """Live /status adapter for HLS FFmpeg/yt-dlp downloads."""

    def __init__(self, listener, helper, gid: str):
        self.listener = listener
        self._helper = helper
        self._gid = gid
        self.engine = "HLS (1DM+ FFmpeg)"

    def gid(self):
        return self._gid

    def name(self):
        return self.listener.name or "HLS Stream"

    def progress(self):
        return f"{round(self._helper.progress_pct, 2)}%"

    def processed_bytes(self):
        return get_readable_file_size(self._helper.downloaded_bytes)

    def size(self):
        est = self._helper.total_bytes or self.listener.size
        return get_readable_file_size(est) if est > 0 else "Estimating..."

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


class HlsDownloadHelper:
    """Downloads selected HLS stream(s) with chosen video quality, audio languages, and subtitles."""

    def __init__(self, listener: "HlsLeech", items: list[dict]):
        self._listener = listener
        self._items = items
        self._proc = None
        self._start_ts = monotonic()
        self.downloaded_bytes = 0
        est_total = 0
        for it in items:
            v = it.get("variant") or {}
            eb = int(v.get("est_bytes") or 0)
            if eb <= 0:
                bw = int(v.get("bandwidth") or 0)
                dur = float(it.get("duration") or 0)
                if bw > 0 and dur > 0:
                    eb = int((bw * dur) / 8.0)
            est_total += eb
        self.total_bytes = est_total
        self.progress_pct = 0.0
        self.speed = 0.0
        self._gid = token_hex(5)

    async def cancel_task(self):
        self._listener.is_cancelled = True
        if self._proc and self._proc.returncode is None:
            try:
                self._proc.kill()
            except Exception:
                pass
        await self._listener.on_download_error("HLS download cancelled by user!")

    async def _download_item_ffmpeg(self, item: dict, out_path: str, idx: int, total: int):
        variant = item.get("variant") or {}
        video_url = variant.get("url") or item.get("url")
        audios = [a for a in (item.get("audios") or []) if a.get("uri")]
        subs = [s for s in (item.get("subtitles") or []) if s.get("uri")]
        headers_str = _ffmpeg_headers_str(item.get("headers"))
        container = (item.get("container") or "mkv").lower()

        cmd = [
            BinConfig.FFMPEG_NAME,
            "-hide_banner",
            "-loglevel", "error",
            "-y",
            "-progress", "pipe:1",
            "-protocol_whitelist", "file,http,https,tcp,tls,crypto,data",
            "-reconnect", "1",
            "-reconnect_streamed", "1",
            "-reconnect_delay_max", "5",
            "-headers", headers_str,
            "-i", video_url,
        ]
        for a in audios:
            cmd.extend([
                "-protocol_whitelist", "file,http,https,tcp,tls,crypto,data",
                "-reconnect", "1",
                "-reconnect_streamed", "1",
                "-reconnect_delay_max", "5",
                "-headers", headers_str,
                "-i", a["uri"],
            ])
        for s in subs:
            cmd.extend([
                "-protocol_whitelist", "file,http,https,tcp,tls,crypto,data",
                "-headers", headers_str,
                "-i", s["uri"],
            ])

        # Stream mapping
        if audios:
            cmd.extend(["-map", "0:v:0?"])
            for ai in range(len(audios)):
                cmd.extend(["-map", f"{ai + 1}:a:0?"])
        else:
            cmd.extend(["-map", "0:v:0?", "-map", "0:a?"])

        sub_offset = 1 + len(audios)
        for si in range(len(subs)):
            cmd.extend(["-map", f"{sub_offset + si}:s:0?"])

        # Metadata for each audio language & subtitle track
        for ai, a in enumerate(audios):
            lang = (a.get("language") or "und")[:3]
            title = a.get("name") or a.get("label") or lang
            cmd.extend([
                f"-metadata:s:a:{ai}", f"language={lang}",
                f"-metadata:s:a:{ai}", f"title={title}",
            ])
            if ai == 0:
                cmd.extend([f"-disposition:a:{ai}", "default"])
        for si, s in enumerate(subs):
            lang = (s.get("language") or "und")[:3]
            title = s.get("name") or s.get("label") or lang
            cmd.extend([
                f"-metadata:s:s:{si}", f"language={lang}",
                f"-metadata:s:s:{si}", f"title={title}",
            ])

        cmd.extend(["-c:v", "copy", "-c:a", "copy"])
        if subs:
            cmd.extend(["-c:s", "mov_text" if container == "mp4" else "srt"])
        if container == "mp4":
            cmd.extend(["-movflags", "+faststart"])
        cmd.append(out_path)

        dur_us = max(1.0, float(item.get("duration") or 0) * 1_000_000.0)
        base_bytes = self.downloaded_bytes
        item_start = monotonic()

        self._proc = await create_subprocess_exec(*cmd, stdout=PIPE, stderr=PIPE)
        stderr_buf = bytearray()

        async def _drain_err():
            while self._proc and self._proc.stderr:
                chunk = await self._proc.stderr.read(4096)
                if not chunk:
                    break
                stderr_buf.extend(chunk)

        err_task = bot_loop.create_task(_drain_err())
        cur_item_bytes = 0
        try:
            while self._proc.stdout:
                raw_line = await self._proc.stdout.readline()
                if not raw_line:
                    break
                if self._listener.is_cancelled:
                    self._proc.kill()
                    return False
                line = raw_line.decode("utf-8", errors="ignore").strip()
                if line.startswith("total_size="):
                    val = line.split("=", 1)[1].strip()
                    if val.isdigit():
                        cur_item_bytes = int(val)
                        self.downloaded_bytes = base_bytes + cur_item_bytes
                        dt = max(0.2, monotonic() - item_start)
                        self.speed = cur_item_bytes / dt
                elif line.startswith("out_time_us="):
                    val = line.split("=", 1)[1].strip()
                    if val.isdigit() and item.get("duration"):
                        frac = min(1.0, int(val) / dur_us)
                        self.progress_pct = ((idx + frac) / total) * 100.0
        finally:
            await err_task
        rc = await self._proc.wait()
        self._proc = None
        if rc != 0 or not os.path.isfile(out_path) or os.path.getsize(out_path) == 0:
            err_msg = stderr_buf.decode("utf-8", errors="ignore").strip()[-400:]
            raise RuntimeError(f"FFmpeg HLS download failed (rc={rc}): {err_msg or 'Unknown error'}")
        self.downloaded_bytes = base_bytes + os.path.getsize(out_path)
        self.progress_pct = ((idx + 1) / total) * 100.0
        return True

    async def start(self):
        path = f"{DOWNLOAD_DIR}{self._listener.mid}"
        os.makedirs(path, exist_ok=True)
        first_title = _safe_filename(self._items[0].get("title") or self._listener.name or "hls_video")
        if len(self._items) == 1:
            ext = (self._items[0].get("container") or "mkv").lower()
            self._listener.name = f"{first_title}.{ext}"
        else:
            self._listener.name = self._listener.name or f"{first_title} ({len(self._items)} files)"
        self._listener.size = self.total_bytes

        add_to_queue, event = await check_running_tasks(self._listener)
        if add_to_queue:
            async with task_dict_lock:
                task_dict[self._listener.mid] = QueueStatus(self._listener, self._gid, "dl")
            await self._listener.on_download_start()
            await send_status_message(self._listener.message)
            await event.wait()
            if self._listener.is_cancelled:
                return

        async with task_dict_lock:
            task_dict[self._listener.mid] = HlsStatus(self._listener, self, self._gid)

        if not add_to_queue:
            await self._listener.on_download_start()
            await send_status_message(self._listener.message)

        try:
            total = len(self._items)
            for idx, item in enumerate(self._items):
                if self._listener.is_cancelled:
                    return
                ext = (item.get("container") or "mkv").lower()
                base_name = _safe_filename(
                    self._listener.name.rsplit(".", 1)[0] if (total == 1 and self._listener.name) else item.get("title") or f"hls_{idx + 1}"
                )
                if total > 1 and not re.search(r"\d+$", base_name):
                    base_name = f"{base_name}_Part{idx + 1:02d}"
                out_path = os.path.join(path, f"{base_name}.{ext}")
                await self._download_item_ffmpeg(item, out_path, idx, total)

            if self._listener.is_cancelled:
                return
            self._listener.is_leech = True
            await self._listener.on_download_complete()
        except Exception as err:
            LOGGER.error(f"HLS download error: {err}", exc_info=True)
            if not self._listener.is_cancelled:
                await self._listener.on_download_error(str(err))


class HlsLeech(TaskListener):
    """TaskListener subclass for /hls: downloads, runs full bot processing, and uploads to Telegram."""

    def __init__(self, client, message):
        self.message = message
        self.client = client
        self.same_dir = {}
        self.bulk = []
        self.multi_tag = None
        self.options = ""
        super().__init__()
        self.is_leech = True
        self.is_ytdlp = False

    def parse_args(self, raw_text: str):
        parts = (raw_text or "").split("\n")[0].split(" ")
        args = {
            "-doc": False,
            "-med": False,
            "-mv": False,
            "-am": False,
            "-merge": False,
            "-tm": False,
            "-te": False,
            "-trim": "",
            "-nodump": False,
            "-sv": False,
            "-ss": False,
            "-hl": False,
            "-bt": False,
            "-ut": False,
            "-sp": 0,
            "-n": "",
            "-m": "",
            "-z": False,
            "-up": "",
            "-ud": "",
            "-t": "",
            "-ca": "",
            "-cv": "",
            "-ns": "",
            "-meta": "",
            "-tl": "",
            "-opt": {},
            "-ff": set(),
            "link": "",
        }
        arg_parser(parts[1:], args)
        self.name = args["-n"]
        self.up_dest = args["-up"]
        self.dump_dest = args["-ud"]
        self.track_manager = bool(args.get("-tm", False))
        self.folder_name = str(args.get("-m", "") or "").strip()
        self.compress = args.get("-z", False)
        _te_raw = args.get("-te", False)
        self.te_requested = bool(_te_raw)
        if isinstance(_te_raw, str) and _te_raw.strip().lower() in {"audio", "subs", "video", "all"}:
            self.te_extract_kinds = [_te_raw.strip().lower()]
        else:
            self.te_extract_kinds = []
        self.trim_arg = str(args.get("-trim", "") or "").strip()
        self.no_dump = bool(args.get("-nodump", False))
        self.merge_videos = bool(args.get("-mv", False))
        if args.get("-am") or args.get("-merge"):
            self.auto_merge = True
            self.merge_mode = self.user_dict.get("AUTO_MERGE_MODE", "normal")
        self.thumb = args["-t"]
        self.split_size = args["-sp"]
        self.sample_video = args["-sv"]
        self.screen_shots = args["-ss"]
        self.convert_audio = args["-ca"]
        self.convert_video = args["-cv"]
        self.name_sub = args["-ns"]
        self.hybrid_leech = args["-hl"]
        self.thumbnail_layout = args["-tl"]
        self.as_doc = args["-doc"]
        self.as_med = args["-med"]
        self.bot_trans = args["-bt"]
        self.user_trans = args["-ut"]
        self.ffmpeg_cmds = args["-ff"]
        if meta := args.get("-meta"):
            self.metadata_dict = self.metadata_processor.merge_dicts(
                self.default_metadata_dict, self.metadata_processor.parse_string(meta)
            )
        self.link = args["link"] or ""
        if not self.link and self.message.reply_to_message:
            rtxt = self.message.reply_to_message.text or self.message.reply_to_message.caption or ""
            urls = expand_url_ranges(rtxt)
            if urls:
                self.link = rtxt.strip()


def _build_tg_hls_buttons(mid: int, token: str, session_obj: dict):
    streams = session_obj.get("streams") or []
    active_idx = session_obj.get("active_idx", 0)
    v_idx = session_obj.get("v_idx", 0)
    a_idxs = session_obj.get("a_idxs", set())
    s_idxs = session_obj.get("s_idxs", set())
    container = session_obj.get("container", "mkv")
    st = streams[active_idx] if streams else {}
    variants = st.get("variants") or []
    audios = st.get("audio_tracks") or []
    subs = st.get("subtitles") or []

    buttons = ButtonMaker()
    web_url = _hls_web_url(mid, token)
    if web_url:
        buttons.url_button("🌐 Open HLS Browser (Address Bar)", web_url, "header")

    # Video qualities
    for i, v in enumerate(variants[:6]):
        mark = "✅ " if i == v_idx else ""
        buttons.data_button(f"{mark}{v.get('quality', 'Auto')}", f"hls q {mid} {i}")

    # Audio languages
    for i, a in enumerate(audios[:6]):
        mark = "🔊 " if i in a_idxs else "🔇 "
        buttons.data_button(f"{mark}{a.get('label', 'Audio')[:18]}", f"hls a {mid} {i}")

    # Subtitles
    for i, s in enumerate(subs[:4]):
        mark = "💬 " if i in s_idxs else "▫️ "
        buttons.data_button(f"{mark}{s.get('label', 'Sub')[:16]}", f"hls s {mid} {i}")

    if len(streams) > 1:
        buttons.data_button("⬅️ Prev Stream", f"hls st {mid} -1")
        buttons.data_button("Next Stream ➡️", f"hls st {mid} 1")

    buttons.data_button(
        f"📁 Format: {container.upper()}", f"hls fmt {mid}", "footer"
    )
    buttons.data_button("⬇️ Start Download", f"hls go {mid}", "footer")
    buttons.data_button("✖ Cancel", f"hls cancel {mid}", "footer")
    return buttons.build_menu(2)


async def _poll_web_hls_session(mid: int, token: str, session_obj: dict, timeout: int = 1800):
    """Poll session JSON so clicking Start Download in the Web Address Bar starts the Telegram task."""
    deadline = monotonic() + timeout
    relay_status = None
    while monotonic() < deadline:
        if session_obj.get("done"):
            return
        data = _read_hls_session(mid, token)
        if data:
            st = data.get("status")
            if st == "browser_downloading":
                from .m3u8_dl import M3U8BrowserRelayStatus, _M3U8BrowserRelayTask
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
                from .m3u8_dl import _launch_browser_uploaded_m3u8
                session_obj["done"] = True
                _ACTIVE_HLS_SESSIONS.pop(str(mid), None)
                await _launch_browser_uploaded_m3u8(session_obj, data)
                return
            if st == "start" and data.get("selected_items"):
                session_obj["done"] = True
                _ACTIVE_HLS_SESSIONS.pop(str(mid), None)
                _cleanup_hls_session_files(mid, token)
                items = data["selected_items"]
                await _launch_hls_download(session_obj, items)
                return
            if st == "cancelled":
                session_obj["done"] = True
                _ACTIVE_HLS_SESSIONS.pop(str(mid), None)
                _cleanup_hls_session_files(mid, token)
                if session_obj.get("msg"):
                    await edit_message(session_obj["msg"], "✖ HLS session cancelled.")
                return
        await sleep(1.0)
    if not session_obj.get("done"):
        session_obj["done"] = True
        _ACTIVE_HLS_SESSIONS.pop(str(mid), None)
        _cleanup_hls_session_files(mid, token)
        if session_obj.get("msg"):
            await edit_message(session_obj["msg"], "⏱ HLS session timed out.")


async def _launch_hls_download(session_obj: dict, items: list[dict]):
    listener: HlsLeech = session_obj["listener"]
    msg = session_obj.get("msg")
    first = items[0]
    var = first.get("variant") or {}
    auds = ", ".join(a.get("label", "") for a in (first.get("audios") or [])) or "Embedded Default"
    subs = ", ".join(s.get("label", "") for s in (first.get("subtitles") or [])) or "None"
    summary = (
        f"<b>🚀 Starting HLS Download &amp; Telegram Upload</b>\n"
        f"<b>📄 Title:</b> <code>{_hesc(first.get('title') or 'HLS Video')}</code>\n"
        f"<b>📡 Streams:</b> <code>{len(items)}</code> | <b>📺 Quality:</b> <code>{_hesc(var.get('quality', 'Best'))}</code>\n"
        f"<b>🔊 Audio:</b> <code>{_hesc(auds[:160])}</code>\n"
        f"<b>💬 Subtitles:</b> <code>{_hesc(subs[:160])}</code>\n"
        f"<b>⏱ Duration:</b> <code>{_hesc(first.get('duration_text', 'Unknown'))}</code> | <b>📦 Est. Size:</b> <code>{_hesc(var.get('est_size', 'Unknown'))}</code>"
    )
    if msg:
        await edit_message(msg, summary)
    helper = HlsDownloadHelper(listener, items)
    await helper.start()


@new_task
async def hls_leech(client, message):
    """Authorized /hls command entry point (supports CMD_SUFFIX)."""
    listener = HlsLeech(client, message)
    listener.parse_args(message.text or message.caption or "")
    listener.is_leech = True
    await listener.before_start()
    listener.is_leech = True

    check_msg, check_button = await pre_task_check(message)
    if check_msg:
        await send_message(message, check_msg, check_button)
        return

    mid = message.id
    token = token_hex(8)
    web_url = _hls_web_url(mid, token)
    initial_url = listener.link.strip()

    payload = {
        "mid": str(mid),
        "user_id": str(listener.user_id),
        "token": token,
        "initial_url": initial_url,
        "streams": [],
        "selected_items": [],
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
        "streams": [],
        "active_idx": 0,
        "v_idx": 0,
        "a_idxs": set(),
        "s_idxs": set(),
        "container": "mkv",
        "msg": None,
        "done": False,
    }
    _ACTIVE_HLS_SESSIONS[str(mid)] = session_obj

    if not initial_url:
        buttons = ButtonMaker()
        if web_url:
            buttons.url_button("🌐 Open HLS Browser (Address Bar)", web_url)
        buttons.data_button("✖ Cancel", f"hls cancel {mid}")
        text = (
            "<b>🌐 LAMBU HLS Browser &amp; 1DM+ Sniffer</b>\n\n"
            + (
                "Tap <b>Open HLS Browser</b> below, paste your webpage URL, direct <code>.m3u8</code>, or range link "
                "(e.g. <code>ep[01-12]</code>) in the address bar, preview <b>Quality, Languages, Subtitles &amp; Size</b>, "
                "then tap <b>Download &amp; Upload to Telegram</b>!"
                if web_url
                else "Send <code>/hls &lt;webpage_or_m3u8_url&gt;</code> (or range like <code>ep[1-12]</code>) to sniff qualities, languages, and start downloading!"
            )
        )
        session_obj["msg"] = await send_message(message, text, buttons.build_menu(1))
        bot_loop.create_task(_poll_web_hls_session(mid, token, session_obj))
        return

    # URL provided directly — sniff immediately AND expose Web Address Bar button
    status_msg = await send_message(
        message,
        "<b>🔍 Sniffing HLS streams, qualities, audio languages &amp; subtitles...</b>",
    )
    session_obj["msg"] = status_msg
    bot_loop.create_task(_poll_web_hls_session(mid, token, session_obj))

    res = await extract_hls_batch(initial_url)
    streams = res.get("streams") or []
    if not streams:
        buttons = ButtonMaker()
        if web_url:
            buttons.url_button("🌐 Open HLS Browser (Custom Headers)", web_url)
        buttons.data_button("✖ Cancel", f"hls cancel {mid}")
        await edit_message(
            status_msg,
            f"<b>⚠️ No direct HLS stream detected automatically.</b>\n"
            f"<code>{_hesc(res.get('error') or 'Try pasting with custom Referer/Cookie in the HLS Browser.')}</code>",
            buttons.build_menu(1),
        )
        return

    session_obj["streams"] = streams
    session_obj["a_idxs"] = set(range(len(streams[0].get("audio_tracks") or [])))
    session_obj["s_idxs"] = set(range(len(streams[0].get("subtitles") or [])))
    payload["streams"] = streams
    _write_hls_session(mid, token, payload)

    card = _format_1dm_details_card(
        streams, 0, 0, session_obj["a_idxs"], session_obj["s_idxs"], session_obj["container"]
    )
    markup = _build_tg_hls_buttons(mid, token, session_obj)
    await edit_message(status_msg, card, markup)


@new_task
async def hls_callback(_, query):
    data = query.data.split()
    if len(data) < 3:
        await query.answer()
        return
    action = data[1]
    mid_str = data[2]
    session_obj = _ACTIVE_HLS_SESSIONS.get(mid_str)
    if not session_obj or session_obj.get("done"):
        await query.answer("HLS session expired.", show_alert=True)
        return
    if query.from_user.id != session_obj["user_id"]:
        await query.answer("This HLS session belongs to another user.", show_alert=True)
        return

    mid = session_obj["mid"]
    token = session_obj["token"]
    streams = session_obj.get("streams") or []

    if action == "cancel":
        session_obj["done"] = True
        _ACTIVE_HLS_SESSIONS.pop(mid_str, None)
        _cleanup_hls_session_files(mid, token)
        await query.answer("Cancelled")
        await edit_message(query.message, "✖ HLS session cancelled.")
        return

    if not streams:
        await query.answer("No extracted streams yet. Use the HLS Browser!", show_alert=True)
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
        await query.answer("Audio selection updated")
    elif action == "s" and len(data) >= 4:
        idx = int(data[3])
        if idx in session_obj["s_idxs"]:
            session_obj["s_idxs"].discard(idx)
        else:
            session_obj["s_idxs"].add(idx)
        await query.answer("Subtitle selection updated")
    elif action == "st" and len(data) >= 4:
        delta = int(data[3])
        new_idx = (session_obj["active_idx"] + delta) % len(streams)
        session_obj["active_idx"] = new_idx
        session_obj["v_idx"] = 0
        session_obj["a_idxs"] = set(range(len(streams[new_idx].get("audio_tracks") or [])))
        session_obj["s_idxs"] = set(range(len(streams[new_idx].get("subtitles") or [])))
        await query.answer(f"Stream #{new_idx + 1}")
    elif action == "fmt":
        session_obj["container"] = "mp4" if session_obj["container"] == "mkv" else "mkv"
        await query.answer(f"Container: {session_obj['container'].upper()}")
    elif action == "go":
        session_obj["done"] = True
        _ACTIVE_HLS_SESSIONS.pop(mid_str, None)
        await query.answer("Starting download...")
        active_idx = session_obj["active_idx"]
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
                "title": st.get("title") or f"hls_{s_idx + 1}",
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
                "headers": st.get("headers") or {},
                "container": session_obj["container"],
            })
        await _launch_hls_download(session_obj, items)
        return

    card = _format_1dm_details_card(
        streams,
        session_obj["active_idx"],
        session_obj["v_idx"],
        session_obj["a_idxs"],
        session_obj["s_idxs"],
        session_obj["container"],
    )
    markup = _build_tg_hls_buttons(mid, token, session_obj)
    await edit_message(query.message, card, markup)
