from asyncio import gather, iscoroutinefunction
from contextvars import ContextVar
from html import escape
from pyrogram.enums import ButtonStyle
from re import findall
from os.path import exists as path_exists
from re import match as re_match
from time import time

from psutil import cpu_percent, disk_usage, virtual_memory

from ... import (
    DOWNLOAD_DIR,
    bot_cache,
    bot_start_time,
    status_dict,
    task_dict,
    task_dict_lock,
)
from ...core.config_manager import Config
from ..telegram_helper.button_build import ButtonMaker

SIZE_UNITS = ["B", "KB", "MB", "GB", "TB", "PB"]

# When set, status views show only TMV tasks (True) or exclude them (False).
# None = show everything (legacy behaviour for callers that do not set it).
_STATUS_TMV_FILTER: ContextVar[bool | None] = ContextVar("_STATUS_TMV_FILTER", default=None)


class MirrorStatus:
    STATUS_UPLOAD = "Uploading"
    STATUS_DOWNLOAD = "Downloading"
    STATUS_CLONE = "Cloning"
    STATUS_QUEUEDL = "Queued DL"
    STATUS_QUEUEUP = "Queued UP"
    STATUS_PAUSED = "Paused"
    STATUS_ARCHIVE = "Archiving"
    STATUS_EXTRACT = "Extracting"
    STATUS_SPLIT = "Splitting"
    STATUS_CHECK = "Checking"
    STATUS_SEED = "Seeding"
    STATUS_SAMVID = "Sample Video"
    STATUS_CONVERT = "Converting"
    STATUS_MERGE = "Merging"
    STATUS_FFMPEG = "FFmpeg Processing"
    STATUS_YT = "YouTube Uploading"
    STATUS_METADATA = "Applying Metadata"
    STATUS_TRACKMGR = "Track Manager"
    STATUS_SEEDR = "Seedr Downloading"
    STATUS_COMPLETED = "Completed"


class EngineStatus:
    def __init__(self):
        ver = bot_cache.get("eng_versions", {})
        get_v = lambda k, d: ver.get(k) if ver.get(k) and ver.get(k) != "N/A" else d
        self.STATUS_VARNO = f"LAMBU v{get_v('varno', '4.0.0')}"
        self.STATUS_AIOHTTP = f"AioHttp v{get_v('aiohttp', '3.14.5')}"
        self.STATUS_GDAPI = f"Google-API v{get_v('gapi', '2.202.0')}"
        self.STATUS_QBIT = f"qBit v{get_v('qBittorrent', '5.3.1')}"
        self.STATUS_TGRAM = f"cbgram v{get_v('cbgram', '3.1.11')}"
        self.STATUS_MEGA = f"MegaSDK v{get_v('mega', '10.20.20')}"
        self.STATUS_YTDLP = f"yt-dlp v{get_v('yt-dlp', '2026.11.23')}"
        self.STATUS_FFMPEG = f"ffmpeg v{get_v('ffmpeg', '9.1')}"
        self.STATUS_7Z = f"7z v{get_v('7z', '26.06')}"
        self.STATUS_RCLONE = f"RClone v{get_v('rclone', '1.60.1')}"
        self.STATUS_SABNZBD = f"SABnzbd+ v{get_v('SABnzbd+', '5.2.0 RC2')}"
        self.STATUS_QUEUE = "QSystem v2"
        self.STATUS_JD = "JDownloader v2"
        self.STATUS_YT = "Youtube-Api"
        self.STATUS_METADATA = "Metadata"
        self.STATUS_UPHOSTER = "Uphoster"
        self.STATUS_SEEDR = "Seedr"


STATUS_ICONS = {
    MirrorStatus.STATUS_DOWNLOAD: "⬇️",
    MirrorStatus.STATUS_UPLOAD: "⬆️",
    MirrorStatus.STATUS_CLONE: "⚡",
    MirrorStatus.STATUS_QUEUEDL: "⏳",
    MirrorStatus.STATUS_QUEUEUP: "⏳",
    MirrorStatus.STATUS_PAUSED: "⏸️",
    MirrorStatus.STATUS_ARCHIVE: "📦",
    MirrorStatus.STATUS_EXTRACT: "📂",
    MirrorStatus.STATUS_SPLIT: "✂️",
    MirrorStatus.STATUS_CHECK: "🔎",
    MirrorStatus.STATUS_SEED: "🌱",
    MirrorStatus.STATUS_SAMVID: "🎞️",
    MirrorStatus.STATUS_CONVERT: "🔄",
    MirrorStatus.STATUS_MERGE: "🎬",
    MirrorStatus.STATUS_FFMPEG: "⚙️",
    MirrorStatus.STATUS_YT: "📺",
    MirrorStatus.STATUS_METADATA: "📝",
    MirrorStatus.STATUS_TRACKMGR: "🎛️",
    MirrorStatus.STATUS_SEEDR: "☁️",
    MirrorStatus.STATUS_COMPLETED: "✅",
}


STATUSES = {
    "ALL": "All",
    "DL": MirrorStatus.STATUS_DOWNLOAD,
    "UP": MirrorStatus.STATUS_UPLOAD,
    "QD": MirrorStatus.STATUS_QUEUEDL,
    "QU": MirrorStatus.STATUS_QUEUEUP,
    "AR": MirrorStatus.STATUS_ARCHIVE,
    "EX": MirrorStatus.STATUS_EXTRACT,
    "SD": MirrorStatus.STATUS_SEED,
    "CL": MirrorStatus.STATUS_CLONE,
    "CM": MirrorStatus.STATUS_CONVERT,
    "MG": MirrorStatus.STATUS_MERGE,
    "YT": MirrorStatus.STATUS_YT,
    "MD": MirrorStatus.STATUS_METADATA,
    "TM": MirrorStatus.STATUS_TRACKMGR,
    "SR": MirrorStatus.STATUS_SEEDR,
    "DN": MirrorStatus.STATUS_COMPLETED,
    "SP": MirrorStatus.STATUS_SPLIT,
    "SV": MirrorStatus.STATUS_SAMVID,
    "FF": MirrorStatus.STATUS_FFMPEG,
    "PA": MirrorStatus.STATUS_PAUSED,
    "CK": MirrorStatus.STATUS_CHECK,
}


async def get_task_by_gid(gid: str):
    async with task_dict_lock:
        for tk in task_dict.values():
            if hasattr(tk, "seeding"):
                await tk.update()
            if tk.gid() == gid or tk.gid().startswith(gid):
                return tk
        return None


async def get_specific_tasks(status, user_id, tmv_only=None, exclude_tmv=None):
    # Prefer explicit args; otherwise honour the ContextVar set by /status vs /tstatus.
    ctx_filter = _STATUS_TMV_FILTER.get()
    if tmv_only is None and exclude_tmv is None and ctx_filter is not None:
        tmv_only = bool(ctx_filter)
        exclude_tmv = not bool(ctx_filter)
    tmv_only = bool(tmv_only)
    exclude_tmv = bool(exclude_tmv)

    def _match_tmv(tk):
        is_tmv = bool(getattr(tk.listener, "is_tmv", False))
        if tmv_only:
            return is_tmv
        if exclude_tmv:
            return not is_tmv
        return True

    if status == "All":
        if user_id:
            return [
                tk
                for tk in task_dict.values()
                if tk.listener.user_id == user_id and _match_tmv(tk)
            ]
        else:
            return [tk for tk in task_dict.values() if _match_tmv(tk)]
    tasks_to_check = (
        [
            tk
            for tk in task_dict.values()
            if tk.listener.user_id == user_id and _match_tmv(tk)
        ]
        if user_id
        else [tk for tk in task_dict.values() if _match_tmv(tk)]
    )
    coro_tasks = []
    coro_tasks.extend(tk for tk in tasks_to_check if iscoroutinefunction(tk.status))
    coro_statuses = await gather(*[tk.status() for tk in coro_tasks])
    result = []
    coro_index = 0
    for tk in tasks_to_check:
        if tk in coro_tasks:
            st = coro_statuses[coro_index]
            coro_index += 1
        else:
            st = tk.status()
        if (st == status) or (
            status == MirrorStatus.STATUS_DOWNLOAD and st not in STATUSES.values()
        ):
            result.append(tk)
    return result


async def get_all_tasks(req_status: str, user_id):
    async with task_dict_lock:
        return await get_specific_tasks(req_status, user_id)


def get_raw_file_size(size):
    if not size:
        return 0
    m = re_match(r"^\s*([\d.]+)\s*([A-Za-z]+)", str(size))
    if not m:
        return 0
    num, raw_unit = float(m.group(1)), m.group(2).upper()
    unit_map = {
        "B": 0, "KB": 1, "KIB": 1, "K": 1,
        "MB": 2, "MIB": 2, "M": 2,
        "GB": 3, "GIB": 3, "G": 3,
        "TB": 4, "TIB": 4, "T": 4,
        "PB": 5, "PIB": 5, "P": 5,
    }
    power = unit_map.get(raw_unit, 0)
    return int(num * (1024 ** power))


def get_readable_file_size(size_in_bytes):
    if not size_in_bytes:
        return "0B"
    if size_in_bytes < 0:
        return "Unknown"

    index = 0
    while size_in_bytes >= 1024 and index < len(SIZE_UNITS) - 1:
        size_in_bytes /= 1024
        index += 1

    return f"{size_in_bytes:.2f}{SIZE_UNITS[index]}"


def get_readable_time(seconds: int):
    periods = [("d", 86400), ("h", 3600), ("m", 60), ("s", 1)]
    result = ""
    for period_name, period_seconds in periods:
        if seconds >= period_seconds:
            period_value, seconds = divmod(seconds, period_seconds)
            result += f"{int(period_value)}{period_name}"
    return result or "0s"


def get_raw_time(time_str: str) -> int:
    time_units = {"d": 86400, "h": 3600, "m": 60, "s": 1}
    return sum(
        int(value) * time_units[unit]
        for value, unit in findall(r"(\d+)([dhms])", time_str)
    )


def time_to_seconds(time_duration):
    try:
        parts = time_duration.split(":")
        if len(parts) == 3:
            hours, minutes, seconds = map(float, parts)
        elif len(parts) == 2:
            hours = 0
            minutes, seconds = map(float, parts)
        elif len(parts) == 1:
            hours = 0
            minutes = 0
            seconds = float(parts[0])
        else:
            return 0
        return hours * 3600 + minutes * 60 + seconds
    except Exception:
        return 0


def speed_string_to_bytes(size_text: str):
    if not size_text:
        return 0
    m = re_match(r"^\s*([\d.]+)\s*([kmgtb]?)", str(size_text).lower())
    if not m:
        return 0
    num = float(m.group(1))
    unit = m.group(2)
    mult = {"k": 1024, "m": 1048576, "g": 1073741824, "t": 1099511627776, "b": 1, "": 1}
    return num * mult.get(unit, 1)


BAR_LENGTH = 12  # consistent 12-dot progress indicator across all task types
UPDATE_INTERVAL = 2.0


def _progress_percent(percent) -> float:
    """Normalize progress inputs and safely clamp them to 0–100."""
    try:
        value = float(str(percent).strip().removesuffix("%"))
    except (TypeError, ValueError):
        value = 0.0
    if not (value == value and value not in (float("inf"), float("-inf"))):
        value = 0.0
    return max(0.0, min(100.0, value))


def progress_bar(percent: float, task_key=None) -> str:
    """Render a 12-cell single-line progress bar for every task using
    the configured PROGRESS_BAR style (default ▰▱)."""
    value = _progress_percent(percent)
    config_cls = globals().get("Config")
    if config_cls is None:
        try:
            from ...core.config_manager import Config as config_cls
        except Exception:
            config_cls = None
    # Arrow flow progress bar: ━━━━➤──────── (12-cell width)
    filled = min(BAR_LENGTH, int(value * BAR_LENGTH / 100))
    if filled <= 0:
        return "➤" + "─" * (BAR_LENGTH - 1)
    if filled >= BAR_LENGTH:
        return "━" * (BAR_LENGTH - 1) + "➤"
    return "━" * filled + "➤" + "─" * (BAR_LENGTH - filled - 1)


def format_progress(
    title: str,
    percent: float,
    speed: str = "Calculating...",
    filename: str = "Unknown",
) -> str:
    percent = _progress_percent(percent)
    return (
        f"<b>✨ {escape(str(title))}</b>\n"
        f"📊 <b>Progress</b>  <code>{progress_bar(percent)}</code> <b><i>{percent:.1f}%</i></b>\n"
        f"⚡ <b>Speed</b>  <i>{escape(str(speed))}</i>\n"
        f"📄 <b>File</b>  <code>{escape(str(filename))}</code>"
    )


def bar_wave(pct, width=BAR_LENGTH):
    """Backward-compatible alias; all aliases render the same progress style."""
    return progress_bar(pct)


def get_progress_bar_string(pct):
    """Backward-compatible stats helper using the same universal (bracketed) progress bar."""
    return progress_bar(pct)


def _task_progress_key(task):
    """Return a stable identifier for selecting a task's visual bar style."""
    try:
        gid = task.gid()
        if gid:
            return str(gid)
    except Exception:
        pass
    try:
        listener = task.listener
        message = listener.message
        return f"{message.chat.id}:{message.id}:{listener.user_id}"
    except Exception:
        return f"{type(task).__name__}:{id(task)}"


async def get_readable_message(sid, is_user, page_no=1, status="All", page_step=1):
    msg = ""
    button = None

    tasks = await get_specific_tasks(status, sid if is_user else None)

    STATUS_LIMIT = max(1, int(Config.STATUS_LIMIT or 1))
    tasks_no = len(tasks)
    pages = (max(tasks_no, 1) + STATUS_LIMIT - 1) // STATUS_LIMIT
    if page_no > pages:
        page_no = (page_no - 1) % pages + 1
        status_dict[sid]["page_no"] = page_no
    elif page_no < 1:
        page_no = pages - (abs(page_no) % pages)
        status_dict[sid]["page_no"] = page_no
    start_position = (page_no - 1) * STATUS_LIMIT

    for index, task in enumerate(
        tasks[start_position : STATUS_LIMIT + start_position], start=1
    ):
        if status != "All":
            tstatus = status
        elif iscoroutinefunction(task.status):
            tstatus = await task.status()
        else:
            tstatus = task.status()
        msg += f"<b>📦 {index + start_position}. {escape(str(task.name()))}</b>\n"
        if task.listener.subname:
            msg += f"┠ <b>Sub Name:</b> <b>{escape(str(task.listener.subname))}</b>\n"
        source_message = task.listener.message
        source_date = getattr(source_message, "date", None)
        elapsed = time() - source_date.timestamp() if source_date else 0
        source_user = getattr(source_message, "from_user", None)
        if source_user:
            source_user_id = getattr(source_user, "id", task.listener.user_id)
            source_user_name = escape(str(getattr(source_user, "first_name", "User")))
            user_mention = f'<a href="tg://user?id={source_user_id}"><b>{source_user_name}</b></a>'
            msg += f"\n👤 <b>User:</b> {user_mention} <b>(#ID{source_user_id})</b>"
        else:
            msg += f"\n👤 <b>User:</b> <b>#{escape(str(task.listener.user_id))}</b>"
        source_link = getattr(source_message, "link", None)
        if task.listener.is_super_chat and source_link and str(source_link).startswith(("https://", "http://")):
            msg += f' · <a href="{escape(str(source_link), quote=True)}"><b>Source</b></a>'

        if tstatus not in [MirrorStatus.STATUS_SEED, MirrorStatus.STATUS_QUEUEUP] and task.listener.progress:
            progress = task.progress()
            msg += f"\n📊 <b>Progress:</b> <code>{progress_bar(progress)}</code> <b>{_progress_percent(progress):.1f}%</b>"
            if task.listener.subname:
                subsize = f" / {get_readable_file_size(task.listener.subsize)}"
                total_files = len(task.listener.files_to_proceed)
                count = f"{task.listener.proceed_count}/{total_files or '?'}"
            else:
                subsize = ""
                count = ""
            msg += f"\n┠ <b>Processed:</b> <b>{escape(str(task.processed_bytes()))}{escape(str(subsize))} / {escape(str(task.size()))}</b>"
            if count:
                msg += f"\n┠ <b>Files:</b> <b>{escape(str(count))}</b>"
            elif hasattr(task, "current_file") and (cur_f := task.current_file()):
                msg += f"\n┠ <b>File:</b> <code>{escape(str(cur_f))}</code>"
            status_icon = STATUS_ICONS.get(str(tstatus), "✨")
            msg += f"\n┠ <b>Status:</b> {status_icon} <b>{escape(str(tstatus))}</b>"
            msg += f"\n┠ <b>Speed:</b> ⚡ <b>{escape(str(task.speed()))}</b> · <b>ETA:</b> ⏳ <b>{escape(str(task.eta()))}</b>"
            msg += f"\n┠ <b>Elapsed:</b> ⏱️ <b>{escape(str(get_readable_time(elapsed)))}</b>"
            if tstatus == MirrorStatus.STATUS_DOWNLOAD and (task.listener.is_torrent or task.listener.is_qbit):
                try:
                    msg += f"\n┠ <b>Seeders:</b> <b>{task.seeders_num()}</b>"
                    msg += f"\n┠ <b>Leechers:</b> <b>{task.leechers_num()}</b>"
                except Exception:
                    pass
        elif tstatus == MirrorStatus.STATUS_SEED:
            msg += f"\n┠ <b>Size:</b> <b>{escape(str(task.size()))}</b>"
            msg += f"\n┠ <b>Uploaded:</b> <b>{escape(str(task.uploaded_bytes()))}</b>"
            msg += f"\n┠ <b>Status:</b> <b>{escape(str(tstatus))}</b>"
            msg += f"\n┠ <b>Speed:</b> <b>{escape(str(task.seed_speed()))}</b>"
            msg += f"\n┠ <b>Ratio:</b> <b>{escape(str(task.ratio()))}</b>"
            msg += f"\n┠ <b>Seeding Time:</b> <b>{escape(str(task.seeding_time()))}</b>"
            msg += f"\n┠ <b>Elapsed:</b> <b>{escape(str(get_readable_time(elapsed)))}</b>"
        else:
            msg += f"\n┠ <b>Size:</b> <b>{escape(str(task.size()))}</b>"
        msg += f"\n┠ <b>Engine:</b> ⚙️ <b>{escape(str(task.engine))}</b>"
        _mode = getattr(task.listener, "mode", ()) or ()
        in_mode = (str(_mode[0]) if len(_mode) > 0 else ("Leech" if getattr(task.listener, "is_leech", False) else "Direct")).lstrip("#")
        out_mode = (str(_mode[1]) if len(_mode) > 1 else ("Leech" if getattr(task.listener, "is_leech", False) else "Mirror")).lstrip("#")
        msg += f"\n┠ <b>Mode:</b> 🔀 <b>#{escape(in_mode)} ➜ #{escape(out_mode)}</b>"

        from ..telegram_helper.bot_commands import BotCommands

        if tstatus in [MirrorStatus.STATUS_DOWNLOAD, MirrorStatus.STATUS_PAUSED, MirrorStatus.STATUS_QUEUEDL]:
            if task.listener.is_torrent or task.listener.is_qbit or task.listener.is_nzb:
                # BotCommands aliases already include CMD_SUFFIX after
                # _build_command_vars(); do not append it a second time.
                select_command = f"/{BotCommands.SelectCommand[1]}_{task.gid()[:8]}"
                msg += f"\n┠ <b>Select:</b> {select_command}"

        # Keep command text in the normal Telegram font instead of monospace/code styling.
        cancel_command = f"/{BotCommands.CancelTaskCommand[1]}_{task.gid()[:8]}"
        msg += f"\n┖ <b>Cancel:</b> {cancel_command}\n"

    if len(msg) == 0:
        if status == "All":
            return None, None
        else:
            msg = f"<b>💤 No Active <i>{escape(str(status))}</i> Tasks!</b>\n"

    from ...version import get_version
    msg += f"\n<b>━━━━━━━━━━━━━━━━━━</b>\n<b>🚀 LAMBU <code>{escape(get_version())}</code> · 📦 Active: {tasks_no}</b>"
    buttons = ButtonMaker()
    page_tasks = tasks[start_position : STATUS_LIMIT + start_position]
    for idx, tk in enumerate(page_tasks, start=1):
        try:
            tgid = tk.gid()[:8]
            lbl = "🛑 Cancel" if len(page_tasks) == 1 else f"🛑 Cancel #{idx}"
            buttons.data_button(lbl, f"cancel direct {tgid}", position="header", style=ButtonStyle.DANGER)
        except Exception:
            pass
    if not is_user:
        buttons.data_button(
            "📜 TStats",
            f"status {sid} ov",
            position="header",
            style=ButtonStyle.PRIMARY,
        )
    if len(tasks) > STATUS_LIMIT:
        msg += f"\n<b>Page:</b> {page_no}/{pages} | <b>Tasks:</b> {tasks_no} | <b>Step:</b> {page_step}"
        buttons.data_button("<<", f"status {sid} pre", position="header")
        buttons.data_button(">>", f"status {sid} nex", position="header")
        if tasks_no > 30:
            for i in [1, 2, 4, 6, 8, 10, 15]:
                buttons.data_button(i, f"status {sid} ps {i}", position="footer")
    if status != "All" or tasks_no > 20:
        for label, status_value in list(STATUSES.items()):
            if status_value != status:
                # Send the stable status key: the human-readable status can contain spaces.
                buttons.data_button(label, f"status {sid} st {label}")
    buttons.data_button(
        "♻️ Refresh", f"status {sid} ref", position="header", style=ButtonStyle.PRIMARY
    )
    button = buttons.build_menu(8)
    _du = disk_usage(DOWNLOAD_DIR if path_exists(DOWNLOAD_DIR) else "/")
    msg += f"\n<blockquote><b>⚡ CPU: {cpu_percent()}% · 💾 Free: {get_readable_file_size(_du.free)} ({round(100 - _du.percent, 1)}%) · 🧠 RAM: {virtual_memory().percent}% · ⏱️ Up: {get_readable_time(time() - bot_start_time)}</b></blockquote>"
    return msg, button
