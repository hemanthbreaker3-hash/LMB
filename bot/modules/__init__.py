from .bot_settings import send_bot_settings, edit_bot_settings
from .memory import memory_stats, memory_callback
from .cancel_task import cancel, cancel_updates, cancel_multi, cancel_all_buttons, cancel_all_update, cancel_range_link, cancel_range_link_cb
from .chat_permission import (
    authorize,
    unauthorize,
    add_sudo,
    remove_sudo,
    add_blacklist,
    remove_blacklist,
    black_listed,
)
from .clone import clone_node
from .exec import aioexecute, execute, clear
from .file_selector import select, confirm_selection
from .force_start import remove_from_queue
from .gd_count import count_node
from .gd_delete import delete_file
from .leech_del import delete_leech
from .gd_clean import drive_clean, confirm_drive_clean_cb
from .gd_search import gdrive_search, select_type
from .help import arg_usage, bot_help
from .images import picture_add, pictures, pics_callback
from .stream import stream_links
from .join import join_chat
from .category_select import change_category, confirm_category, confirm_dump_chat
from .broadcast import broadcast
from .mirror_leech import (
    mirror,
    leech,
    qb_leech,
    qb_mirror,
    jd_leech,
    jd_mirror,
    nzb_leech,
    nzb_mirror,
    seedr_link,
    uphoster,
    ht_merge_callback,
    planner_callback,
    websel_callback,
    start_merge_callback,
    auto_task_handler,
)
from .restart import (
    restart_bot,
    restart_notification,
    confirm_restart,
    restart_sessions,
)
from .rss import get_rss_menu, rss_listener
from .search import torrent_search, torrent_search_update, initiate_search_tools
from .services import start, start_cb, login, ping, log, log_cb
from .verification import (
    shorteners_command,
    shorteners_callback,
    shortener_input,
    shortener_input_filter,
    verification_command,
    verification_guard,
    verification_guard_filter,
    verify_dm_callback,
)
from .shell import run_shell
from .stats import bot_stats, stats_pages, get_packages_version
from .status import task_status, status_pages, tmv_task_status
from .users_settings import (
    get_users_settings,
    edit_user_settings,
    send_user_settings,
)
from .ytdlp import ytdl, ytdl_leech
from .hls_dl import hls_leech, hls_callback
from .m3u8_dl import m3u8_leech, m3u8_callback
from .gallery_dl import gallery_dl, gallery_dl_leech
from .crunchyroll import crunchy_mirror, crunchy_leech, crunchy_callback
from .ott_dl import ott_mirror, ott_leech, ott_callback, ott_search_command, fetch_command, fetch_callback
from .setwvd import set_wvd_handler
from .nzb_search import hydra_search
from .extra_tools import (
    mediainfo_cmd,
    speedtest_cmd,
    hash_cmd,
    info_cmd,
    purge_cmd,
    wayback_cmd,
    anilist_cmd,
    imdb_cmd,
)
# VT legacy command aliases now use the exact LMB yt-dlp handlers.
socialdl = ytdl
socialdl_leech = ytdl_leech
from .social_cookies import cookiesettings, social_cookie_callback
from .addbot import add_bot_command, add_bot_cb
from .request_ff import request_ff, reqff_callback
from .taskm import taskm_command, taskm_callback, taskuser_command, taskuser_callback
from ..helper.ext_utils.track_manager import tm_callback

__all__ = [
    "tm_callback",
    "join_chat",
    "mention_all",
    "gen_session_cmd",
    "tmv_command",
    "tmv_callback",
    "tmv_picker_callback",
    "start_tmv_monitors",
    "memory_stats",
    "memory_callback",
    "send_bot_settings",
    "edit_bot_settings",
    "cancel",
    "cancel_updates",
    "cancel_multi",
    "cancel_all_buttons",
    "cancel_all_update",
    "cancel_range_link",
    "cancel_range_link_cb",
    "authorize",
    "unauthorize",
    "add_sudo",
    "remove_sudo",
    "add_blacklist",
    "remove_blacklist",
    "black_listed",
    "clone_node",
    "aioexecute",
    "execute",
    "clear",
    "select",
    "confirm_selection",
    "remove_from_queue",
    "count_node",
    "delete_file",
    "delete_leech",
    "drive_clean",
    "confirm_drive_clean_cb",
    "gdrive_search",
    "select_type",
    "arg_usage",
    "uphoster",
    "ht_merge_callback",
    "planner_callback",
    "websel_callback",
    "start_merge_callback",
    "auto_task_handler",
    "mirror",
    "leech",
    "qb_leech",
    "qb_mirror",
    "jd_leech",
    "jd_mirror",
    "nzb_leech",
    "nzb_mirror",
    "seedr_link",
    "ytdl",
    "ytdl_leech",
    "hls_leech",
    "hls_callback",
    "m3u8_leech",
    "m3u8_callback",
    "gallery_dl",
    "gallery_dl_leech",
    "crunchy_mirror",
    "crunchy_leech",
    "crunchy_callback",
    "ott_mirror",
    "ott_leech",
    "ott_callback",
    "ott_search_command",
    "fetch_command",
    "fetch_callback",
    "set_wvd_handler",
    "hydra_search",
    "socialdl",
    "socialdl_leech",
    "cookiesettings",
    "social_cookie_callback",
    "restart_bot",
    "restart_notification",
    "confirm_restart",
    "restart_sessions",
    "get_rss_menu",
    "rss_listener",
    "torrent_search",
    "torrent_search_update",
    "initiate_search_tools",
    "start",
    "start_cb",
    "login",
    "shorteners_command",
    "shorteners_callback",
    "shortener_input",
    "shortener_input_filter",
    "verification_command",
    "verification_guard",
    "verification_guard_filter",
    "verify_dm_callback",
    "bot_help",
    "picture_add",
    "pictures",
    "pics_callback",
    "stream_links",
    "broadcast",
    "change_category",
    "confirm_category",
    "confirm_dump_chat",
    "ping",
    "log",
    "log_cb",
    "run_shell",
    "bot_stats",
    "stats_pages",
    "get_packages_version",
    "task_status",
    "status_pages",
    "tmv_task_status",
    "get_users_settings",
    "edit_user_settings",
    "send_user_settings",
    "add_bot_command",
    "add_bot_cb",
    "request_ff",
    "reqff_callback",
    "taskm_command",
    "taskm_callback",
    "taskuser_command",
    "taskuser_callback",
]

from .mention import mention_all
from .gensession import gen_session_cmd
from .tmv import tmv_command, tmv_callback, tmv_picker_callback, start_tmv_monitors
