from asyncio import create_task, sleep, wait_for, gather, TimeoutError as AsyncTimeoutError
import json
from time import time as _tm_time
from os import makedirs
from secrets import token_urlsafe
from functools import partial
import re
from html import escape
from re import sub
from contextlib import suppress
from os import path as ospath, walk
from asyncio.subprocess import PIPE
from asyncio import create_subprocess_exec

from aiofiles.os import remove, path as aiopath
from aioshutil import move
from pyrogram import StopPropagation, filters
from pyrogram.types import CallbackQuery, Message
from pyrogram.handlers import MessageHandler

from ... import LOGGER, bot_loop, task_dict, task_dict_lock
from ...core.config_manager import BinConfig, Config
from ..telegram_helper.button_build import ButtonMaker
from .bot_utils import new_task, sync_to_async
from .media_utils import FFMpeg, FFProgress, get_document_type
from .track_manager_utils import build_stream_map_args, is_primary_video_stream, selected_track_counts
from ..mirror_leech_utils.status_utils.ffmpeg_status import FFmpegStatus
from ..telegram_helper.message_utils import delete_message, edit_message, send_message, update_status_message

track_manager_sessions = {}


class _TrackManagerProgress(FFProgress):
    """Use the shared rich FFmpeg progress reader and retain error diagnostics."""

    def __init__(self):
        super().__init__()
        self.stderr_tail = []

    async def readlines(self, stream):
        async for line in super().readlines(stream):
            if line:
                self.stderr_tail.append(line.decode("utf-8", errors="replace"))
                self.stderr_tail = self.stderr_tail[-40:]
            yield line


def _disposition_flags(track):
    """Return enabled FFmpeg disposition names for a track."""
    disposition = track.get("disposition") or {}
    return [name for name, enabled in disposition.items() if bool(enabled)]


def _set_track_flag(track, flag, enabled):
    disposition = track.setdefault("disposition", {})
    disposition[flag] = 1 if enabled else 0
    track[flag] = bool(enabled)
    track["disposition_changed"] = True


def get_short_lang(stream):
    tags = stream.get("tags") or {}
    lang = tags.get("language") or ""
    title = tags.get("title") or ""

    code = lang.strip() or title.strip() or "und"
    code_lower = code.lower()

    mapping = {
        "tel": "Tel", "te": "Tel", "telugu": "Tel",
        "tam": "Tam", "ta": "Tam", "tamil": "Tam",
        "hin": "Hin", "hi": "Hin", "hindi": "Hin",
        "eng": "Eng", "en": "Eng", "english": "Eng",
        "kan": "Kan", "kn": "Kan", "kannada": "Kan",
        "mal": "Mal", "ml": "Mal", "malayalam": "Mal",
        "mar": "Mar", "mr": "Mar", "marathi": "Mar",
        "ben": "Ben", "bn": "Ben", "bengali": "Ben",
        "pan": "Pan", "pa": "Pan", "punjabi": "Pan",
        "guj": "Guj", "gu": "Guj", "gujarati": "Guj",
        "ori": "Ori", "or": "Ori", "odia": "Ori",
        "jpn": "Jpn", "ja": "Jpn", "japanese": "Jpn", "jap": "Jpn",
        "kor": "Kor", "ko": "Kor", "korean": "Kor",
        "chi": "Chi", "zh": "Chi", "zho": "Chi", "chinese": "Chi",
        "spa": "Spa", "es": "Spa", "spanish": "Spa",
        "fre": "Fre", "fra": "Fre", "fr": "Fre", "french": "Fre",
        "ger": "Ger", "deu": "Ger", "de": "Ger", "german": "Ger",
        "rus": "Rus", "ru": "Rus", "russian": "Rus",
        "ita": "Ita", "it": "Ita", "italian": "Ita",
        "und": "Und", "unk": "Und", "unknown": "Und",
    }

    if code_lower in mapping:
        return mapping[code_lower]

    for k, v in mapping.items():
        if k in code_lower:
            return v

    with suppress(Exception):
        from langcodes import Language
        l_obj = Language.get(code)
        if l_obj and l_obj.is_valid():
            autonym = l_obj.autonym() or l_obj.display_name()
            if autonym:
                return autonym[:3].capitalize()

    clean_code = sub(r"[^a-zA-Z]", "", code)
    if clean_code:
        return clean_code[:3].capitalize()
    return "Und"



_TM_SYNC_DIR = "downloads/.tm_sync"


def _web_sync_url(session):
    base = str(getattr(Config, "BASE_URL", "") or "").strip().rstrip("/")
    token = session.get("web_token", "")
    mid = session.get("mid", "")
    if base.startswith(("http://", "https://")) and token and mid:
        return f"{base}/app/tmsync?mid={mid}&token={token}"
    return ""


def _write_tm_sync_file(session):
    try:
        makedirs(_TM_SYNC_DIR, exist_ok=True)
        mid = session["mid"]
        ts = _tm_time()
        prev_ts = float(session.get("_last_web_sync_ts", 0) or 0)
        if ts <= prev_ts:
            ts = prev_ts + 0.001
        payload = {
            "mid": mid,
            "user_id": session["user_id"],
            "token": session["web_token"],
            "saved": False,
            "apply_now": False,
            "updated_at": ts,
            "files": [
                {
                    "idx": idx,
                    "name": f["name"],
                    "path": f["path"],
                    "audio_tracks": [
                        {
                            "index": t["index"],
                            "short_lang": t.get("short_lang", "Und"),
                            "full_lang": t.get("full_lang", "und"),
                            "title": t.get("title", ""),
                            "default": bool(t.get("default", False)),
                            "delay_ms": int(t.get("delay_ms", 0) or 0),
                            "cut_start_ms": max(0, int(t.get("cut_start_ms", 0) or 0)),
                            "cut_end_ms": max(0, int(t.get("cut_end_ms", 0) or 0)),
                            "volume_pct": max(0, min(300, int(t.get("volume_pct", 100) if t.get("volume_pct") is not None else 100))),
                            "fade_in_ms": max(0, int(t.get("fade_in_ms", 0) or 0)),
                            "fade_out_ms": max(0, int(t.get("fade_out_ms", 0) or 0)),
                            "external": bool(t.get("external", False)),
                            "ext_path": t.get("ext_path", ""),
                        }
                        for t in f["audio_tracks"]
                    ],
                    "sub_tracks": [
                        {
                            "index": t["index"],
                            "short_lang": t.get("short_lang", "Und"),
                            "full_lang": t.get("full_lang", "und"),
                            "title": t.get("title", ""),
                            "default": bool(t.get("default", False)),
                            "forced": bool(t.get("forced", False)),
                            "delay_ms": int(t.get("delay_ms", 0) or 0),
                            "cut_start_ms": max(0, int(t.get("cut_start_ms", 0) or 0)),
                            "cut_end_ms": max(0, int(t.get("cut_end_ms", 0) or 0)),
                            "external": bool(t.get("external", False)),
                            "ext_path": t.get("ext_path", ""),
                        }
                        for t in f["sub_tracks"]
                    ],
                    "selected_audio": sorted(f["selected_audio"]),
                    "selected_sub": sorted(f["selected_sub"]),
                    "audio_order": list(f.get("audio_order", list(range(len(f["audio_tracks"]))))),
                    "sub_order": list(f.get("sub_order", list(range(len(f["sub_tracks"]))))),
                    "video_cut_start_ms": max(0, int(f.get("video_cut_start_ms", 0) or 0)),
                    "video_cut_end_ms": max(0, int(f.get("video_cut_end_ms", 0) or 0)),
                }
                for idx, f in enumerate(session["files"])
            ],
        }
        sync_path = ospath.join(_TM_SYNC_DIR, f"{mid}.json")
        tmp_path = f"{sync_path}.{token_urlsafe(4)}.tmp"
        with open(tmp_path, "w", encoding="utf-8") as fh:
            json.dump(payload, fh)
        from os import replace as _os_replace
        _os_replace(tmp_path, sync_path)
        session["_last_web_sync_ts"] = ts
    except Exception as e:
        LOGGER.warning(f"Track Manager: failed to write web sync state: {e}")


def _sync_from_web_file(session):
    path = ospath.join(_TM_SYNC_DIR, f"{session['mid']}.json")
    if not ospath.isfile(path):
        return False
    try:
        with open(path, "r", encoding="utf-8") as fh:
            data = json.load(fh)
        file_ts = float(data.get("updated_at", 0) or 0)
        last_ts = float(session.get("_last_web_sync_ts", 0) or 0)
        if file_ts <= last_ts and not data.get("apply_now"):
            return False
        session["_last_web_sync_ts"] = max(last_ts, file_ts)
        for wf in data.get("files", []):
            idx = int(wf.get("idx", -1))
            if not 0 <= idx < len(session["files"]):
                continue
            f = session["files"][idx]
            for pos, wt in enumerate(wf.get("audio_tracks", [])):
                cs = max(0, int(wt.get("cut_start_ms", 0) or 0))
                ce = max(0, int(wt.get("cut_end_ms", 0) or 0))
                if ce > 0 and ce <= cs:
                    ce = 0
                vol = max(0, min(300, int(wt.get("volume_pct", 100) if wt.get("volume_pct") is not None else 100)))
                fi = max(0, int(wt.get("fade_in_ms", 0) or 0))
                fo = max(0, int(wt.get("fade_out_ms", 0) or 0))
                if pos < len(f["audio_tracks"]):
                    t_cur = f["audio_tracks"][pos]
                    t_cur["delay_ms"] = int(wt.get("delay_ms", 0) or 0)
                    t_cur["cut_start_ms"] = cs
                    t_cur["cut_end_ms"] = ce
                    t_cur["volume_pct"] = vol
                    t_cur["fade_in_ms"] = fi
                    t_cur["fade_out_ms"] = fo
                    if "default" in wt and bool(wt["default"]) != bool(t_cur.get("default", False)):
                        _set_track_flag(t_cur, "default", bool(wt["default"]))
                    if "title" in wt and str(wt["title"]) != str(t_cur.get("title", "")):
                        t_cur["title"] = str(wt["title"])
                        t_cur["metadata_changed"] = True
                    if "full_lang" in wt and str(wt["full_lang"]) != str(t_cur.get("full_lang", "und")):
                        t_cur["full_lang"] = str(wt["full_lang"])
                        t_cur["short_lang"] = wt.get("short_lang") or get_short_lang({"tags": {"language": t_cur["full_lang"], "title": t_cur.get("title", "")}})
                        t_cur["metadata_changed"] = True
                elif wt.get("external") and wt.get("ext_path"):
                    f["audio_tracks"].append({
                        "index": 0,
                        "external": True,
                        "ext_path": wt["ext_path"],
                        "short_lang": wt.get("short_lang", "Und"),
                        "full_lang": wt.get("full_lang", "und"),
                        "match_lang": wt.get("full_lang", "und"),
                        "title": wt.get("title", ""),
                        "default": bool(wt.get("default", False)),
                        "delay_ms": int(wt.get("delay_ms", 0) or 0),
                        "cut_start_ms": cs,
                        "cut_end_ms": ce,
                        "volume_pct": vol,
                        "fade_in_ms": fi,
                        "fade_out_ms": fo,
                        "metadata_changed": True,
                        "disposition_changed": False,
                    })
                    f["audio_order"].append(len(f["audio_tracks"]) - 1)
            for pos, wt in enumerate(wf.get("sub_tracks", [])):
                cs = max(0, int(wt.get("cut_start_ms", 0) or 0))
                ce = max(0, int(wt.get("cut_end_ms", 0) or 0))
                if ce > 0 and ce <= cs:
                    ce = 0
                if pos < len(f["sub_tracks"]):
                    t_cur = f["sub_tracks"][pos]
                    t_cur["delay_ms"] = int(wt.get("delay_ms", 0) or 0)
                    t_cur["cut_start_ms"] = cs
                    t_cur["cut_end_ms"] = ce
                    if "default" in wt and bool(wt["default"]) != bool(t_cur.get("default", False)):
                        _set_track_flag(t_cur, "default", bool(wt["default"]))
                    if "forced" in wt and bool(wt["forced"]) != bool(t_cur.get("forced", False)):
                        _set_track_flag(t_cur, "forced", bool(wt["forced"]))
                    if "title" in wt and str(wt["title"]) != str(t_cur.get("title", "")):
                        t_cur["title"] = str(wt["title"])
                        t_cur["metadata_changed"] = True
                    if "full_lang" in wt and str(wt["full_lang"]) != str(t_cur.get("full_lang", "und")):
                        t_cur["full_lang"] = str(wt["full_lang"])
                        t_cur["short_lang"] = wt.get("short_lang") or get_short_lang({"tags": {"language": t_cur["full_lang"], "title": t_cur.get("title", "")}})
                        t_cur["metadata_changed"] = True
                elif wt.get("external") and wt.get("ext_path"):
                    f["sub_tracks"].append({
                        "index": 0,
                        "external": True,
                        "ext_path": wt["ext_path"],
                        "short_lang": wt.get("short_lang", "Und"),
                        "full_lang": wt.get("full_lang", "und"),
                        "match_lang": wt.get("full_lang", "und"),
                        "title": wt.get("title", ""),
                        "default": bool(wt.get("default", False)),
                        "forced": bool(wt.get("forced", False)),
                        "delay_ms": int(wt.get("delay_ms", 0) or 0),
                        "cut_start_ms": cs,
                        "cut_end_ms": ce,
                        "metadata_changed": True,
                        "disposition_changed": False,
                    })
                    f["sub_order"].append(len(f["sub_tracks"]) - 1)
            if "selected_audio" in wf:
                f["selected_audio"] = {int(x) for x in wf["selected_audio"] if 0 <= int(x) < len(f["audio_tracks"])}
            if "selected_sub" in wf:
                f["selected_sub"] = {int(x) for x in wf["selected_sub"] if 0 <= int(x) < len(f["sub_tracks"])}
            vcs = max(0, int(wf.get("video_cut_start_ms", 0) or 0))
            vce = max(0, int(wf.get("video_cut_end_ms", 0) or 0))
            if vce > 0 and vce <= vcs:
                vce = 0
            f["video_cut_start_ms"] = vcs
            f["video_cut_end_ms"] = vce
            if isinstance(wf.get("audio_order"), list):
                valid_ao = [int(x) for x in wf["audio_order"] if 0 <= int(x) < len(f["audio_tracks"])]
                for p in range(len(f["audio_tracks"])):
                    if p not in valid_ao:
                        valid_ao.append(p)
                if len(valid_ao) == len(f["audio_tracks"]):
                    f["audio_order"] = valid_ao
            if isinstance(wf.get("sub_order"), list):
                valid_so = [int(x) for x in wf["sub_order"] if 0 <= int(x) < len(f["sub_tracks"])]
                for p in range(len(f["sub_tracks"])):
                    if p not in valid_so:
                        valid_so.append(p)
                if len(valid_so) == len(f["sub_tracks"]):
                    f["sub_order"] = valid_so
        return bool(data.get("apply_now"))
    except Exception as e:
        LOGGER.warning(f"Track Manager: failed to read web sync state: {e}")
        return False


def _cleanup_tm_sync_files(mid):
    with suppress(Exception):
        if ospath.isdir(_TM_SYNC_DIR):
            from os import listdir, remove as os_remove
            for fname in listdir(_TM_SYNC_DIR):
                if fname == f"{mid}.json" or fname.startswith((f"cache_{mid}_", f"added_{mid}_")):
                    with suppress(OSError):
                        os_remove(ospath.join(_TM_SYNC_DIR, fname))


def _track_display(track):
    lang = str(track.get("short_lang") or "Und")
    title = str(track.get("title") or "").strip()
    label = f"{lang} — {title}" if title else lang
    flags = []
    if track.get("default"):
        flags.append("Default")
    if track.get("forced"):
        flags.append("Forced")
    delay_ms = int(track.get("delay_ms", 0) or 0)
    if delay_ms:
        flags.append(f"{delay_ms:+d}ms")
    return f"{label} ({', '.join(flags)})" if flags else label


def format_tm_ui(session):
    mid = session["mid"]
    files = session["files"]
    view_mode = session["view_mode"]
    page = session["page"]
    page_size = session.get("page_size", 5)
    cur_idx = session.get("current_file_idx", 0)
    is_multi = session["is_multi"]

    total_files = len(files)
    total_pages = max(1, (total_files + page_size - 1) // page_size)
    page = max(1, min(page, total_pages))
    session["page"] = page

    buttons = ButtonMaker()

    if view_mode == "list":
        start_i = (page - 1) * page_size
        end_i = min(start_i + page_size, total_files)
        page_files = files[start_i:end_i]

        lines = [
            "<b>📂 Track Manager - Files List</b>",
            f"👤 <b>Planner:</b> {session.get('user_mention', 'User')}",
            "",
            f"• <b>Total Files:</b> {total_files}",
            f"• <b>Page:</b> {page}/{total_pages}\n",
            "<b>Track Summary:</b>",
        ]

        for i, f in enumerate(page_files, start=start_i + 1):
            aud_str_list = []
            for pos in f["audio_order"]:
                if pos in f["selected_audio"]:
                    lang = _track_display(f["audio_tracks"][pos])
                    aud_str_list.append(lang)
            aud_str = ", ".join(aud_str_list) if aud_str_list else "None"

            sub_str_list = []
            for pos in f["sub_order"]:
                if pos in f["selected_sub"]:
                    lang = _track_display(f["sub_tracks"][pos])
                    sub_str_list.append(lang)
            sub_str = ", ".join(sub_str_list) if sub_str_list else "None"

            lines.append(f"{i}. <code>{escape(f['name'])}</code>")
            lines.append(f"   ↳ Audio: <b>{escape(aud_str)}</b>")
            lines.append(f"   ↳ Subtitle: <b>{escape(sub_str)}</b>")

        caption = "\n".join(lines)

        # Pagination in header (h_cols=3)
        if total_pages > 1:
            prev_p = page - 1 if page > 1 else total_pages
            next_p = page + 1 if page < total_pages else 1
            buttons.data_button("◀️ Prev", f"tmcb page {mid} {prev_p}", position="header")
            buttons.data_button(f"Page {page}/{total_pages}", "tmcb dummy", position="header")
            buttons.data_button("Next ▶️", f"tmcb page {mid} {next_p}", position="header")

        # Main controls in default (b_cols=1)
        buttons.data_button("🔄 Apply to All", f"tmcb apply_all {mid}", position="default")

        # Last row in footer: Cancel, Select File, Done, and Web Sync in final row
        buttons.data_button("❌ Cancel", f"tmcb cancel {mid}", position="footer")
        buttons.data_button("📁 Select File", f"tmcb select_file {mid}", position="footer")
        buttons.data_button("✅ Done", f"tmcb done {mid}", position="footer")
        sync_url = _web_sync_url(session)
        if sync_url:
            buttons.url_button("🎛️ Web Sync", sync_url, position="footer")
        else:
            buttons.data_button("🎛️ Web Sync", f"tmcb websync {mid}", position="footer")

        return caption, buttons.build_menu(b_cols=1, h_cols=3, f_cols=3)

    elif view_mode == "select_file":
        start_i = (page - 1) * page_size
        end_i = min(start_i + page_size, total_files)
        page_files = files[start_i:end_i]

        caption = (
            f"<b>📂 Select a File to Edit Tracks:</b>\n"
            f"👤 <b>Planner:</b> {session.get('user_mention', 'User')}\n"
            f"[Page {page}/{total_pages}]"
        )

        for i, f in enumerate(page_files, start=start_i):
            buttons.data_button(f"{i + 1}. {f['name'][:30]}", f"tmcb file {mid} {i}", position="default")

        if total_pages > 1:
            prev_p = page - 1 if page > 1 else total_pages
            next_p = page + 1 if page < total_pages else 1
            buttons.data_button("◀️ Prev", f"tmcb page {mid} {prev_p}", position="header")
            buttons.data_button(f"Page {page}/{total_pages}", "tmcb dummy", position="header")
            buttons.data_button("Next ▶️", f"tmcb page {mid} {next_p}", position="header")

        buttons.data_button("◀️ Back", f"tmcb back {mid}", position="footer")
        return caption, buttons.build_menu(b_cols=1, h_cols=3, f_cols=1)

    elif view_mode in ("audio", "sub"):
        cur_file = files[cur_idx] if 0 <= cur_idx < len(files) else files[0]
        fname = cur_file["name"]

        is_aud = (view_mode == "audio")
        tracks = cur_file["audio_tracks"] if is_aud else cur_file["sub_tracks"]
        order = cur_file["audio_order"] if is_aud else cur_file["sub_order"]
        selected = cur_file["selected_audio"] if is_aud else cur_file["selected_sub"]

        track_page_size = int(session.get("track_page_size", 6) or 6)
        total_tracks = len(order)
        total_tpages = max(1, (total_tracks + track_page_size - 1) // track_page_size)
        tpage = max(1, min(int(session.get("track_page", 1) or 1), total_tpages))
        session["track_page"] = tpage
        t_start = (tpage - 1) * track_page_size
        t_end = min(t_start + track_page_size, total_tracks)
        page_order = list(enumerate(order[t_start:t_end], start=t_start))

        mode_title = "🎵 Audio Track Selection" if is_aud else "💬 Subtitle Track Selection"

        lines = [
            f"<b>{mode_title}</b>",
            f"👤 <b>Planner:</b> {session.get('user_mention', 'User')}",
            "",
            f"• <b>File:</b> <code>{escape(fname)}</code>",
            f"• <b>Tracks:</b> {len(selected)}/{total_tracks} selected" + (f" (Page {tpage}/{total_tpages})" if total_tpages > 1 else "") + "\n",
            "<b>Available Tracks:</b>",
        ]

        if not tracks:
            lines.append("<i>No tracks available</i>")
        else:
            for order_idx, pos in page_order:
                display_pos = order_idx + 1
                t = tracks[pos]
                status = "✓" if pos in selected else "✗"
                lang_disp = escape(str(t.get("short_lang") or "Und"))
                title_disp = escape(str(t.get("title") or "").strip())
                title_text = f" — <i>{title_disp}</i>" if title_disp else ""
                language_code = escape(str(t.get("full_lang") or "und"))
                flags = []
                if t.get("default"):
                    flags.append("⭐ Default")
                if not is_aud and t.get("forced"):
                    flags.append("🚩 Forced")
                delay_ms = int(t.get("delay_ms", 0) or 0)
                if delay_ms:
                    flags.append(f"{delay_ms:+d}ms")
                flag_text = f" · <b>{' / '.join(flags)}</b>" if flags else ""
                lines.append(f"{display_pos}. <b>{lang_disp}</b> [{status}] · <code>{language_code}</code>{title_text}{flag_text}")

        caption = "\n".join(lines)
        if len(caption) > 3900:
            caption = caption[:3890] + "\n<i>…(more tracks on next page)</i>"

        if total_tpages > 1:
            prev_tp = tpage - 1 if tpage > 1 else total_tpages
            next_tp = tpage + 1 if tpage < total_tpages else 1
            buttons.data_button("◀️ Prev", f"tmcb tpage {mid} {prev_tp}", position="header")
            buttons.data_button(f"Tracks {tpage}/{total_tpages}", "tmcb dummy", position="header")
            buttons.data_button("Next ▶️", f"tmcb tpage {mid} {next_tp}", position="header")

        # First column: Available tracks on current page (keeps total buttons well under Telegram's 100-button limit)
        for order_idx, pos in page_order:
            display_pos = order_idx + 1
            t = tracks[pos]
            status = "✓" if pos in selected else "✗"
            btn_label = f"{display_pos}. {t['short_lang']} [{status}]"
            toggle_action = "toggle_aud" if is_aud else "toggle_sub"
            edit_action = "edit_aud" if is_aud else "edit_sub"
            buttons.data_button(btn_label, f"tmcb {toggle_action} {mid} {pos}", position="default")
            buttons.data_button(f"✏️ Edit #{display_pos}", f"tmcb {edit_action} {mid} {pos}", position="f_body")
            default_icon = "⭐" if t.get("default") else "☆"
            default_action = "toggle_default_aud" if is_aud else "toggle_default_sub"
            buttons.data_button(f"{default_icon} Default #{display_pos}", f"tmcb {default_action} {mid} {pos}", position="f_body")
            if not is_aud:
                forced_icon = "🚩" if t.get("forced") else "⚑"
                buttons.data_button(f"{forced_icon} Forced #{display_pos}", f"tmcb toggle_forced_sub {mid} {pos}", position="f_body")

        # Up and Down reorder buttons for current page tracks in f_body (fb_cols=2)
        if len(order) > 1:
            reorder_action = "move_aud" if is_aud else "move_sub"
            for order_idx, _ in page_order:
                up_cb = f"tmcb {reorder_action} {mid} {order_idx} -1" if order_idx > 0 else "tmcb dummy"
                dn_cb = f"tmcb {reorder_action} {mid} {order_idx} 1" if order_idx < len(order) - 1 else "tmcb dummy"
                buttons.data_button(f"#{order_idx + 1} ⬆️", up_cb, position="f_body")
                buttons.data_button(f"#{order_idx + 1} ⬇️", dn_cb, position="f_body")

        # Footer controls: bulk selection, switch track type, and multi-file actions.
        bulk_all = "select_aud_all" if is_aud else "select_sub_all"
        bulk_none = "select_aud_none" if is_aud else "select_sub_none"
        buttons.data_button("☑️ Select All", f"tmcb {bulk_all} {mid}", position="footer")
        buttons.data_button("◻️ Select None", f"tmcb {bulk_none} {mid}", position="footer")
        if is_aud:
            buttons.data_button("💬 Subtitles", f"tmcb view {mid} sub", position="footer")
        else:
            buttons.data_button("🎵 Audio", f"tmcb view {mid} audio", position="footer")

        if is_multi:
            buttons.data_button("🔄 Apply to All", f"tmcb apply_all {mid}", position="footer")
            buttons.data_button("◀️ Back", f"tmcb back {mid}", position="footer")

        buttons.data_button("✅ Done", f"tmcb done {mid}", position="footer")
        sync_url = _web_sync_url(session)
        if sync_url:
            buttons.url_button("🎛️ Web Sync", sync_url, position="footer")
        else:
            buttons.data_button("🎛️ Web Sync", f"tmcb websync {mid}", position="footer")

        footer_cols = 3
        return caption, buttons.build_menu(b_cols=1, h_cols=3, fb_cols=2, f_cols=footer_cols)


@new_task
async def tm_callback(client, query: CallbackQuery):
    data = query.data.split()
    cmd = data[1] if len(data) > 1 else ""

    if cmd == "dummy":
        return await query.answer()

    mid = int(data[2]) if len(data) > 2 and data[2].isdigit() else 0
    session = track_manager_sessions.get(mid)

    if not session:
        return await query.answer("Track Manager session expired!", show_alert=True)

    if query.from_user.id != session["user_id"]:
        return await query.answer("This menu is not for you!", show_alert=True)

    files = session["files"]
    cur_idx = session.get("current_file_idx", 0)

    if cmd == "page":
        target_page = int(data[3])
        session["page"] = target_page
        await query.answer(f"Page {target_page}")
        caption, markup = format_tm_ui(session)
        await edit_message(session["msg"], caption, markup)

    elif cmd == "tpage":
        target_tpage = int(data[3])
        session["track_page"] = target_tpage
        await query.answer(f"Tracks Page {target_tpage}")
        caption, markup = format_tm_ui(session)
        await edit_message(session["msg"], caption, markup)

    elif cmd == "select_file":
        session["view_mode"] = "select_file"
        await query.answer()
        caption, markup = format_tm_ui(session)
        await edit_message(session["msg"], caption, markup)

    elif cmd == "file":
        target_f_idx = int(data[3])
        session["current_file_idx"] = target_f_idx
        session["view_mode"] = "audio"
        session["track_page"] = 1
        await query.answer(f"Editing file #{target_f_idx + 1}")
        caption, markup = format_tm_ui(session)
        await edit_message(session["msg"], caption, markup)

    elif cmd == "view":
        target_view = data[3]
        session["view_mode"] = target_view
        session["track_page"] = 1
        await query.answer()
        caption, markup = format_tm_ui(session)
        await edit_message(session["msg"], caption, markup)

    elif cmd == "cancel_edit":
        session["pending_edit"] = None
        old_prompt = session.pop("edit_prompt_msg", None)
        if old_prompt:
            with suppress(Exception):
                await delete_message(old_prompt)
        await query.answer("Metadata edit cancelled")
        caption, markup = format_tm_ui(session)
        await edit_message(session["msg"], caption, markup)

    elif cmd in ("edit_aud", "edit_sub"):
        track_pos = int(data[3])
        cur_file = files[cur_idx] if 0 <= cur_idx < len(files) else files[0]
        kind = "audio" if cmd == "edit_aud" else "subtitle"
        tracks = cur_file["audio_tracks"] if kind == "audio" else cur_file["sub_tracks"]
        if not 0 <= track_pos < len(tracks):
            return await query.answer("Track no longer exists", show_alert=True)
        track = tracks[track_pos]
        old_prompt = session.pop("edit_prompt_msg", None)
        if old_prompt:
            with suppress(Exception):
                await delete_message(old_prompt)
        session["pending_edit"] = {"kind": kind, "position": track_pos, "file_idx": cur_idx}
        await query.answer("Send track metadata in chat")
        edit_btns = ButtonMaker()
        edit_btns.data_button("❌ Cancel Edit", f"tmcb cancel_edit {mid}")
        prompt_target = session.get("msg") or session["source_message"]
        session["edit_prompt_msg"] = await send_message(
            prompt_target,
            "<b>✏️ Edit Track Metadata</b>\n\n"
            f"Track: <b>{escape(_track_display(track))}</b>\n"
            "• <code>eng | English Dub</code> — set language &amp; title\n"
            "• <code>tel |</code> — set language &amp; clear title\n"
            "• <code>| My Title</code> or plain <code>My Title</code> — update title only\n"
            "• <code>tel</code> or <code>Telugu</code> — update language only\n"
            "Send <code>cancel</code> or tap below to abort.",
            edit_btns.build_menu(1),
        )

    elif cmd in ("toggle_default_aud", "toggle_default_sub", "toggle_forced_sub"):
        track_pos = int(data[3])
        cur_file = files[cur_idx] if 0 <= cur_idx < len(files) else files[0]
        is_audio = cmd == "toggle_default_aud"
        kind = "audio" if is_audio else "subtitle"
        tracks_key = "audio_tracks" if is_audio else "sub_tracks"
        tracks = cur_file[tracks_key]
        if not 0 <= track_pos < len(tracks):
            return await query.answer("Track no longer exists", show_alert=True)
        flag = "forced" if cmd == "toggle_forced_sub" else "default"
        track = tracks[track_pos]
        new_value = not bool(track.get(flag, False))
        if flag == "default" and new_value:
            # Only one default stream per type should be active at a time.
            for other_pos, other in enumerate(tracks):
                if other_pos != track_pos and other.get("default"):
                    _set_track_flag(other, "default", False)
        _set_track_flag(track, flag, new_value)
        _write_tm_sync_file(session)
        label = "Forced subtitle" if flag == "forced" else f"Default {kind} track"
        await query.answer(f"{label} {'enabled' if new_value else 'disabled'}")
        caption, markup = format_tm_ui(session)
        await edit_message(session["msg"], caption, markup)

    elif cmd in ("select_aud_all", "select_aud_none", "select_sub_all", "select_sub_none"):
        cur_file = files[cur_idx] if 0 <= cur_idx < len(files) else files[0]
        is_audio = cmd.startswith("select_aud")
        tracks_key = "audio_tracks" if is_audio else "sub_tracks"
        selected_key = "selected_audio" if is_audio else "selected_sub"
        if cmd.endswith("_all"):
            cur_file[selected_key] = set(range(len(cur_file[tracks_key])))
            await query.answer("All tracks selected")
        else:
            cur_file[selected_key] = set()
            await query.answer("All tracks deselected")
        _write_tm_sync_file(session)
        caption, markup = format_tm_ui(session)
        await edit_message(session["msg"], caption, markup)

    elif cmd == "toggle_aud":
        track_pos = int(data[3])
        cur_file = files[cur_idx] if 0 <= cur_idx < len(files) else files[0]
        if track_pos in cur_file["selected_audio"]:
            cur_file["selected_audio"].remove(track_pos)
            await query.answer("Audio track deselected")
        else:
            cur_file["selected_audio"].add(track_pos)
            await query.answer("Audio track selected")
        _write_tm_sync_file(session)
        caption, markup = format_tm_ui(session)
        await edit_message(session["msg"], caption, markup)

    elif cmd == "toggle_sub":
        track_pos = int(data[3])
        cur_file = files[cur_idx] if 0 <= cur_idx < len(files) else files[0]
        if track_pos in cur_file["selected_sub"]:
            cur_file["selected_sub"].remove(track_pos)
            await query.answer("Subtitle track deselected")
        else:
            cur_file["selected_sub"].add(track_pos)
            await query.answer("Subtitle track selected")
        _write_tm_sync_file(session)
        caption, markup = format_tm_ui(session)
        await edit_message(session["msg"], caption, markup)

    elif cmd == "move_aud":
        display_pos = int(data[3])
        direction = int(data[4])
        target_disp_pos = display_pos + direction
        cur_file = files[cur_idx] if 0 <= cur_idx < len(files) else files[0]
        order = cur_file["audio_order"]
        if 0 <= display_pos < len(order) and 0 <= target_disp_pos < len(order):
            order[display_pos], order[target_disp_pos] = order[target_disp_pos], order[display_pos]
            _write_tm_sync_file(session)
            await query.answer("Audio track reordered")
            caption, markup = format_tm_ui(session)
            await edit_message(session["msg"], caption, markup)

    elif cmd == "move_sub":
        display_pos = int(data[3])
        direction = int(data[4])
        target_disp_pos = display_pos + direction
        cur_file = files[cur_idx] if 0 <= cur_idx < len(files) else files[0]
        order = cur_file["sub_order"]
        if 0 <= display_pos < len(order) and 0 <= target_disp_pos < len(order):
            order[display_pos], order[target_disp_pos] = order[target_disp_pos], order[display_pos]
            _write_tm_sync_file(session)
            await query.answer("Subtitle track reordered")
            caption, markup = format_tm_ui(session)
            await edit_message(session["msg"], caption, markup)

    elif cmd == "apply_all":
        cur_file = files[cur_idx] if 0 <= cur_idx < len(files) else files[0]

        def apply_track_rules(kind, source_order, source_selected, target_files):
            source_key = "audio_tracks" if kind == "audio" else "sub_tracks"
            selected_key = "selected_audio" if kind == "audio" else "selected_sub"
            order_key = "audio_order" if kind == "audio" else "sub_order"
            source_tracks = cur_file[source_key]

            for target_file in target_files:
                target_tracks = target_file[source_key]
                used = set()
                new_order = []
                new_selected = set()

                for source_pos in source_order:
                    source_track = source_tracks[source_pos]
                    source_match = str(source_track.get("match_lang") or source_track.get("short_lang") or "und").lower()
                    target_pos = next(
                        (
                            pos for pos, target_track in enumerate(target_tracks)
                            if pos not in used
                            and str(target_track.get("match_lang") or target_track.get("short_lang") or "und").lower() == source_match
                        ),
                        None,
                    )
                    if target_pos is None:
                        continue

                    target_track = target_tracks[target_pos]
                    used.add(target_pos)
                    new_order.append(target_pos)
                    if source_pos in source_selected:
                        new_selected.add(target_pos)

                    if source_track.get("metadata_changed"):
                        target_track["full_lang"] = source_track.get("full_lang") or "und"
                        target_track["title"] = source_track.get("title", "")
                        target_track["short_lang"] = source_track.get("short_lang") or get_short_lang({"tags": {"language": target_track["full_lang"], "title": target_track["title"]}})
                        target_track["metadata_changed"] = True

                    if source_track.get("disposition_changed"):
                        for flag in ("default", "forced"):
                            _set_track_flag(target_track, flag, bool(source_track.get(flag, False)))

                    for sync_key in ("delay_ms", "cut_start_ms", "cut_end_ms", "volume_pct", "fade_in_ms", "fade_out_ms"):
                        if sync_key in source_track:
                            target_track[sync_key] = source_track[sync_key]

                # Include unmatched tracks at the end so they are retained, but
                # leave them unselected, matching the source selection rules.
                for target_pos in range(len(target_tracks)):
                    if target_pos not in used:
                        new_order.append(target_pos)

                target_file[order_key] = new_order
                target_file[selected_key] = new_selected

        apply_track_rules(
            "audio", cur_file["audio_order"], cur_file["selected_audio"], files
        )
        apply_track_rules(
            "subtitle", cur_file["sub_order"], cur_file["selected_sub"], files
        )
        _write_tm_sync_file(session)

        await query.answer("Applied matching track rules to all files", show_alert=True)
        caption, markup = format_tm_ui(session)
        await edit_message(session["msg"], caption, markup)

    elif cmd == "back":
        session["view_mode"] = "list"
        await query.answer()
        caption, markup = format_tm_ui(session)
        await edit_message(session["msg"], caption, markup)

    elif cmd == "cancel":
        session["pending_edit"] = None
        old_prompt = session.pop("edit_prompt_msg", None)
        if old_prompt:
            with suppress(Exception):
                await delete_message(old_prompt)
        await query.answer("Track Manager cancelled")
        fut = session.get("future")
        if fut and not fut.done():
            fut.set_result(False)

    elif cmd == "websync":
        _sync_from_web_file(session)
        from .tunnel_monitor import apply_tunnel_url_once
        await apply_tunnel_url_once()
        _write_tm_sync_file(session)
        sync_url = _web_sync_url(session)
        if sync_url:
            await query.answer("Web Sync link ready!")
            caption, markup = format_tm_ui(session)
            await edit_message(session["msg"], caption, markup)
        else:
            await query.answer(
                "BASE_URL / Cloudflare Try URL is not ready yet. Ensure port & cloudflared are running.",
                show_alert=True,
            )

    elif cmd == "done":
        if session.get("pending_edit"):
            return await query.answer("Finish or cancel the metadata edit first", show_alert=True)
        _sync_from_web_file(session)
        await query.answer("Applying track choices...")
        fut = session.get("future")
        if fut and not fut.done():
            fut.set_result(True)


_TM_LANG_NAME_TO_CODE = {
    "telugu": "tel", "tel": "tel", "te": "tel",
    "tamil": "tam", "tam": "tam", "ta": "tam",
    "hindi": "hin", "hin": "hin", "hi": "hin",
    "english": "eng", "eng": "eng", "en": "eng",
    "malayalam": "mal", "mal": "mal", "ml": "mal",
    "kannada": "kan", "kan": "kan", "kn": "kan",
    "japanese": "jpn", "jpn": "jpn", "ja": "jpn", "jap": "jpn",
    "korean": "kor", "kor": "kor", "ko": "kor",
    "chinese": "chi", "chi": "chi", "zho": "zho", "zh": "chi",
    "spanish": "spa", "spa": "spa", "es": "spa",
    "french": "fra", "fra": "fra", "fre": "fra", "fr": "fra",
    "german": "deu", "deu": "deu", "ger": "deu", "de": "deu",
    "italian": "ita", "ita": "ita", "it": "ita",
    "russian": "rus", "rus": "rus", "ru": "rus",
    "arabic": "ara", "ara": "ara", "ar": "ara",
    "portuguese": "por", "por": "por", "pt": "por",
    "bengali": "ben", "ben": "ben", "bn": "ben",
    "marathi": "mar", "mar": "mar", "mr": "mar",
    "gujarati": "guj", "guj": "guj", "gu": "guj",
    "punjabi": "pan", "pan": "pan", "pa": "pan",
    "urdu": "urd", "urd": "urd", "ur": "urd",
    "indonesian": "ind", "ind": "ind", "id": "ind",
    "thai": "tha", "tha": "tha", "th": "tha",
    "vietnamese": "vie", "vie": "vie", "vi": "vie",
    "turkish": "tur", "tur": "tur", "tr": "tur",
    "unknown": "und", "und": "und",
}


def _parse_tm_edit_input(raw: str, current_lang: str, current_title: str):
    """Parse flexible Track Manager metadata edit input into (lang_code, title, error)."""
    cur_lang = (current_lang or "und").strip().lower() or "und"
    cur_title = (current_title or "").strip()
    if "|" in raw:
        lang_part, title_part = (part.strip() for part in raw.split("|", 1))
        if not lang_part:
            language = cur_lang
        else:
            mapped = _TM_LANG_NAME_TO_CODE.get(lang_part.lower())
            if mapped:
                language = mapped
            elif re.fullmatch(r"[A-Za-z]{2,3}", lang_part):
                language = lang_part.lower()
            else:
                return None, None, (
                    "Invalid language code. Use a 2–3 letter code (e.g. <code>eng</code>, <code>tel</code>, <code>jpn</code>) "
                    "or language name (e.g. <code>Telugu</code>)."
                )
        title = title_part
    else:
        low = raw.lower()
        if low in _TM_LANG_NAME_TO_CODE:
            language = _TM_LANG_NAME_TO_CODE[low]
            title = cur_title
        elif re.fullmatch(r"[A-Za-z]{2,3}", raw):
            language = low
            title = cur_title
        else:
            language = cur_lang
            title = raw
    if len(title) > 200:
        return None, None, "Track title must be 200 characters or fewer."
    return language, title, None


async def _tm_text_handler(client, message: Message, mid: int):
    session = track_manager_sessions.get(mid)
    pending = session.get("pending_edit") if session else None
    raw = (message.text or message.caption or "").strip()
    if not session or not pending or not raw:
        return

    _sfx = str(Config.CMD_SUFFIX or "").strip().lower()
    low_cmd = raw.lower().split("@", 1)[0]
    if low_cmd in {"cancel", "/cancel", f"/cancel{_sfx}"}:
        session["pending_edit"] = None
        old_prompt = session.pop("edit_prompt_msg", None)
        if old_prompt:
            with suppress(Exception):
                await delete_message(old_prompt)
        with suppress(Exception):
            await message.delete()
        caption, markup = format_tm_ui(session)
        await edit_message(session["msg"], caption, markup)
        raise StopPropagation

    file_idx = pending["file_idx"]
    cur_file = session["files"][file_idx]
    tracks_key = "audio_tracks" if pending["kind"] == "audio" else "sub_tracks"
    track_pos = pending["position"]
    if not 0 <= track_pos < len(cur_file[tracks_key]):
        session["pending_edit"] = None
        old_prompt = session.pop("edit_prompt_msg", None)
        if old_prompt:
            with suppress(Exception):
                await delete_message(old_prompt)
        await send_message(session.get("msg") or session["source_message"], "This track is no longer available. Please reopen Track Manager.")
        raise StopPropagation

    track = cur_file[tracks_key][track_pos]
    language, title, err = _parse_tm_edit_input(
        raw,
        track.get("full_lang", "und"),
        track.get("title", ""),
    )
    if err:
        await send_message(session.get("msg") or session["source_message"], err)
        raise StopPropagation

    track["full_lang"] = language.lower()
    track["title"] = title
    track["short_lang"] = get_short_lang({"tags": {"language": language.lower(), "title": title}})
    track["metadata_changed"] = True
    session["pending_edit"] = None
    old_prompt = session.pop("edit_prompt_msg", None)
    if old_prompt:
        with suppress(Exception):
            await delete_message(old_prompt)
    with suppress(Exception):
        await message.delete()
    _write_tm_sync_file(session)
    caption, markup = format_tm_ui(session)
    await edit_message(session["msg"], caption, markup)
    raise StopPropagation


async def proceed_track_manager(listener, dl_path, gid):
    if not dl_path or not await aiopath.exists(dl_path):
        return dl_path

    # Discover media files
    all_files = []
    if listener.is_file or await aiopath.isfile(dl_path):
        is_vid, is_aud, _ = await get_document_type(dl_path)
        if is_vid or is_aud:
            all_files.append(dl_path)
    else:
        for dirpath, _, files in await sync_to_async(walk, dl_path, topdown=False):
            for file_ in files:
                fp = ospath.join(dirpath, file_)
                is_vid, is_aud, _ = await get_document_type(fp)
                if is_vid or is_aud:
                    all_files.append(fp)

    if not all_files:
        LOGGER.info("Track Manager: No media files found to inspect.")
        return dl_path

    all_files.sort(key=lambda x: [int(c) if c.isdigit() else c.lower() for c in re.split(r"(\d+)", ospath.basename(x))])

    ffmpeg = FFMpeg(listener)
    files_data = []

    for fp in all_files:
        streams = await ffmpeg.get_streams(fp)
        if not streams:
            continue

        aud_streams = [s for s in streams if s.get("codec_type") == "audio"]
        sub_streams = [s for s in streams if s.get("codec_type") == "subtitle"]

        audio_tracks = [
            {
                "index": s.get("index"),
                "codec": s.get("codec_name"),
                "short_lang": get_short_lang(s),
                "match_lang": get_short_lang(s),
                "title": s.get("tags", {}).get("title", ""),
                "full_lang": s.get("tags", {}).get("language", "und"),
                "disposition": dict(s.get("disposition") or {}),
                "default": bool((s.get("disposition") or {}).get("default", 0)),
                "forced": bool((s.get("disposition") or {}).get("forced", 0)),
                "disposition_changed": False,
                "metadata_changed": False,
            }
            for s in aud_streams
        ]

        sub_tracks = [
            {
                "index": s.get("index"),
                "codec": s.get("codec_name"),
                "short_lang": get_short_lang(s),
                "match_lang": get_short_lang(s),
                "title": s.get("tags", {}).get("title", ""),
                "full_lang": s.get("tags", {}).get("language", "und"),
                "disposition": dict(s.get("disposition") or {}),
                "default": bool((s.get("disposition") or {}).get("default", 0)),
                "forced": bool((s.get("disposition") or {}).get("forced", 0)),
                "disposition_changed": False,
                "metadata_changed": False,
            }
            for s in sub_streams
        ]

        files_data.append(
            {
                "path": fp,
                "name": ospath.basename(fp),
                "audio_tracks": audio_tracks,
                "sub_tracks": sub_tracks,
                "video_stream_count": sum(1 for stream in streams if is_primary_video_stream(stream)),
                "audio_order": list(range(len(audio_tracks))),
                "sub_order": list(range(len(sub_tracks))),
                "selected_audio": set(range(len(audio_tracks))),
                "selected_sub": set(range(len(sub_tracks))),
            }
        )

    if not files_data:
        LOGGER.info("Track Manager: No audio/subtitle streams found.")
        return dl_path

    mid = listener.mid
    user_id = listener.user_id
    fut = bot_loop.create_future()

    session = {
        "mid": mid,
        "user_id": user_id,
        "web_token": token_urlsafe(12),
        "user_mention": (
            listener.message.from_user.mention(style="html")
            if listener.message.from_user
            else escape(str(user_id))
        ),
        "dl_path": dl_path,
        "gid": gid,
        "is_multi": len(files_data) > 1,
        "files": files_data,
        "current_file_idx": 0,
        "view_mode": "list" if len(files_data) > 1 else "audio",
        "page": 1,
        "page_size": 5,
        "future": fut,
        "source_message": listener.message,
        "pending_edit": None,
    }

    track_manager_sessions[mid] = session
    _write_tm_sync_file(session)

    caption, markup = format_tm_ui(session)

    try:
        msg = await send_message(listener.message, caption, markup)
    except Exception as e:
        LOGGER.error(f"Failed to send Track Manager message: {e}")
        track_manager_sessions.pop(mid, None)
        return dl_path

    session["msg"] = msg

    tm_chat_id = listener.message.chat.id

    async def _tm_text_filter(_, __, event):
        sess = track_manager_sessions.get(mid)
        if not sess or not sess.get("pending_edit"):
            return False
        sender = event.from_user or event.sender_chat
        if not sender or sender.id != user_id:
            return False
        if not event.chat or event.chat.id not in (tm_chat_id, user_id):
            return False
        return bool(event.text or event.caption)

    text_handler = listener.client.add_handler(
        MessageHandler(
            partial(_tm_text_handler, mid=mid),
            filters.create(_tm_text_filter),
        ),
        group=-5,
    )
    async def _watch_web_sync():
        while not fut.done():
            await sleep(2)
            if _sync_from_web_file(session) and not fut.done():
                fut.set_result(True)
                break

    watcher = create_task(_watch_web_sync())
    try:
        # Stay active indefinitely with no timeout until the user clicks Save or Cancel.
        res = await fut
    except Exception as e:
        LOGGER.warning(f"Track Manager wait ended unexpectedly for {mid}: {e}")
        res = False
    finally:
        watcher.cancel()
        _sync_from_web_file(session)
        with suppress(Exception):
            listener.client.remove_handler(*text_handler)
        old_prompt = session.pop("edit_prompt_msg", None)
        if old_prompt:
            with suppress(Exception):
                await delete_message(old_prompt)
        track_manager_sessions.pop(mid, None)
        await delete_message(msg)

    if not res:
        LOGGER.info("Track Manager cancelled by user.")
        return dl_path

    # Execute FFmpeg modifications for each file. Publish a named status while
    # FFmpeg remuxing is active, and make the child process cancellable.
    status_obj = None
    previous_status = None
    status_registered = False
    remux_failures = []
    try:
        async with task_dict_lock:
            previous_status = task_dict.get(mid)
        for f in files_data:
            fp = f["path"]
            aud_tracks = f["audio_tracks"]
            sub_tracks = f["sub_tracks"]
            aud_order = f["audio_order"]
            sub_order = f["sub_order"]
            sel_aud = f["selected_audio"]
            sel_sub = f["selected_sub"]

            # Check if modification is needed
            vid_cs = max(0, int(f.get("video_cut_start_ms", 0) or 0))
            vid_ce = max(0, int(f.get("video_cut_end_ms", 0) or 0))
            if vid_ce > 0 and vid_ce <= vid_cs:
                vid_ce = 0
            vid_modified = vid_cs > 0 or vid_ce > 0

            aud_modified = (
                len(sel_aud) != len(aud_tracks)
                or sel_aud != set(range(len(aud_tracks)))
                or aud_order != list(range(len(aud_tracks)))
                or any(
                    pos in sel_aud
                    and (
                        aud_tracks[pos].get("metadata_changed")
                        or aud_tracks[pos].get("disposition_changed")
                        or int(aud_tracks[pos].get("delay_ms", 0) or 0) != 0
                        or int(aud_tracks[pos].get("cut_start_ms", 0) or 0) > 0
                        or int(aud_tracks[pos].get("cut_end_ms", 0) or 0) > 0
                        or int(aud_tracks[pos].get("volume_pct", 100) if aud_tracks[pos].get("volume_pct") is not None else 100) != 100
                        or int(aud_tracks[pos].get("fade_in_ms", 0) or 0) > 0
                        or int(aud_tracks[pos].get("fade_out_ms", 0) or 0) > 0
                        or bool(aud_tracks[pos].get("external"))
                    )
                    for pos in range(len(aud_tracks))
                )
            )
            sub_modified = (
                len(sel_sub) != len(sub_tracks)
                or sel_sub != set(range(len(sub_tracks)))
                or sub_order != list(range(len(sub_tracks)))
                or any(
                    pos in sel_sub
                    and (
                        sub_tracks[pos].get("metadata_changed")
                        or sub_tracks[pos].get("disposition_changed")
                        or int(sub_tracks[pos].get("delay_ms", 0) or 0) != 0
                        or int(sub_tracks[pos].get("cut_start_ms", 0) or 0) > 0
                        or int(sub_tracks[pos].get("cut_end_ms", 0) or 0) > 0
                        or bool(sub_tracks[pos].get("external"))
                    )
                    for pos in range(len(sub_tracks))
                )
            )

            if not vid_modified and not aud_modified and not sub_modified:
                continue

            expected_audio, expected_subs = selected_track_counts(
                aud_order, sel_aud, aud_tracks, sub_order, sel_sub, sub_tracks
            )
            if not int(f.get("video_stream_count", 0) or 0) and not expected_audio and not expected_subs:
                remux_failures.append(
                    f"{ospath.basename(fp)}: cannot remove every stream from a media file"
                )
                continue

            src_ext = ospath.splitext(fp)[1].lower()
            mp4_audio_ok = {"aac", "mp3", "ac3", "eac3", "alac", "mp2", "opus", ""}
            mp4_sub_ok = {"mov_text", "tx3g", "srt", "subrip", "webvtt", ""}
            use_mp4_out = False
            if src_ext in (".mp4", ".m4v", ".mov"):
                sel_aud_codecs = {str(aud_tracks[pos].get("codec") or "").lower() for pos in aud_order if pos in sel_aud and 0 <= pos < len(aud_tracks)}
                sel_sub_codecs = {str(sub_tracks[pos].get("codec") or "").lower() for pos in sub_order if pos in sel_sub and 0 <= pos < len(sub_tracks)}
                has_non_mp4_ext_sub = any(
                    sub_tracks[pos].get("external") and ospath.splitext(str(sub_tracks[pos].get("ext_path") or ""))[1].lower() not in (".srt", ".vtt", "")
                    for pos in sub_order if pos in sel_sub and 0 <= pos < len(sub_tracks)
                )
                if sel_aud_codecs.issubset(mp4_audio_ok) and sel_sub_codecs.issubset(mp4_sub_ok) and not has_non_mp4_ext_sub:
                    use_mp4_out = True
            out_ext = src_ext if use_mp4_out else ".mkv"
            out_path = f"{fp}.tm_out{out_ext}"
            progress_obj = _TrackManagerProgress()
            progress_obj.listener = listener
            progress_obj.path = fp
            progress_obj.outfile = out_path
            status_obj = progress_obj
            async with task_dict_lock:
                task_dict[mid] = FFmpegStatus(listener, progress_obj, gid, "Track Manager (Remux)")
                status_registered = True
            with suppress(Exception):
                await update_status_message(listener.message.chat.id)
            extra_inputs = []
            aud_input_map = {}
            sub_input_map = {}
            next_in_idx = 1
            for pos in aud_order:
                if pos in sel_aud:
                    track = aud_tracks[pos]
                    dms = int(track.get("delay_ms", 0) or 0)
                    cs = max(0, int(track.get("cut_start_ms", 0) or 0))
                    ce = max(0, int(track.get("cut_end_ms", 0) or 0))
                    if ce > 0 and ce <= cs:
                        ce = 0
                    has_cut = cs > 0 or ce > 0
                    # Match Web Sync preview sample-accurately:
                    # negative delay seeks forward (-ss cs + abs(dms)); positive delay uses adelay filter below.
                    eff_ss = cs + (abs(dms) if dms < 0 else 0)
                    if track.get("external") and track.get("ext_path"):
                        if eff_ss > 0:
                            extra_inputs.extend(["-ss", f"{eff_ss / 1000.0:.3f}"])
                        if ce > cs:
                            extra_inputs.extend(["-t", f"{(ce - cs) / 1000.0:.3f}"])
                        extra_inputs.extend(["-i", track["ext_path"]])
                        aud_input_map[pos] = (next_in_idx, "a:0")
                        next_in_idx += 1
                    elif dms < 0 or has_cut:
                        if eff_ss > 0:
                            extra_inputs.extend(["-ss", f"{eff_ss / 1000.0:.3f}"])
                        if ce > cs:
                            extra_inputs.extend(["-t", f"{(ce - cs) / 1000.0:.3f}"])
                        extra_inputs.extend(["-i", fp])
                        aud_input_map[pos] = (next_in_idx, str(track["index"]))
                        next_in_idx += 1
                    else:
                        aud_input_map[pos] = (0, str(track["index"]))
            for pos in sub_order:
                if pos in sel_sub:
                    track = sub_tracks[pos]
                    dms = int(track.get("delay_ms", 0) or 0)
                    cs = max(0, int(track.get("cut_start_ms", 0) or 0))
                    ce = max(0, int(track.get("cut_end_ms", 0) or 0))
                    if ce > 0 and ce <= cs:
                        ce = 0
                    has_cut = cs > 0 or ce > 0
                    if track.get("external") and track.get("ext_path"):
                        if dms != 0:
                            extra_inputs.extend(["-itsoffset", f"{dms / 1000.0:.3f}"])
                        if cs > 0:
                            extra_inputs.extend(["-ss", f"{cs / 1000.0:.3f}"])
                        if ce > 0:
                            extra_inputs.extend(["-t", f"{(ce - cs) / 1000.0:.3f}"])
                        extra_inputs.extend(["-i", track["ext_path"]])
                        sub_input_map[pos] = (next_in_idx, "s:0")
                        next_in_idx += 1
                    elif dms != 0 or has_cut:
                        if dms != 0:
                            extra_inputs.extend(["-itsoffset", f"{dms / 1000.0:.3f}"])
                        if cs > 0:
                            extra_inputs.extend(["-ss", f"{cs / 1000.0:.3f}"])
                        if ce > 0:
                            extra_inputs.extend(["-t", f"{(ce - cs) / 1000.0:.3f}"])
                        extra_inputs.extend(["-i", fp])
                        sub_input_map[pos] = (next_in_idx, str(track["index"]))
                        next_in_idx += 1
                    else:
                        sub_input_map[pos] = (0, str(track["index"]))

            cmd = [BinConfig.FFMPEG_NAME, "-hide_banner", "-loglevel", "info", "-stats_period", "0.5", "-y"]
            if vid_cs > 0:
                cmd.extend(["-ss", f"{vid_cs / 1000.0:.3f}"])
            if vid_ce > 0:
                cmd.extend(["-t", f"{(vid_ce - vid_cs) / 1000.0:.3f}"])
            cmd.extend(["-i", fp, *extra_inputs])
            stream_map_args, audio_out_pos, subtitle_out_pos = build_stream_map_args(
                aud_order, sel_aud, aud_input_map, aud_tracks,
                sub_order, sel_sub, sub_input_map, sub_tracks,
                preserve_attachments=(out_ext == ".mkv" and src_ext == ".mkv"),
            )
            cmd.extend(stream_map_args)
            cmd.extend(["-map_metadata", "0", "-map_chapters", "0"])

            # Apply metadata to the compacted output stream indexes.
            out_audio_pos = 0
            for pos in aud_order:
                if pos in sel_aud:
                    track = aud_tracks[pos]
                    if track.get("metadata_changed"):
                        cmd.extend([f"-metadata:s:a:{out_audio_pos}", f"language={track.get('full_lang') or 'und'}"])
                        cmd.extend([f"-metadata:s:a:{out_audio_pos}", f"title={track.get('title', '')}"])
                    out_audio_pos += 1

            out_sub_pos = 0
            for pos in sub_order:
                if pos in sel_sub:
                    track = sub_tracks[pos]
                    if track.get("metadata_changed"):
                        cmd.extend([f"-metadata:s:s:{out_sub_pos}", f"language={track.get('full_lang') or 'und'}"])
                        cmd.extend([f"-metadata:s:s:{out_sub_pos}", f"title={track.get('title', '')}"])
                    out_sub_pos += 1


            if any(pos in sel_aud and aud_tracks[pos].get("disposition_changed") for pos in range(len(aud_tracks))):
                audio_out_pos = 0
                for pos in aud_order:
                    if pos in sel_aud:
                        flags = _disposition_flags(aud_tracks[pos])
                        cmd.extend(["-disposition:a:" + str(audio_out_pos), "+".join(flags) if flags else "0"])
                        audio_out_pos += 1
            if any(pos in sel_sub and sub_tracks[pos].get("disposition_changed") for pos in range(len(sub_tracks))):
                subtitle_out_pos = 0
                for pos in sub_order:
                    if pos in sel_sub:
                        flags = _disposition_flags(sub_tracks[pos])
                        cmd.extend(["-disposition:s:" + str(subtitle_out_pos), "+".join(flags) if flags else "0"])
                        subtitle_out_pos += 1

            # Per-stream codec/filter: copy video, compatible subs, and untouched audio;
            # transcode incompatible subtitle codecs (e.g. mov_text -> srt in MKV) and filtered audio.
            cmd.extend(["-c:v", "copy"])
            sub_codec_idx = 0
            for pos in sub_order:
                if pos in sel_sub and 0 <= pos < len(sub_tracks):
                    sc = str(sub_tracks[pos].get("codec") or "").lower()
                    if out_ext == ".mkv" and sc in ("mov_text", "tx3g"):
                        cmd.extend([f"-c:s:{sub_codec_idx}", "srt"])
                    elif use_mp4_out and sc not in ("mov_text", "tx3g"):
                        cmd.extend([f"-c:s:{sub_codec_idx}", "mov_text"])
                    else:
                        cmd.extend([f"-c:s:{sub_codec_idx}", "copy"])
                    sub_codec_idx += 1
            audio_out_pos = 0
            for pos in aud_order:
                if pos in sel_aud:
                    track = aud_tracks[pos]
                    dms = int(track.get("delay_ms", 0) or 0)
                    cs_ms = max(0, int(track.get("cut_start_ms", 0) or 0))
                    ce_ms = max(0, int(track.get("cut_end_ms", 0) or 0))
                    if ce_ms > 0 and ce_ms <= cs_ms:
                        ce_ms = 0
                    vol_pct = max(0, min(300, int(track.get("volume_pct", 100) if track.get("volume_pct") is not None else 100)))
                    fi_ms = max(0, int(track.get("fade_in_ms", 0) or 0))
                    fo_ms = max(0, int(track.get("fade_out_ms", 0) or 0))
                    filters = []
                    if dms < 0 or cs_ms > 0:
                        filters.append("asetpts=PTS-STARTPTS")
                    if dms > 0:
                        filters.append(f"adelay={dms}:all=1")
                    if vol_pct != 100:
                        filters.append(f"volume={vol_pct / 100.0:.3f}")
                    if fi_ms > 0:
                        filters.append(f"afade=t=in:st=0:d={fi_ms / 1000.0:.3f}")
                    if fo_ms > 0:
                        if ce_ms > cs_ms:
                            fo_st = max(0.0, (ce_ms - cs_ms - fo_ms) / 1000.0)
                            filters.append(f"afade=t=out:st={fo_st:.3f}:d={fo_ms / 1000.0:.3f}")
                    if filters:
                        cmd.extend([f"-filter:a:{audio_out_pos}", ",".join(filters)])
                        cmd.extend([f"-c:a:{audio_out_pos}", "aac", f"-b:a:{audio_out_pos}", "192k"])
                    else:
                        cmd.extend([f"-c:a:{audio_out_pos}", "copy"])
                    audio_out_pos += 1
            if vid_modified:
                cmd.extend(["-avoid_negative_ts", "make_zero"])
            if use_mp4_out:
                cmd.extend(["-movflags", "+faststart"])
            cmd.append(out_path)
            proc = await create_subprocess_exec(*cmd, stderr=PIPE)
            listener.subproc = proc
            try:
                _, code = await gather(progress_obj.progress(), proc.wait())
            finally:
                listener.subproc = None
            err = "\n".join(progress_obj.stderr_tail[-20:]).strip()
            try:
                if code != 0 or not await aiopath.exists(out_path):
                    detail = err[-1200:] if err else f"FFmpeg exited with code {code}"
                    LOGGER.error(f"Track Manager FFmpeg error for {fp} (exit={code}): {detail}")
                    remux_failures.append(f"{ospath.basename(fp)}: FFmpeg remux failed")
                    if await aiopath.exists(out_path):
                        await remove(out_path)
                    continue

                # Never replace the source unless the produced file exactly
                # matches the selected audio/subtitle counts and keeps video.
                output_streams = await ffmpeg.get_streams(out_path)
                actual_video = sum(1 for stream in output_streams if is_primary_video_stream(stream))
                actual_audio = sum(1 for stream in output_streams if stream.get("codec_type") == "audio")
                actual_subs = sum(1 for stream in output_streams if stream.get("codec_type") == "subtitle")
                expected_audio, expected_subs = selected_track_counts(
                    aud_order, sel_aud, aud_tracks, sub_order, sel_sub, sub_tracks
                )
                expected_video = int(f.get("video_stream_count", 0) or 0)
                if (actual_audio != expected_audio or actual_subs != expected_subs
                        or actual_video != expected_video):
                    detail = (
                        f"stream verification failed: video {actual_video}/{expected_video}, "
                        f"audio {actual_audio}/{expected_audio}, subtitles {actual_subs}/{expected_subs}"
                    )
                    LOGGER.error(f"Track Manager rejected output for {fp}: {detail}")
                    remux_failures.append(f"{ospath.basename(fp)}: selected-track verification failed")
                    await remove(out_path)
                    continue

                if out_ext == ".mkv" and src_ext in (".mp4", ".m4v", ".mov"):
                    target_fp = f"{ospath.splitext(fp)[0]}.mkv"
                    await move(out_path, target_fp)
                    if target_fp != fp and await aiopath.exists(fp):
                        with suppress(OSError):
                            await remove(fp)
                    if dl_path == fp:
                        dl_path = target_fp
                    fp = target_fp
                else:
                    await move(out_path, fp)
                LOGGER.info(
                    f"Track Manager updated {fp}: video={actual_video}, "
                    f"audio={actual_audio}, subtitles={actual_subs}"
                )
            except Exception as e:
                LOGGER.error(f"Track Manager could not validate/commit remux output for {fp}: {e}", exc_info=True)
                remux_failures.append(f"{ospath.basename(fp)}: {type(e).__name__}")
                with suppress(Exception):
                    if await aiopath.exists(out_path):
                        await remove(out_path)

    finally:
        if status_registered:
            async with task_dict_lock:
                current = task_dict.get(mid)
                if current is not None and getattr(current, "_obj", None) is status_obj:
                    if previous_status is not None:
                        task_dict[mid] = previous_status
                    else:
                        task_dict.pop(mid, None)
        _cleanup_tm_sync_files(mid)

    if remux_failures:
        summary = "\n".join(f"• {escape(item)}" for item in remux_failures[:8])
        with suppress(Exception):
            await send_message(
                listener.message,
                "<b>Track Manager could not apply some changes.</b>\n"
                "The original files were kept for those items.\n" + summary,
            )

    return dl_path
