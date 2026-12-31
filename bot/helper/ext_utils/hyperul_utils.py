from asyncio import CancelledError, create_task, gather, sleep, wait_for
from collections import deque

from PIL import Image
from pyrogram import StopTransmission
from pyrogram.enums import ParseMode
from pyrogram.errors import FloodWait, PhotoInvalidDimensions, RPCError
from pyrogram.types import ReplyParameters

try:
    from pyrogram.errors import FloodPremiumWait
except ImportError:
    FloodPremiumWait = FloodWait

from inspect import signature
from os import path as ospath
from time import monotonic, time as _wall_now
from aiofiles.os import path as aiopath, remove

try:
    from pyrogram.raw.types import DocumentAttributeFilename
except ImportError:
    DocumentAttributeFilename = None

from ... import LOGGER
from ...core.config_manager import Config
from ...core.tg_client import BOT_MAX_BYTES, TgClient
from ..telegram_helper.tg_transfer import HypertgTransfer
from ..ext_utils.media_utils import (
    get_audio_thumbnail,
    get_document_type,
    get_media_info,
    get_multiple_frames_thumbnail,
    get_video_thumbnail,
)
from ..ext_utils.bot_utils import parse_dest
from ..ext_utils.flood_guard import note_floodwait, wait_if_needed
from ..ext_utils.tmdb_utils import get_auto_cover, get_auto_thumbnail, user_lang


class HypertgUpload(HypertgTransfer):
    def __init__(self, obj):
        super().__init__(obj)
        self._up_file = ""
        self._file_progress = {}
        self._done_flag = {"ok": False}
        self._meter = {"t": monotonic(), "b": 0, "speed": 0.0}
        self._speed_samples = deque(maxlen=64)
        self._upload_begin_ts = 0.0
        self._last_edit = 0.0

    @staticmethod
    def _cap_send_name(name: str, max_len: int = 240) -> str:
        if len(name) <= max_len:
            return name
        stem, ext = ospath.splitext(name)
        if len(ext) >= max_len:
            return name[:max_len]
        return f"{stem[: max_len - len(ext)]}{ext}"

    async def _get_upload_client_for_part(self, file_path: str):
        """Choose the upload identity per part. >2 GB requires the configured user/premium session."""
        part_size = ospath.getsize(file_path)
        if part_size > BOT_MAX_BYTES:
            if TgClient.user is None or not getattr(TgClient, "IS_PREMIUM_USER", False):
                raise RuntimeError(
                    "Part exceeds 2 GiB (BOT_MAX_BYTES); a Telegram Premium USER_SESSION_STRING is required."
                )
            return TgClient.user, True
        return TgClient.bot, False

    async def _progress(self, current, total_bytes, file_path):
        if self._done_flag.get("ok"):
            return
        if self._listener.is_cancelled and StopTransmission is not None:
            raise StopTransmission()  # only reliable way to abort cbgram transfer

        # Start the speed clock on the first real byte so status does not
        # average in session warm-up / caption / thumb prep as "slow upload".
        if not getattr(self._obj, "_speed_clock_started", False) and current > 0:
            self._obj._start_time = _wall_now()
            self._obj._speed_clock_started = True
        now = monotonic()
        if current == 0:
            self._upload_begin_ts = now
            self._speed_samples.clear()
            self._speed_samples.append((now, 0))
            return
        if not self._speed_samples:
            base_t = self._upload_begin_ts if self._upload_begin_ts > 0 else now
            self._speed_samples.append((base_t, 0))

        self._speed_samples.append((now, current))
        # Clean 3.0s sliding window prevents artificial first-tick spikes and descending decay
        while len(self._speed_samples) > 2 and (now - self._speed_samples[0][0]) > 3.0:
            self._speed_samples.popleft()
        t0, b0 = self._speed_samples[0]
        dt = now - t0
        db = current - b0
        if db > 0 and dt >= 0.1:
            live_speed = db / dt
            self._meter["speed"] = live_speed
            self._meter["t"], self._meter["b"] = now, current
            speed_map = getattr(self._obj, "_speed_map", None)
            if isinstance(speed_map, dict):
                speed_map[file_path] = live_speed
                self._obj._instant_speed = sum(speed_map.values())
            else:
                self._obj._instant_speed = live_speed

        # Update processed bytes immediately on first tick or every >= 0.1s
        self._last_edit = now

        self._file_progress[file_path] = current
        prog_map = getattr(self._obj, "_file_progress_map", None)
        if isinstance(prog_map, dict):
            prog_map[file_path] = current
            self._obj._processed_bytes = sum(prog_map.values())
        else:
            self._obj._processed_bytes = sum(self._file_progress.values())

    async def upload(
        self,
        file_path,
        cap_mono,
        reply_target,
        reply_msg_id,
        force_document=False,
        user_thumb=None,
        user_session=False,
    ):
        self._cancel.clear()
        self._up_file = ospath.basename(file_path)
        if not await aiopath.isfile(file_path):
            raise FileNotFoundError(f'[Errno 2] No such file or directory: {file_path!r}')

        is_video, is_audio, is_image = await get_document_type(file_path)

        thumb = user_thumb if user_thumb and user_thumb != "none" else None
        hd_cover = getattr(self._obj, "_hd_thumb", None)
        if hd_cover and not await aiopath.isfile(hd_cover):
            hd_cover = None

        if not is_image and thumb is None:
            file_name = ospath.splitext(self._up_file)[0]
            base_path = getattr(self._obj, "_path", "")
            thumb_path = f"{base_path}/yt-dlp-thumb/{file_name}.jpg"
            if await aiopath.isfile(thumb_path):
                thumb = thumb_path
            elif await aiopath.isfile(thumb_path.replace("/yt-dlp-thumb", "")):
                thumb = thumb_path.replace("/yt-dlp-thumb", "")
            elif is_audio and not is_video:
                thumb = await get_audio_thumbnail(file_path)

        duration = 0
        width = 480
        height = 320
        artist = ""
        title = ""

        async def _fetch_auto_thumb():
            user_dict = self._listener.user_dict or {}
            mode = str(user_dict.get("THUMBNAIL_MODE") or "").strip().lower()
            auto_on = user_dict.get("AUTO_THUMBNAIL")
            if auto_on is None:
                auto_on = getattr(Config, "AUTO_THUMBNAIL", True)
            if mode not in ("auto", "random", "") or not auto_on:
                return None, hd_cover
            try:
                from ..ext_utils.media_utils import format_tg_thumbnail
                from ..ext_utils.bot_utils import sync_to_async

                u_lang = user_lang(
                    getattr(self._listener, "user", None)
                    or getattr(getattr(self._listener, "message", None), "from_user", None)
                )
                t_res = await wait_for(
                    get_auto_thumbnail(
                        self._up_file or self._listener.name or file_path,
                        force_document or self._listener.as_doc,
                        u_lang,
                    ),
                    timeout=15.0,
                )
                cov = hd_cover
                if not cov and t_res:
                    auto_cov = get_auto_cover(t_res)
                    if auto_cov and await aiopath.isfile(auto_cov):
                        cov = auto_cov
                if t_res and await aiopath.isfile(t_res) and ospath.basename(t_res) != "auto_thumb.jpg":
                    formatted = await sync_to_async(
                        format_tg_thumbnail, t_res, None, True
                    )
                    if formatted and await aiopath.isfile(formatted):
                        t_res = formatted
                return t_res, cov
            except Exception as e:
                LOGGER.debug(f"Auto thumbnail skipped: {e}")
                return None, hd_cover

        need_auto_thumb = not is_image and thumb is None and user_thumb not in ("none",)
        _mi_cache = getattr(self._obj, "_media_info_cache", {})
        _cached_mi = _mi_cache.get(ospath.abspath(file_path)) or _mi_cache.get(self._up_file)

        if (
            force_document
            or self._listener.as_doc
            or (not is_video and not is_audio and not is_image)
        ):
            key = "documents"
            if need_auto_thumb:
                thumb, hd_cover = await _fetch_auto_thumb()
            if is_video and thumb is None:
                thumb = await get_video_thumbnail(file_path, None)
        elif is_video:
            key = "videos"
            if need_auto_thumb and not _cached_mi:
                (thumb, hd_cover), mi_res = await gather(
                    _fetch_auto_thumb(),
                    get_media_info(file_path),
                )
                duration = mi_res[0]
            else:
                if need_auto_thumb:
                    thumb, hd_cover = await _fetch_auto_thumb()
                duration = _cached_mi[0] if _cached_mi else (await get_media_info(file_path))[0]
            if thumb is None and self._listener.thumbnail_layout:
                thumb = await get_multiple_frames_thumbnail(
                    file_path,
                    self._listener.thumbnail_layout,
                    self._listener.screen_shots,
                )
            if thumb is None:
                thumb = await get_video_thumbnail(file_path, duration)
            if thumb is not None and thumb != "none":
                try:
                    with Image.open(thumb) as img:
                        width, height = img.size
                except Exception as img_err:
                    LOGGER.warning(f"Invalid thumbnail '{thumb}', falling back to video frame: {img_err}")
                    thumb = await get_video_thumbnail(file_path, duration)
                    if thumb is not None and thumb != "none":
                        try:
                            with Image.open(thumb) as img:
                                width, height = img.size
                        except Exception:
                            thumb = None
        elif is_audio:
            key = "audios"
            _mi_audio = await get_media_info(file_path)
            duration, artist, title = (_mi_audio + (0, None, None))[:3]
        else:
            key = "photos"

        if thumb == "none":
            thumb = None

        up_size = ospath.getsize(file_path)
        hyper_user_only = False

        if getattr(self._listener, "merge_dump_exclusive", False) and self._listener.up_dest:
            # Merge dump(s) configured: upload directly to merged dump (skip normal LEECH_LOG_CHAT).
            upload_chat_id = self._listener.up_dest
            thread_id = self._listener.chat_thread_id
        elif Config.LEECH_LOG_CHAT and not getattr(self._listener, "merge_dump_exclusive", False):
            # Bot settings dump is always the primary staging destination;
            # bot then copies sequentially to User PM and all user/additional dumps.
            upload_chat_id, thread_id = parse_dest(Config.LEECH_LOG_CHAT)
        elif self._listener.up_dest:
            upload_chat_id = self._listener.up_dest
            thread_id = self._listener.chat_thread_id
        elif getattr(self._listener, "leech_dests", None):
            # If the primary field is empty, use the first configured dump
            # from Bot Settings / User Settings as the initial upload target.
            # Remaining destinations are copied after the Bot PM delivery.
            first_dump = self._listener.leech_dests[0]
            if isinstance(first_dump, (tuple, list)):
                upload_chat_id, thread_id = first_dump[0], (first_dump[1] if len(first_dump) > 1 else None)
            else:
                upload_chat_id, thread_id = parse_dest(first_dump)
        else:
            # No dump configured: deliver directly to the user's Bot PM.
            upload_chat_id, thread_id = self._listener.user_id, None

        is_private_dm_target = (
            upload_chat_id == self._listener.user_id
            or (isinstance(upload_chat_id, int) and upload_chat_id > 0)
        )

        await TgClient.ensure_user_client()
        _, part_needs_user = await self._get_upload_client_for_part(file_path)
        # Primary upload to leech_chat / leech_dump_chats must use USER_SESSION_STRING
        # whenever configured; Private PM delivery always uses bot session only.
        if is_private_dm_target:
            user_session = False
            use_hyper = False
            hyper_user_only = False
        elif part_needs_user or (TgClient.user is not None and self._listener.transmission_mode == "user"):
            user_session = True
            has_user_helpers = bool(TgClient.helper_users)
            use_hyper = bool(getattr(Config, "USE_HYPER", True) and has_user_helpers)
            hyper_user_only = True
        elif TgClient.user is not None and (
            self._listener.transmission_mode == "both"
            or bool(Config.LEECH_LOG_CHAT)
            or bool(getattr(self._listener, "leech_dests", None))
        ):
            # <= 2 GiB file: distribute across all configured helper bots/users via USE_HYPER
            # instead of bottlenecking every file onto a single user session.
            user_session = True
            use_hyper = bool(getattr(Config, "USE_HYPER", True) and self.num_clients > 1)
            hyper_user_only = False
        else:
            user_session = False
            use_hyper = bool(
                getattr(Config, "USE_HYPER", True)
                and self.num_clients > 0
                and not part_needs_user
            )

        now_ts = monotonic()
        self._done_flag = {"ok": False}
        self._meter = {"t": now_ts, "b": 0, "speed": 0.0}
        self._speed_samples = deque([(now_ts, 0)], maxlen=64)
        self._upload_begin_ts = now_ts
        self._last_edit = 0.0
        try:
            if use_hyper:
                hyper_rply = (
                    reply_msg_id if upload_chat_id == reply_target.chat.id else None
                )
                try:
                    sent = await self._hyper_send(
                        file_path,
                        key,
                        thumb,
                        cap_mono,
                        upload_chat_id,
                        hyper_rply,
                        thread_id,
                        duration=duration,
                        width=width,
                        height=height,
                        artist=artist,
                        title=title,
                        hd_cover=hd_cover,
                        user_only=hyper_user_only,
                    )
                except Exception as hyper_err:
                    LOGGER.warning(
                        f"HypertgUL helper upload to {upload_chat_id} failed ({hyper_err}); falling back to direct send"
                    )
                    sent = await self._direct_send(
                        file_path,
                        key,
                        thumb,
                        cap_mono,
                        upload_chat_id,
                        hyper_rply,
                        thread_id,
                        duration=duration,
                        width=width,
                        height=height,
                        artist=artist,
                        title=title,
                        hd_cover=hd_cover,
                        user_session=user_session or (up_size > BOT_MAX_BYTES),
                    )
            else:
                direct_rply = (
                    reply_msg_id if upload_chat_id == reply_target.chat.id else None
                )
                sent = await self._direct_send(
                    file_path,
                    key,
                    thumb,
                    cap_mono,
                    upload_chat_id,
                    direct_rply,
                    thread_id,
                    duration=duration,
                    width=width,
                    height=height,
                    artist=artist,
                    title=title,
                    hd_cover=hd_cover,
                    user_session=user_session,
                )

            # Ensure final progress reflects 100% of file bytes
            self._file_progress[file_path] = up_size
            prog_map = getattr(self._obj, "_file_progress_map", None)
            if isinstance(prog_map, dict):
                prog_map[file_path] = up_size
                self._obj._processed_bytes = sum(prog_map.values())
            else:
                self._obj._processed_bytes = sum(self._file_progress.values())
            LOGGER.info(f"HypertgUL uploaded {self._up_file}")
            return sent

        except StopTransmission:
            LOGGER.warning(f"HypertgUL cancelled {self._up_file}")
            raise
        except Exception as e:
            LOGGER.error(f"HypertgUL fail {self._up_file}: {type(e).__name__}: {e}")
            raise
        finally:
            self._done_flag["ok"] = True
            speed_map = getattr(self._obj, "_speed_map", None)
            if isinstance(speed_map, dict):
                speed_map.pop(file_path, None)
                self._obj._instant_speed = sum(speed_map.values()) if speed_map else 0.0
            if user_thumb is None and thumb is not None and "thumbnails/" not in str(thumb) and await aiopath.exists(thumb):
                try:
                    await remove(thumb)
                except Exception:
                    pass

    @staticmethod
    def _safe_caption(cap):
        if not cap or len(cap) <= 1024:
            return cap
        return cap[:1020] + "..."

    @staticmethod
    async def _reset_media_sessions(client):
        if client is None:
            return
        media_sessions = getattr(client, "media_sessions", None)
        if isinstance(media_sessions, dict) and media_sessions:
            for sess in list(media_sessions.values()):
                try:
                    await sess.stop()
                except Exception:
                    pass
            media_sessions.clear()

    @staticmethod
    def _is_transient_rpc_error(err: Exception) -> bool:
        up = str(err).upper()
        code = getattr(err, "CODE", None)
        if code in (-500, 500, 502, 503, 504, -503):
            return True
        return any(
            tok in up
            for tok in (
                "NO WORKERS",
                "NO_WORKERS",
                "WORKERS RUNNING",
                "RESTARTING ITS WORKERS",
                "-500",
                "-503",
                "TIMEOUT",
                "TIMED OUT",
                "INTERNAL",
                "500",
                "502",
                "503",
                "504",
                "SERVICE_UNAVAILABLE",
                "WORKER_BUSY",
                "RPC_CALL_FAIL",
                "INTERDC",
                "FILE_PART",
                "CONNECTION",
                "RESET",
                "BROKEN PIPE",
                "EOF",
                "SOCKET",
                "NETWORK",
                "BAD_MSG",
            )
        )

    async def _send_with_retry(self, send_func, **kwargs):
        if kwargs.get("caption"):
            kwargs["caption"] = self._safe_caption(kwargs["caption"])
        owner = getattr(send_func, "__self__", None)
        acct_key = f"ul_{id(owner)}" if owner is not None else "ul"
        transient_attempts = 0
        max_attempts = 7
        stall_timeout = 90.0
        has_progress = "progress" in kwargs
        file_key = (kwargs.get("progress_args") or (None,))[0]

        while True:
            if self._listener.is_cancelled:
                raise StopTransmission()
            await wait_if_needed(acct_key)
            if transient_attempts > 0 and file_key:
                self._file_progress[file_key] = 0
                prog_map = getattr(self._obj, "_file_progress_map", None)
                if isinstance(prog_map, dict):
                    prog_map[file_key] = 0
                self._last_edit = monotonic()
            try:
                if not has_progress:
                    return await send_func(**kwargs)
                # Run send with a 90s no-progress stall watchdog so halfway-frozen sockets auto-recover
                self._last_edit = monotonic()
                send_task = create_task(send_func(**kwargs))
                try:
                    while not send_task.done():
                        await sleep(2.0)
                        if send_task.done():
                            break
                        if self._listener.is_cancelled:
                            send_task.cancel()
                            raise StopTransmission()
                        idle_for = monotonic() - (self._last_edit or monotonic())
                        if idle_for > stall_timeout:
                            LOGGER.warning(
                                f"HypertgUL stalled for {idle_for:.0f}s on {self._up_file}; resetting media session and retrying"
                            )
                            send_task.cancel()
                            try:
                                await send_task
                            except (CancelledError, Exception):
                                pass
                            raise TimeoutError(f"Upload stalled with no progress for {idle_for:.0f}s")
                    return await send_task
                finally:
                    if not send_task.done():
                        send_task.cancel()
            except (FloodWait, FloodPremiumWait) as f:
                val = getattr(f, "value", 5)
                LOGGER.warning(f"HypertgUL flood {val}s on {self._up_file}")
                await note_floodwait(val, account=acct_key)
                await sleep(min(max(int(val) + 1, 1), 300))
            except (FileNotFoundError, StopTransmission):
                raise
            except (TimeoutError, ConnectionError, OSError, RPCError) as net_err:
                if isinstance(net_err, RPCError) and not self._is_transient_rpc_error(net_err):
                    raise
                transient_attempts += 1
                if transient_attempts >= max_attempts or self._listener.is_cancelled:
                    raise
                LOGGER.warning(
                    f"HypertgUL transient error on {self._up_file} (attempt {transient_attempts}/{max_attempts}): {net_err}"
                )
                await self._reset_media_sessions(owner)
                is_no_workers = (
                    "NO WORKERS" in str(net_err).upper()
                    or "RESTARTING ITS WORKERS" in str(net_err).upper()
                    or getattr(net_err, "CODE", None) == -500
                )
                wait_sec = min(6 * transient_attempts, 30) if is_no_workers else min(3 * transient_attempts, 15)
                await sleep(wait_sec)

    async def _try_send(self, key, client, kwargs):
        try:
            if key == "videos":
                return await self._send_with_retry(client.send_video, **kwargs)
            elif key == "audios":
                return await self._send_with_retry(client.send_audio, **kwargs)
            elif key == "photos":
                return await self._send_with_retry(client.send_photo, **kwargs)
            else:
                return await self._send_with_retry(client.send_document, **kwargs)
        except PhotoInvalidDimensions:
            kwargs.pop("thumb", None)
            kwargs.pop("video_cover", None)
            try:
                if key == "videos":
                    return await self._send_with_retry(client.send_video, **kwargs)
                elif key == "audios":
                    return await self._send_with_retry(client.send_audio, **kwargs)
                elif key == "photos":
                    return await self._send_with_retry(client.send_photo, **kwargs)
                else:
                    return await self._send_with_retry(client.send_document, **kwargs)
            except Exception:
                if key in ("photos", "videos", "audios"):
                    doc_kwargs = dict(kwargs)
                    media_path = (
                        doc_kwargs.pop("photo", None)
                        or doc_kwargs.pop("video", None)
                        or doc_kwargs.pop("audio", None)
                    )
                    for k in ("duration", "width", "height", "performer", "title", "video_cover"):
                        doc_kwargs.pop(k, None)
                    if media_path:
                        doc_name = self._cap_send_name(ospath.basename(media_path), 240)
                        doc_kwargs["document"] = media_path
                        doc_kwargs.setdefault("file_name", doc_name)
                        if (
                            DocumentAttributeFilename is not None
                            and "attributes" in signature(client.send_document).parameters
                        ):
                            doc_kwargs.setdefault("attributes", [DocumentAttributeFilename(file_name=doc_name)])
                        return await self._send_with_retry(client.send_document, **doc_kwargs)
                raise
        except TypeError as t_err:
            # Strip any unsupported optional media kwargs (e.g. video_cover / cover / file_name / attributes) and retry
            cleaned = False
            for opt_k in ("video_cover", "cover", "attributes", "file_name"):
                if opt_k in kwargs and opt_k in str(t_err):
                    kwargs.pop(opt_k, None)
                    cleaned = True
            if cleaned:
                return await self._try_send(key, client, kwargs)
            raise
        except Exception as err:
            err_up = str(err).upper()
            if any(tok in err_up for tok in ("REPLY_MESSAGE_NOT_FOUND", "MESSAGE_ID_INVALID", "TOPIC_CLOSED", "TOPIC_DELETED")) and (
                "reply_parameters" in kwargs or "message_thread_id" in kwargs
            ):
                kwargs.pop("reply_parameters", None)
                kwargs.pop("message_thread_id", None)
                return await self._try_send(key, client, kwargs)
            if any(tok in err_up for tok in ("PARSE", "ENTITY", "CAN'T PARSE")) and "parse_mode" in kwargs:
                kwargs.pop("parse_mode", None)
                return await self._try_send(key, client, kwargs)
            if key in ("photos", "videos", "audios") and any(
                tok in err_up
                for tok in ("IMAGE_PROCESS_FAILED", "PHOTO_EXT_INVALID", "VIDEO_CONTENT_TYPE_INVALID", "PHOTO_INVALID")
            ):
                LOGGER.warning(f"Media send failed ({err}) for {self._up_file}; falling back to send_document")
                doc_kwargs = dict(kwargs)
                media_path = (
                    doc_kwargs.pop("photo", None)
                    or doc_kwargs.pop("video", None)
                    or doc_kwargs.pop("audio", None)
                )
                for k in ("duration", "width", "height", "performer", "title", "video_cover", "thumb"):
                    doc_kwargs.pop(k, None)
                if media_path:
                    doc_name = self._cap_send_name(ospath.basename(media_path), 240)
                    doc_kwargs["document"] = media_path
                    doc_kwargs.setdefault("file_name", doc_name)
                    if (
                        DocumentAttributeFilename is not None
                        and "attributes" in signature(client.send_document).parameters
                    ):
                        doc_kwargs.setdefault("attributes", [DocumentAttributeFilename(file_name=doc_name)])
                    return await self._send_with_retry(client.send_document, **doc_kwargs)
            raise

    async def _upload_via_bot_bridge(
        self,
        key,
        user_client,
        kwargs,
        target_chat_id,
        reply_msg_id=None,
        thread_id=None,
    ):
        """Stage >2 GiB upload from user_client to TgClient.bot, then copy to target_chat_id via TgClient.bot."""
        bot_uname = TgClient.BNAME or getattr(TgClient.bot.me, "username", "")
        bot_peer = f"@{str(bot_uname).lstrip('@')}"
        user_me = getattr(user_client, "me", None) or await user_client.get_me()
        user_uid = user_me.id

        anchor = None
        try:
            anchor = await TgClient.bot.send_message(
                chat_id=user_uid, text="⏳", disable_notification=True
            )
        except Exception:
            try:
                s_msg = await user_client.send_message(bot_peer, "/start")
                await sleep(0.5)
                await s_msg.delete()
                anchor = await TgClient.bot.send_message(
                    chat_id=user_uid, text="⏳", disable_notification=True
                )
            except Exception:
                anchor = None

        tag = f"__wzbridge_{id(self)}_{int(ospath.getsize(kwargs.get('video') or kwargs.get('document') or kwargs.get('audio') or kwargs.get('photo')))}__"
        stage_kwargs = dict(kwargs)
        stage_kwargs["chat_id"] = bot_peer
        stage_kwargs["caption"] = tag
        stage_kwargs.pop("reply_parameters", None)
        stage_kwargs.pop("message_thread_id", None)

        staged_user_msg = None
        bot_view_msg = None
        try:
            staged_user_msg = await self._try_send(key, user_client, stage_kwargs)
            if anchor is not None:
                probe_ids = list(range(anchor.id + 1, anchor.id + 30))
                for _ in range(4):
                    try:
                        cands = await TgClient.bot.get_messages(
                            chat_id=user_uid, message_ids=probe_ids
                        )
                        if not isinstance(cands, list):
                            cands = [cands]
                        for c in cands:
                            if c and not getattr(c, "empty", False) and tag in str(getattr(c, "caption", "") or ""):
                                bot_view_msg = c
                                break
                    except Exception:
                        pass
                    if bot_view_msg is not None:
                        break
                    await sleep(0.5)

            if bot_view_msg is None:
                raise RuntimeError("Bot bridge could not locate staged upload message")

            copy_kwargs = {
                "chat_id": target_chat_id,
                "from_chat_id": user_uid,
                "message_id": bot_view_msg.id,
                "caption": kwargs.get("caption") or "",
                "disable_notification": True,
            }
            if reply_msg_id:
                copy_kwargs["reply_parameters"] = ReplyParameters(message_id=reply_msg_id)
            elif thread_id:
                copy_kwargs["message_thread_id"] = thread_id

            try:
                return await self._send_with_retry(TgClient.bot.copy_message, **copy_kwargs)
            except Exception:
                copy_kwargs.pop("reply_parameters", None)
                copy_kwargs.pop("message_thread_id", None)
                return await self._send_with_retry(TgClient.bot.copy_message, **copy_kwargs)
        finally:
            for m in (anchor, bot_view_msg, staged_user_msg):
                if m is not None:
                    try:
                        await m.delete()
                    except Exception:
                        pass

    async def _hyper_send(
        self,
        file_path,
        key,
        thumb,
        cap_mono,
        chat_id,
        reply_msg_id,
        thread_id=None,
        duration=0,
        width=0,
        height=0,
        artist="",
        title="",
        hd_cover=None,
        user_only=False,
    ):
        if user_only:
            candidates = {
                k: self.work_loads.get(k, 0) for k in self.clients if k < 0
            }
            idx = min(candidates, key=candidates.get) if candidates else self._pick_client()
        else:
            # Prefer user/Premium sessions (k < 0) when load ties because Telegram gives
            # user MTProto sessions higher sustained upload bandwidth than bot tokens.
            bot_trans = bool(getattr(self._listener, "bot_trans", False))
            if not bot_trans and self.client_ids:
                idx = min(
                    self.client_ids,
                    key=lambda i: (self.work_loads.get(i, 0), 0 if i < 0 else 1, i),
                )
            else:
                idx = self._pick_client()
        client = self.clients[idx]
        self.work_loads[idx] += 1

        try:
            kwargs = {
                "chat_id": chat_id,
                "disable_notification": True,
                "progress": self._progress,
                "progress_args": (file_path,),
                "parse_mode": ParseMode.HTML,
            }
            if cap_mono:
                kwargs["caption"] = cap_mono
            if reply_msg_id:
                kwargs["reply_parameters"] = ReplyParameters(message_id=reply_msg_id)
            elif thread_id:
                kwargs["message_thread_id"] = thread_id

            if key == "videos":
                if duration:
                    kwargs["duration"] = duration
                if width:
                    kwargs["width"] = width
                if height:
                    kwargs["height"] = height
                if thumb:
                    kwargs["thumb"] = thumb
                _sv_params = signature(client.send_video).parameters
                _cover_val = hd_cover or thumb
                if _cover_val:
                    if "video_cover" in _sv_params:
                        kwargs["video_cover"] = _cover_val
                    elif "cover" in _sv_params:
                        kwargs["cover"] = _cover_val
            elif key == "audios":
                if duration:
                    kwargs["duration"] = duration
                if artist:
                    kwargs["performer"] = artist
                if title:
                    kwargs["title"] = title
                if thumb:
                    kwargs["thumb"] = thumb
            elif key == "documents":
                # Telegram supports a custom thumbnail on sendDocument too.
                # Previously the document branch omitted this argument, so
                # custom thumbnails appeared on videos/audio but not documents.
                if thumb and await aiopath.isfile(thumb):
                    kwargs["thumb"] = thumb

            if key == "videos":
                kwargs["video"] = file_path
            elif key == "audios":
                kwargs["audio"] = file_path
            elif key == "photos":
                kwargs["photo"] = file_path
            else:
                kwargs["document"] = file_path

            await TgClient.ensure_peer(client, chat_id, fallback_client=TgClient.bot)
            sent = await self._try_send(key, client, kwargs)
            return sent
        finally:
            self.work_loads[idx] -= 1

    async def _direct_send(
        self,
        file_path,
        key,
        thumb,
        cap_mono,
        chat_id,
        reply_msg_id,
        thread_id=None,
        duration=0,
        width=0,
        height=0,
        artist="",
        title="",
        hd_cover=None,
        user_session=False,
    ):
        up_size = ospath.getsize(file_path)
        is_private_dm_target = (
            chat_id == self._listener.user_id
            or (isinstance(chat_id, int) and chat_id > 0)
        )
        client = (
            TgClient.user
            if (user_session and TgClient.user and not is_private_dm_target)
            else TgClient.bot
        )
        kwargs = {
            "chat_id": chat_id,
            "disable_notification": True,
            "progress": self._progress,
            "progress_args": (file_path,),
            "parse_mode": ParseMode.HTML,
        }
        if cap_mono:
            kwargs["caption"] = cap_mono
        if reply_msg_id:
            kwargs["reply_parameters"] = ReplyParameters(message_id=reply_msg_id)
        elif thread_id:
            kwargs["message_thread_id"] = thread_id

        if key == "videos":
            if thumb:
                kwargs["thumb"] = thumb
            _sv_params = signature(client.send_video).parameters
            _cover_val = hd_cover or thumb
            if _cover_val:
                if "video_cover" in _sv_params:
                    kwargs["video_cover"] = _cover_val
                elif "cover" in _sv_params:
                    kwargs["cover"] = _cover_val
            if duration:
                kwargs["duration"] = duration
            if width:
                kwargs["width"] = width
            if height:
                kwargs["height"] = height
        elif key == "audios":
            if thumb:
                kwargs["thumb"] = thumb
            if duration:
                kwargs["duration"] = duration
            if artist:
                kwargs["performer"] = artist
            if title:
                kwargs["title"] = title
        elif key == "documents":
            # sendDocument accepts `thumb`; sendPhoto does not.
            if thumb and await aiopath.isfile(thumb):
                kwargs["thumb"] = thumb

        send_name = self._cap_send_name(ospath.basename(file_path), 240)
        if key == "videos":
            kwargs["video"] = file_path
            if "file_name" in signature(client.send_video).parameters:
                kwargs["file_name"] = send_name
        elif key == "audios":
            kwargs["audio"] = file_path
            if "file_name" in signature(client.send_audio).parameters:
                kwargs["file_name"] = send_name
        elif key == "photos":
            kwargs["photo"] = file_path
        else:
            kwargs["document"] = file_path
            kwargs["file_name"] = send_name
            if (
                DocumentAttributeFilename is not None
                and "attributes" in signature(client.send_document).parameters
            ):
                kwargs["attributes"] = [DocumentAttributeFilename(file_name=send_name)]

        # If target is User PM and file > 2 GiB, stage via TgClient.user -> TgClient.bot bridge
        if is_private_dm_target and up_size > BOT_MAX_BYTES and TgClient.user is not None:
            return await self._upload_via_bot_bridge(
                key,
                TgClient.user,
                kwargs,
                chat_id,
                reply_msg_id=reply_msg_id,
                thread_id=thread_id,
            )

        try:
            await TgClient.ensure_peer(client, chat_id, fallback_client=TgClient.bot)
            return await self._try_send(key, client, kwargs)
        except Exception as err:
            # If user_session failed on a dump chat, fallback to TgClient.bot (or bot bridge for >2 GiB)
            if client is TgClient.user:
                LOGGER.warning(
                    f"User session direct upload to {chat_id} failed ({err}); falling back to bot delivery"
                )
                if up_size <= BOT_MAX_BYTES:
                    try:
                        return await self._try_send(key, TgClient.bot, kwargs)
                    except Exception:
                        kwargs["chat_id"] = self._listener.user_id
                        kwargs.pop("reply_parameters", None)
                        kwargs.pop("message_thread_id", None)
                        return await self._try_send(key, TgClient.bot, kwargs)
                return await self._upload_via_bot_bridge(
                    key,
                    TgClient.user,
                    kwargs,
                    chat_id,
                    reply_msg_id=reply_msg_id,
                    thread_id=thread_id,
                )
            elif chat_id != self._listener.user_id:
                LOGGER.warning(
                    f"Bot upload to dump {chat_id} failed ({err}); delivering directly to User PM {self._listener.user_id}"
                )
                kwargs["chat_id"] = self._listener.user_id
                kwargs.pop("reply_parameters", None)
                kwargs.pop("message_thread_id", None)
                return await self._try_send(key, TgClient.bot, kwargs)
            raise

    async def cancel(self):
        await super().cancel()
