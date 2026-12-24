import os
import re
from asyncio import gather, sleep, wait_for
from contextlib import suppress
from html import escape
from os import path as ospath, walk
from pyrogram.types import Message
from re import sub
from secrets import token_hex
from shlex import split

from aiofiles.os import listdir, makedirs, remove, rmdir, path as aiopath
from aioshutil import copy2, move, rmtree
from pyrogram.enums import ButtonStyle, ChatAction, ChatType

from .. import (
    DOWNLOAD_DIR,
    LOGGER,
    categories_dict,
    excluded_extensions,
    included_extensions,
    intervals,
    multi_tags,
    task_dict,
    task_dict_lock,
    user_data,
)
from ..core.config_manager import Config, BinConfig
from ..core.cpu import ffmpeg_layout
from ..core.tg_client import (
    TgClient,
    TELEGRAM_PREMIUM_MAX_BYTES,
    PREMIUM_PART_BYTES,
    BOT_MAX_BYTES,
    PREMIUM_MAX_BYTES,
    PREMIUM_CHUNK_BYTES,
)
from ..helper.ext_utils.bot_lock import ff_lock
from .telegram_helper.button_build import ButtonMaker
from .ext_utils.bot_utils import (
    dump_chats_for,
    extract_dest_mode,
    fetch_drive_cat,
    get_size_bytes,
    new_task,
    parse_dest,
    sync_to_async,
)
from .ext_utils.bulk_links import extract_bulk_links
from .ext_utils.files_utils import (
    SevenZ,
    get_base_name,
    get_path_size,
    is_archive,
    is_archive_split,
    is_first_archive_split,
    split_file,
)
from .ext_utils.links_utils import (
    is_gdrive_id,
    is_gdrive_link,
    is_rclone_path,
    is_telegram_link,
    is_mega_link,
)
from .ext_utils.media_utils import (
    FFMpeg,
    create_thumb,
    download_image_thumb,
    get_document_type,
    take_ss,
)
from .ext_utils.metadata_utils import MetadataProcessor
from .mirror_leech_utils.gdrive_utils.list import GoogleDriveList
from .mirror_leech_utils.rclone_utils.list import RcloneList
from .mirror_leech_utils.status_utils.ffmpeg_status import FFmpegStatus
from .mirror_leech_utils.status_utils.sevenz_status import SevenZStatus
from .telegram_helper.bot_commands import BotCommands
from .telegram_helper.message_utils import (
    delete_message,
    edit_message,
    get_tg_link_message,
    open_category_btns,
    open_dump_chat_btns,
    send_message,
    send_status_message,
)


def parse_track_selectors(config_str):
    aud_langs, aud_positions = set(), set()
    sub_langs, sub_positions = set(), set()

    if not config_str:
        return aud_langs, aud_positions, sub_langs, sub_positions

    parts = config_str.replace("\n", ",").replace("|", ",").split(",")
    current_mode = "aud"

    for part in parts:
        part = part.strip().lower()
        if not part:
            continue

        if "=" in part:
            prefix, val = part.split("=", 1)
            prefix = prefix.strip()
            if prefix in ("audio", "aud"):
                current_mode = "aud"
            elif prefix in ("subtitle", "sub"):
                current_mode = "sub"
            else:
                current_mode = "aud"
            part = val.strip()

        tokens = part.split()
        for token in tokens:
            token = token.strip()
            if token in ("audio", "aud"):
                current_mode = "aud"
                continue
            elif token in ("subtitle", "sub"):
                current_mode = "sub"
                continue

            if token.isdigit():
                pos = int(token)
                if current_mode == "aud":
                    aud_positions.add(pos)
                else:
                    sub_positions.add(pos)
            else:
                if current_mode == "aud":
                    aud_langs.add(token)
                else:
                    sub_langs.add(token)

    return aud_langs, aud_positions, sub_langs, sub_positions


def match_stream_track(stream, pos_1based, target_langs, target_positions):
    if pos_1based in target_positions:
        return True
    if not target_langs:
        return False
    lang = stream.get("tags", {}).get("language", "").lower()
    title = stream.get("tags", {}).get("title", "").lower()
    for l in target_langs:
        if l in lang or l in title:
            return True
        with suppress(Exception):
            from langcodes import Language
            display = Language.get(l).display_name().lower()
            if display in lang or display in title or lang in display:
                return True
    return False


def parse_reorder_rules(config_str):
    aud_swaps = []
    sub_swaps = []
    if not config_str:
        return aud_swaps, sub_swaps

    for item in config_str.split(","):
        item = item.strip().lower()
        if not item:
            continue
        if "-" in item and item.replace("-", "").isdigit():
            nums = [int(x) for x in item.split("-") if x.isdigit()]
            if len(nums) == 2:
                aud_swaps.append([nums[0], nums[1]])
        elif item.startswith("aud="):
            val = item.split("=", 1)[1]
            if ":" in val:
                for sub_item in val.split(","):
                    parts = sub_item.split(":")
                    if len(parts) == 2:
                        p1 = int(parts[0]) if parts[0].strip().isdigit() else parts[0].strip()
                        p2 = int(parts[1]) if parts[1].strip().isdigit() else parts[1].strip()
                        aud_swaps.append([p1, p2])
        elif item.startswith("sub="):
            val = item.split("=", 1)[1]
            if ":" in val:
                for sub_item in val.split(","):
                    parts = sub_item.split(":")
                    if len(parts) == 2:
                        p1 = int(parts[0]) if parts[0].strip().isdigit() else parts[0].strip()
                        p2 = int(parts[1]) if parts[1].strip().isdigit() else parts[1].strip()
                        sub_swaps.append([p1, p2])
        elif ":" in item:
            parts = item.split(":", 1)
            pos_str = parts[0].strip()
            val_str = parts[1].strip()
            if pos_str.isdigit():
                pos = int(pos_str)
                aud_swaps.append([pos, val_str])

    return aud_swaps, sub_swaps




def parse_name_swap_rules(raw_swap):
    """Parse NAME_SWAP rules from numbered lists, pipe-separated, newline-separated, or colon/slash formats."""
    if not raw_swap:
        return []
    if isinstance(raw_swap, list):
        return [x for x in raw_swap if x and x[0]]
    if not isinstance(raw_swap, str):
        return []

    rules = []
    for raw_line in raw_swap.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        # Strip optional serial number prefix: "1. text", "2) text", "3 - text", "4: text"
        line = sub(r"^\s*\d+\s*(?:\.|\)|\s*-\s*|:\s+)\s*", "", line).strip()
        if not line:
            continue
        for chunk in line.split("|"):
            item = chunk.strip()
            if not item:
                continue
            if ":" in item:
                parts = item.split(":")
            elif "/" in item and not item.startswith(("http://", "https://")):
                s_parts = item.split("/")
                if len(s_parts) == 2:
                    parts = [s_parts[0], s_parts[1]]
                elif len(s_parts) >= 3:
                    parts = [s_parts[0], s_parts[1], "0", s_parts[2]]
                else:
                    parts = [item]
            else:
                parts = [item]
            if parts and parts[0]:
                rules.append(parts)
    return rules


def apply_name_swap(text, swaps, preserve_ext=True):
    if not text or not swaps:
        return text
    if isinstance(swaps, str):
        swaps = parse_name_swap_rules(swaps)

    def _swap_segment(seg):
        for swap in swaps:
            if not swap or not swap[0]:
                continue
            pattern = str(swap[0]).replace(r"\s", " ")
            res = str(swap[1]).replace(r"\s", " ") if len(swap) > 1 else ""
            cnt_raw = str(swap[2]).strip() if len(swap) > 2 else "0"
            sen = str(swap[3]).strip() if len(swap) > 3 else "NOFLAG"
            try:
                cnt = 0 if not cnt_raw else int(cnt_raw)
            except ValueError:
                cnt = 0
            flags = getattr(re, sen.upper(), 0)
            try:
                if pattern in seg:
                    seg = sub(re.escape(pattern), res, seg, cnt, flags=flags)
                else:
                    seg = sub(rf"{pattern}", res, seg, cnt, flags=flags)
            except re.error:
                try:
                    seg = sub(re.escape(pattern), res, seg, cnt, flags=flags)
                except Exception as e:
                    LOGGER.error(f"Swap Error: pattern: {pattern} res: {res}. Error: {e}")
                    continue
            except Exception as e:
                LOGGER.error(f"Swap Error: pattern: {pattern} res: {res}. Error: {e}")
                continue
        seg = sub(r"\[\s*\]|\(\s*\)", "", seg)
        return sub(r" {2,}", " ", seg).strip() if preserve_ext else sub(r" {2,}", " ", seg).strip(" ")

    if preserve_ext:
        orig_stem, ext = ospath.splitext(text)
        stem = sub(r"www\S+", "", orig_stem)
        stem = _swap_segment(stem)
        if not stem:
            stem = orig_stem
        if len(stem.encode()) > 255:
            LOGGER.error(f"Name Swap: {stem} is too long")
            return False
        return stem + ext

    # Caption / free-text mode: preserve HTML tags while swapping all text segments
    parts = re.split(r"(<[^>]+>)", text)
    out = []
    for part in parts:
        if part.startswith("<") and part.endswith(">"):
            out.append(part)
        else:
            out.append(_swap_segment(part))
    return "".join(out)


class TaskConfig:
    def __init__(self):
        self.mid = self.message.id
        self.user = self.message.from_user or self.message.sender_chat
        self._admin_user = self.user
        self.user_id = self.user.id
        self.user_dict = user_data.get(self.user_id, {})
        self.tmv_dump_rules = list(getattr(self.message, "_tmv_dump_rules", []) or [])
        self.tmv_auto_extract = bool(getattr(self.message, "_tmv_auto_extract", False))
        self.is_tmv = bool(getattr(self.message, "_tmv_monitor", False))
        if tmv_ov := getattr(self.message, "_tmv_overrides", None):
            merged_ud = dict(self.user_dict)
            for k, v in tmv_ov.items():
                if k == "UPLOAD_DEST":
                    continue
                merged_ud[k] = v
            self.user_dict = merged_ud
        self.metadata_processor = MetadataProcessor()
        self._load_user_metadata()
        self.dir = f"{DOWNLOAD_DIR}{self.mid}"
        self.up_dir = ""
        self.link = ""
        self.up_dest = ""
        self.drive_id = ""
        self.leech_dests = []
        self.leech_dest = ""
        self.cmd_up_dest = ""
        self.cmd_thread_id = None
        self.cmd_up_dests = []
        self.leech_thread_id = None
        self.dump_dest = ""
        self.key_dump_dests = []
        self.rc_flags = ""
        self.tag = ""
        self.name = ""
        # Requested output name supplied with the mirror/leech -n option.
        # Keep it separate because download backends overwrite self.name with
        # their detected source filename when a download completes.
        self.custom_name = ""
        self.subname = ""
        self.category = ""
        self.index_link = ""
        self.name_swap = ""
        self.thumbnail_layout = ""
        self.folder_name = ""
        self.split_size = 0
        self.max_split_size = 0
        self.split_mode = "part"
        self.multi = 0
        self.size = 0
        self.subsize = 0
        self.proceed_count = 0
        self.is_leech = False
        self.is_yt = False
        self.is_qbit = False
        self.is_mega = False
        self.is_nzb = False
        self.is_seedr = False
        self.is_jd = False
        self.is_clone = False
        self.is_uphoster = False
        self.is_gdrive = False
        self.is_rclone = False
        self.is_ytdlp = False
        self.is_alldebrid = False
        self._alldebrid_magnet_id = 0
        self.equal_splits = False
        self.buzzheavier = False
        self.zip_images = False
        self.merge_videos = False
        self.track_manager = False
        self.te_requested = False
        self.te_extract_kinds = []
        self.trim_arg = ""
        self.trim_ranges = []
        self.no_dump = False
        self.merged_source_videos = []
        self.merged_video_map = {}
        self.transmission_mode = "bot"
        self.extract = False
        self.compress = False
        self.select = False
        self.files_selected = False
        self.seed = False
        self.join = False
        self.private_link = False
        self.stop_duplicate = False
        self.auto_merge = False
        self.sample_video = False
        self.convert_audio = False
        self.convert_video = False
        self.screen_shots = False
        self.is_cancelled = False
        self.force_run = False
        self.force_download = False
        self.force_upload = False
        self.is_torrent = False
        self.as_med = False
        self.as_doc = False
        self.is_file = False
        self.hybrid_leech = False
        self.manual_merge = False
        self.manual_reorder = False
        self.manual_trim = False
        self.manual_extract = False
        self.manual_rm_stream = False
        self.bot_trans = False
        self.user_trans = False
        self.is_rss = getattr(self.message, "_rss_trigger", False)
        self.progress = True
        self.ffmpeg_cmds = None
        self.dump_chat = 0
        self.dump_msg_id = 0
        self.metadata_title = None
        self.chat_thread_id = None
        self.subproc = None
        self.thumb = None
        # A URL supplied explicitly with -t takes precedence over every saved/automatic thumbnail mode.
        self.thumb_url_override = False
        self._torbox_torrent_id = 0
        self._torbox_web_id = 0
        self.is_torbox = False
        self.excluded_extensions = []
        self.included_extensions = []
        self.split_ext_suffix = False
        self.clone_dump_chats = {}
        self.files_to_proceed = []
        self.is_super_chat = self.message.chat.type in [
            ChatType.SUPERGROUP,
            ChatType.CHANNEL,
            ChatType.FORUM,
        ]
        self.source_url = None
        self.bot_pm = Config.BOT_PM or self.user_dict.get("BOT_PM")
        self.pm_msg = None
        self.file_details = {}
        self.mode = tuple()
        self._post_dl_started = False

    def _set_mode_engine(self):
        if self.is_nzb and self.link and "/getnzb/api/" in self.link:
            try:
                nzb_id = self.link.split("/getnzb/api/")[1].split("?")[0]
                self.source_url = f"NZB: {nzb_id}"
            except Exception:
                self.source_url = "NZB Link"
        else:
            self.source_url = (
                self.link
                if len(self.link) > 0 and self.link.startswith("http")
                else (
                    f"https://t.me/share/url?url={self.link}"
                    if self.link
                    else self.message.link
                )
            )

        out_mode = f"#{'Leech' if self.is_leech else 'UphosterUpload' if self.is_uphoster else 'Clone' if self.is_clone else 'Mega' if self.up_dest in ('mega', 'mega:') else 'RClone' if self.up_dest.startswith('mrcc:') or is_rclone_path(self.up_dest) else 'GDrive' if self.up_dest.startswith(('mtp:', 'tp:', 'sa:')) or is_gdrive_id(self.up_dest) else 'UpHosters'}"
        out_mode += " (Zip)" if self.compress else " (Unzip)" if self.extract else ""

        self.is_rclone = is_rclone_path(self.link)
        self.is_gdrive = is_gdrive_link(self.source_url) if self.source_url else False
        self.is_mega = is_mega_link(self.link) if self.source_url else False

        in_mode = f"#{'Seedr' if self.is_seedr else 'Mega' if self.is_mega else 'qBit' if self.is_qbit else 'SABnzbd' if self.is_nzb else 'JDown' if self.is_jd else 'RCloneDL' if self.is_rclone else 'ytdlp' if self.is_ytdlp else 'GDrive' if (self.is_clone or self.is_gdrive) else 'Aria2' if (self.source_url and self.source_url != self.message.link) else 'TgMedia'}"

        self.mode = (in_mode, out_mode)

    def _ensure_mode(self):
        if not isinstance(getattr(self, 'mode', None), (tuple, list)) or len(self.mode) < 2:
            try:
                self._set_mode_engine()
            except Exception:
                in_m = '#Leech' if getattr(self, 'is_leech', False) else '#Direct'
                out_m = '#Leech' if getattr(self, 'is_leech', False) else '#Mirror'
                self.mode = (in_m, out_m)
        return self.mode

    @staticmethod
    def _normalize_mt_prefix(val):
        if isinstance(val, str) and val.startswith("mt:"):
            rest = val[3:]
            return f"mrcc:{rest}" if ":" in rest else f"mtp:{rest}"
        return val

    def _user_token_pickle_path(self):
        cfg_tok = str((getattr(self, "user_dict", {}) or {}).get("TOKEN_PICKLE") or "").strip()
        if cfg_tok and ospath.isfile(cfg_tok):
            return cfg_tok
        default_tok = f"tokens/{self.user_id}.pickle"
        if ospath.isfile(default_tok):
            return default_tok
        return None

    def get_token_path(self, dest):
        dest = self._normalize_mt_prefix(str(dest or ""))
        if dest.startswith("mtp:"):
            return self._user_token_pickle_path() or f"tokens/{self.user_id}.pickle"
        if dest.startswith("sa:"):
            return "accounts"
        if dest.startswith("tp:"):
            return "token.pickle"
        user_tok = self._user_token_pickle_path()
        if user_tok:
            return user_tok
        if Config.USE_SERVICE_ACCOUNTS:
            return "accounts"
        return "token.pickle"

    def get_config_path(self, dest):
        dest = self._normalize_mt_prefix(dest)
        return (
            f"rclone/{self.user_id}.conf" if dest.startswith("mrcc:") else "rclone.conf"
        )

    async def is_token_exists(self, path, status):
        if is_rclone_path(path):
            config_path = self.get_config_path(path)
            if config_path != "rclone.conf" and status == "up":
                self.private_link = True
            if not await aiopath.exists(config_path):
                raise ValueError(f"Rclone Config: {config_path} not Exists!")
        elif (
            status == "dl"
            and is_gdrive_link(path)
            or status == "up"
            and is_gdrive_id(path)
        ):
            token_path = self.get_token_path(path)
            if token_path.startswith("tokens/") and status == "up":
                self.private_link = True
            if not await aiopath.exists(token_path):
                raise ValueError(f"NO TOKEN! {token_path} not Exists!")

    def _resolve_dest_alias(self, raw_val):
        if not raw_val or isinstance(raw_val, int):
            return raw_val
        s_val = str(raw_val).strip()
        prefix = ""
        for p in ("b:", "u:", "h:"):
            if s_val.lower().startswith(p):
                prefix = s_val[:2]
                s_val = s_val[2:].strip()
                break
        user_up = (
            self.user_dict.get("UPLOAD_PATHS")
            if isinstance(self.user_dict.get("UPLOAD_PATHS"), dict)
            else {}
        )
        global_up = (
            Config.UPLOAD_PATHS if isinstance(Config.UPLOAD_PATHS, dict) else {}
        )
        dump_chats = dump_chats_for(self.user_id)
        mapped = user_up.get(s_val) or global_up.get(s_val) or dump_chats.get(s_val)
        if mapped is not None:
            mapped_str = str(mapped).strip()
            if prefix and not mapped_str.lower().startswith(("b:", "u:", "h:")):
                return f"{prefix}{mapped_str}"
            return mapped
        return raw_val

    def _add_dest_seat(self, seats, raw_val):
        if not raw_val:
            return
        resolved = self._resolve_dest_alias(raw_val)
        if isinstance(resolved, int):
            if resolved != self.user_id and (resolved, None) not in seats:
                seats.append((resolved, None))
            return
        text = str(resolved).strip()
        for p in ("b:", "u:", "h:"):
            if text.lower().startswith(p):
                text = text[len(p) :].strip()
        if not text or text.casefold() in ("pm", "dm", "me", "botpm"):
            return
        seat = parse_dest(text)
        if seat[0] and seat[0] != self.user_id and seat not in seats:
            seats.append(seat)

    def _collect_seats_from_raw(self, raw_src):
        seats = []
        if not raw_src:
            return seats
        if isinstance(raw_src, dict):
            for one in raw_src.values():
                self._add_dest_seat(seats, one)
        elif isinstance(raw_src, (list, tuple, set)):
            for one in raw_src:
                self._add_dest_seat(seats, one)
        elif isinstance(raw_src, int):
            self._add_dest_seat(seats, raw_src)
        elif isinstance(raw_src, str) and raw_src.strip():
            for token in re.split(r"[,\s]+", raw_src.strip()):
                self._add_dest_seat(seats, token)
        return seats

    def _auth_dump_seats(self):
        seats = []
        if Config.LEECH_LOG_CHAT:
            self._add_dest_seat(seats, Config.LEECH_LOG_CHAT)
        for src in (
            Config.LEECH_DUMP_CHATS,
            getattr(Config, "FFMPEG_DUMP", None),
            getattr(Config, "AUTO_MERGE_DUMP", None),
        ):
            for seat in self._collect_seats_from_raw(src):
                if seat not in seats:
                    seats.append(seat)
        return seats

    def _user_only_dump_seats(self):
        auth_seats = set(self._auth_dump_seats())
        auth_cids = {s[0] for s in auth_seats}
        user_seats = []
        for src in (
            self.user_dict.get("LEECH_DUMP_CHATS"),
            self.user_dict.get("LEECH_DUMP_CHAT"),
            self.user_dict.get("FFMPEG_DUMP"),
            self.user_dict.get("AUTO_MERGE_DUMP"),
        ):
            for seat in self._collect_seats_from_raw(src):
                if seat not in auth_seats and seat[0] not in auth_cids and seat not in user_seats:
                    user_seats.append(seat)
        return user_seats

    def is_excluded_user_dump(self, dest, thread_id=None):
        if not getattr(self, "no_dump", False) or not dest:
            return False
        auth_seats = set(self._auth_dump_seats())
        if (dest, thread_id) in auth_seats or (dest, None) in auth_seats:
            return False
        user_seats = self._user_only_dump_seats()
        user_cids = {s[0] for s in user_seats}
        return (dest, thread_id) in user_seats or dest in user_cids

    def own_leech_dests(self):
        seats = []
        # 1. Global LEECH_LOG_CHAT (auth/bot dump - always preserved even with -nodump)
        if Config.LEECH_LOG_CHAT:
            self._add_dest_seat(seats, Config.LEECH_LOG_CHAT)
        # 2 & 3. User LEECH_DUMP_CHATS / legacy LEECH_DUMP_CHAT (excluded when -nodump is active)
        if not getattr(self, "no_dump", False):
            mine = self.user_dict.get("LEECH_DUMP_CHATS")
            if isinstance(mine, dict):
                for one in mine.values():
                    self._add_dest_seat(seats, one)
            elif isinstance(mine, (list, tuple, set)):
                for one in mine:
                    self._add_dest_seat(seats, one)
            elif isinstance(mine, str) and mine.strip():
                for token in re.split(r"[,\s]+", mine.strip()):
                    self._add_dest_seat(seats, token)
            legacy = self.user_dict.get("LEECH_DUMP_CHAT")
            if legacy:
                if isinstance(legacy, int):
                    self._add_dest_seat(seats, legacy)
                elif isinstance(legacy, str):
                    for token in re.split(r"[,\s]+", legacy.strip()):
                        self._add_dest_seat(seats, token)
        # 4. Owner Config.LEECH_DUMP_CHATS (auth/bot dumps - always preserved even with -nodump)
        owner_dumps = Config.LEECH_DUMP_CHATS
        if isinstance(owner_dumps, dict):
            for one in owner_dumps.values():
                self._add_dest_seat(seats, one)
        # 5. FFmpeg preset dump destinations (if -ff configured)
        for one in getattr(self, "key_dump_dests", ()):
            self._add_dest_seat(seats, one)
        return seats

    async def resolve_dump_dest(self, wanted):
        dump_chats = dump_chats_for(self.user_id)
        found = dump_chats.get(wanted)
        if found is not None:
            return found
        resolved = self._resolve_dest_alias(wanted)
        if resolved != wanted:
            return resolved
        w_str = str(wanted).strip()
        for p in ("b:", "u:", "h:"):
            if w_str.lower().startswith(p):
                w_str = w_str[len(p) :].strip()
        chat_part = w_str.partition("|")[0].strip()
        if chat_part.lstrip("-").isdigit() or chat_part.startswith("@"):
            return w_str
        if not dump_chats:
            raise ValueError(f"Unknown dump chat '{wanted}'! Configured dumps: none")
        picked, is_cancelled = await open_dump_chat_btns(
            self.message, dump_chats, wanted
        )
        if is_cancelled:
            self.is_cancelled = True
            return None
        if not picked:
            raise ValueError("No dump chat selected!")
        return picked
    def _load_user_metadata(self):
            set_all_meta = self.user_dict.get("SET_ALL_METADATA_ENABLE", False) and self.user_dict.get(
                "SET_ALL_METADATA"
            )
            if set_all_meta:
                v = self.user_dict.get("SET_ALL_METADATA")
                if isinstance(v, dict):
                    parsed_v = self.metadata_processor.parse_string(v)
                elif isinstance(v, str) and v.strip():
                    # Plain branding string → expand to every supported field so
                    # Title and all other tags receive the same value.
                    parsed = self.metadata_processor.parse_string(v)
                    if len(parsed) == 1 and "title" in parsed:
                        brand = parsed["title"]
                        parsed_v = {
                            field: brand
                            for field in MetadataProcessor.ALLOWED_METADATA_FIELDS
                        }
                    else:
                        parsed_v = parsed
                else:
                    parsed_v = {}
                # Always ensure title is present when any value was configured.
                if parsed_v and "title" not in {k.lower() for k in parsed_v}:
                    # Prefer writing_library / comment / first value as title fallback.
                    fallback = (
                        parsed_v.get("writing_library")
                        or parsed_v.get("comment")
                        or next(iter(parsed_v.values()), "")
                    )
                    if fallback:
                        parsed_v["title"] = str(fallback)
                # Apply the same metadata to container + every stream type.
                self.default_metadata_dict = dict(parsed_v)
                self.video_metadata_dict = dict(parsed_v)
                self.audio_metadata_dict = dict(parsed_v)
                self.subtitle_metadata_dict = dict(parsed_v)
            else:
                # Generic metadata from user settings is the base for every stream.
                # Stream-specific settings override matching generic keys.
                raw_default = self.user_dict.get("METADATA", {})
                default_meta = self.metadata_processor.parse_string(raw_default)
                raw_audio = self.user_dict.get("AUDIO_METADATA", {})
                raw_video = self.user_dict.get("VIDEO_METADATA", {})
                raw_subtitle = self.user_dict.get("SUBTITLE_METADATA", {})
                audio_meta = self.metadata_processor.parse_string(raw_audio)
                video_meta = self.metadata_processor.parse_string(raw_video)
                subtitle_meta = self.metadata_processor.parse_string(raw_subtitle)
                self.default_metadata_dict = dict(default_meta)
                self.video_metadata_dict = {**default_meta, **video_meta}
                self.audio_metadata_dict = {**default_meta, **audio_meta}
                self.subtitle_metadata_dict = {**default_meta, **subtitle_meta}

    async def assign_task_user(self, raw_target):
        if not raw_target:
            return True
        from .telegram_helper.filters import CustomFilters
        if not (await CustomFilters.sudo("", self.message) or await CustomFilters.authorized("", self.message) or await CustomFilters.authorized_uset("", self.message)):
            await send_message(
                self.message,
                "<b>❌ The <code>-id</code> flag is only available to authorized users.</b>",
            )
            return False

        raw_tokens = str(raw_target).strip().split()
        raw_str = raw_tokens[0] if raw_tokens else ""
        target_uid = None
        resolved_user = None

        if raw_str.lstrip("-").isdigit():
            target_uid = int(raw_str)
            for cli in (self.client, getattr(TgClient, "user", None)):
                if cli is None:
                    continue
                try:
                    resolved_user = await cli.get_users(target_uid)
                    if isinstance(resolved_user, list):
                        resolved_user = resolved_user[0] if resolved_user else None
                    if resolved_user is not None:
                        break
                except Exception:
                    resolved_user = None
        else:
            uname = raw_str.lstrip("@").strip()
            if not uname:
                await send_message(self.message, "<b>❌ Invalid target user for <code>-id</code>.</b>")
                return False
            for cli in (self.client, getattr(TgClient, "user", None)):
                if cli is None:
                    continue
                try:
                    resolved_user = await cli.get_users(uname)
                    if isinstance(resolved_user, list):
                        resolved_user = resolved_user[0] if resolved_user else None
                    if resolved_user is not None:
                        target_uid = resolved_user.id
                        break
                except Exception:
                    resolved_user = None
            if not target_uid:
                for uid_cand, udata in list(user_data.items()):
                    if isinstance(udata, dict):
                        stored_u = str(udata.get("USERNAME") or udata.get("username") or "").lstrip("@").strip()
                        if stored_u and stored_u.casefold() == uname.casefold():
                            target_uid = int(uid_cand)
                            break
            # Fallback: lookup user by username in MongoDB (DATABASE_URL)
            if not target_uid:
                try:
                    from .ext_utils.db_handler import _part, database
                    if database.db is not None:
                        row = await database.db.users[_part()].find_one(
                            {
                                "$or": [
                                    {"USERNAME": {"$regex": f"^@?{re.escape(uname)}$", "$options": "i"}},
                                    {"username": {"$regex": f"^@?{re.escape(uname)}$", "$options": "i"}},
                                ]
                            }
                        )
                        if row and row.get("_id"):
                            target_uid = int(row["_id"])
                            row.pop("_id", None)
                            user_data.setdefault(target_uid, row)
                except Exception as db_err:
                    LOGGER.debug("DB username lookup failed for %s: %s", uname, db_err)

        if not target_uid or target_uid <= 0:
            await send_message(
                self.message,
                f"<b>❌ Could not resolve target user:</b> <code>{escape(raw_str)}</code>",
            )
            return False

        ud = user_data.get(target_uid)
        if not isinstance(ud, dict):
            ud = {}
            try:
                from .ext_utils.db_handler import _part, database
                if database.db is not None:
                    row = await database.db.users[_part()].find_one({"_id": {"$in": [target_uid, str(target_uid)]}})
                    if isinstance(row, dict):
                        row.pop("_id", None)
                        ud = row
                        user_data[target_uid] = ud
            except Exception as db_err:
                LOGGER.debug("DB user_data lookup failed for %s: %s", target_uid, db_err)

        self._operator_id = self.message.from_user.id if getattr(self.message, 'from_user', None) else self.user_id
        self._assigned_by_id = True
        self.user_id = target_uid
        self.user_dict = ud if isinstance(ud, dict) else {}
        if resolved_user is not None:
            self.user = resolved_user
            self.tag = resolved_user.mention(style="html")
        else:
            self.tag = f"<a href='tg://user?id={target_uid}'>User {target_uid}</a>"
        self._load_user_metadata()
        LOGGER.info("User assigned task %s to user %s via -id", self.mid, target_uid)
        return True

    async def before_start(self):
        if isinstance(self.link, str) and self.link.startswith("mt:"):
            self.link = self._normalize_mt_prefix(self.link)
        if isinstance(self.up_dest, str) and self.up_dest.startswith("mt:"):
            self.up_dest = self._normalize_mt_prefix(self.up_dest)
        if self.buzzheavier and not self.up_dest:
            self.up_dest = "buzzheavier"
        raw_swap = (
            self.name_swap
            or self.user_dict.get("NAME_SWAP")
            or self.user_dict.get("NAME_SUBSTITUTE")
            or Config.NAME_SWAP
            or ""
        )
        self.name_swap = parse_name_swap_rules(raw_swap)
        ie_val = self.user_dict.get("INCLUDED_EXTENSIONS")
        if ie_val:
            self.included_extensions = [
                f".{x.strip().lower().lstrip('.')}"
                for x in (ie_val.split() if isinstance(ie_val, str) else ie_val)
                if str(x).strip()
            ]
        elif "INCLUDED_EXTENSIONS" not in self.user_dict:
            self.included_extensions = list(included_extensions)
        self.split_ext_suffix = bool(
            self.split_ext_suffix
            or self.user_dict.get("SPLIT_EXT_SUFFIX")
            or (Config.SPLIT_EXT_SUFFIX and "SPLIT_EXT_SUFFIX" not in self.user_dict)
        )
        self.excluded_extensions = self.user_dict.get("EXCLUDED_EXTENSIONS") or (
            excluded_extensions
            if "EXCLUDED_EXTENSIONS" not in self.user_dict
            else ["aria2", "!qB"]
        )
        if not self.rc_flags:
            if self.user_dict.get("RCLONE_FLAGS"):
                self.rc_flags = self.user_dict["RCLONE_FLAGS"]
            elif "RCLONE_FLAGS" not in self.user_dict and Config.RCLONE_FLAGS:
                self.rc_flags = Config.RCLONE_FLAGS
        if self.link not in ["rcl", "gdl"]:
            if not self.is_jd:
                if is_rclone_path(self.link):
                    if not self.link.startswith("mrcc:") and self.user_dict.get(
                        "USER_TOKENS", False
                    ):
                        self.link = f"mrcc:{self.link}"
                    await self.is_token_exists(self.link, "dl")
                elif is_gdrive_link(self.link):
                    if not self.link.startswith(
                        ("mtp:", "tp:", "sa:")
                    ) and self.user_dict.get("USER_TOKENS", False):
                        self.link = f"mtp:{self.link}"
                    await self.is_token_exists(self.link, "dl")
        elif self.link == "rcl":
            if not self.is_ytdlp and not self.is_jd:
                self.link = await RcloneList(self).get_rclone_path("rcd")
                if not is_rclone_path(self.link):
                    raise ValueError(self.link)
        elif self.link == "gdl":
            if not self.is_ytdlp and not self.is_jd:
                self.link = await GoogleDriveList(self).get_target_id("gdd")
                if not is_gdrive_id(self.link):
                    raise ValueError(self.link)

        self.transmission_mode = Config.TRANSMISSION_MODE

        if self.user_dict.get("UPLOAD_PATHS", False):
            if self.up_dest in self.user_dict["UPLOAD_PATHS"]:
                self.up_dest = self.user_dict["UPLOAD_PATHS"][self.up_dest]
        elif "UPLOAD_PATHS" not in self.user_dict and Config.UPLOAD_PATHS:
            if self.up_dest in Config.UPLOAD_PATHS:
                self.up_dest = Config.UPLOAD_PATHS[self.up_dest]

        if self.category and not self.is_leech:
            dcats = fetch_drive_cat(self.user_id)
            default_id = self.user_dict.get("GDRIVE_ID") or Config.GDRIVE_ID
            default_index = self.user_dict.get("INDEX_URL") or Config.INDEX_URL
            merged_cats = {
                "Default": {"drive_id": default_id, "index_link": default_index},
                **dcats,
                **categories_dict,
            }
            if self.category == "gdl":
                self.up_dest = "gdl"
            elif self.category == "gd":
                self.up_dest = default_id
                self.index_link = default_index
            elif "|" in self.category:
                parts = self.category.split("|", 1)
                self.up_dest = parts[0]
                self.index_link = parts[1] if len(parts) > 1 else ""
            elif is_gdrive_id(self.category):
                self.up_dest = self.category
            elif self.category in merged_cats:
                self.up_dest = merged_cats[self.category]["drive_id"]
                self.index_link = merged_cats[self.category].get("index_link", "")
            else:
                drive_id, index_link, is_cancelled = await open_category_btns(
                    self.message
                )
                if is_cancelled:
                    self.is_cancelled = True
                    return
                if drive_id:
                    self.up_dest = drive_id
                    self.index_link = index_link or ""
            gc_used = True
        else:
            gc_used = False

        enable_ffc = self.user_dict.get("ENABLE_FFMPEG_CMDS") if "ENABLE_FFMPEG_CMDS" in self.user_dict else Config.ENABLE_FFMPEG_CMDS
        user_ff = self.user_dict.get("FFMPEG_CMDS") or {}
        global_ff = Config.FFMPEG_CMDS or {}
        ffmpeg_dict = {**global_ff, **user_ff} if isinstance(user_ff, dict) and isinstance(global_ff, dict) else (user_ff or global_ff or {})

        DEFAULT_BLOCKED_FFMPEG = {
            "compress": [
                "-i mltb.video -c:v libx264 -crf 28 -preset medium -c:a aac -b:a 128k mltb -del"
            ],
            "encode": [
                "-i mltb.video -c:v libx265 -crf 28 -preset medium -c:a aac -b:a 128k mltb -del"
            ],
            "watermark": [
                "-i mltb.video -vf \"drawtext=text='anizoneflix':fontcolor=red:fontsize=48:x=w-tw-20:y=20\" -map 0:v -map 0:a? -c:v libx264 -c:a copy mltb -del"
            ]
        }
        for b_key, b_cmd in DEFAULT_BLOCKED_FFMPEG.items():
            if b_key not in ffmpeg_dict:
                ffmpeg_dict[b_key] = b_cmd

        if not enable_ffc:
            self.ffmpeg_cmds = None

        if enable_ffc and self.ffmpeg_cmds is not None:
            raw_input = self.ffmpeg_cmds if isinstance(self.ffmpeg_cmds, (list, set, tuple)) else [self.ffmpeg_cmds]
            keys = []
            custom_cmd_strings = []
            for item in raw_input:
                if isinstance(item, str):
                    if item.strip().startswith("-i "):
                        custom_cmd_strings.append(item.strip())
                    else:
                        for sub_k in item.split(","):
                            if sub_k.strip():
                                keys.append(sub_k.strip().lower())
                else:
                    keys.append(str(item).strip().lower())

            valid = {
                str(key).lower(): (cmds if isinstance(cmds, (list, tuple)) else [cmds])
                for key, cmds in ffmpeg_dict.items()
            } if isinstance(ffmpeg_dict, dict) else {}

            enc_enabled = Config.ENABLE_ENCODE and (self.user_dict.get("ENABLE_ENCODE") if "ENABLE_ENCODE" in self.user_dict else True)
            com_enabled = Config.ENABLE_COMPRESS and (self.user_dict.get("ENABLE_COMPRESS") if "ENABLE_COMPRESS" in self.user_dict else True)
            wm_enabled = Config.ENABLE_WATERMARK and (self.user_dict.get("ENABLE_WATERMARK") if "ENABLE_WATERMARK" in self.user_dict else True)

            allowed_keys = []
            blocked_keys = []
            for k in keys:
                if k == "encode" and not enc_enabled:
                    blocked_keys.append(k)
                elif k == "compress" and not com_enabled:
                    blocked_keys.append(k)
                elif k == "watermark" and not wm_enabled:
                    blocked_keys.append(k)
                else:
                    allowed_keys.append(k)

            if blocked_keys:
                await send_message(
                    self.message,
                    f"FFmpeg feature option(s) disabled: {', '.join(blocked_keys)}.",
                )

            if missing := [key for key in allowed_keys if key not in valid]:
                await send_message(
                    self.message,
                    f"Unknown FFmpeg Cmds key(s): {', '.join(map(str, missing))}. Check FF Media Settings in /bsetting.",
                )

            resolved_cmds = [
                value for key in allowed_keys if key in valid for value in valid[key]
            ]
            resolved_cmds.extend(custom_cmd_strings)
            self.ffmpeg_cmds = resolved_cmds or None

            user_dump = {} if getattr(self, "no_dump", False) else (self.user_dict.get("FFMPEG_DUMP") or {})
            global_dump = Config.FFMPEG_DUMP or {}
            dump_chats = dict(Config.LEECH_DUMP_CHATS or {}) if getattr(self, "no_dump", False) else dump_chats_for(self.user_id)
            has_preset_dump = False
            for k in keys:
                d_val = user_dump.get(k) or global_dump.get(k)
                if d_val:
                    resolved_dest = dump_chats.get(d_val) or (Config.LEECH_DUMP_CHATS or {}).get(d_val) or d_val
                    if resolved_dest and resolved_dest not in self.key_dump_dests:
                        self.key_dump_dests.append(resolved_dest)
                        has_preset_dump = True

            if has_preset_dump:
                self.has_preset_dump = True
                if not self.dump_dest:
                    self.dump_dest = self.key_dump_dests[0]
            else:
                self.has_preset_dump = False

        if getattr(self, "trim_arg", "") and not getattr(self, "trim_ranges", None):
            from .video_utils.tjml_tools import parse_trim_ranges
            parsed_trim = parse_trim_ranges(str(self.trim_arg))
            if not parsed_trim:
                raise ValueError(
                    "Invalid -trim format! Use: 00:01:30-00:05:00, 90-300, 00:10:00, or comma-separated ranges."
                )
            self.trim_ranges = parsed_trim

        self.metadata_title = self.user_dict.get("METADATA")

        if not self.is_leech:
            self.stop_duplicate = (
                self.user_dict.get("STOP_DUPLICATE")
                or "STOP_DUPLICATE" not in self.user_dict
                and Config.STOP_DUPLICATE
            )
            if not gc_used:
                default_upload = (
                    self.user_dict.get("DEFAULT_UPLOAD", "") or Config.DEFAULT_UPLOAD
                )
                if not self.is_uphoster and (
                    (not self.up_dest and default_upload == "rc")
                    or self.up_dest == "rc"
                ):
                    self.up_dest = (
                        self.user_dict.get("RCLONE_PATH") or Config.RCLONE_PATH
                    )
                elif not self.is_uphoster and (
                    (not self.up_dest and default_upload == "gd")
                    or self.up_dest == "gd"
                ):
                    self.up_dest = self.user_dict.get("GDRIVE_ID") or Config.GDRIVE_ID
                elif not self.is_uphoster and (
                    (not self.up_dest and default_upload == "mega")
                    or self.up_dest == "mega"
                ):
                    self.up_dest = "mega:"

                _uphoster_names = {
                    "uphoster", "ddl", "gofile", "gf", "buzzheavier", "bh",
                    "pixeldrain", "pd", "devuploads", "vikingfile", "gdflix",
                    "hubcloud", "filepress", "lulustream", "streamtape",
                    "filemoon", "uploadhub", "filestreams", "terabox", "tbx",
                }
                if self.up_dest and not self.is_uphoster:
                    parts_up = [x.strip().lower() for x in str(self.up_dest).split(",") if x.strip()]
                    if parts_up and all(x in _uphoster_names for x in parts_up):
                        self.is_uphoster = True
                if self.is_uphoster and not self.up_dest:
                    uphoster_service = self.user_dict.get("UPHOSTER_SERVICE", "gofile")
                    services = uphoster_service.split(",")
                    for service in services:
                        service = service.strip().lower()
                        # GoFile, BuzzHeavier, and PixelDrain support guest/anonymous uploads
                        # when no token is configured; authenticated accounts still use theirs.
                        if service == "devuploads" and not (
                            self.user_dict.get("DEVUPLOADS_KEY") or Config.DEVUPLOADS_KEY
                        ):
                            raise ValueError("No DevUploads Key Found!")
                    self.up_dest = "Uphoster"

            if not self.up_dest:
                raise ValueError("No Upload Destination!")

            if self.up_dest in ("gdl", "rcl"):
                pass
            elif is_gdrive_id(self.up_dest):
                if not self.up_dest.startswith(
                    ("mtp:", "tp:", "sa:")
                ) and self.user_dict.get("USER_TOKENS", False):
                    self.up_dest = f"mtp:{self.up_dest}"
            elif self.up_dest == "mega:":
                pass
            elif is_rclone_path(self.up_dest):
                if not self.up_dest.startswith("mrcc:") and self.user_dict.get(
                    "USER_TOKENS", False
                ):
                    self.up_dest = f"mrcc:{self.up_dest}"
                self.up_dest = self.up_dest.strip("/")
            elif self.is_uphoster:
                pass
            else:
                raise ValueError("Wrong Upload Destination!")

            if (
                self.up_dest not in ["rcl", "gdl"]
                and not self.is_uphoster
                and self.up_dest != "mega:"
            ):
                await self.is_token_exists(self.up_dest, "up")

            if self.up_dest == "rcl":
                if self.is_clone:
                    if not is_rclone_path(self.link):
                        raise ValueError(
                            "You can't clone from different types of tools"
                        )
                    config_path = self.get_config_path(self.link)
                else:
                    config_path = None
                self.up_dest = await RcloneList(self).get_rclone_path(
                    "rcu", config_path
                )
                if not is_rclone_path(self.up_dest):
                    raise ValueError(self.up_dest)
            elif self.up_dest == "gdl":
                if self.is_clone:
                    if not is_gdrive_link(self.link):
                        raise ValueError(
                            "You can't clone from different types of tools"
                        )
                    token_path = self.get_token_path(self.link)
                else:
                    token_path = None
                self.up_dest = await GoogleDriveList(self).get_target_id(
                    "gdu", token_path
                )
                if not is_gdrive_id(self.up_dest):
                    raise ValueError(self.up_dest)
            elif self.is_clone:
                if is_gdrive_link(self.link) and self.get_token_path(
                    self.link
                ) != self.get_token_path(self.up_dest):
                    raise ValueError("You must use the same token to clone!")
                elif is_rclone_path(self.link) and self.get_config_path(
                    self.link
                ) != self.get_config_path(self.up_dest):
                    raise ValueError("You must use the same config to clone!")
        else:
            # Always deliver leeched files to User PM through the bot
            self.bot_pm = True
            self.leech_dests = self.own_leech_dests()
            self.cmd_up_dests = []

            self.transmission_mode = Config.TRANSMISSION_MODE
            raw_cmd_up = self.up_dest
            self.cmd_up_dest = ""
            self.up_dest = ""
            if raw_cmd_up:
                tokens = (
                    [str(raw_cmd_up)]
                    if isinstance(raw_cmd_up, int)
                    else [t for t in re.split(r"[,\s]+", str(raw_cmd_up).strip()) if t]
                )
                for tok in tokens:
                    resolved_tok = str(self._resolve_dest_alias(tok)).strip()
                    if resolved_tok.startswith("b:"):
                        resolved_tok = resolved_tok.replace("b:", "", 1)
                        self.transmission_mode = "bot"
                    elif resolved_tok.startswith("u:"):
                        resolved_tok = resolved_tok.replace("u:", "", 1)
                        self.transmission_mode = "user"
                    elif resolved_tok.startswith("h:"):
                        resolved_tok = resolved_tok.replace("h:", "", 1)
                        self.transmission_mode = "both"
                    if resolved_tok.lower() in ("pm", "dm", "me", "botpm"):
                        chat, thread = self.user_id, None
                    else:
                        chat, thread = parse_dest(resolved_tok)
                    if chat:
                        if not self.cmd_up_dest:
                            self.cmd_up_dest = chat
                            self.cmd_thread_id = thread
                        if (chat, thread) not in self.cmd_up_dests:
                            self.cmd_up_dests.append((chat, thread))
                        if chat != self.user_id and (chat, thread) not in self.leech_dests:
                            self.leech_dests.append((chat, thread))

            if self.bot_trans:
                self.transmission_mode = "bot"
            if self.user_trans:
                self.transmission_mode = "user"
            if self.hybrid_leech:
                self.transmission_mode = "both"

            if getattr(self, "no_dump", False):
                self.dump_dest = ""
                self.leech_dests = [
                    seat for seat in self.leech_dests
                    if not self.is_excluded_user_dump(seat[0], seat[1])
                ]

            resolved_ud_seats = []
            if self.dump_dest:
                ud_tokens = [
                    t for t in re.split(r"[,\s]+", str(self.dump_dest).strip()) if t
                ]
                for tok in ud_tokens:
                    tok_str = str(tok).strip()
                    if tok_str.startswith("b:"):
                        tok_str = tok_str.replace("b:", "", 1)
                        if not (self.bot_trans or self.user_trans or self.hybrid_leech):
                            self.transmission_mode = "bot"
                    elif tok_str.startswith("u:"):
                        tok_str = tok_str.replace("u:", "", 1)
                        if not (self.bot_trans or self.user_trans or self.hybrid_leech):
                            self.transmission_mode = "user"
                    elif tok_str.startswith("h:"):
                        tok_str = tok_str.replace("h:", "", 1)
                        if not (self.bot_trans or self.user_trans or self.hybrid_leech):
                            self.transmission_mode = "both"
                    if tok_str.lower() in ("pm", "dm", "me", "botpm"):
                        continue
                    resolved_ud = await self.resolve_dump_dest(tok_str)
                    if self.is_cancelled:
                        return
                    if resolved_ud:
                        seat = parse_dest(resolved_ud)
                        if seat[0] and seat[0] != self.user_id:
                            if seat not in resolved_ud_seats:
                                resolved_ud_seats.append(seat)
                            if seat not in self.leech_dests:
                                self.leech_dests.insert(0, seat)

            # Determine primary dump upload destination (never the authorized source group chat):
            # 1) Bot Settings Dump (Config.LEECH_LOG_CHAT) — always upload here first when set,
            #    then bot copies sequentially to User PM and all additional destinations.
            # 2) Explicit -ud dump chat, 3) Explicit -up dump chat (if not PM),
            # 4) First configured dump in self.leech_dests,
            # 5) Empty string "" -> uploads directly to User PM via TgClient.bot
            parsed_bot_dump, parsed_bot_dump_thread = (
                parse_dest(Config.LEECH_LOG_CHAT) if Config.LEECH_LOG_CHAT else ("", None)
            )
            if parsed_bot_dump and parsed_bot_dump != self.user_id:
                self.up_dest, self.chat_thread_id = parsed_bot_dump, parsed_bot_dump_thread
            elif resolved_ud_seats:
                self.up_dest, self.chat_thread_id = resolved_ud_seats[0]
            elif self.cmd_up_dest and self.cmd_up_dest != self.user_id:
                self.up_dest, self.chat_thread_id = self.cmd_up_dest, self.cmd_thread_id
            elif self.leech_dests:
                self.up_dest, self.chat_thread_id = self.leech_dests[0]
            else:
                self.up_dest, self.chat_thread_id = "", None

            if self.up_dest:
                if not isinstance(self.up_dest, int):
                    self.up_dest, self.chat_thread_id = parse_dest(self.up_dest)

                if self.transmission_mode in ("user", "both"):
                    if not TgClient.user:
                        self.transmission_mode = "bot"
                    else:
                        try:
                            await TgClient.ensure_peer(
                                TgClient.user, self.up_dest, fallback_client=self.client
                            )
                            chat = await TgClient.user.get_chat(self.up_dest)
                        except Exception:
                            chat = None
                        if chat is None:
                            self.transmission_mode = "bot"
                        elif chat.type not in [
                            ChatType.SUPERGROUP,
                            ChatType.CHANNEL,
                            ChatType.GROUP,
                            ChatType.FORUM,
                        ]:
                            self.transmission_mode = "bot"

                try:
                    chat = await self.client.get_chat(self.up_dest)
                except Exception:
                    chat = None
                if chat is None:
                    if self.transmission_mode == "bot":
                        LOGGER.warning(
                            f"Bot cannot access dump chat {self.up_dest}; falling back to Bot PM upload"
                        )
                        self.up_dest, self.chat_thread_id = "", None
                else:
                    uploader_id = self.client.me.id
                    if chat.type in [
                        ChatType.SUPERGROUP,
                        ChatType.CHANNEL,
                        ChatType.GROUP,
                        ChatType.FORUM,
                    ]:
                        member = await chat.get_member(uploader_id)
                        if (
                            not member.privileges
                            or not member.privileges.can_manage_chat
                            or not member.privileges.can_delete_messages
                        ):
                            if self.transmission_mode == "bot":
                                LOGGER.warning(
                                    f"Bot lacks privileges in dump chat {self.up_dest}; falling back to Bot PM upload"
                                )
                                self.up_dest, self.chat_thread_id = "", None
                            else:
                                self.transmission_mode = "user"
                    else:
                        if self.transmission_mode == "bot":
                            try:
                                await self.client.send_chat_action(
                                    self.up_dest, ChatAction.TYPING
                                )
                            except Exception:
                                self.up_dest, self.chat_thread_id = "", None
                        else:
                            self.transmission_mode = "user"
            elif self.transmission_mode in ("user", "both") and not TgClient.user:
                self.transmission_mode = "bot"

            explicit_split = bool(self.split_size)
            if self.split_size:
                if str(self.split_size).isdigit():
                    self.split_size = int(self.split_size)
                else:
                    self.split_size = get_size_bytes(self.split_size)
            self.max_split_size = (
                TgClient.max_split_size_for_user(self.user_id, self.user_dict)
                if ((TgClient.user or TgClient.helper_users) and not self.bot_trans)
                else TgClient.BOT_MAX_BYTES
            )
            self.max_split_size = int(self.max_split_size or 0) or TgClient.MAX_SPLIT_SIZE or TgClient.BOT_MAX_BYTES
            self.split_size = (
                self.split_size
                or self.user_dict.get("LEECH_SPLIT_SIZE")
                or Config.LEECH_SPLIT_SIZE
                or self.max_split_size
            )
            self.equal_splits = (
                self.user_dict.get("EQUAL_SPLITS")
                or Config.EQUAL_SPLITS
                and "EQUAL_SPLITS" not in self.user_dict
            )
            if (
                not explicit_split
                and self.max_split_size == TgClient.TELEGRAM_PREMIUM_MAX_BYTES
                and int(self.split_size or 0) in (2_000_000_000, TgClient.BOT_MAX_BYTES, 2_147_483_648, 4_000_000_000)
            ):
                self.split_size = TgClient.TELEGRAM_PREMIUM_MAX_BYTES
            self.split_size = min(int(self.split_size or self.max_split_size), self.max_split_size)
            if self.split_size <= 0:
                self.split_size = self.max_split_size

            if not self.as_doc:
                self.as_doc = (
                    not self.as_med
                    if self.as_med
                    else (
                        self.user_dict.get("AS_DOCUMENT", False)
                        or Config.AS_DOCUMENT
                        and "AS_DOCUMENT" not in self.user_dict
                    )
                )

            self.thumbnail_layout = (
                self.thumbnail_layout
                or self.user_dict.get("THUMBNAIL_LAYOUT", False)
                or (
                    Config.THUMBNAIL_LAYOUT
                    if "THUMBNAIL_LAYOUT" not in self.user_dict
                    else ""
                )
            )

            self.split_mode = (
                self.user_dict.get("SPLIT_MODE")
                or getattr(Config, "SPLIT_MODE", "part")
            )

            if not self.auto_merge:
                self.auto_merge = self.user_dict.get("AUTO_MERGE", False) or (
                    "AUTO_MERGE" not in self.user_dict
                    and getattr(Config, "AUTO_MERGE", False)
                )

            if self.thumb and self.thumb != "none":
                if is_telegram_link(self.thumb):
                    msg = (await get_tg_link_message(self.thumb))[0]
                    self.thumb = (
                        await create_thumb(msg) if msg.photo or msg.document else ""
                    )
                elif self.thumb.startswith("http"):
                    self.thumb = await download_image_thumb(self.thumb)
    async def get_tag(self, text: list):
        if getattr(self, "_assigned_by_id", False) and self.user is getattr(self, "_admin_user", None):
            return
        if len(text) > 1 and text[1].startswith("Tag: "):
            user_info = text[1].split("Tag: ")
            if len(user_info) >= 3:
                id_ = user_info[-1]
                self.tag = escape(" ".join(user_info[:-1]))
            else:
                tag, id_ = text[1].split("Tag: ")[1].split()
                self.tag = escape(tag)
            self.user = self.message.from_user = await self.client.get_users(int(id_))
            self.user_id = self.user.id
            self.user_dict = user_data.get(self.user_id, {})
            with suppress(Exception):
                await self.message.unpin()
        if self.user:
            if username := self.user.username:
                self.tag = f"@{username}"
            elif hasattr(self.user, "mention"):
                # Call it explicitly with HTML style instead of relying on the
                # bare property's default style/escaping - every message that
                # uses self.tag is sent as HTML, so an unescaped or wrongly
                # styled mention here breaks the surrounding tags (unclosed
                # <a href=...>, swallowed text) for the rest of the message.
                self.tag = self.user.mention(style="html")
            else:
                self.tag = escape(str(self.user.title or ""))

    @new_task
    async def run_multi(self, input_list, obj):
        await sleep(getattr(Config, "MULTI_TIMEGAP", 3) or 0)
        if not self.multi_tag and self.multi > 1:
            self.multi_tag = token_hex(3)
            multi_tags.add(self.multi_tag)
        elif self.multi <= 1:
            if self.multi_tag in multi_tags:
                multi_tags.discard(self.multi_tag)
            return
        if self.multi_tag and self.multi_tag not in multi_tags:
            await send_message(
                self.message, f"{self.tag} Multi Task has been cancelled!"
            )
            await send_status_message(self.message)
            async with task_dict_lock:
                for fd_name, fd_val in self.same_dir.items():
                    if str(fd_name).startswith("_") or not isinstance(fd_val, dict):
                        continue
                    fd_val["total"] -= self.multi
            return

        remaining = self.multi - 1
        next_link = None
        nextmsg = None

        if len(self.bulk) != 0:
            # Queued multi links (from bulk file or multi URLs on one command)
            next_link = self.bulk[0]
            cmd0 = input_list[0] if input_list else "/leech"
            opt = self.options if isinstance(self.options, str) else " ".join(self.options or [])
            msgts = f"{cmd0} -i {remaining}"
            if opt:
                msgts += f" {opt}"
            msgts += f" {next_link}"
            if remaining > 1:
                msgts += f"\n• <b>Cancel Multi:</b> <i>/{(BotCommands.CancelTaskCommand[1] if isinstance(BotCommands.CancelTaskCommand, list) else BotCommands.CancelTaskCommand)}_{self.multi_tag}</i>"
            nextmsg = await send_message(self.message, msgts)
        else:
            # WZML-X style: if replying to consecutive Telegram messages, automatically
            # advance to reply_id + 1 without waiting 3 minutes for manual input.
            reply_id = self.message.reply_to_message_id
            if reply_id is not None and not getattr(self.message, "_is_interactive_multi", False):
                for _offset in range(1, 4):
                    try:
                        cand = await self.client.get_messages(
                            chat_id=self.message.chat.id,
                            message_ids=reply_id + _offset,
                        )
                        if (
                            isinstance(cand, Message)
                            and not getattr(cand, "empty", False)
                            and (
                                cand.document
                                or cand.video
                                or cand.audio
                                or cand.photo
                                or (cand.text or cand.caption or "").strip()
                            )
                        ):
                            cmd0 = input_list[0] if input_list else "/leech"
                            opt = self.options if isinstance(self.options, str) else " ".join(self.options or [])
                            msgts = f"{cmd0} -i {remaining} {opt}".strip()
                            if remaining > 1:
                                msgts += f"\n• <b>Cancel Multi:</b> <i>/{(BotCommands.CancelTaskCommand[1] if isinstance(BotCommands.CancelTaskCommand, list) else BotCommands.CancelTaskCommand)}_{self.multi_tag}</i>"
                            nextmsg = await send_message(cand, msgts)
                            break
                    except Exception:
                        continue

        if nextmsg is None and len(self.bulk) == 0:
            # Wait for the user's next message (link or archive/media file)
            wait_note = await send_message(
                self.message,
                f"{self.tag} <b>Multi {self.multi} → remaining {remaining}</b>\n"
                f"Send the <b>next archive/link</b> now"
                + (f" (folder: <code>{escape(str(self.folder_name).lstrip('/'))}</code>)" if self.folder_name else "")
                + "\n⏱️ Timeout: 3 min",
            )
            from asyncio import Future, wait_for, TimeoutError as AsyncTimeoutError
            from contextlib import suppress as _suppress
            event_done = Future()
            collected = {"msg": None}

            async def _multi_filter(_, __, event):
                u = event.from_user or event.sender_chat
                if not u or u.id != self.user_id:
                    return False
                if event.chat.id != self.message.chat.id:
                    return False
                # Accept URL text or any downloadable media/document (zips etc.)
                if event.document or event.video or event.audio or event.photo:
                    return True
                text = (event.text or event.caption or "").strip()
                if not text:
                    return False
                low = text.lower()
                return (
                    "://" in low
                    or low.startswith(("http://", "https://", "magnet:", "www."))
                )

            async def _multi_handler(_, msg):
                if event_done.done():
                    return
                collected["msg"] = msg
                event_done.set_result(True)

            from pyrogram.handlers import MessageHandler
            from pyrogram.filters import create
            from ..core.tg_client import TgClient

            handler = TgClient.bot.add_handler(
                MessageHandler(_multi_handler, filters=create(_multi_filter)), group=-2
            )
            try:
                await wait_for(event_done, timeout=180)
            except AsyncTimeoutError:
                await send_message(
                    self.message,
                    f"{self.tag} Multi timed out waiting for the next archive/link. "
                    f"Only completed downloads in this batch will continue.",
                )
                async with task_dict_lock:
                    for fd_name in list(self.same_dir.keys()):
                        if fd_name.startswith("_"):
                            continue
                        try:
                            self.same_dir[fd_name]["total"] = max(
                                1, len(self.same_dir[fd_name].get("tasks", []))
                            )
                        except Exception:
                            pass
                with _suppress(Exception):
                    await delete_message(wait_note)
                TgClient.bot.remove_handler(*handler)
                return
            finally:
                with _suppress(Exception):
                    TgClient.bot.remove_handler(*handler)
                with _suppress(Exception):
                    await delete_message(wait_note)

            user_next = collected["msg"]
            if user_next is None:
                return

            # Build a synthetic command message that keeps -m/-e/-ht and points at
            # the new link so the next Mirror task joins the same_dir folder.
            text = (user_next.text or user_next.caption or "").strip()
            next_link = text.split()[0] if text else ""
            cmd0 = input_list[0] if input_list else "/leech"
            opt = self.options if isinstance(self.options, str) else " ".join(self.options or [])
            # Prefer options already carrying -m/-e/-ht; rebuild if empty
            if not opt:
                opt_parts = []
                if self.folder_name:
                    opt_parts.append(f"-m {str(self.folder_name).lstrip('/')}")
                if self.extract:
                    opt_parts.append("-e")
                if getattr(self, "ht_flag", False):
                    opt_parts.append("-ht")
                if getattr(self, "auto_merge", False):
                    opt_parts.append("-am")
                if getattr(self, "merge_videos", False):
                    opt_parts.append("-mv")
                if getattr(self, "track_manager", False):
                    opt_parts.append("-tm")
                if getattr(self, "te_requested", False):
                    opt_parts.append("-te")
                if getattr(self, "trim_arg", ""):
                    opt_parts.append(f"-trim {self.trim_arg}")
                if getattr(self, "no_dump", False):
                    opt_parts.append("-nodump")
                opt = " ".join(opt_parts)

            if next_link and ("://" in next_link or next_link.lower().startswith("magnet:")):
                msgts = f"{cmd0} {next_link} -i {remaining} {opt}".strip()
                nextmsg = await send_message(user_next, msgts)
            else:
                # Media/document message — reply-based multi: run against that message
                # with flags only so new_event picks the replied file.
                msgts = f"{cmd0} -i {remaining} {opt}".strip()
                nextmsg = await send_message(user_next, msgts)
                # Ensure the bot-generated command is treated as reply to the media
                try:
                    nextmsg = await self.client.get_messages(
                        chat_id=self.message.chat.id, message_ids=nextmsg.id
                    )
                    # Force reply context for file downloads
                    if not getattr(nextmsg, "reply_to_message", None):
                        nextmsg.reply_to_message = user_next
                except Exception:
                    pass

        if not isinstance(nextmsg, Message):
            return
        nextmsg = await self.client.get_messages(
            chat_id=self.message.chat.id, message_ids=nextmsg.id
        )
        admin_actor = getattr(self, "_admin_user", self.user)
        if self.message.from_user:
            nextmsg.from_user = admin_actor
        else:
            nextmsg.sender_chat = admin_actor
        setattr(nextmsg, "_is_bulk_subtask", True)
        if self.message.reply_to_message_id is None or getattr(self.message, "_is_interactive_multi", False):
            setattr(nextmsg, "_is_interactive_multi", True)
        if intervals["stopAll"]:
            return

        await obj(
            client=self.client,
            message=nextmsg,
            is_qbit=self.is_qbit,
            is_leech=self.is_leech,
            is_jd=self.is_jd,
            is_nzb=self.is_nzb,
            is_seedr=self.is_seedr,
            is_uphoster=self.is_uphoster,
            same_dir=self.same_dir,
            bulk=self.bulk,
            multi_tag=self.multi_tag,
            options=self.options,
        ).new_event()

    async def init_bulk(self, input_list, bulk_start, bulk_end, obj):
        if Config.DISABLE_BULK:
            await send_message(self.message, "Bulk downloads are currently disabled.")
            return
        try:
            self.bulk = await extract_bulk_links(self.message, bulk_start, bulk_end)
            if len(self.bulk) == 0:
                raise ValueError("Bulk Empty!")
            from shlex import quote as shlex_quote
            b_msg = input_list[:1]
            raw_opts = list(input_list[1:])
            if "-b" in raw_opts:
                index = raw_opts.index("-b")
                del raw_opts[index]
                if (bulk_start or bulk_end) and index < len(raw_opts):
                    del raw_opts[index]
            self.options = " ".join(shlex_quote(tok) for tok in raw_opts)
            b_msg.append(f"-i {len(self.bulk)}")
            if self.options:
                b_msg.append(self.options)
            b_msg.append(self.bulk[0])
            msg = " ".join(b_msg)
            if len(self.bulk) > 2:
                self.multi_tag = token_hex(3)
                multi_tags.add(self.multi_tag)
                msg += f"\n• <b>Cancel Multi:</b> <i>/{(BotCommands.CancelTaskCommand[1] if isinstance(BotCommands.CancelTaskCommand, list) else BotCommands.CancelTaskCommand)}_{self.multi_tag}</i>"
            nextmsg = await send_message(self.message, msg)
            if not isinstance(nextmsg, Message):
                return
            nextmsg = await self.client.get_messages(
                chat_id=self.message.chat.id, message_ids=nextmsg.id
            )
            if self.message.from_user:
                nextmsg.from_user = self.user
            else:
                nextmsg.sender_chat = self.user
            setattr(nextmsg, "_is_bulk_subtask", True)

            await obj(
                client=self.client,
                message=nextmsg,
                is_qbit=self.is_qbit,
                is_leech=self.is_leech,
                is_jd=self.is_jd,
                is_nzb=self.is_nzb,
                is_seedr=self.is_seedr,
                is_uphoster=self.is_uphoster,
                same_dir=self.same_dir,
                bulk=self.bulk,
                multi_tag=self.multi_tag,
                options=self.options,
            ).new_event()
        except Exception:
            await send_message(
                self.message,
                "Reply to text file or to telegram message that has links separated by new line!",
            )

    @staticmethod
    def _is_archive_magic_sync(file_path):
        try:
            with open(file_path, "rb") as fh:
                head = fh.read(265)
            if not head:
                return False
            if head.startswith((
                b"PK\x03\x04",
                b"PK\x05\x06",
                b"PK\x07\x08",
                b"Rar!\x1a\x07",
                b"7z\xbc\xaf\x27\x1c",
                b"\x1f\x8b\x08",
                b"BZh",
                b"\xfd7zXZ\x00",
                b"(\xb5/\xfd",
                b"\x28\xb5\x2f\xfd",
                b"\x04\x22\x4d\x18",
                b"\x89LZO\x00\r\n\x1a\n",
                b"MSCF",
            )):
                return True
            if len(head) >= 262 and head[257:262] == b"ustar":
                return True
        except Exception:
            pass
        return False

    async def proceed_extract(self, dl_path, gid):
        pswd = self.extract if isinstance(self.extract, str) else ""
        self.is_file = await aiopath.isfile(dl_path)
        self.files_to_proceed = []
        if self.is_file:
            if (
                is_archive(dl_path)
                or is_first_archive_split(dl_path)
                or (self.extract and await sync_to_async(self._is_archive_magic_sync, dl_path))
            ):
                self.files_to_proceed.append(dl_path)
        else:
            for dirpath, _, files in await sync_to_async(walk, dl_path, topdown=False):
                for file_ in files:
                    f_path = ospath.join(dirpath, file_)
                    if (
                        is_first_archive_split(file_)
                        or (is_archive(file_) and not is_archive_split(file_))
                        or (
                            self.extract
                            and not is_archive_split(file_)
                            and await sync_to_async(self._is_archive_magic_sync, f_path)
                        )
                    ):
                        self.files_to_proceed.append(f_path)

        if not self.files_to_proceed:
            return dl_path
        sevenz = SevenZ(self)
        LOGGER.info(f"Extracting: {self.name}")
        async with task_dict_lock:
            task_dict[self.mid] = SevenZStatus(self, sevenz, gid, "Extract")
        t_path = dl_path
        extracted_ok = False
        if self.is_file:
            self.proceed_count += 1
            try:
                t_path = get_base_name(dl_path)
            except Exception:
                # `-e` is allowed to identify archives by their file signature,
                # even when the server gives them an unusual/no archive suffix.
                t_path = ospath.splitext(dl_path)[0]
            # Repeatedly strip known inner/media/archive suffixes. Examples:
            # Movie.mkv.zip, Movie.mkv.zip.zip, backup.tar.gz, file.bin.7z.
            inner_suffixes = (
                ".mkv", ".mp4", ".avi", ".mov", ".flv", ".wmv", ".webm", ".m4v", ".ts",
                ".mp3", ".flac", ".aac", ".m4a", ".wav", ".ogg", ".opus", ".srt", ".ass",
                ".ssa", ".vtt", ".sub", ".pdf", ".txt", ".apk", ".exe", ".bin",
                ".zip", ".7z", ".rar", ".tar", ".gz", ".gzip", ".bz2", ".xz", ".zst",
            )
            while True:
                suffix = ospath.splitext(t_path)[1].lower()
                if suffix not in inner_suffixes:
                    break
                stripped = ospath.splitext(t_path)[0]
                if not stripped or stripped == t_path:
                    break
                t_path = stripped
            if not t_path or t_path == dl_path or await aiopath.isfile(t_path):
                t_path = f"{ospath.splitext(dl_path)[0]}_extracted"
                if t_path == dl_path or await aiopath.isfile(t_path):
                    t_path = f"{dl_path}_extracted"
            code = await sevenz.extract(dl_path, t_path, pswd)
            if self.is_cancelled:
                return False
            if code == 0:
                extracted_ok = True
                with suppress(Exception):
                    if await aiopath.exists(dl_path):
                        await remove(dl_path)
                parent_dir = ospath.dirname(dl_path)
                try:
                    base_prefix = ospath.basename(get_base_name(dl_path))
                except Exception:
                    base_prefix = ospath.basename(ospath.splitext(dl_path)[0])
                if parent_dir and await aiopath.isdir(parent_dir) and base_prefix:
                    for file_ in await listdir(parent_dir):
                        if file_.startswith(base_prefix) and (is_archive_split(file_) or is_archive(file_)):
                            with suppress(Exception):
                                await remove(ospath.join(parent_dir, file_))
        else:
            t_path = dl_path
            for dirpath, _, files in await sync_to_async(
                walk, dl_path, topdown=False
            ):
                extracted_prefixes = []
                for file_ in files:
                    if self.is_cancelled:
                        return False
                    f_path = ospath.join(dirpath, file_)
                    if f_path in self.files_to_proceed:
                        self.proceed_count += 1
                        self.subname = file_
                        code = await sevenz.extract(f_path, dirpath, pswd)
                        if self.is_cancelled:
                            return False
                        if code == 0:
                            extracted_ok = True
                            try:
                                extracted_prefixes.append(ospath.basename(get_base_name(f_path)))
                            except Exception:
                                extracted_prefixes.append(ospath.basename(ospath.splitext(f_path)[0]))
                            with suppress(Exception):
                                if await aiopath.exists(f_path):
                                    await remove(f_path)
                if extracted_prefixes:
                    for file_ in files:
                        if (is_archive_split(file_) or is_archive(file_)) and any(
                            file_.startswith(pref) for pref in extracted_prefixes if pref
                        ):
                            del_path = ospath.join(dirpath, file_)
                            with suppress(Exception):
                                if await aiopath.exists(del_path):
                                    await remove(del_path)

        if not extracted_ok:
            LOGGER.error(f"Extraction failed for {dl_path} (files={self.files_to_proceed})")
            if hasattr(self, "on_upload_error"):
                await self.on_upload_error(
                    f"Unable to extract archive: {ospath.basename(dl_path)}. Check password or archive format."
                )
            return False
        result_path = t_path if (extracted_ok and await aiopath.exists(str(t_path))) else dl_path
        # Second pass if nested archives were unpacked inside a directory
        if extracted_ok and await aiopath.isdir(str(result_path)):
            nested_archives = []
            for dirpath, _, files in await sync_to_async(walk, str(result_path), topdown=False):
                for file_ in files:
                    nested_path = ospath.join(dirpath, file_)
                    if (
                        is_first_archive_split(file_)
                        or (is_archive(file_) and not is_archive_split(file_))
                        or (not is_archive_split(file_) and await sync_to_async(self._is_archive_magic_sync, nested_path))
                    ):
                        nested_archives.append((dirpath, file_))
            for dirpath, file_ in nested_archives:
                if self.is_cancelled:
                    return False
                f_path = ospath.join(dirpath, file_)
                if not await aiopath.exists(f_path):
                    continue
                self.proceed_count += 1
                self.subname = file_
                ncode = await sevenz.extract(f_path, dirpath, pswd)
                if ncode == 0:
                    try:
                        base_pref = ospath.basename(get_base_name(f_path))
                    except Exception:
                        base_pref = ospath.basename(ospath.splitext(f_path)[0])
                    with suppress(Exception):
                        if await aiopath.exists(f_path):
                            await remove(f_path)
                    for cand in await listdir(dirpath):
                        if (is_archive_split(cand) or is_archive(cand)) and (not base_pref or cand.startswith(base_pref)):
                            with suppress(Exception):
                                await remove(ospath.join(dirpath, cand))
        self.is_file = await aiopath.isfile(str(result_path))
        return result_path

    async def proceed_ffmpeg(self, dl_path, gid):
        cores, _ = ffmpeg_layout()
        checked = False
        lock_acquired = False
        cmds = [
            [part.strip() for part in split(item) if part.strip()]
            for item in self.ffmpeg_cmds
        ]
        try:
            ffmpeg = FFMpeg(self)
            for ffmpeg_cmd in cmds:
                self.proceed_count = 0
                cmd = [
                    "taskset",
                    "-c",
                    f"{cores}",
                    BinConfig.FFMPEG_NAME,
                    "-hide_banner",
                    "-loglevel",
                    "error",
                    "-progress",
                    "pipe:1",
                ] + ffmpeg_cmd
                if "-del" in cmd:
                    cmd.remove("-del")
                    delete_files = True
                else:
                    delete_files = False
                if "-i" not in cmd:
                    LOGGER.error(f"Skipping ffmpeg cmd without -i: {ffmpeg_cmd}")
                    continue
                index = cmd.index("-i")
                input_file = cmd[index + 1]
                if input_file.strip().endswith(".video"):
                    ext = "video"
                elif input_file.strip().endswith(".audio"):
                    ext = "audio"
                elif "." not in input_file:
                    ext = "all"
                else:
                    ext = ospath.splitext(input_file)[-1].lower()
                if await aiopath.isfile(dl_path):
                    is_video, is_audio, _ = await get_document_type(dl_path)
                    if not is_video and not is_audio:
                        break
                    elif is_video and ext == "audio":
                        continue
                    elif is_audio and not is_video and ext == "video":
                        continue
                    elif ext not in [
                        "all",
                        "audio",
                        "video",
                    ] and not dl_path.strip().lower().endswith(ext):
                        continue
                    new_folder = ospath.splitext(dl_path)[0]
                    if await aiopath.isfile(new_folder):
                        new_folder = f"{new_folder}_temp"
                    name = ospath.basename(dl_path)
                    await makedirs(new_folder, exist_ok=True)
                    file_path = f"{new_folder}/{name}"
                    await move(dl_path, file_path)
                    if not checked:
                        checked = True
                        async with task_dict_lock:
                            task_dict[self.mid] = FFmpegStatus(
                                self, ffmpeg, gid, "FFmpeg"
                            )
                        self.progress = False
                        await ff_lock.acquire()
                        lock_acquired = True
                        self.progress = True
                    LOGGER.info(f"Running ffmpeg cmd for: {file_path}")
                    var_cmd = cmd.copy()
                    var_cmd[index + 1] = file_path
                    self.subsize = self.size
                    res = await ffmpeg.ffmpeg_cmds(var_cmd, file_path)
                    if res:
                        if delete_files:
                            await remove(file_path)
                        remaining = await listdir(new_folder)
                        if len(remaining) == 1:
                            folder = new_folder.rsplit("/", 1)[0]
                            single_res = ospath.join(new_folder, remaining[0])
                            self.name = ospath.basename(single_res)
                            if self.name.startswith("ffmpeg"):
                                self.name = self.name.split(".", 1)[-1]
                            dl_path = ospath.join(folder, self.name)
                            await move(single_res, dl_path)
                            await rmtree(new_folder)
                            self.is_file = True
                        else:
                            # Clean up 'ffmpeg' prefix for all generated output files in folder
                            for item in remaining:
                                item_path = ospath.join(new_folder, item)
                                if item.startswith("ffmpeg"):
                                    clean_name = item.split(".", 1)[-1]
                                    clean_path = ospath.join(new_folder, clean_name)
                                    await move(item_path, clean_path)
                            dl_path = new_folder
                            self.name = new_folder.rsplit("/", 1)[-1]
                            self.is_file = False
                    else:
                        await move(file_path, dl_path)
                        await rmtree(new_folder)
                else:
                    for dirpath, _, files in await sync_to_async(
                        walk, dl_path, topdown=False
                    ):
                        for file_ in files:
                            var_cmd = cmd.copy()
                            if self.is_cancelled:
                                return False
                            f_path = ospath.join(dirpath, file_)
                            is_video, is_audio, _ = await get_document_type(f_path)
                            if not is_video and not is_audio:
                                continue
                            elif is_video and ext == "audio":
                                continue
                            elif is_audio and not is_video and ext == "video":
                                continue
                            elif ext not in [
                                "all",
                                "audio",
                                "video",
                            ] and not f_path.strip().lower().endswith(ext):
                                continue
                            self.proceed_count += 1
                            var_cmd[index + 1] = f_path
                            if not checked:
                                checked = True
                                async with task_dict_lock:
                                    task_dict[self.mid] = FFmpegStatus(
                                        self, ffmpeg, gid, "FFmpeg"
                                    )
                                self.progress = False
                                await ff_lock.acquire()
                                lock_acquired = True
                                self.progress = True
                            LOGGER.info(f"Running ffmpeg cmd for: {f_path}")
                            self.subsize = await get_path_size(f_path)
                            self.subname = file_
                            res = await ffmpeg.ffmpeg_cmds(var_cmd, f_path)
                            if res:
                                if delete_files:
                                    await remove(f_path)
                                for output_path in res:
                                    file_name = ospath.basename(output_path)
                                    if file_name.startswith("ffmpeg"):
                                        newname = file_name.split(".", 1)[-1]
                                        newres = ospath.join(dirpath, newname)
                                        await move(output_path, newres)
        finally:
            if lock_acquired:
                await ff_lock.release()
        return dl_path

    async def auto_rename(self, dl_path):
        auto_rename_enabled = self.user_dict.get("AUTO_RENAME", False) or (
            "AUTO_RENAME" not in self.user_dict and getattr(Config, "AUTO_RENAME", False)
        )
        if not auto_rename_enabled or not dl_path or not await aiopath.exists(dl_path):
            return dl_path

        from .ext_utils.rename_utils import extract_media_metadata, format_auto_rename

        format_template = self.user_dict.get("AUTO_RENAME_FORMAT") or getattr(
            Config, "AUTO_RENAME_FORMAT", "{TITLE} - {SEASON} {EPISODE} {QUALITY}"
        )

        file_details = getattr(self, "file_details", None) or {}
        caption = file_details.get("caption") or ""
        # Prefer command/custom name as TITLE when the user already set -n.
        preferred_title = (getattr(self, "name", None) or "").strip()
        if preferred_title and preferred_title not in (ospath.basename(dl_path), ""):
            # Only use as title seed if it does not look like a pure folder id.
            if not preferred_title.isdigit():
                file_details = {**file_details, "preferred_title": preferred_title}

        def _rename_one(path, name):
            metadata = extract_media_metadata(name, caption, file_details)
            if not metadata.get("TITLE") and preferred_title:
                metadata["TITLE"] = ospath.splitext(preferred_title)[0]
            new_name = format_auto_rename(format_template, metadata)
            if not new_name or new_name == name:
                return None
            # Avoid illegal path characters on all platforms.
            new_name = re.sub(r"\s+", " ", re.sub(r'[<>:"/\\|?*\x00-\x1f]', " ", new_name)).strip(" .")
            if not new_name:
                return None
            return new_name

        if self.is_file:
            up_dir = ospath.dirname(dl_path)
            file_name = ospath.basename(dl_path)
            new_name = _rename_one(dl_path, file_name)
            if not new_name:
                return dl_path
            new_path = ospath.join(up_dir, new_name)
            if new_path != dl_path and await aiopath.exists(new_path):
                base, ext = ospath.splitext(new_name)
                new_path = ospath.join(up_dir, f"{base}_{self.mid}{ext}")
                new_name = ospath.basename(new_path)
            await move(dl_path, new_path)
            self.name = new_name
            LOGGER.info(f"Auto rename: {file_name} → {new_name}")
            return new_path
        else:
            for dirpath, _, files in await sync_to_async(walk, dl_path, topdown=False):
                for file_ in files:
                    f_path = ospath.join(dirpath, file_)
                    new_name = _rename_one(f_path, file_)
                    if not new_name:
                        continue
                    dest = ospath.join(dirpath, new_name)
                    if dest != f_path and await aiopath.exists(dest):
                        base, ext = ospath.splitext(new_name)
                        dest = ospath.join(dirpath, f"{base}_{self.mid}{ext}")
                    await move(f_path, dest)
                    LOGGER.info(f"Auto rename: {file_} → {ospath.basename(dest)}")
            return dl_path

    async def substitute(self, dl_path):
        def perform_swap(name, swaps):
            return apply_name_swap(name, swaps, preserve_ext=True)

        if self.is_file:
            up_dir, name = ospath.split(dl_path)
            new_name = perform_swap(name, self.name_swap)
            if not new_name or new_name == name:
                return dl_path
            new_path = ospath.join(up_dir, new_name)
            await move(dl_path, new_path)
            self.name = new_name
            return new_path
        else:
            for dirpath, _, files in await sync_to_async(walk, dl_path, topdown=False):
                for file_ in files:
                    f_path = ospath.join(dirpath, file_)
                    new_name = perform_swap(file_, self.name_swap)
                    if not new_name or new_name == file_:
                        continue
                    dest_path = ospath.join(dirpath, new_name)
                    if await aiopath.exists(dest_path):
                        base, ext = ospath.splitext(new_name)
                        dest_path = ospath.join(dirpath, f"{base}_{self.mid}{ext}")
                    await move(f_path, dest_path)
            return dl_path

    async def generate_screenshots(self, dl_path):
        ss_nb = int(self.screen_shots) if isinstance(self.screen_shots, str) else 10
        if self.is_file:
            if (await get_document_type(dl_path))[0]:
                LOGGER.info(f"Creating Screenshot for: {dl_path}")
                res = await take_ss(dl_path, ss_nb)
                if res:
                    new_folder = ospath.splitext(dl_path)[0]
                    if await aiopath.isfile(new_folder):
                        new_folder = f"{new_folder}_temp"
                    name = ospath.basename(dl_path)
                    await makedirs(new_folder, exist_ok=True)
                    await gather(
                        move(dl_path, f"{new_folder}/{name}"),
                        move(res, new_folder),
                    )
                    return new_folder
        else:
            LOGGER.info(f"Creating Screenshot for: {dl_path}")
            for dirpath, _, files in await sync_to_async(walk, dl_path, topdown=False):
                for file_ in files:
                    f_path = ospath.join(dirpath, file_)
                    if (await get_document_type(f_path))[0]:
                        await take_ss(f_path, ss_nb)
        return dl_path

    async def convert_media(self, dl_path, gid):
        fvext = []
        if self.convert_video:
            vdata = self.convert_video.split()
            vext = vdata[0].lower()
            if len(vdata) > 2:
                if "+" in vdata[1].split():
                    vstatus = "+"
                elif "-" in vdata[1].split():
                    vstatus = "-"
                else:
                    vstatus = ""
                fvext.extend(f".{ext.lower()}" for ext in vdata[2:])
            else:
                vstatus = ""
        else:
            vext = ""
            vstatus = ""

        faext = []
        if self.convert_audio:
            adata = self.convert_audio.split()
            aext = adata[0].lower()
            if len(adata) > 2:
                if "+" in adata[1].split():
                    astatus = "+"
                elif "-" in adata[1].split():
                    astatus = "-"
                else:
                    astatus = ""
                faext.extend(f".{ext.lower()}" for ext in adata[2:])
            else:
                astatus = ""
        else:
            aext = ""
            astatus = ""

        self.files_to_proceed = {}
        all_files = []
        if self.is_file:
            all_files.append(dl_path)
        else:
            for dirpath, _, files in await sync_to_async(walk, dl_path, topdown=False):
                for file_ in files:
                    f_path = ospath.join(dirpath, file_)
                    all_files.append(f_path)

        for f_path in all_files:
            is_video, is_audio, _ = await get_document_type(f_path)
            if (
                is_video
                and vext
                and not f_path.strip().lower().endswith(f".{vext}")
                and (
                    vstatus == "+"
                    and f_path.strip().lower().endswith(tuple(fvext))
                    or vstatus == "-"
                    and not f_path.strip().lower().endswith(tuple(fvext))
                    or not vstatus
                )
            ):
                self.files_to_proceed[f_path] = "video"
            elif (
                is_audio
                and aext
                and not is_video
                and not f_path.strip().lower().endswith(f".{aext}")
                and (
                    astatus == "+"
                    and f_path.strip().lower().endswith(tuple(faext))
                    or astatus == "-"
                    and not f_path.strip().lower().endswith(tuple(faext))
                    or not astatus
                )
            ):
                self.files_to_proceed[f_path] = "audio"
        del all_files

        if self.files_to_proceed:
            ffmpeg = FFMpeg(self)
            async with task_dict_lock:
                task_dict[self.mid] = FFmpegStatus(self, ffmpeg, gid, "Convert")
            self.progress = False
            async with ff_lock:
                self.progress = True
                for f_path, f_type in self.files_to_proceed.items():
                    self.proceed_count += 1
                    LOGGER.info(f"Converting: {f_path}")
                    if self.is_file:
                        self.subsize = self.size
                    else:
                        self.subsize = await get_path_size(f_path)
                        self.subname = ospath.basename(f_path)
                    if f_type == "video":
                        res = await ffmpeg.convert_video(f_path, vext)
                    else:
                        res = await ffmpeg.convert_audio(f_path, aext)
                    if res:
                        try:
                            await remove(f_path)
                        except Exception:
                            self.is_cancelled = True
                            return False
                        if self.is_file:
                            return res
        return dl_path

    async def generate_sample_video(self, dl_path, gid):
        data = (
            self.sample_video.split(":") if isinstance(self.sample_video, str) else ""
        )
        if data:
            sample_duration = int(data[0]) if data[0] else 60
            part_duration = int(data[1]) if len(data) > 1 else 4
        else:
            sample_duration = 60
            part_duration = 4

        self.files_to_proceed = {}
        if self.is_file and (await get_document_type(dl_path))[0]:
            file_ = ospath.basename(dl_path)
            self.files_to_proceed[dl_path] = file_
        else:
            for dirpath, _, files in await sync_to_async(walk, dl_path, topdown=False):
                for file_ in files:
                    f_path = ospath.join(dirpath, file_)
                    if (await get_document_type(f_path))[0]:
                        self.files_to_proceed[f_path] = file_
        if self.files_to_proceed:
            ffmpeg = FFMpeg(self)
            async with task_dict_lock:
                task_dict[self.mid] = FFmpegStatus(self, ffmpeg, gid, "Sample Video")
            self.progress = False
            async with ff_lock:
                self.progress = True
                LOGGER.info(f"Creating Sample video: {self.name}")
                for f_path, file_ in self.files_to_proceed.items():
                    self.proceed_count += 1
                    if self.is_file:
                        self.subsize = self.size
                    else:
                        self.subsize = await get_path_size(f_path)
                        self.subname = file_
                    res = await ffmpeg.sample_video(
                        f_path, sample_duration, part_duration
                    )
                    if res and self.is_file:
                        new_folder = ospath.splitext(f_path)[0]
                        if await aiopath.isfile(new_folder):
                            new_folder = f"{new_folder}_temp"
                        await makedirs(new_folder, exist_ok=True)
                        await gather(
                            move(f_path, f"{new_folder}/{file_}"),
                            move(res, f"{new_folder}/SAMPLE.{file_}"),
                        )
                        return new_folder
        return dl_path

    async def proceed_encode(self, dl_path, gid):
        if not dl_path or not await aiopath.exists(dl_path) or is_archive(dl_path) or is_archive_split(dl_path):
            return dl_path
        all_files = [dl_path] if self.is_file else []
        if not self.is_file:
            for dirpath, _, files in await sync_to_async(walk, dl_path, topdown=False):
                for file_ in files:
                    f_path = ospath.join(dirpath, file_)
                    if (await get_document_type(f_path))[0]:
                        all_files.append(f_path)

        if not all_files:
            return dl_path

        ffmpeg = FFMpeg(self)
        async with task_dict_lock:
            task_dict[self.mid] = FFmpegStatus(self, ffmpeg, gid, "Encode")

        self.progress = True
        eq = self.user_dict.get("ENC_QUALITY") or getattr(Config, "ENC_QUALITY", "")
        ec = self.user_dict.get("ENC_CRF") or getattr(Config, "ENC_CRF", "")
        ep = self.user_dict.get("ENC_PRESET") or getattr(Config, "ENC_PRESET", "")
        eco = self.user_dict.get("ENC_CODEC") or getattr(Config, "ENC_CODEC", "")
        er = self.user_dict.get("ENC_RESOLUTION") or getattr(Config, "ENC_RESOLUTION", "")
        ef = self.user_dict.get("ENC_FPS") or getattr(Config, "ENC_FPS", "")

        en_qualities = list(getattr(self, "en_qualities", None) or [])
        if en_qualities:
            from ..helper.video_utils.en_menu import EN_QUALITY_MAP

            last_single_out = None
            multi_out_dir = None
            total_encoded = 0
            total_jobs = len(all_files) * len(en_qualities)
            job_idx = 0
            for f_path in all_files:
                if self.is_cancelled:
                    return False
                parent_dir = ospath.dirname(f_path)
                stem, ext = ospath.splitext(ospath.basename(f_path))
                out_ext = ext if ext.lower() in (".mp4", ".mkv", ".mov", ".m4v", ".webm") else ".mp4"
                target_dir = parent_dir
                if self.is_file and len(en_qualities) > 1:
                    target_dir = ospath.join(parent_dir, stem)
                    await makedirs(target_dir, exist_ok=True)
                    multi_out_dir = target_dir
                encoded_for_file = []
                for q_key in en_qualities:
                    if self.is_cancelled:
                        return False
                    job_idx += 1
                    spec = EN_QUALITY_MAP.get(q_key)
                    if not spec:
                        continue
                    async with task_dict_lock:
                        if self.mid in task_dict:
                            task_dict[self.mid]._cstatus = f"Encode ({job_idx}/{total_jobs}: {q_key})"
                    out_path = ospath.join(target_dir, f"{stem} [{q_key}]{out_ext}")
                    LOGGER.info(f"Encoding video [{job_idx}/{total_jobs} {q_key}]: {f_path} -> {out_path}")
                    res = await ffmpeg.encode_video(
                        f_path,
                        crf=spec["crf"],
                        preset=spec["preset"],
                        codec=spec["codec"],
                        height=spec["height"],
                        output_path=out_path,
                        target_size=int(getattr(self, "en_target_size", 0) or 0),
                    )
                    if res and await aiopath.exists(res):
                        encoded_for_file.append(res)
                        last_single_out = res
                        total_encoded += 1
                if encoded_for_file and await aiopath.exists(f_path):
                    await remove(f_path)
            if self.is_file:
                if total_encoded == 1 and last_single_out and await aiopath.exists(last_single_out):
                    return last_single_out
                if total_encoded > 1:
                    return multi_out_dir or ospath.dirname(dl_path)
            return dl_path

        for f_path in all_files:
            if self.is_cancelled:
                return False
            LOGGER.info(f"Encoding video: {f_path}")
            res = await ffmpeg.encode_video(f_path, quality=eq, crf=ec, preset=ep, codec=eco, resolution=er, fps=ef)
            if res:
                await remove(f_path)
                await move(res, f_path)

        return dl_path

    async def proceed_compress_video(self, dl_path, gid):
        if not dl_path or not await aiopath.exists(dl_path) or is_archive(dl_path) or is_archive_split(dl_path):
            return dl_path
        all_files = [dl_path] if self.is_file else []
        if not self.is_file:
            for dirpath, _, files in await sync_to_async(walk, dl_path, topdown=False):
                for file_ in files:
                    f_path = ospath.join(dirpath, file_)
                    if (await get_document_type(f_path))[0]:
                        all_files.append(f_path)

        if not all_files:
            return dl_path

        ffmpeg = FFMpeg(self)
        async with task_dict_lock:
            task_dict[self.mid] = FFmpegStatus(self, ffmpeg, gid, "Compress")

        self.progress = True
        cq = self.user_dict.get("COM_QUALITY") or getattr(Config, "COM_QUALITY", "")
        cc = self.user_dict.get("COM_CRF") or getattr(Config, "COM_CRF", "")
        cp = self.user_dict.get("COM_PRESET") or getattr(Config, "COM_PRESET", "")
        ca = self.user_dict.get("COM_AUDIO_BITRATE") or getattr(Config, "COM_AUDIO_BITRATE", "")
        cac = self.user_dict.get("COM_AUDIO_CODEC") or getattr(Config, "COM_AUDIO_CODEC", "")

        for f_path in all_files:
            if self.is_cancelled:
                return False
            LOGGER.info(f"Compressing video: {f_path}")
            res = await ffmpeg.compress_video(f_path, quality=cq, crf=cc, preset=cp, audio_bitrate=ca, audio_codec=cac)
            if res:
                await remove(f_path)
                await move(res, f_path)

        return dl_path

    async def proceed_watermark(self, dl_path, gid):
        if not dl_path or not await aiopath.exists(dl_path) or is_archive(dl_path) or is_archive_split(dl_path):
            return dl_path
        all_files = [dl_path] if self.is_file else []
        if not self.is_file:
            for dirpath, _, files in await sync_to_async(walk, dl_path, topdown=False):
                for file_ in files:
                    f_path = ospath.join(dirpath, file_)
                    if (await get_document_type(f_path))[0]:
                        all_files.append(f_path)

        if not all_files:
            return dl_path

        wm_user = self.user_dict.get("WM_USERNAME") or getattr(Config, "WM_USERNAME", "")
        wm_text = self.user_dict.get("WM_TEXT") or getattr(Config, "WM_TEXT", "")
        wm_img = self.user_dict.get("WM_IMAGE") or getattr(Config, "WM_IMAGE", "")
        wm_size = self.user_dict.get("WM_SIZE") or getattr(Config, "WM_SIZE", "")
        wm_color = self.user_dict.get("WM_COLOR") or getattr(Config, "WM_COLOR", "white")
        wm_img_pos = self.user_dict.get("WM_IMAGE_POSITION") or self.user_dict.get("WM_POSITION") or getattr(Config, "WM_POSITION", "Top-Left")
        wm_text_pos = self.user_dict.get("WM_TEXT_POSITION") or self.user_dict.get("WM_POSITION") or getattr(Config, "WM_POSITION", "Top-Left")

        disp_text = wm_text or (f"@{wm_user}" if wm_user else "")
        img_path = ""

        if wm_img:
            if wm_img.startswith(("http://", "https://")):
                downloaded = await download_image_thumb(wm_img)
                if downloaded and await aiopath.exists(downloaded):
                    img_path = downloaded
            elif await aiopath.exists(wm_img):
                img_path = wm_img

        if not disp_text and not img_path:
            return dl_path

        ffmpeg = FFMpeg(self)
        async with task_dict_lock:
            task_dict[self.mid] = FFmpegStatus(self, ffmpeg, gid, "Watermark")

        self.progress = True
        for f_path in all_files:
            if self.is_cancelled:
                return False
            LOGGER.info(f"Applying watermark to: {f_path}")
            res = await ffmpeg.apply_watermark(
                f_path,
                text=disp_text,
                image_path=img_path,
                color=wm_color,
                size=wm_size,
                image_position=wm_img_pos,
                text_position=wm_text_pos,
            )
            if res:
                await remove(f_path)
                await move(res, f_path)

        if img_path and img_path.startswith(f"{DOWNLOAD_DIR}thumbnails"):
            with suppress(Exception):
                await remove(img_path)

        return dl_path

    async def proceed_zip_images(self, dl_path, gid):
        if not dl_path or not await aiopath.exists(dl_path) or await aiopath.isfile(dl_path):
            return dl_path
        image_exts = {".jpg", ".jpeg", ".png", ".webp", ".gif", ".bmp", ".tiff", ".tif", ".avif", ".heic", ".heif"}
        img_files = []
        for dirpath, _, files in await sync_to_async(walk, dl_path, topdown=False):
            for file_ in files:
                if ospath.splitext(file_)[1].lower() in image_exts:
                    img_files.append(ospath.join(dirpath, file_))
        if not img_files:
            return dl_path
        out_zip = ospath.join(dl_path, "Images.zip")
        if await aiopath.exists(out_zip):
            out_zip = ospath.join(dl_path, f"Images_{gid[:6]}.zip")
        import zipfile
        def _pack_images(files_list, dst_zip, base_dir):
            with zipfile.ZipFile(dst_zip, "w", compression=zipfile.ZIP_STORED) as zf:
                for fp in sorted(files_list):
                    zf.write(fp, arcname=ospath.relpath(fp, base_dir))
        try:
            await sync_to_async(_pack_images, img_files, out_zip, dl_path)
            if await aiopath.exists(out_zip) and await get_path_size(out_zip) > 0:
                for fp in img_files:
                    try:
                        await remove(fp)
                    except Exception:
                        pass
                LOGGER.info(f"Packed {len(img_files)} images into {out_zip}")
        except Exception as e:
            LOGGER.error(f"proceed_zip_images failed: {e}")
        return dl_path

    async def proceed_compress(self, dl_path, gid):
        pswd = self.compress if isinstance(self.compress, str) else ""
        self.is_file = await aiopath.isfile(dl_path)
        if (
            self.is_file
            and str(dl_path).lower().endswith(".zip")
            and not pswd
            and not (self.is_leech and await get_path_size(dl_path) > self.split_size)
        ):
            return dl_path
        if self.is_leech and self.is_file:
            new_folder = ospath.splitext(dl_path)[0]
            if await aiopath.isfile(new_folder):
                new_folder = f"{new_folder}_temp"
            name = ospath.basename(dl_path)
            await makedirs(new_folder, exist_ok=True)
            new_dl_path = f"{new_folder}/{name}"
            await move(dl_path, new_dl_path)
            dl_path = new_dl_path
            up_path = f"{new_dl_path}.zip"
            self.is_file = False
        else:
            up_path = f"{dl_path}.zip"
        sevenz = SevenZ(self)
        async with task_dict_lock:
            task_dict[self.mid] = SevenZStatus(self, sevenz, gid, "Zip")
        return await sevenz.zip(dl_path, up_path, pswd)

    async def proceed_reorder(self, dl_path, gid):
        if not dl_path or not await aiopath.exists(dl_path):
            return dl_path
        all_files = [dl_path] if self.is_file else []
        if not self.is_file:
            for dirpath, _, files in await sync_to_async(walk, dl_path, topdown=False):
                for file_ in files:
                    fp = ospath.join(dirpath, file_)
                    is_vid, is_aud, _ = await get_document_type(fp)
                    if is_vid or is_aud:
                        all_files.append(fp)
        if not all_files:
            return dl_path

        ffmpeg = FFMpeg(self)
        aud_swaps = getattr(self, "reorder_aud", [])
        sub_swaps = getattr(self, "reorder_sub", [])
        aud_select = getattr(self, "aud_select", None)
        sub_select = getattr(self, "sub_select", None)
        aud_order = getattr(self, "aud_order", None)
        sub_order = getattr(self, "sub_order", None)

        if aud_swaps or sub_swaps or aud_select is not None or sub_select is not None or aud_order is not None or sub_order is not None:
            for f_path in all_files:
                if self.is_cancelled:
                    return False
                streams = await ffmpeg.get_streams(f_path)
                if not streams:
                    continue

                aud_streams = [s for s in streams if s.get("codec_type") == "audio"]
                sub_streams = [s for s in streams if s.get("codec_type") == "subtitle"]

                if not aud_streams and not sub_streams:
                    continue

                async with task_dict_lock:
                    task_dict[self.mid] = FFmpegStatus(self, ffmpeg, gid, "Reorder Streams")
                await ffmpeg.reorder_tracks(
                    f_path,
                    aud_swaps,
                    sub_swaps,
                    aud_select=aud_select,
                    sub_select=sub_select,
                    aud_order=aud_order,
                    sub_order=sub_order,
                )

        return dl_path

    async def proceed_trim(self, dl_path, gid):
        if not dl_path or not await aiopath.exists(dl_path):
            return dl_path
        trim_range = getattr(self, "trim_range", "") or ""
        if not trim_range or "-" not in trim_range:
            return dl_path

        # Support multiple ranges:
        #   "00:01:00-00:02:00, 00:05:00-00:06:30"
        # or space-separated pairs: "00:01:00 00:02:00, 00:05:00 00:06:30"
        ranges = []
        for chunk in trim_range.replace("–", "-").split(","):
            chunk = chunk.strip()
            if not chunk:
                continue
            if "-" in chunk:
                parts = [p.strip() for p in chunk.split("-", 1)]
            else:
                parts = chunk.split()
            if len(parts) >= 2 and parts[0] and parts[1]:
                ranges.append((parts[0], parts[1]))
        if not ranges:
            return dl_path

        all_files = [dl_path] if self.is_file else []
        if not self.is_file:
            for dirpath, _, files in await sync_to_async(walk, dl_path, topdown=False):
                for file_ in files:
                    fp = ospath.join(dirpath, file_)
                    if (await get_document_type(fp))[0]:
                        all_files.append(fp)
        if not all_files:
            return dl_path

        ffmpeg = FFMpeg(self)
        multi = len(ranges) > 1
        for f_path in all_files:
            if self.is_cancelled:
                return False
            base_dir = ospath.dirname(f_path)
            stem, ext = ospath.splitext(ospath.basename(f_path))
            for idx, (start_t, end_t) in enumerate(ranges, 1):
                if self.is_cancelled:
                    return False
                async with task_dict_lock:
                    task_dict[self.mid] = FFmpegStatus(
                        self, ffmpeg, gid, f"Trim {idx}/{len(ranges)}"
                    )
                if multi:
                    out_name = f"{stem}_trim{idx:02d}{ext or '.mkv'}"
                    out_path = ospath.join(base_dir, out_name)
                    ok = await ffmpeg.trim_media_to(
                        f_path, start_t, end_t, out_path
                    )
                    if not ok:
                        LOGGER.warning(
                            f"Trim segment {idx} failed for {f_path}"
                        )
                else:
                    await ffmpeg.trim_media(f_path, start_t, end_t)
            if multi and await aiopath.exists(f_path):
                # Keep original only when single range; multi produces clips
                try:
                    await remove(f_path)
                except Exception:
                    pass
                if self.is_file:
                    self.is_file = False
        return dl_path

    async def proceed_extract_content(self, dl_path, gid):
        if not dl_path or not await aiopath.exists(dl_path):
            return dl_path
        extract_types = getattr(self, "extract_types", [])
        if not extract_types:
            return dl_path

        all_files = [dl_path] if self.is_file else []
        if not self.is_file:
            for dirpath, _, files in await sync_to_async(walk, dl_path, topdown=False):
                for file_ in files:
                    fp = ospath.join(dirpath, file_)
                    if (await get_document_type(fp))[0]:
                        all_files.append(fp)
        if not all_files:
            return dl_path

        ffmpeg = FFMpeg(self)
        for f_path in all_files:
            if self.is_cancelled:
                return False
            async with task_dict_lock:
                task_dict[self.mid] = FFmpegStatus(self, ffmpeg, gid, "Extracting")
            await ffmpeg.extract_tracks(f_path, extract_types)

        if self.is_file:
            self.is_file = False
            return ospath.dirname(dl_path)
        return dl_path

    def _add_auto_merge_dumps(self):
        if not hasattr(self, "leech_dests") or self.leech_dests is None:
            self.leech_dests = []
        sources = (
            (getattr(Config, "AUTO_MERGE_DUMP", ""),)
            if getattr(self, "no_dump", False)
            else (
                self.user_dict.get("AUTO_MERGE_DUMP", ""),
                getattr(Config, "AUTO_MERGE_DUMP", ""),
            )
        )
        for raw_src in sources:
            if not raw_src:
                continue
            tokens = (
                [str(x).strip() for x in raw_src.values()]
                if isinstance(raw_src, dict)
                else (
                    [str(x).strip() for x in raw_src]
                    if isinstance(raw_src, (list, tuple, set))
                    else re.split(r"[,\s]+", str(raw_src).strip())
                )
            )
            for tok in tokens:
                if tok:
                    self._add_dest_seat(self.leech_dests, tok)

    def _effective_split_size(self):
        return int(
            self.split_size
            or getattr(self, "max_split_size", 0)
            or TgClient.MAX_SPLIT_SIZE
            or TgClient.BOT_MAX_BYTES
        )

    def _is_no_half_merge(self):
        mode = str(self.user_dict.get("AUTO_MERGE_SPLIT_MODE", "default")).lower()
        return mode == "no_half" and self.is_leech and not self.compress and self._effective_split_size() > 0

    async def _next_no_half_part_path(self, work_dir, base_stem, idx, pad, ext, v_files, used_paths, self_path=None):
        candidate_names = [
            f"{base_stem} - Part {idx:0{pad}d}{ext}",
            f"{base_stem}_merged - Part {idx:0{pad}d}{ext}",
        ]
        for cname in candidate_names:
            cpath = ospath.join(work_dir, cname)
            if cpath == self_path and cpath not in used_paths:
                return cpath
            if cpath not in v_files and cpath not in used_paths and not await aiopath.exists(cpath):
                return cpath
        counter = 1
        while True:
            cpath = ospath.join(work_dir, f"{base_stem}_merged - Part {idx:0{pad}d}_{counter}{ext}")
            if cpath not in v_files and cpath not in used_paths and not await aiopath.exists(cpath):
                return cpath
            counter += 1

    async def _plan_no_half_batches(self, v_files, extra_bytes=0):
        limit = self._effective_split_size()
        effective_limit = max(1, int(limit * 0.95) - int(extra_bytes or 0))
        batches = []
        cur_batch = []
        cur_size = 0
        for vf in v_files:
            try:
                f_size = await get_path_size(vf)
            except Exception:
                f_size = 0
            if cur_batch and (cur_size + f_size > effective_limit):
                batches.append(cur_batch)
                cur_batch = [vf]
                cur_size = f_size
            else:
                cur_batch.append(vf)
                cur_size += f_size
        if cur_batch:
            batches.append(cur_batch)
        return batches

    async def _concat_videos_with_fallback(self, ffmpeg, v_files, output_file, gid):
        res = await ffmpeg.merge_tracks(v_files, [], [], output_file, gid)
        if (not res or not await aiopath.exists(output_file)) and not self.is_cancelled:
            LOGGER.info("Fast stream-copy concat failed for -mv; retrying with FFmpeg re-encode concat.")
            from asyncio import create_subprocess_exec as _cse
            from asyncio.subprocess import PIPE as _PIPE
            from ..core.config_manager import BinConfig as _BC
            try:
                first_streams = await ffmpeg.get_streams(v_files[0])
                v0 = next((s for s in (first_streams or []) if s.get("codec_type") == "video"), {})
                w = int(v0.get("width") or 1280)
                h = int(v0.get("height") or 720)
                w = w if w % 2 == 0 else w + 1
                h = h if h % 2 == 0 else h + 1
                has_all_audio = True
                for vf in v_files:
                    sts = await ffmpeg.get_streams(vf)
                    if not any(s.get("codec_type") == "audio" for s in (sts or [])):
                        has_all_audio = False
                        break
                fc_parts = []
                concat_in = []
                rcmd = [_BC.FFMPEG_NAME, "-hide_banner", "-loglevel", "error", "-y"]
                for idx_v, vf in enumerate(v_files):
                    rcmd.extend(["-i", vf])
                    fc_parts.append(f"[{idx_v}:v:0]scale={w}:{h}:force_original_aspect_ratio=decrease,pad={w}:{h}:(ow-iw)/2:(oh-ih)/2,setsar=1,fps=30[v{idx_v}]")
                    concat_in.append(f"[v{idx_v}]")
                    if has_all_audio:
                        fc_parts.append(f"[{idx_v}:a:0]aresample=48000,aformat=channel_layouts=stereo[a{idx_v}]")
                        concat_in.append(f"[a{idx_v}]")
                n_v = len(v_files)
                if has_all_audio:
                    fc = ";".join(fc_parts) + f";{''.join(concat_in)}concat=n={n_v}:v=1:a=1[outv][outa]"
                    rcmd.extend(["-filter_complex", fc, "-map", "[outv]", "-map", "[outa]", "-c:v", "libx264", "-preset", "veryfast", "-crf", "23", "-c:a", "aac", "-b:a", "192k", output_file])
                else:
                    fc = ";".join(fc_parts) + f";{''.join(concat_in)}concat=n={n_v}:v=1:a=0[outv]"
                    rcmd.extend(["-filter_complex", fc, "-map", "[outv]", "-c:v", "libx264", "-preset", "veryfast", "-crf", "23", output_file])
                self.subproc = await _cse(*rcmd, stdout=_PIPE, stderr=_PIPE)
                _, _err = await self.subproc.communicate()
                if self.subproc.returncode == 0 and await aiopath.exists(output_file):
                    res = output_file
            except Exception as mv_err:
                LOGGER.error("Re-encode concat fallback for -mv failed: %s", mv_err)
        return res

    async def proceed_web_select(self, dl_path, gid):
        if not dl_path or not await aiopath.exists(dl_path):
            return dl_path
        base_url = str(getattr(Config, "BASE_URL", "") or "").strip().rstrip("/")
        if not base_url:
            return dl_path

        is_single_file = await aiopath.isfile(dl_path)
        file_map = {}
        file_entries = []
        if is_single_file:
            rel_name = ospath.basename(dl_path)
            sz = await get_path_size(dl_path)
            file_map[rel_name] = dl_path
            file_entries.append({"rel": rel_name, "new_rel": rel_name, "size": int(sz or 0)})
        else:
            for dirpath, _, files in await sync_to_async(walk, dl_path):
                for file_ in sorted(files):
                    abs_p = ospath.join(dirpath, file_)
                    rel_p = ospath.relpath(abs_p, dl_path).replace("\\", "/")
                    sz = await get_path_size(abs_p)
                    file_map[rel_p] = abs_p
                    file_entries.append({"rel": rel_p, "new_rel": rel_p, "size": int(sz or 0)})

        if not file_entries:
            return dl_path

        import json
        import tempfile
        from time import time

        sel_dir = ospath.join(tempfile.gettempdir(), "lmb_web_select")
        os.makedirs(sel_dir, exist_ok=True)
        sel_json = ospath.join(sel_dir, f"{self.mid}_{self.user_id}.json")
        state_payload = {
            "mid": str(self.mid),
            "user_id": str(self.user_id),
            "status": "pending",
            "created_at": time(),
            "timeout_seconds": 600,
            "files": file_entries,
        }
        tmp_json = sel_json + ".tmp"
        with open(tmp_json, "w", encoding="utf-8") as fh:
            json.dump(state_payload, fh)
        os.replace(tmp_json, sel_json)

        web_url = f"{base_url}/app/select?mid={self.mid}&user_id={self.user_id}"
        btns = ButtonMaker()
        btns.url_button("🌐 Open Web Selector", web_url)
        btns.data_button("✅ Save & Send", f"websel save {self.mid} {self.user_id}")
        btns.data_button("❌ Cancel", f"websel cancel {self.mid} {self.user_id}")

        preview_lines = "\n".join(
            f"{i + 1}. <code>{escape(f['rel'])}</code>" for i, f in enumerate(file_entries[:15])
        )
        more_line = f"\n<i>...and {len(file_entries) - 15} more file(s)</i>" if len(file_entries) > 15 else ""
        msg_text = (
            f"<b>📂 Web File Selector</b>\n"
            f"• <b>Files ({len(file_entries)}):</b>\n{preview_lines}{more_line}\n\n"
            f"<blockquote>Open <b>Web Selector</b> to delete, shuffle, move, or rename files, then click <b>Save &amp; Send</b>.</blockquote>"
        )
        sel_msg = await send_message(self.message, msg_text, btns.build_menu(2))

        final_status = "timeout"
        final_entries = list(file_entries)
        deadline = time() + 600
        try:
            while time() < deadline:
                if self.is_cancelled:
                    final_status = "cancelled"
                    break
                if ospath.isfile(sel_json):
                    try:
                        with open(sel_json, "r", encoding="utf-8") as fh:
                            cur = json.load(fh)
                        st = cur.get("status", "pending")
                        if st == "saved":
                            final_status = "saved"
                            final_entries = cur.get("files") or final_entries
                            break
                        if st == "cancelled":
                            final_status = "cancelled"
                            break
                    except Exception:
                        pass
                await sleep(0.5)
        finally:
            if ospath.isfile(sel_json):
                with suppress(Exception):
                    os.remove(sel_json)

        if final_status == "cancelled":
            with suppress(Exception):
                await edit_message(sel_msg, "<b>❌ Task cancelled from Web Selector.</b>")
            self.is_cancelled = True
            await self.on_download_error("Cancelled by user in Web Selector!")
            return None

        if final_status == "saved":
            with suppress(Exception):
                await edit_message(
                    sel_msg,
                    f"<b>✅ Selection Saved!</b>\n<i>Processing and sending {len(final_entries)} file(s)...</i>",
                )
        else:
            with suppress(Exception):
                await edit_message(
                    sel_msg,
                    f"<b>⏰ Web Selector Timed Out</b>\n<i>Proceeding with {len(final_entries)} file(s)...</i>",
                )

        kept_rels = {str(item.get("rel") or "") for item in final_entries}
        for rel_n, abs_p in list(file_map.items()):
            if rel_n not in kept_rels and await aiopath.exists(abs_p):
                with suppress(Exception):
                    await remove(abs_p)
                    LOGGER.info(f"Web Selector deleted deselected file: {abs_p}")

        ordered_abs = []
        base_root = ospath.dirname(dl_path) if is_single_file else dl_path
        for item in final_entries:
            rel_n = str(item.get("rel") or "")
            new_rel = str(item.get("new_rel") or rel_n).strip().lstrip("/\\")
            abs_p = file_map.get(rel_n)
            if not abs_p or not await aiopath.exists(abs_p):
                continue
            if new_rel and new_rel != rel_n and ".." not in new_rel.split("/"):
                target_p = ospath.join(base_root, new_rel)
                target_dir = ospath.dirname(target_p)
                if target_dir and not await aiopath.exists(target_dir):
                    await makedirs(target_dir, exist_ok=True)
                if target_p != abs_p:
                    await move(abs_p, target_p)
                    abs_p = target_p
                    if is_single_file:
                        dl_path = target_p
                        self.name = ospath.basename(target_p)
            ordered_abs.append(abs_p)

        if not is_single_file and await aiopath.isdir(dl_path):
            for dirpath, dirnames, filenames in await sync_to_async(walk, dl_path, topdown=False):
                if dirpath != dl_path and not dirnames and not filenames:
                    with suppress(Exception):
                        await rmdir(dirpath)

        if not ordered_abs:
            self.is_cancelled = True
            await self.on_download_error("No files selected to send!")
            return None

        self.selected_order_files = ordered_abs
        return dl_path

    async def proceed_merge_videos(self, dl_path, gid, custom_name=""):
        if not dl_path or not await aiopath.exists(dl_path):
            return dl_path
        work_dir = ospath.dirname(dl_path) if self.is_file else dl_path
        all_files = []
        if self.is_file:
            all_files.append(dl_path)
        if await aiopath.isdir(work_dir):
            for dirpath, _, files in await sync_to_async(walk, work_dir, topdown=False):
                for file_ in files:
                    fp = ospath.join(dirpath, file_)
                    if fp not in all_files:
                        all_files.append(fp)

        video_exts = (".mp4", ".mkv", ".webm", ".avi", ".mov", ".flv", ".wmv", ".m4v", ".ts", ".3gp")
        audio_exts = (".mp3", ".m4a", ".flac", ".aac", ".ac3", ".ogg", ".opus", ".wav", ".wma", ".eac3", ".mka")
        sub_exts = (".srt", ".ass", ".vtt", ".sub", ".idx")

        v_files = []
        a_files = []
        s_files = []
        for fp in all_files:
            ext = ospath.splitext(fp)[1].lower()
            if ext in video_exts or (await get_document_type(fp))[0]:
                if fp not in v_files:
                    v_files.append(fp)
            elif ext in audio_exts or (await get_document_type(fp))[1]:
                if fp not in a_files:
                    a_files.append(fp)
            elif ext in sub_exts:
                if fp not in s_files:
                    s_files.append(fp)

        def _nat_key(text):
            return [int(c) if c.isdigit() else c.lower() for c in re.split(r"(\d+)", text)]

        v_files.sort(key=lambda x: _nat_key(ospath.basename(x)))
        a_files.sort(key=lambda x: _nat_key(ospath.basename(x)))
        s_files.sort(key=lambda x: _nat_key(ospath.basename(x)))

        if not v_files:
            LOGGER.info("Merge videos (-mv) skipped: no video file found.")
            return dl_path

        has_extra_tracks = bool(a_files or s_files)
        if len(v_files) < 2 and not has_extra_tracks:
            LOGGER.info("Merge videos (-mv) skipped: found %d video(s) and no audio/subtitle files.", len(v_files))
            return dl_path

        out_base = custom_name or self.name or ospath.basename(v_files[0])
        out_base = ospath.splitext(out_base)[0] if ospath.splitext(out_base)[1].lower() in video_exts else out_base
        if not out_base:
            out_base = "Merged_Video"
        out_filename = f"{out_base}.mkv"
        output_file = ospath.join(work_dir, out_filename)
        if output_file in v_files:
            out_filename = f"{out_base}_merged.mkv"
            output_file = ospath.join(work_dir, out_filename)

        ffmpeg = FFMpeg(self)
        async with task_dict_lock:
            task_dict[self.mid] = FFmpegStatus(self, ffmpeg, gid, "Merge")
        self.progress = True

        save_files = self.user_dict.get("SAVE_FILES", False) or getattr(Config, "SAVE_FILES", False)

        # When external audio and/or subtitle files are detected alongside video(s):
        # 1) Concat multiple videos first if len(v_files) >= 2.
        # 2) Mux ALL detected audio + subtitle files into the video, setting the
        #    added audio as default with handler_name=SoundHandler.
        if has_extra_tracks:
            base_video = v_files[0]
            temp_concat = None
            if len(v_files) >= 2:
                temp_concat = ospath.join(work_dir, f".{out_base}_mv_concat.mkv")
                LOGGER.info("Merging %d videos (-mv) before muxing %d audio + %d sub track(s)", len(v_files), len(a_files), len(s_files))
                c_res = await self._concat_videos_with_fallback(ffmpeg, v_files, temp_concat, gid)
                if not c_res or not await aiopath.exists(temp_concat) or await get_path_size(temp_concat) <= 0:
                    if temp_concat and await aiopath.exists(temp_concat):
                        with suppress(Exception):
                            await remove(temp_concat)
                    return dl_path
                base_video = temp_concat

            self.name = out_filename
            LOGGER.info(
                "Muxing (-mv) video + %d audio + %d subtitle track(s) into %s (default audio = SoundHandler default)",
                len(a_files), len(s_files), output_file,
            )
            res = await ffmpeg.merge_tracks(
                [base_video],
                a_files,
                s_files,
                output_file,
                gid,
                default_added_audio=True,
                soundhandler_default=True,
            )
            if temp_concat and await aiopath.exists(temp_concat):
                with suppress(Exception):
                    await remove(temp_concat)
            if res and await aiopath.exists(output_file) and await get_path_size(output_file) > 0:
                src_names = [ospath.basename(vf) for vf in v_files]
                if len(v_files) >= 2:
                    self.merged_source_videos = src_names
                    self._add_auto_merge_dumps()
                    self.merged_video_map[ospath.abspath(output_file)] = src_names
                if not save_files:
                    for sf in v_files + a_files + s_files:
                        if sf != output_file:
                            with suppress(Exception):
                                await remove(sf)
                    if work_dir != dl_path:
                        for root, dirs, _ in await sync_to_async(walk, work_dir, topdown=False):
                            for d in dirs:
                                dp = ospath.join(root, d)
                                if not await listdir(dp):
                                    with suppress(Exception):
                                        await rmtree(dp)
                self.is_file = True
                return output_file
            return dl_path

        if self._is_no_half_merge():
            batches = await self._plan_no_half_batches(v_files)
            if len(batches) > 1:
                LOGGER.info(
                    "File No Half merge (-mv): packing %d videos into %d whole-file parts (limit=%d).",
                    len(v_files), len(batches), self.split_size,
                )
                pad = 2 if len(batches) >= 10 else 1
                created_parts = []
                used_parts = set()
                for idx, batch in enumerate(batches, start=1):
                    if self.is_cancelled:
                        return dl_path
                    if len(batch) == 1:
                        single_v = batch[0]
                        single_ext = ospath.splitext(single_v)[1] or ".mkv"
                        part_out = await self._next_no_half_part_path(
                            work_dir, out_base, idx, pad, single_ext, v_files, used_parts, self_path=single_v
                        )
                        used_parts.add(part_out)
                        if single_v != part_out:
                            if not save_files:
                                await move(single_v, part_out)
                            else:
                                await copy2(single_v, part_out)
                        created_parts.append(part_out)
                        self.merged_video_map[ospath.abspath(part_out)] = [ospath.basename(single_v)]
                    else:
                        part_out = await self._next_no_half_part_path(
                            work_dir, out_base, idx, pad, ".mkv", v_files, used_parts
                        )
                        used_parts.add(part_out)
                        res = await self._concat_videos_with_fallback(ffmpeg, batch, part_out, gid)
                        if res and await aiopath.exists(part_out) and await get_path_size(part_out) > 0:
                            created_parts.append(part_out)
                            self.merged_video_map[ospath.abspath(part_out)] = [ospath.basename(vf) for vf in batch]
                            if not save_files:
                                for vf in batch:
                                    if vf != part_out:
                                        with suppress(Exception):
                                            await remove(vf)
                        else:
                            for vf in batch:
                                if await aiopath.exists(vf):
                                    created_parts.append(vf)
                if created_parts:
                    if not save_files and work_dir != dl_path:
                        for root, dirs, _ in await sync_to_async(walk, work_dir, topdown=False):
                            for d in dirs:
                                dp = ospath.join(root, d)
                                if not await listdir(dp):
                                    with suppress(Exception):
                                        await rmtree(dp)
                    self.merged_source_videos = [ospath.basename(vf) for vf in v_files]
                    self.is_file = False
                    self.name = ospath.basename(work_dir)
                    self._add_auto_merge_dumps()
                    return work_dir
                return dl_path

        self.name = out_filename
        LOGGER.info("Merging %d videos (-mv) into %s via FFmpeg concat", len(v_files), output_file)
        res = await self._concat_videos_with_fallback(ffmpeg, v_files, output_file, gid)
        if res and await aiopath.exists(output_file) and await get_path_size(output_file) > 0:
            src_names = [ospath.basename(vf) for vf in v_files]
            self.merged_source_videos = src_names
            self._add_auto_merge_dumps()
            self.merged_video_map[ospath.abspath(output_file)] = src_names
            if not save_files:
                for vf in v_files:
                    if vf != output_file:
                        with suppress(Exception):
                            await remove(vf)
            self.is_file = True
            return output_file
        return dl_path

    async def proceed_merge(self, dl_path, gid, custom_name=""):
        all_files = []
        if self.is_file:
            all_files.append(dl_path)
            work_dir = ospath.dirname(dl_path)
        else:
            work_dir = dl_path
            for dirpath, _, files in await sync_to_async(walk, dl_path, topdown=False):
                for file_ in files:
                    all_files.append(ospath.join(dirpath, file_))

        if await aiopath.isdir(work_dir):
            for dirpath, _, files in await sync_to_async(walk, work_dir, topdown=False):
                for file_ in files:
                    fp = ospath.join(dirpath, file_)
                    if fp not in all_files:
                        all_files.append(fp)

        video_exts = (".mp4", ".mkv", ".webm", ".avi", ".mov", ".flv", ".wmv", ".m4v", ".ts", ".3gp")
        audio_exts = (".mp3", ".m4a", ".flac", ".aac", ".ac3", ".ogg", ".opus", ".wav", ".wma", ".eac3", ".mka")
        sub_exts = (".srt", ".ass", ".vtt", ".sub", ".idx")

        v_files = []
        a_files = []
        s_files = []

        for fp in all_files:
            ext = ospath.splitext(fp)[1].lower()
            if ext in video_exts or (await get_document_type(fp))[0]:
                if fp not in v_files:
                    v_files.append(fp)
            elif ext in audio_exts or (await get_document_type(fp))[1]:
                if fp not in a_files:
                    a_files.append(fp)
            elif ext in sub_exts:
                if fp not in s_files:
                    s_files.append(fp)

        def natural_key(text):
            return [
                int(c) if c.isdigit() else c.lower()
                for c in re.split(r"(\d+)", text)
            ]

        v_files.sort(key=lambda x: natural_key(ospath.basename(x)))
        a_files.sort(key=lambda x: natural_key(ospath.basename(x)))
        s_files.sort(key=lambda x: natural_key(ospath.basename(x)))

        # Merge policy: a video is mandatory. Audio and subtitles are optional.
        # Use every available audio/subtitle input when a video is present.
        # Never attempt an audio-only or subtitle-only merge.
        if not v_files:
            LOGGER.info(
                "Merge skipped: video is required; found %d audio and %d subtitle files.",
                len(a_files), len(s_files),
            )
            return dl_path

        total_inputs = len(v_files) + len(a_files) + len(s_files)
        if total_inputs < 2 and len(v_files) < 2:
            LOGGER.info("Merge skipped: video only; no additional tracks to merge.")
            if custom_name and len(v_files) == 1:
                single_v = v_files[0]
                parent_d = ospath.dirname(single_v)
                v_ext = ospath.splitext(single_v)[1]
                target_n = custom_name if custom_name.lower().endswith(v_ext.lower()) else f"{custom_name}{v_ext}"
                target_p = ospath.join(parent_d, target_n)
                if single_v != target_p:
                    await move(single_v, target_p)
                    self.name = target_n
                    return target_p
            return dl_path

        if custom_name:
            out_base = custom_name
        elif (self.extract or getattr(self, "user_extract", False)) and getattr(self, "name", ""):
            out_base = self.name
        else:
            main_f = v_files[0] if v_files else (a_files[0] if a_files else all_files[0])
            out_base = ospath.basename(main_f)

        for non_vid_ext in [".zip", ".7z", ".rar", ".tar", ".gz", ".xz", ".pdf", ".txt", ".bin", ".tmp", ".001", ".part1"]:
            if out_base.lower().endswith(non_vid_ext):
                out_base = out_base[:-len(non_vid_ext)]

        out_ext = ospath.splitext(out_base)[1].lower()
        if out_ext not in video_exts:
            out_base = ospath.splitext(out_base)[0] if out_ext else out_base
            out_filename = f"{out_base}.mkv"
        else:
            out_filename = out_base

        merge_mode = getattr(self, "merge_mode", None) or self.user_dict.get("AUTO_MERGE_MODE") or getattr(Config, "AUTO_MERGE_MODE", "normal")
        if merge_mode == "advanced" and len(v_files) > 1:
            from bot import planner_tasks, bot_loop
            from web.wserver import planner_store
            key = f"{self.mid}_{self.user_id}"
            fut = bot_loop.create_future()

            files_to_plan = v_files
            file_map = {ospath.basename(f): f for f in files_to_plan}
            file_names = list(file_map.keys())

            from time import time
            planner_info = {
                "mid": self.mid,
                "user_id": self.user_id,
                "files": file_names,
                "orig_files": list(file_names),
                "file_map": file_map,
                "output_filename": out_filename,
                "saved": False,
                "future": fut,
                "created_at": time(),
                "timeout_seconds": 600,
            }
            planner_tasks[key] = planner_info
            planner_store[key] = planner_info

            def format_planner_ui(p_info, is_dm=True, page=1):
                cur_files = p_info.get("files", [])
                cur_out = p_info.get("output_filename", out_filename)
                page_size = 10
                total_files = len(cur_files)
                total_pages = max(1, (total_files + page_size - 1) // page_size)
                page = max(1, min(page, total_pages))
                p_info["page"] = page

                start_idx = (page - 1) * page_size
                end_idx = min(start_idx + page_size, total_files)
                page_files = cur_files[start_idx:end_idx]

                planner_user = self.tag or escape(str(getattr(self.user, "first_name", "User")))
                msg_text = (
                    f"<b>🧩 Merge Planner</b>\n"
                    f"👤 <b>Planner:</b> {planner_user}\n\n"
                    f"• <b>Output Filename:</b> <code>{escape(cur_out)}</code>\n"
                    f"• <b>Files to Merge ({total_files}):</b> [Page {page}/{total_pages}]\n"
                    + "\n".join([f"{start_idx + idx + 1}. {escape(fn)}" for idx, fn in enumerate(page_files)])
                    + "\n\n<i>Reorder files below or edit output filename.</i>"
                )
                buttons = ButtonMaker()

                for idx, fn in enumerate(page_files):
                    global_idx = start_idx + idx
                    up_cb = f"plcb move {p_info['mid']} {global_idx} -1 {page}" if global_idx > 0 else "plcb dummy"
                    dn_cb = f"plcb move {p_info['mid']} {global_idx} 1 {page}" if global_idx < total_files - 1 else "plcb dummy"
                    rm_cb = f"plcb rmfile {p_info['mid']} {global_idx} {page}"
                    buttons.data_button(f"#{global_idx + 1} ⬆️", up_cb)
                    buttons.data_button(f"#{global_idx + 1} ⬇️", dn_cb)
                    buttons.data_button(f"❌ #{global_idx + 1}", rm_cb)

                if total_pages > 1:
                    prev_page = page - 1 if page > 1 else total_pages
                    next_page = page + 1 if page < total_pages else 1
                    buttons.data_button("◀️ Prev", f"plcb page {p_info['mid']} {prev_page}")
                    buttons.data_button(f"Page {page}/{total_pages}", "plcb dummy")
                    buttons.data_button("Next ▶️", f"plcb page {p_info['mid']} {next_page}")

                buttons.data_button("🔄 Reset Order", f"plcb reset {p_info['mid']}")
                buttons.data_button("✏️ Rename Output", f"plcb name {p_info['mid']}")
                buttons.data_button("💾 Save Order", f"plcb save {p_info['mid']}")
                buttons.data_button("🗑️ Delete Session", f"plcb delete {p_info['mid']}")

                return msg_text, buttons.build_menu(3)

            planner_msg_text, markup = format_planner_ui(planner_info, is_dm=True)

            try:
                dm_msg = await TgClient.bot.send_message(
                    chat_id=self.user_id,
                    text=planner_msg_text,
                    reply_markup=markup,
                )
            except Exception as e:
                LOGGER.warning(f"Failed to send planner DM: {e}")
                planner_msg_text, group_markup = format_planner_ui(planner_info, is_dm=False)
                dm_msg = await send_message(
                    self.message,
                    planner_msg_text,
                    group_markup,
                )

            planner_info["msg"] = dm_msg

            async def on_save(p_data):
                b_save = ButtonMaker()
                b_save.data_button("🚀 Start Merging", f"startmerge {self.mid}")
                updated_files = p_data.get("files", file_names)
                updated_out = p_data.get("output_filename", out_filename)
                save_text = (
                    f"<b>🧩 Merge Planner (Saved)</b>\n\n"
                    f"• <b>Configured Output:</b> <code>{escape(updated_out)}</code>\n"
                    f"• <b>Configured File Order:</b>\n"
                    + "\n".join([f"{idx + 1}. {escape(fn)}" for idx, fn in enumerate(updated_files)])
                    + "\n\n<i>Click button below to start merging.</i>"
                )
                await edit_message(dm_msg, save_text, b_save.build_menu(1))

            async def on_delete(p_data):
                if not fut.done():
                    fut.set_result(False)
                await edit_message(dm_msg, "<b>🗑️ Merge Planner Deleted. Using default merge order.</b>")

            planner_info["on_save_cb"] = on_save
            planner_info["on_delete_cb"] = on_delete
            planner_info["format_ui"] = format_planner_ui

            try:
                from asyncio import wait_for, TimeoutError as AsyncTimeoutError
                res = await wait_for(fut, timeout=600)
                if res and planner_info.get("saved"):
                    ordered_names = planner_info.get("files", [])
                    v_files = [file_map[fn] for fn in ordered_names if fn in file_map]
                    if p_out := planner_info.get("output_filename"):
                        out_filename = p_out
            except AsyncTimeoutError:
                LOGGER.info(f"Merge Planner timed out after 10 min for {key}. Auto-saving default configuration.")
                planner_info["saved"] = True
                ordered_names = planner_info.get("files", file_names)
                v_files = [file_map[fn] for fn in ordered_names if fn in file_map]
                if p_out := planner_info.get("output_filename"):
                    out_filename = p_out
                with suppress(Exception):
                    await edit_message(
                        dm_msg,
                        f"<b>⏰ Merge Planner Timed Out (10 min)</b>\n\n"
                        f"Automatically proceeding with current file order and default output: <code>{escape(out_filename)}</code>"
                    )
            except Exception as e:
                LOGGER.error(f"Error in Planner execution: {e}")
            finally:
                planner_tasks.pop(key, None)

        if not v_files and not a_files and not s_files:
            LOGGER.info("Merge Planner left 0 files. Returning dl_path.")
            return dl_path

        if len(v_files) == 1 and not a_files and not s_files:
            LOGGER.info("Merge Planner left only 1 video file. Returning single file.")
            single_v = v_files[0]
            if out_filename:
                parent_d = ospath.dirname(single_v)
                v_ext = ospath.splitext(single_v)[1]
                target_n = out_filename if out_filename.lower().endswith(v_ext.lower()) else f"{out_filename}{v_ext}"
                target_p = ospath.join(parent_d, target_n)
                if single_v != target_p:
                    await move(single_v, target_p)
                    self.name = target_n
                    return target_p
            return single_v

        self.name = out_filename
        output_file = ospath.join(work_dir, out_filename)

        ffmpeg = FFMpeg(self)
        async with task_dict_lock:
            task_dict[self.mid] = FFmpegStatus(self, ffmpeg, gid, "Merge")

        a_langs = []
        for af in a_files:
            if self.extract or getattr(self, "user_extract", False):
                a_langs.append("eng")
                continue
            prompt_str = f"<b>🗣️ Track Language:</b>\nPlease send the language name for audio track: <code>{ospath.basename(af)}</code>\n⏱️ <i>Timeout: 30s</i>"
            prompt_msg = await send_message(self.user_id, prompt_str)
            lang = "eng"
            if prompt_msg and isinstance(prompt_msg, Message):
                event_done = TgClient.bot.loop.create_future()
                user_lang = []

                async def lang_filter(_, __, event):
                    u = event.from_user or event.sender_chat
                    return bool(u and u.id == self.user_id and event.chat.id == prompt_msg.chat.id and event.text)

                async def lang_handler(_, msg):
                    user_lang.append(msg.text.strip())
                    await delete_message(msg)
                    if not event_done.done():
                        event_done.set_result(True)

                from pyrogram.handlers import MessageHandler
                from pyrogram.filters import create
                h = TgClient.bot.add_handler(MessageHandler(lang_handler, filters=create(lang_filter)), group=-1)
                try:
                    await wait_for(event_done, timeout=30)
                    if user_lang:
                        lang = user_lang[0]
                except Exception:
                    pass
                finally:
                    TgClient.bot.remove_handler(*h)
                    await delete_message(prompt_msg)
            a_langs.append(lang)

        s_langs = []
        for sf in s_files:
            if self.extract or getattr(self, "user_extract", False):
                s_langs.append("eng")
                continue
            prompt_str = f"<b>📝 Track Language:</b>\nPlease send the language name for subtitle track: <code>{ospath.basename(sf)}</code>\n⏱️ <i>Timeout: 30s</i>"
            prompt_msg = await send_message(self.user_id, prompt_str)
            lang = "eng"
            if prompt_msg and isinstance(prompt_msg, Message):
                event_done = TgClient.bot.loop.create_future()
                user_lang = []

                async def lang_filter(_, __, event):
                    u = event.from_user or event.sender_chat
                    return bool(u and u.id == self.user_id and event.chat.id == prompt_msg.chat.id and event.text)

                async def lang_handler(_, msg):
                    user_lang.append(msg.text.strip())
                    await delete_message(msg)
                    if not event_done.done():
                        event_done.set_result(True)

                from pyrogram.handlers import MessageHandler
                from pyrogram.filters import create
                h = TgClient.bot.add_handler(MessageHandler(lang_handler, filters=create(lang_filter)), group=-1)
                try:
                    await wait_for(event_done, timeout=30)
                    if user_lang:
                        lang = user_lang[0]
                except Exception:
                    pass
                finally:
                    TgClient.bot.remove_handler(*h)
                    await delete_message(prompt_msg)
            s_langs.append(lang)

        # When external audio/subs have no languages (or only defaults), try to
        # harvest language tags already present on the source video streams so
        # the merged file still exposes them to captions / media info.
        if v_files and (not a_langs or not any(a_langs)):
            try:
                streams = await ffmpeg.get_streams(v_files[0])
                harvested = []
                for st in streams or []:
                    if st.get("codec_type") != "audio":
                        continue
                    tags = st.get("tags") or {}
                    code = tags.get("language") or tags.get("LANGUAGE") or ""
                    if code and code.lower() not in ("und", "unk", "unknown"):
                        harvested.append(code)
                if harvested:
                    a_langs = harvested
            except Exception as e:
                LOGGER.debug(f"Could not harvest audio languages from source video: {e}")
        if v_files and (not s_langs or not any(s_langs)):
            try:
                streams = await ffmpeg.get_streams(v_files[0])
                harvested = []
                for st in streams or []:
                    if st.get("codec_type") != "subtitle":
                        continue
                    tags = st.get("tags") or {}
                    code = tags.get("language") or tags.get("LANGUAGE") or ""
                    if code and code.lower() not in ("und", "unk", "unknown"):
                        harvested.append(code)
                if harvested:
                    s_langs = harvested
            except Exception as e:
                LOGGER.debug(f"Could not harvest subtitle languages from source video: {e}")

        save_files = self.user_dict.get("SAVE_FILES", False) or getattr(Config, "SAVE_FILES", False)
        if len(v_files) > 1 and self._is_no_half_merge():
            extra_sz = 0
            for ef in a_files + s_files:
                with suppress(Exception):
                    extra_sz += await get_path_size(ef)
            batches = await self._plan_no_half_batches(v_files, extra_bytes=extra_sz)
            if len(batches) > 1:
                LOGGER.info(
                    "File No Half auto-merge: packing %d videos into %d whole-file parts (limit=%d).",
                    len(v_files), len(batches), self._effective_split_size(),
                )
                stem, ext = ospath.splitext(out_filename)
                pad = 2 if len(batches) >= 10 else 1
                self.progress = True
                created_parts = []
                used_parts = set()
                for idx, batch in enumerate(batches, start=1):
                    if self.is_cancelled:
                        return dl_path
                    if len(batch) == 1 and not a_files and not s_files:
                        single_v = batch[0]
                        single_ext = ospath.splitext(single_v)[1] or ext
                        part_out = await self._next_no_half_part_path(
                            work_dir, stem, idx, pad, single_ext, v_files, used_parts, self_path=single_v
                        )
                        used_parts.add(part_out)
                        if single_v != part_out:
                            if not save_files:
                                await move(single_v, part_out)
                            else:
                                await copy2(single_v, part_out)
                        created_parts.append(part_out)
                        self.merged_video_map[ospath.abspath(part_out)] = [ospath.basename(single_v)]
                    else:
                        part_out = await self._next_no_half_part_path(
                            work_dir, stem, idx, pad, ext, v_files, used_parts
                        )
                        used_parts.add(part_out)
                        res = await ffmpeg.merge_tracks(batch, a_files, s_files, part_out, gid, a_langs=a_langs, s_langs=s_langs)
                        if (not res or not await aiopath.exists(part_out)) and not a_files and not s_files and not self.is_cancelled:
                            res = await self._concat_videos_with_fallback(ffmpeg, batch, part_out, gid)
                        if res and await aiopath.exists(part_out) and await get_path_size(part_out) > 0:
                            created_parts.append(part_out)
                            self.merged_video_map[ospath.abspath(part_out)] = [ospath.basename(vf) for vf in batch]
                            if not save_files:
                                for vf in batch:
                                    if vf != part_out:
                                        with suppress(Exception):
                                            await remove(vf)
                        else:
                            for vf in batch:
                                if await aiopath.exists(vf):
                                    created_parts.append(vf)
                if created_parts:
                    if not save_files:
                        for sf in a_files + s_files:
                            if sf not in created_parts:
                                with suppress(Exception):
                                    await remove(sf)
                        if work_dir != dl_path:
                            for root, dirs, _ in await sync_to_async(walk, work_dir, topdown=False):
                                for d in dirs:
                                    dp = ospath.join(root, d)
                                    if not await listdir(dp):
                                        with suppress(Exception):
                                            await rmtree(dp)
                    self.merged_source_videos = [ospath.basename(vf) for vf in v_files]
                    self.is_file = False
                    self.name = ospath.basename(work_dir)
                    self._add_auto_merge_dumps()
                    return work_dir
                return dl_path

        LOGGER.info(
            f"Merging {len(v_files)} video(s) + {len(a_files)} audio track(s) + "
            f"{len(s_files)} subtitle track(s) into {output_file}; "
            "video required, optional tracks included when available."
        )
        self.progress = True
        res = await ffmpeg.merge_tracks(v_files, a_files, s_files, output_file, gid, a_langs=a_langs, s_langs=s_langs)

        if res and await aiopath.exists(output_file):
            if len(v_files) >= 2:
                src_names = [ospath.basename(vf) for vf in v_files]
                self.merged_source_videos = src_names
                self._add_auto_merge_dumps()
                self.merged_video_map[ospath.abspath(output_file)] = src_names
            save_files = self.user_dict.get("SAVE_FILES", False) or getattr(Config, "SAVE_FILES", False)
            if not save_files:
                merged_sources = v_files + a_files + s_files
                for sf in merged_sources:
                    if sf != output_file:
                        with suppress(Exception):
                            await remove(sf)

                if work_dir != dl_path:
                    for root, dirs, files in await sync_to_async(walk, work_dir, topdown=False):
                        for d in dirs:
                            dp = ospath.join(root, d)
                            if not await listdir(dp):
                                with suppress(Exception):
                                    await rmtree(dp)

                self.is_file = True
                return output_file
            else:
                self.is_file = False
                self.name = ospath.basename(work_dir)
                return work_dir

        return dl_path

    async def proceed_split(self, dl_path, gid):
        if not self.split_size or int(self.split_size) <= 0:
            self.split_size = int(getattr(self, "max_split_size", 0) or TgClient.MAX_SPLIT_SIZE or TgClient.BOT_MAX_BYTES)
        self.files_to_proceed = {}
        if self.is_file:
            f_size = await get_path_size(dl_path)
            if f_size > self.split_size:
                self.files_to_proceed[dl_path] = [f_size, ospath.basename(dl_path)]
        else:
            for dirpath, _, files in await sync_to_async(walk, dl_path, topdown=False):
                for file_ in files:
                    f_path = ospath.join(dirpath, file_)
                    f_size = await get_path_size(f_path)
                    if f_size > self.split_size:
                        self.files_to_proceed[f_path] = [f_size, file_]
        if self.files_to_proceed:
            ffmpeg = FFMpeg(self)
            async with task_dict_lock:
                task_dict[self.mid] = FFmpegStatus(self, ffmpeg, gid, "Split")
            LOGGER.info(f"Splitting: {self.name}")
            for f_path, (f_size, file_) in self.files_to_proceed.items():
                self.proceed_count += 1
                if self.is_file:
                    self.subsize = self.size
                else:
                    self.subsize = f_size
                    self.subname = file_
                parts = -(-f_size // self.split_size)
                if self.equal_splits:
                    split_size = (f_size // parts) + (f_size % parts)
                else:
                    split_size = self.split_size
                if not self.as_doc and (await get_document_type(f_path))[0]:
                    self.progress = True
                    res = await ffmpeg.split(f_path, file_, parts, split_size, self.split_ext_suffix)
                    if not res and not self.is_cancelled:
                        LOGGER.warning(f"FFmpeg split failed for {file_}; falling back to binary split.")
                        self.progress = False
                        res = await split_file(f_path, split_size, self)
                else:
                    self.progress = False
                    res = await split_file(f_path, split_size, self)
                if self.is_cancelled:
                    return False
                if res and await aiopath.exists(f_path):
                    try:
                        await remove(f_path)
                    except Exception:
                        self.is_cancelled = True

    def parse_metadata_string(self, metadata_str):
        return self.metadata_processor.parse_string(metadata_str)

    def merge_metadata_dicts(self, default_dict, cmd_dict):
        return self.metadata_processor.merge_dicts(default_dict, cmd_dict)
