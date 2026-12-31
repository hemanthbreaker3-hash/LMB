from asyncio import Condition, Lock, Semaphore, ensure_future, gather, sleep, wait_for
from logging import getLogger
from os import path as ospath, walk
from re import match as re_match, sub as re_sub, I as re_I
from time import time

from aioshutil import rmtree
from natsort import natsorted
from pyrogram import StopTransmission
from pyrogram.enums import ChatType, ParseMode
from pyrogram.errors import FloodWait, RPCError

try:
    from pyrogram.errors import FloodPremiumWait
except ImportError:
    FloodPremiumWait = FloodWait

from aiofiles.os import (
    path as aiopath,
    remove,
    rename,
)
from pyrogram.types import (
    InputMediaDocument,
    InputMediaPhoto,
    InputMediaVideo,
    LinkPreviewOptions,
    ReplyParameters,
)

from ....core.config_manager import Config
from ....core.tg_client import BOT_MAX_BYTES, TgClient
from ...common import apply_name_swap
from ...ext_utils.bot_utils import parse_dest, sync_to_async
from ...ext_utils.files_utils import get_base_name, is_archive
from ...ext_utils.status_utils import get_readable_file_size, get_readable_time

from ...ext_utils.media_utils import get_md5_hash, get_media_info
from ...telegram_helper.message_utils import delete_message
from ...telegram_helper.tg_copy import call_with_flood_retry as _call_with_flood_retry
from ...ext_utils.hyperul_utils import HypertgUpload
from ...ext_utils.media_utils import format_tg_thumbnail
from ...ext_utils.rename_utils import format_episodes_list, strip_episodes_placeholder

LOGGER = getLogger(__name__)
_USER_COPY_LOCKS: dict[int, Lock] = {}
_USER_SEQ_CONDS: dict[int, Condition] = {}
_USER_SEQ_QUEUES: dict[int, list[int]] = {}


def _get_user_copy_lock(user_id: int) -> Lock:
    lock = _USER_COPY_LOCKS.get(user_id)
    if lock is None:
        lock = Lock()
        _USER_COPY_LOCKS[user_id] = lock
    return lock


def _get_user_seq_state(user_id: int):
    cond = _USER_SEQ_CONDS.get(user_id)
    if cond is None:
        cond = Condition()
        _USER_SEQ_CONDS[user_id] = cond
    q = _USER_SEQ_QUEUES.setdefault(user_id, [])
    return cond, q


class TelegramUploader:
    def __init__(self, listener, path):
        self._processed_bytes = 0
        self._listener = listener
        self._path = path
        self._start_time = time()
        self._total_files = 0
        self._thumb = self._listener.thumb
        self._hd_thumb = None
        self._msgs_dict = {}
        self._corrupted = 0
        self._is_corrupted = False
        self._media_dict = {"videos": {}, "documents": {}}
        self._last_msg_in_group = False
        self._lprefix = ""
        self._lsuffix = ""
        self._lcaption = ""
        self._lfont = ""
        self._bot_pm = False
        self._media_group = False
        self._is_private = False
        self._sent_msg = None
        self._user_session = self._listener.transmission_mode in ("user", "both")
        self._hu: HypertgUpload | None = None
        self._active_hus: set = set()
        self._file_progress_map = {}
        self._speed_map = {}
        self._error = ""
        self._upload_seq = []
        self._msg_to_seq = {}
        # Cache media-info (duration/quality/languages/subtitles) so split parts
        # of a merged file still get a full caption instead of empty languages.
        self._media_info_cache = {}
        self._media_lock = Lock()
        self._rename_lock = Lock()
        self._current_file_index = 0
        self._current_file_name = ""
        self._upload_waiting = False

    async def _user_settings(self):
        settings_map = {
            "MEDIA_GROUP": ("_media_group", False),
            "BOT_PM": ("_bot_pm", False),
            "LEECH_PREFIX": ("_lprefix", ""),
            "LEECH_SUFFIX": ("_lsuffix", ""),
            "LEECH_CAPTION": ("_lcaption", ""),
            "LEECH_FONT": ("_lfont", ""),
        }

        user_dict = self._listener.user_dict or {}
        for key, (attr, default) in settings_map.items():
            value = user_dict.get(key)
            if value is None:
                value = getattr(Config, key, default)
            setattr(self, attr, value)

        # Always deliver through the bot account. This avoids depending on the
        # user session for private-message delivery.
        self._bot_pm = True

        # Thumbnail resolution order:
        # 1) explicit -t / "none"
        # 2) THUMBNAIL_MODE: custom | auto | random | none
        # 3) saved user thumbnail file
        # 4) AUTO_THUMBNAIL → leave None so HypertgUpload fetches artwork
        explicit_thumb = self._listener.thumb
        mode = str(user_dict.get("THUMBNAIL_MODE") or "").strip().lower()
        saved_thumb = user_dict.get("THUMBNAIL") or f"thumbnails/{self._listener.user_id}.jpg"
        auto_thumb_on = user_dict.get("AUTO_THUMBNAIL")
        if auto_thumb_on is None:
            auto_thumb_on = getattr(Config, "AUTO_THUMBNAIL", True)

        if explicit_thumb == "none" or mode == "none":
            self._thumb = "none"
        elif explicit_thumb and explicit_thumb != "none":
            self._thumb = explicit_thumb
        elif mode == "custom":
            self._thumb = saved_thumb if await aiopath.isfile(saved_thumb) else None
        elif mode in ("auto", "random"):
            self._thumb = None  # resolved later by auto-thumbnail path
        elif user_dict.get("THUMBNAIL") and await aiopath.isfile(str(user_dict.get("THUMBNAIL"))):
            self._thumb = user_dict.get("THUMBNAIL")
        elif await aiopath.isfile(saved_thumb):
            self._thumb = saved_thumb
        elif auto_thumb_on:
            self._thumb = None  # HypertgUpload will call get_auto_thumbnail
        else:
            self._thumb = None

        if self._thumb not in (None, "none"):
            if not await aiopath.isfile(self._thumb):
                LOGGER.warning(f"Configured thumbnail does not exist: {self._thumb}")
                self._thumb = None
            else:
                # Telegram upload thumbnails must be JPEG, <=320x320 and <200 KB.
                formatted = await sync_to_async(format_tg_thumbnail, self._thumb, None, True)
                if formatted and await aiopath.isfile(formatted):
                    self._thumb = formatted
                else:
                    LOGGER.warning(f"Could not format thumbnail: {self._thumb}")
                    self._thumb = None

        self._hd_thumb = None
        if self._thumb not in (None, "none") and user_dict.get("HD_THUMBNAIL"):
            source = (
                explicit_thumb
                if explicit_thumb and explicit_thumb != "none" and await aiopath.isfile(explicit_thumb)
                else (saved_thumb if await aiopath.isfile(saved_thumb) else self._thumb)
            )
            hd = await sync_to_async(format_tg_thumbnail, source, None, True)
            self._hd_thumb = hd if hd and await aiopath.isfile(hd) else self._thumb

    async def _msg_to_reply(self):
        if self._user_session and TgClient.user is None:
            self._user_session = False

        # Exclusive merged-dump routing: when AUTO_MERGE_DUMP is configured for
        # a merge task, upload ONLY to merged dump(s) — never to normal dumps.
        merged_only = bool(getattr(self._listener, "merged_dump_only", False))
        merged_dests = getattr(self._listener, "merged_dump_dests", None) or []
        if merged_only and merged_dests:
            md0 = merged_dests[0]
            first_dump = md0[0] if isinstance(md0, (tuple, list)) else md0
            first_thread = md0[1] if isinstance(md0, (tuple, list)) and len(md0) > 1 else None
            self._listener.up_dest = first_dump
            self._listener.chat_thread_id = first_thread
            if TgClient.user is not None and self._listener.up_dest:
                self._user_session = True
            has_primary_dump = bool(self._listener.up_dest)
        else:
            # Prefer sudo-configured leech chat as the PRIMARY upload target.
            # User session (if present) uploads there first at full MTProto speed;
            # the bot then copies to user DM + dumps (no user session on those hops).
            leech_dests = getattr(self._listener, "leech_dests", None) or []
            first_dump = None
            if leech_dests:
                fd = leech_dests[0]
                first_dump = fd[0] if isinstance(fd, (tuple, list)) else fd

            parsed_bot_dump, parsed_bot_dump_thread = (
                parse_dest(Config.LEECH_LOG_CHAT) if Config.LEECH_LOG_CHAT else (None, None)
            )
            if parsed_bot_dump and parsed_bot_dump != self._listener.user_id:
                self._listener.up_dest = parsed_bot_dump
                self._listener.chat_thread_id = parsed_bot_dump_thread
            elif not getattr(self._listener, "up_dest", None) and first_dump:
                self._listener.up_dest = first_dump
                if leech_dests and isinstance(leech_dests[0], (tuple, list)) and len(leech_dests[0]) > 1:
                    self._listener.chat_thread_id = leech_dests[0][1]

            if TgClient.user is not None and (Config.LEECH_LOG_CHAT or self._listener.up_dest or first_dump):
                # Always prefer user session for the primary high-speed upload hop to leech/dump chat.
                self._user_session = True
            has_primary_dump = bool(self._listener.up_dest or Config.LEECH_LOG_CHAT or first_dump)

        if not has_primary_dump:
            # No leech chat configured — upload directly to User PM via bot only.
            if self._listener.pm_msg is not None:
                self._sent_msg = self._listener.pm_msg
            elif self._listener.message.chat.type == ChatType.PRIVATE and self._listener.message.chat.id == self._listener.user_id:
                self._sent_msg = self._listener.message
            else:
                try:
                    self._sent_msg = await _call_with_flood_retry(
                        TgClient.bot.send_message,
                        chat_id=self._listener.user_id,
                        text=(
                            f"<b>💎 LMB · Task Started</b>\n"
                            f"<a href='{self._listener.source_url}'>Source</a>"
                        ),
                        link_preview_options=LinkPreviewOptions(is_disabled=True),
                        disable_notification=True,
                    )
                    self._listener.pm_msg = self._sent_msg
                except Exception as e:
                    LOGGER.error(f"Cannot send to User PM {self._listener.user_id}: {e}")
                    await self._listener.on_upload_error(
                        "Start the bot in PM (Private) first so it can send your files!"
                    )
                    return False
            self._is_private = True
            return True

        # Anchor reply in the command chat; actual bytes go to leech chat via user session.
        self._sent_msg = self._listener.message
        self._is_private = self._sent_msg.chat.type == ChatType.PRIVATE
        return True

    async def _prepare_file(self, pre_file_, dirpath):
        cap_file_ = file_ = pre_file_
        _swaps = getattr(self._listener, "name_swap", None)
        if _swaps:
            _swapped_f = apply_name_swap(file_, _swaps, preserve_ext=True)
            if _swapped_f:
                cap_file_ = file_ = _swapped_f
        lprefix = self._lprefix
        lsuffix = self._lsuffix
        lcaption = self._lcaption

        if lprefix:
            cap_file_ = lprefix.replace(r"\s", " ") + file_
            lprefix = re_sub(r"<.*?>", "", lprefix).replace(r"\s", " ")
            if not file_.startswith(lprefix):
                file_ = f"{lprefix}{file_}"

        if lsuffix:
            name, ext = ospath.splitext(cap_file_)
            cap_file_ = name + lsuffix.replace(r"\s", " ") + ext
            lsuffix = re_sub(r"<.*?>", "", lsuffix).replace(r"\s", " ")

        # Build the caption first, then apply the selected font to the final
        # caption. Previously only the bare filename was styled; a custom
        # LEECH_CAPTION replaced that value and silently discarded the font.
        lfont = self._lfont if self._lfont is not None else Config.LEECH_FONT
        cap_mono = cap_file_
        if lcaption:
            lcaption = re_sub(
                r"(\\\||\\\{|\\\}|\\s)",
                lambda m: {r"\|": "%%", r"\{": "&%&", r"\}": "$%$", r"\s": " "}[
                    m.group(0)
                ],
                lcaption,
            )

            parts = lcaption.split("|")
            parts[0] = re_sub(
                r"\{([^}]+)\}", lambda m: f"{{{m.group(1).lower()}}}", parts[0]
            )
            up_path = ospath.join(dirpath, pre_file_)
            probe_path = up_path
            # Split parts (.mkv.001 / .part2.rar style) are not full media files —
            # probe the original unsplit path when present, otherwise reuse cache.
            split_match = re_match(
                r"^(.+?)(?:\.part\d+(?:\.\w+)?|\.\d{3}|\.r\d+)$",
                pre_file_,
                flags=0,
            )
            if split_match:
                candidate = ospath.join(dirpath, split_match.group(1))
                if await aiopath.isfile(candidate):
                    probe_path = candidate
                else:
                    # Common pattern: name.mkv → name.mkv.001 (suffix after full name)
                    for ext in (
                        ".mkv", ".mp4", ".avi", ".mov", ".webm", ".m4v",
                        ".ts", ".mp3", ".m4a", ".flac", ".zip", ".rar", ".7z",
                    ):
                        base = pre_file_
                        for suffix in (r"\.\d{3}$", r"\.part\d+$", r"\.r\d+$"):
                            base2 = re_sub(suffix, "", base)
                            if base2 != base:
                                base = base2
                        cand2 = ospath.join(dirpath, base if base.endswith(ext) else f"{base}{ext}")
                        if await aiopath.isfile(cand2):
                            probe_path = cand2
                            break

            cache_key = ospath.abspath(probe_path)
            # Prefer any previously cached info for this logical file / basename family
            family_key = re_sub(
                r"(?:\.part\d+(?:\.\w+)?|\.\d{3}|\.r\d+)$",
                "",
                ospath.basename(pre_file_),
            )
            media_info_res = self._media_info_cache.get(cache_key) or self._media_info_cache.get(
                family_key
            )
            if not media_info_res:
                media_info_res = await get_media_info(probe_path, True)
                # If probe of split part failed (empty langs), try parent without numeric suffix
                if (
                    (not media_info_res or not any(media_info_res[2:5] if len(media_info_res) >= 5 else media_info_res[2:4]))
                    and probe_path == up_path
                    and split_match
                ):
                    # last resort: reuse any cache entry for this family
                    for k, v in self._media_info_cache.items():
                        if family_key and family_key in str(k):
                            media_info_res = v
                            break
                if media_info_res:
                    self._media_info_cache[cache_key] = media_info_res
                    if family_key:
                        self._media_info_cache[family_key] = media_info_res
            if len(media_info_res) >= 5:
                dur, qual, lang, subs, langr = media_info_res[:5]
            else:
                dur, qual, lang, subs = media_info_res[:4] if media_info_res else (0, "", "", "")
                langr = lang
            lang = ", ".join(
                dict.fromkeys(
                    item.strip()
                    for item in str(lang or "").split(",")
                    if item.strip()
                )
            )
            langr = ", ".join(
                dict.fromkeys(
                    item.strip()
                    for item in str(langr or "").split(",")
                    if item.strip()
                )
            )
            if not lang and langr:
                lang = langr
            if not langr and lang:
                langr = lang
            subs = ", ".join(
                dict.fromkeys(
                    item.strip()
                    for item in str(subs or "").split(",")
                    if item.strip()
                )
            )
            md5_val = (
                await sync_to_async(get_md5_hash, up_path)
                if "{md5_hash}" in parts[0]
                else ""
            )
            merged_map = getattr(self._listener, "merged_video_map", None) or {}
            merged_videos = merged_map.get(ospath.abspath(up_path))
            if not merged_videos and split_match:
                merged_videos = merged_map.get(ospath.abspath(probe_path))
                if not merged_videos and family_key:
                    for mk, mv in merged_map.items():
                        if ospath.splitext(ospath.basename(mk))[0] == ospath.splitext(family_key)[0] or family_key in ospath.basename(mk):
                            merged_videos = mv
                            break
                if not merged_videos:
                    merged_videos = getattr(self._listener, "merged_source_videos", None) or []
            episodes_list_str = format_episodes_list(merged_videos) if merged_videos else ""
            cap_template = parts[0] if episodes_list_str else strip_episodes_placeholder(parts[0])
            cap_mono = cap_template.format(
                filename=cap_file_,
                size=get_readable_file_size(await aiopath.getsize(up_path)),
                duration=get_readable_time(dur),
                quality=qual,
                languages=lang,
                languagesr=langr,
                subtitles=subs,
                md5_hash=md5_val,
                episodeslist=episodes_list_str,
                mime_type=self._listener.file_details.get("mime_type", "text/plain"),
                prefilename=apply_name_swap(self._listener.file_details.get("filename", ""), _swaps, preserve_ext=True) if _swaps else self._listener.file_details.get("filename", ""),
                precaption=apply_name_swap(self._listener.file_details.get("caption", ""), _swaps, preserve_ext=False) if _swaps else self._listener.file_details.get("caption", ""),
            )

            for part in parts[1:]:
                args = part.split(":")
                cap_mono = cap_mono.replace(
                    args[0],
                    args[1] if len(args) > 1 else "",
                    int(args[2]) if len(args) == 3 else -1,
                )
            cap_mono = re_sub(
                r"%%|&%&|\$%\$",
                lambda m: {"%%": "|", "&%&": "{", "$%$": "}"}[m.group()],
                cap_mono,
            )

        # Telegram font styles are HTML entities. Apply after custom-caption
        # formatting so both default filename captions and custom templates
        # receive the selected style. Restrict tags to the settings UI values.
        font_tags = {
            "b": ("<b>", "</b>"),
            "bold": ("<b>", "</b>"),
            "i": ("<i>", "</i>"),
            "italic": ("<i>", "</i>"),
            "u": ("<u>", "</u>"),
            "underline": ("<u>", "</u>"),
            "bi": ("<b><i>", "</i></b>"),
            "ib": ("<b><i>", "</i></b>"),
            "bold_italic": ("<b><i>", "</i></b>"),
            "bu": ("<b><u>", "</u></b>"),
            "ub": ("<b><u>", "</u></b>"),
            "bold_underline": ("<b><u>", "</u></b>"),
            "iu": ("<i><u>", "</u></i>"),
            "ui": ("<i><u>", "</u></i>"),
            "italic_underline": ("<i><u>", "</u></i>"),
            "biu": ("<b><i><u>", "</u></i></b>"),
            "bui": ("<b><i><u>", "</u></i></b>"),
            "bold_italic_underline": ("<b><i><u>", "</u></i></b>"),
            "code": ("<code>", "</code>"),
            "tg-spoiler": ("<tg-spoiler>", "</tg-spoiler>"),
            "spoiler": ("<tg-spoiler>", "</tg-spoiler>"),
            "s": ("<s>", "</s>"),
        }
        if cap_mono and _swaps:
            cap_mono = apply_name_swap(cap_mono, _swaps, preserve_ext=False)
        selected_pair = font_tags.get(str(lfont or "none").strip().lower())
        if cap_mono:
            if selected_pair:
                open_tag, close_tag = selected_pair
                max_inner = 1024 - len(open_tag) - len(close_tag)
                if len(cap_mono) > max_inner:
                    cap_mono = cap_mono[: max(0, max_inner - 3)] + "..."
                cap_mono = f"{open_tag}{cap_mono}{close_tag}"
            elif len(cap_mono) > 1024:
                cap_mono = cap_mono[:1021] + "..."

        if lsuffix:
            if is_archive(file_):
                _sn = get_base_name(file_)
                _se = file_.split(_sn, 1)[1]
                file_ = f"{_sn}{lsuffix}{_se}"
            elif _sm := re_match(r".+(?=\..+\.0*\d+$)|.+(?=\.part\d+\..+$)", file_):
                _sn = _sm.group(0)
                _se = file_.split(_sn, 1)[1]
                file_ = f"{_sn}{lsuffix}{_se}"
            else:
                _sn, _se = ospath.splitext(file_)
                file_ = f"{_sn}{lsuffix}{_se}"

        if len(file_.encode("utf-8")) > 240 or len(file_) > 240:
            if is_archive(file_):
                name = get_base_name(file_)
                ext = file_.split(name, 1)[1]
            elif match := re_match(r".+(?=\..+\.0*\d+$)|.+(?=\.part\d+\..+$)", file_):
                name = match.group(0)
                ext = file_.split(name, 1)[1]
            elif len(fsplit := ospath.splitext(file_)) > 1:
                name = fsplit[0]
                ext = fsplit[1]
            else:
                name = file_
                ext = ""
            max_name_bytes = max(1, 240 - len(ext.encode("utf-8")))
            while len(name.encode("utf-8")) > max_name_bytes and len(name) > 1:
                name = name[:-1]
            file_ = f"{name[: max(1, 240 - len(ext))]}{ext}"

        old_path = ospath.join(dirpath, pre_file_)
        new_path = ospath.join(dirpath, file_)
        async with self._rename_lock:
            if not await aiopath.exists(old_path):
                raise FileNotFoundError(f'No such file or directory: {old_path!r}')
            if old_path != new_path:
                if await aiopath.exists(new_path):
                    stem, ext = ospath.splitext(file_)
                    counter = 1
                    while await aiopath.exists(new_path):
                        suffix_tag = f"_{counter}"
                        new_name = f"{stem[: max(1, 200 - len(ext) - len(suffix_tag))]}{suffix_tag}{ext}"
                        new_path = ospath.join(dirpath, new_name)
                        counter += 1
                await rename(old_path, new_path)

        return new_path, cap_mono

    def _get_input_media(self, subkey, key):
        rlist = []
        for msg in self._media_dict[key][subkey]:
            caption = msg.caption.html if msg.caption else None
            if key == "videos":
                input_media = InputMediaVideo(
                    media=msg.video.file_id,
                    caption=caption,
                    parse_mode=ParseMode.HTML,
                )
            else:
                input_media = InputMediaDocument(
                    media=msg.document.file_id,
                    caption=caption,
                    parse_mode=ParseMode.HTML,
                )
            rlist.append(input_media)
        return rlist

    async def _send_screenshots(self, dirpath, outputs):
        inputs = [
            InputMediaPhoto(ospath.join(dirpath, p), p.rsplit("/", 1)[-1])
            for p in outputs
        ]
        for i in range(0, len(inputs), 10):
            batch = inputs[i : i + 10]
            await _call_with_flood_retry(
                TgClient.bot.send_media_group,
                chat_id=self._listener.user_id,
                media=batch,
                disable_notification=True,
            )
            if self._listener.up_dest and self._listener.up_dest != self._listener.user_id:
                with_thread = (
                    {"message_thread_id": self._listener.chat_thread_id}
                    if self._listener.chat_thread_id
                    else {}
                )
                try:
                    self._sent_msg = (
                        await _call_with_flood_retry(
                            TgClient.bot.send_media_group,
                            chat_id=self._listener.up_dest,
                            media=batch,
                            disable_notification=True,
                            **with_thread,
                        )
                    )[-1]
                except Exception as e:
                    LOGGER.warning(f"Failed to send screenshots to dump {self._listener.up_dest}: {e}")

    async def _send_media_group(self, subkey, key, msgs):
        old_ids = [(msg[0], msg[1]) for msg in msgs]
        for index, msg in enumerate(msgs):
            if self._listener.transmission_mode == "both" or not self._user_session:
                msgs[index] = await _call_with_flood_retry(
                    self._listener.client.get_messages,
                    chat_id=msg[0],
                    message_ids=msg[1],
                )
            else:
                msgs[index] = await _call_with_flood_retry(
                    TgClient.user.get_messages, chat_id=msg[0], message_ids=msg[1]
                )
        media = self._get_input_media(subkey, key)
        del self._media_dict[key][subkey]
        if reply_target := msgs[0].reply_to_message:
            msgs_list = await _call_with_flood_retry(
                reply_target.reply_media_group,
                media=media,
                reply_parameters=ReplyParameters(message_id=reply_target.id),
                disable_notification=True,
            )
        else:
            msgs_list = await _call_with_flood_retry(
                (
                    self._listener.client
                    if self._listener.transmission_mode == "both"
                    or not self._user_session
                    else TgClient.user
                ).send_media_group,
                chat_id=msgs[0].chat.id,
                media=media,
                disable_notification=True,
                message_thread_id=(
                    self._listener.chat_thread_id
                    if msgs[0].chat.id == self._listener.up_dest
                    else None
                ),
            )
        for msg in msgs:
            if msg.link in self._msgs_dict:
                del self._msgs_dict[msg.link]
            await delete_message(msg)
        if self._listener.is_super_chat or self._listener.up_dest:
            for m in msgs_list:
                self._msgs_dict[m.link] = m.caption
        for i, (old_cid, old_mid) in enumerate(old_ids):
            old_key = (old_cid, old_mid)
            if old_key in self._msg_to_seq and i < len(msgs_list):
                seq_idx = self._msg_to_seq.pop(old_key)
                new_msg = msgs_list[i]
                prev_entry = self._upload_seq[seq_idx] or {}
                self._upload_seq[seq_idx] = {
                    "chat_id": new_msg.chat.id,
                    "msg_id": new_msg.id,
                    "link": new_msg.link,
                    "file_": prev_entry.get("file_", ""),
                    "caption": prev_entry.get("caption", ""),
                    "user_session": prev_entry.get("user_session", False),
                }
                self._msg_to_seq[(new_msg.chat.id, new_msg.id)] = seq_idx
        self._sent_msg = msgs_list[-1]

    async def _copy_media(self):
        try:
            if self._bot_pm:
                await _call_with_flood_retry(
                    TgClient.bot.copy_message,
                    chat_id=self._listener.user_id,
                    from_chat_id=self._sent_msg.chat.id,
                    message_id=self._sent_msg.id,
                    reply_parameters=(
                        ReplyParameters(message_id=self._listener.pm_msg.id)
                        if self._listener.pm_msg
                        else None
                    ),
                )
        except Exception as err:
            if not self._listener.is_cancelled:
                err_msg = str(err)
                if "Can't copy" in err_msg:
                    LOGGER.warning(
                        f"BotPM copy skipped (restricted content): {err_msg}"
                    )
                else:
                    LOGGER.error(f"Failed To Send in BotPM:\n{err_msg}")

    async def _sequence_copies(self, src_chat):
        """Deliver every uploaded item to Bot PM and configured dump targets.

        For user-session uploads, first make a bot-authored copy in the upload
        chat (where possible). Keep the original until the DM and all requested
        extra destinations have been copied successfully, then remove it.
        """
        for entry in self._upload_seq:
            if not entry:
                continue

            original_chat = entry["chat_id"]
            original_msg = entry["msg_id"]
            # Track the uploader per message. A task may contain files on both
            # sides of the session threshold, so the instance-wide flag is not
            # reliable once concurrent upload tasks have completed.
            entry_uses_user = bool(entry.get("user_session", self._user_session))
            copy_from_chat = original_chat
            copy_from_msg = original_msg
            ghost_copy = None

            # Keep original user-session upload in the primary leech/dump chat
            # and copy directly via TgClient.bot (no duplicate message in primary chat).

            # If upload landed in a separate dump (e.g. dump-only mode), make
            # a bot-owned staging copy in the command/source chat as WZML does.
            if (
                original_chat != src_chat.id
                and not self._listener.up_dest
                and not ghost_copy
                and not entry_uses_user
            ):
                try:
                    staged = await _call_with_flood_retry(
                        TgClient.bot.copy_message,
                        chat_id=src_chat.id,
                        from_chat_id=original_chat,
                        message_id=original_msg,
                    )
                    copy_from_chat, copy_from_msg = src_chat.id, staged.id
                    entry["chat_id"], entry["msg_id"] = copy_from_chat, copy_from_msg
                    if getattr(staged, "link", None):
                        entry["link"] = staged.link
                except Exception as err:
                    LOGGER.error(f"Failed to stage upload from dump chat: {err}")
                    continue

            delivery_ok = True

            # 1) Always copy to the requesting user's private chat using bot.
            if copy_from_chat != self._listener.user_id:
                try:
                    dm_kwargs = {
                        "chat_id": self._listener.user_id,
                        "from_chat_id": copy_from_chat,
                        "message_id": copy_from_msg,
                    }
                    if self._listener.pm_msg:
                        dm_kwargs["reply_parameters"] = ReplyParameters(
                            message_id=self._listener.pm_msg.id
                        )
                    await _call_with_flood_retry(TgClient.bot.copy_message, **dm_kwargs)
                except Exception as err:
                    err_text = str(err)
                    # A stale/deleted reply target should not prevent delivery.
                    if "REPLY" in err_text.upper() or "MESSAGE_ID_INVALID" in err_text.upper():
                        try:
                            await _call_with_flood_retry(
                                TgClient.bot.copy_message,
                                chat_id=self._listener.user_id,
                                from_chat_id=copy_from_chat,
                                message_id=copy_from_msg,
                            )
                        except Exception as retry_err:
                            delivery_ok = False
                            LOGGER.error(f"Failed to deliver upload to Bot PM: {retry_err}")
                    else:
                        delivery_ok = False
                        if "Can't copy" in err_text:
                            LOGGER.warning(f"Bot PM copy restricted: {err_text}")
                        else:
                            LOGGER.error(f"Failed to deliver upload to Bot PM: {err_text}")

            # 2) Copy to configured dumps.
            # When merged_dump_only is active for a merge task, fan out ONLY to
            # merged_dump_dests and skip all normal dumps / key dumps / tmv rules.
            if getattr(self._listener, "merged_dump_only", False) and getattr(self._listener, "merged_dump_dests", None):
                extras = list(self._listener.merged_dump_dests)
            else:
                extras = [
                    (self._listener.up_dest, self._listener.chat_thread_id),
                    (self._listener.cmd_up_dest, self._listener.cmd_thread_id),
                    *getattr(self._listener, "cmd_up_dests", ()),
                    *getattr(self._listener, "leech_dests", ()),
                ]
                for kd in getattr(self._listener, "key_dump_dests", ()) or ():
                    if isinstance(kd, (tuple, list)):
                        extras.append((kd[0], kd[1] if len(kd) > 1 else None))
                    else:
                        kd_cid, kd_tid = parse_dest(kd)
                        if kd_cid:
                            extras.append((kd_cid, kd_tid))
                # Match /tmv custom dump rules: "." = all files; keyword = match in filename or caption
                if tmv_rules := getattr(self._listener, "tmv_dump_rules", None):
                    fname_low = str(entry.get("file_", "") or "").lower()
                    cap_low = str(entry.get("caption", "") or "").lower()
                    for rule in tmv_rules:
                        if not isinstance(rule, dict):
                            continue
                        r_name = str(rule.get("name", ".") or ".").strip().lower()
                        r_chat = rule.get("chat_id", "")
                        if not r_chat:
                            continue
                        if r_name == "." or r_name in fname_low or r_name in cap_low:
                            d_cid, d_tid = parse_dest(r_chat)
                            if d_cid:
                                extras.append((d_cid, d_tid))
            primary_thread = (
                self._listener.chat_thread_id
                if copy_from_chat == self._listener.up_dest
                else None
            )
            done = {
                (copy_from_chat, None),
                (copy_from_chat, primary_thread),
                (self._listener.user_id, None),
            }
            async def _copy_to_dump(dest, thread_id):
                nonlocal delivery_ok
                try:
                    await TgClient.ensure_peer(TgClient.bot, dest)
                    kwargs = {
                        "chat_id": dest,
                        "from_chat_id": copy_from_chat,
                        "message_id": copy_from_msg,
                    }
                    if thread_id:
                        kwargs["message_thread_id"] = thread_id
                    copied = await _call_with_flood_retry(
                        TgClient.bot.copy_message, **kwargs
                    )
                    if copied and getattr(copied, "link", None) and not entry.get("link"):
                        entry["link"] = copied.link
                except Exception as err:
                    if thread_id and any(
                        token in str(err).upper()
                        for token in ("THREAD", "TOPIC", "MESSAGE_ID_INVALID")
                    ):
                        try:
                            copied = await _call_with_flood_retry(
                                TgClient.bot.copy_message,
                                chat_id=dest,
                                from_chat_id=copy_from_chat,
                                message_id=copy_from_msg,
                            )
                            if copied and getattr(copied, "link", None) and not entry.get("link"):
                                entry["link"] = copied.link
                            return
                        except Exception as retry_err:
                            err = retry_err
                    delivery_ok = False
                    if not self._listener.is_cancelled:
                        LOGGER.error(f"Failed to copy upload to dump {dest}: {err}")

            for dest, thread_id in extras:
                if self._listener.is_cancelled:
                    return
                if not dest or dest == self._listener.user_id:
                    continue
                if getattr(self._listener, "no_dump", False) and hasattr(self._listener, "is_excluded_user_dump") and self._listener.is_excluded_user_dump(dest, thread_id):
                    continue
                target = (dest, thread_id)
                if target in done:
                    continue
                done.add(target)
                await _copy_to_dump(dest, thread_id)

            # Keep every Telegram upload in its configured Leech Dump Chat.
            # Dump messages are permanent archive copies: never delete the
            # original upload after DM delivery or additional-dump fan-out.
            # This intentionally applies to bot- and user-session uploads.

    async def _upload_file_task(self, file_, f_path, dirpath, user_session, seq_idx, reply_anchor=None, pre_prepared=None):
        up_path = None
        try:
            if pre_prepared is not None:
                up_path, cap_mono = pre_prepared if isinstance(pre_prepared, tuple) else await pre_prepared
            else:
                up_path, cap_mono = await self._prepare_file(file_, dirpath)
            sent = await self._upload_file(
                cap_mono, up_path, file_, seq_idx, user_session=user_session, reply_anchor=reply_anchor
            )
            if sent and not self._is_corrupted:
                if self._listener.is_super_chat or self._listener.up_dest:
                    if not self._is_private:
                        entry = self._upload_seq[seq_idx]
                        if entry and entry["msg_id"] == sent.id:
                            self._msgs_dict[sent.link] = file_
            elif not self._listener.is_cancelled and not self._is_corrupted:
                self._corrupted += 1
                self._error = self._error or f"Upload returned empty message for {file_}"
            return sent
        except StopTransmission:
            if not self._listener.is_cancelled:
                LOGGER.error(f"Unexpected StopTransmission for {f_path}")
                self._error = f"Transmission interrupted for {file_}"
                self._corrupted += 1
            return None
        except Exception as err:
            LOGGER.error(f"{err}. Path: {f_path}", exc_info=True)
            self._error = str(err)
            self._corrupted += 1
            return None
        finally:
            for _p in {up_path, f_path}:
                if _p and await aiopath.isfile(_p):
                    try:
                        await remove(_p)
                    except Exception:
                        pass

    async def upload(self):
        await self._user_settings()
        res = await self._msg_to_reply()
        if not res:
            return
        if TgClient.user is not None and self._listener.up_dest:
            try:
                await TgClient.ensure_peer(
                    TgClient.user, self._listener.up_dest, fallback_client=TgClient.bot
                )
            except Exception:
                pass
        # Pre-cache media info for the primary download path so that after
        # proceed_split removes the original and only .001/.002 parts remain,
        # captions still show languages/quality from the merged source.
        _cap_needs_probe = bool(
            self._lcaption
            and any(
                tag in str(self._lcaption).lower()
                for tag in ("{duration}", "{quality}", "{languages}", "{subtitles}", "{lang}")
            )
        )
        try:
            if not _cap_needs_probe:
                pass
            elif await aiopath.isfile(self._path):
                info = await get_media_info(self._path, True)
                if info:
                    self._media_info_cache[ospath.abspath(self._path)] = info
                    self._media_info_cache[ospath.basename(self._path)] = info
                    family = re_sub(
                        r"(?:\.part\d+(?:\.\w+)?|\.\d{3}|\.r\d+)$",
                        "",
                        ospath.basename(self._path),
                    )
                    if family:
                        self._media_info_cache[family] = info
            elif await aiopath.isdir(self._path):
                async def _cache_one(fp, f):
                    info = await wait_for(get_media_info(fp, True), timeout=4.0)
                    if info and (info[2] or info[3] if len(info) > 3 else False):
                        self._media_info_cache[ospath.abspath(fp)] = info
                        self._media_info_cache[f] = info
                        family = re_sub(
                            r"(?:\.part\d+(?:\.\w+)?|\.\d{3}|\.r\d+)$",
                            "",
                            f,
                        )
                        if family:
                            self._media_info_cache[family] = info
                cache_coros = []
                for dirpath, _, files in await sync_to_async(walk, self._path):
                    for f in files:
                        if re_match(r".+\.(mkv|mp4|webm|avi|mov|m4v|ts)$", f, re_I):
                            cache_coros.append(_cache_one(ospath.join(dirpath, f), f))
                if cache_coros:
                    await gather(*cache_coros[:8], return_exceptions=True)
        except Exception as e:
            LOGGER.debug(f"Media-info pre-cache skipped: {e}")
        user_dict = self._listener.user_dict or {}
        seq_enabled = bool(user_dict.get("LEECH_SEQUENCE", False))
        uid = int(self._listener.user_id)
        seq_cond, seq_q = _get_user_seq_state(uid)
        if seq_enabled:
            async with seq_cond:
                if self._listener.mid not in seq_q:
                    seq_q.append(self._listener.mid)
                    seq_q.sort()
        self._upload_waiting = False
        try:
            if self._listener.is_cancelled:
                return
            self._start_time = time()
            self._speed_clock_started = False
            ordered_files = []
            if await aiopath.isfile(self._path):
                ordered_files.append((ospath.dirname(self._path), ospath.basename(self._path)))
            else:
                walked = await sync_to_async(walk, self._path)
                for dirpath, _, files in natsorted(
                    walked, key=lambda item: ospath.relpath(item[0], self._path)
                ):
                    if dirpath.strip().endswith("/yt-dlp-thumb"):
                        continue
                    if dirpath.strip().endswith("_mltbss"):
                        await self._send_screenshots(dirpath, natsorted(files))
                        await rmtree(dirpath, ignore_errors=True)
                        continue
                    for file_ in natsorted(files):
                        ordered_files.append((dirpath, file_))
                sel_order = getattr(self._listener, "selected_order_files", None)
                if sel_order:
                    order_map = {ospath.abspath(p): idx for idx, p in enumerate(sel_order)}
                    ordered_files.sort(
                        key=lambda item: (
                            0 if ospath.abspath(ospath.join(item[0], item[1])) in order_map else 1,
                            order_map.get(ospath.abspath(ospath.join(item[0], item[1])), 999999),
                        )
                    )

            seq_idx = 0
            anchor_msg = self._sent_msg
            total_candidates = len(ordered_files)
            can_parallel_stage = (
                bool(Config.LEECH_LOG_CHAT or self._listener.up_dest or getattr(self._listener, "leech_dests", None))
                and total_candidates > 1
                and not self._media_group
                and not seq_enabled
            )
            if can_parallel_stage:
                valid_jobs = []
                for pos, (dirpath, file_) in enumerate(ordered_files, start=1):
                    if self._listener.is_cancelled:
                        return
                    f_path = ospath.join(dirpath, file_)
                    if not await aiopath.exists(f_path):
                        LOGGER.error(f"{f_path} not exists! Continue uploading!")
                        continue
                    f_size = await aiopath.getsize(f_path)
                    self._total_files += 1
                    if f_size == 0:
                        LOGGER.warning(f"{f_path} size is zero, skipping")
                        self._corrupted += 1
                        if not self._listener.is_cancelled:
                            await remove(f_path)
                        continue
                    if f_size > BOT_MAX_BYTES:
                        if TgClient.user is None or not getattr(TgClient, "IS_PREMIUM_USER", False):
                            raise RuntimeError(
                                "Part exceeds 2 GiB (BOT_MAX_BYTES); a Telegram Premium USER_SESSION_STRING is required."
                            )
                        part_user_session = True
                    else:
                        part_user_session = (
                            TgClient.user is not None
                            and (self._listener.transmission_mode in ("user", "both") or bool(self._listener.up_dest or Config.LEECH_LOG_CHAT))
                        )
                    self._upload_seq.append(None)
                    valid_jobs.append((pos, dirpath, file_, f_path, part_user_session, seq_idx))
                    seq_idx += 1

                pool_sz = (
                    len(TgClient.helper_bots)
                    + len(TgClient.helper_users)
                    + (1 if TgClient.user else 0)
                    + 1
                )
                # Keep multi-file upload concurrency DC-safe (each file already uses
                # cbgram's multi-socket Rust pipeline; flooding >3 files at once triggers
                # Telegram's [-500 No workers running] on upload.SaveBigFilePart).
                ul_sem = Semaphore(min(3, max(1, pool_sz)))

                async def _run_parallel_job(pos, dirpath, file_, f_path, part_user_session, s_idx):
                    async with ul_sem:
                        if self._listener.is_cancelled:
                            return
                        self._current_file_index = pos
                        self._current_file_name = file_
                        self._user_session = part_user_session
                        LOGGER.info(
                            f"Concurrent cbgram Upload [{pos}/{total_candidates}]: {file_}"
                        )
                        await self._upload_file_task(
                            file_, f_path, dirpath, part_user_session, s_idx, reply_anchor=anchor_msg
                        )

                if valid_jobs:
                    await gather(
                        *(_run_parallel_job(*job) for job in valid_jobs),
                        return_exceptions=True,
                    )
                if self._listener.is_cancelled:
                    return
            else:
                next_prep_task = None
                try:
                 for pos, (dirpath, file_) in enumerate(ordered_files, start=1):
                    if self._listener.is_cancelled:
                        if next_prep_task is not None and not next_prep_task.done():
                            next_prep_task.cancel()
                        return
                    self._error = ""
                    self._current_file_index = pos
                    self._current_file_name = file_
                    f_path = ospath.join(dirpath, file_)
                    cur_prep = next_prep_task
                    next_prep_task = None
                    if pos < total_candidates:
                        n_dirpath, n_file = ordered_files[pos]
                        n_path = ospath.join(n_dirpath, n_file)
                        if ospath.exists(n_path) and ospath.getsize(n_path) > 0:
                            next_prep_task = ensure_future(self._prepare_file(n_file, n_dirpath))
                    prepared_pair = None
                    if cur_prep is not None:
                        try:
                            prepared_pair = await cur_prep
                        except Exception as prep_err:
                            LOGGER.error(f"{prep_err}. Path: {f_path}", exc_info=True)
                            self._total_files += 1
                            self._error = str(prep_err)
                            self._corrupted += 1
                            continue
                    effective_path = prepared_pair[0] if prepared_pair else f_path
                    if not await aiopath.exists(effective_path):
                        LOGGER.error(f"{effective_path} not exists! Continue uploading!")
                        continue
                    try:
                        f_size = await aiopath.getsize(effective_path)
                        self._total_files += 1
                        if f_size == 0:
                            LOGGER.warning(f"{f_path} size is zero, skipping")
                            self._corrupted += 1
                            if cur_prep is not None and not cur_prep.done():
                                cur_prep.cancel()
                            if not self._listener.is_cancelled:
                                await remove(f_path)
                            continue
                        if self._listener.is_cancelled:
                            if cur_prep is not None and not cur_prep.done():
                                cur_prep.cancel()
                            return
                        if self._last_msg_in_group:
                            group_lists = [
                                x for v in self._media_dict.values() for x in v.keys()
                            ]
                            match = re_match(r".+(?=\.0*\d+$)|.+(?=\.part\d+\..+$)", f_path)
                            if not match or (match and match.group(0) not in group_lists):
                                for key, value in list(self._media_dict.items()):
                                    for subkey, msgs in list(value.items()):
                                        if len(msgs) > 1:
                                            await self._send_media_group(subkey, key, msgs)
                        # Client selection per part size: >2 GB requires user/premium session;
                        # <=2 GB prefers bot client when possible.
                        if f_size > BOT_MAX_BYTES:
                            if TgClient.user is None or not getattr(TgClient, "IS_PREMIUM_USER", False):
                                raise RuntimeError(
                                    "Part exceeds 2 GiB (BOT_MAX_BYTES); a Telegram Premium USER_SESSION_STRING is required."
                                )
                            part_user_session = True
                        else:
                            part_user_session = (
                                TgClient.user is not None
                                and (self._listener.transmission_mode in ("user", "both") or bool(self._listener.up_dest or Config.LEECH_LOG_CHAT))
                            )
                        self._user_session = part_user_session
                        self._last_msg_in_group = False
                        self._upload_seq.append(None)
                        LOGGER.info(
                            f"Sequential cbgram Upload [{pos}/{total_candidates}]: {file_}"
                        )
                        await self._upload_file_task(
                            file_, effective_path, dirpath, part_user_session, seq_idx,
                            reply_anchor=anchor_msg, pre_prepared=prepared_pair,
                        )
                        seq_idx += 1
                        if self._listener.is_cancelled:
                            return
                    except Exception as err:
                        LOGGER.error(f"{err}. Path: {f_path}", exc_info=True)
                        self._error = str(err)
                        self._corrupted += 1
                        if self._listener.is_cancelled:
                            return
                finally:
                    if next_prep_task is not None and not next_prep_task.done():
                        next_prep_task.cancel()

            for key, value in list(self._media_dict.items()):
                for subkey, msgs in list(value.items()):
                    if len(msgs) > 1:
                        try:
                            await self._send_media_group(subkey, key, msgs)
                        except Exception as e:
                            LOGGER.info(
                                f"While sending media group at the end of task. Error: {e}"
                            )

            if self._upload_seq:
                src_chat = self._listener.message.chat
                if seq_enabled:
                    async with seq_cond:
                        while seq_q and seq_q[0] != self._listener.mid and not self._listener.is_cancelled:
                            await seq_cond.wait()
                async with _get_user_copy_lock(uid):
                    if not self._listener.is_cancelled:
                        await self._sequence_copies(src_chat)
                self._msgs_dict = {
                    e["link"]: e["file_"]
                    for e in self._upload_seq
                    if e is not None and e.get("link")
                }
        finally:
            if seq_enabled:
                async with seq_cond:
                    if self._listener.mid in seq_q:
                        seq_q.remove(self._listener.mid)
                    seq_cond.notify_all()
        if self._listener.is_cancelled:
            return
        if self._total_files == 0:
            await self._listener.on_upload_error(
                "No files to upload. In case you have filled EXCLUDED_EXTENSIONS, then check if all files have those extensions or not."
            )
            return
        if self._total_files <= self._corrupted:
            await self._listener.on_upload_error(
                f"Files Corrupted or unable to upload. {self._error or 'Check logs!'}"
            )
            return
        LOGGER.info(f"Leech Completed: {self._listener.name}")
        await self._listener.on_upload_complete(
            None, self._msgs_dict, self._total_files, self._corrupted
        )
        return

    async def _upload_file(
        self, cap_mono, o_path, file_, seq_idx, force_document=False, user_session=False, reply_anchor=None
    ):
        if self._sent_msg is None:
            LOGGER.error("Cannot upload: _sent_msg is None")
            await self._listener.on_upload_error(
                "Upload failed: Message not initialized"
            )
            return

        if not hasattr(self._sent_msg, "chat") or self._sent_msg.chat is None:
            LOGGER.error("Cannot upload: _sent_msg.chat is None")
            await self._listener.on_upload_error(
                "Upload failed: Invalid message object"
            )
            return

        if (
            self._thumb is not None
            and not await aiopath.exists(self._thumb)
            and self._thumb != "none"
        ):
            self._thumb = None
        self._is_corrupted = False
        hu = None
        try:
            hu = HypertgUpload(self)
            self._hu = hu
            self._active_hus.add(hu)
            target_msg = reply_anchor or self._sent_msg

            sent_msg = await hu.upload(
                file_path=o_path,
                cap_mono=cap_mono,
                reply_target=target_msg,
                reply_msg_id=target_msg.id,
                force_document=force_document,
                user_session=user_session,
                user_thumb=self._thumb,
            )

            if self._listener.is_cancelled:
                return

            self._sent_msg = sent_msg

            self._upload_seq[seq_idx] = {
                "chat_id": sent_msg.chat.id,
                "msg_id": sent_msg.id,
                "link": sent_msg.link,
                "file_": file_,
                "caption": cap_mono or "",
                "user_session": bool(user_session),
            }
            self._msg_to_seq[(sent_msg.chat.id, sent_msg.id)] = seq_idx

            if (
                not self._listener.is_cancelled
                and self._media_group
                and (sent_msg.video or sent_msg.document)
            ):
                key = "documents" if sent_msg.document else "videos"
                if match := re_match(r".+(?=\.0*\d+$)|.+(?=\.part\d+\..+$)", o_path):
                    pname = match.group(0)
                    flush_msgs = None
                    async with self._media_lock:
                        if pname in self._media_dict[key]:
                            self._media_dict[key][pname].append(
                                [sent_msg.chat.id, sent_msg.id]
                            )
                        else:
                            self._media_dict[key][pname] = [[sent_msg.chat.id, sent_msg.id]]
                        msgs = self._media_dict[key][pname]
                        if len(msgs) == 10:
                            flush_msgs = list(msgs)
                        else:
                            self._last_msg_in_group = True
                    if flush_msgs is not None:
                        await self._send_media_group(pname, key, flush_msgs)

            return sent_msg
        except StopTransmission:
            raise
        except Exception as err:
            err_type = "RPCError: " if isinstance(err, RPCError) else ""
            LOGGER.error(f"{err_type}{err}. Path: {o_path}", exc_info=True)
            raise err
        finally:
            if hu is not None:
                self._active_hus.discard(hu)

    @property
    def speed(self):
        """Prefer recent-window throughput so status reflects live MTProto speed."""
        try:
            instant = float(getattr(self, "_instant_speed", 0) or 0)
            if instant > 0:
                return instant
            elapsed = time() - self._start_time
            if elapsed <= 0.05:
                elapsed = 0.05
            return self._processed_bytes / elapsed
        except ZeroDivisionError:
            return 0

    @property
    def processed_bytes(self):
        return self._processed_bytes

    async def cancel_task(self):
        self._listener.is_cancelled = True
        LOGGER.info(f"Cancelling Upload: {self._listener.name}")
        for hu in list(self._active_hus):
            try:
                await hu.cancel()
            except Exception:
                pass
        self._active_hus.clear()
        await self._listener.on_upload_error("Your upload has been stopped!")
