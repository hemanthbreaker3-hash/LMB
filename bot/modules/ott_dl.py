from html import escape
from time import time

from .. import LOGGER, bot_loop
from ..helper.ext_utils.bot_utils import arg_parser, new_task
from ..helper.ext_utils.links_utils import detect_ott_platform, is_url
from ..helper.listeners.task_listener import TaskListener
from ..helper.mirror_leech_utils.download_utils.ott_download import (
    OTT_LABELS,
    OTTHelper,
)
from ..helper.telegram_helper.button_build import ButtonMaker
from ..helper.telegram_helper.message_utils import (
    delete_message,
    edit_message,
    send_message,
)

_ott_sessions = {}


def _cleanup_sessions():
    now = time()
    stale = [k for k, v in _ott_sessions.items() if now - v.get("ts", 0) > 1800]
    for k in stale:
        _ott_sessions.pop(k, None)


def _format_ott_menu(st: dict):
    label = OTT_LABELS.get(st["platform"], "OTT")
    q = st["quality"]
    text = (
        f"<b>{label} Downloader</b>\n"
        f"<b>URL:</b> <code>{escape(st['url'][:120])}</code>\n"
        f"<b>Quality:</b> <code>{escape(q)}</code>\n\n"
        f"Select quality or start downloading:"
    )
    buttons = ButtonMaker()
    for opt in ("best", "1080", "720", "480"):
        mark = "✅ " if q == opt else ""
        disp = "Best" if opt == "best" else f"{opt}p"
        buttons.data_button(f"{mark}{disp}", f"ott q {st['key']} {opt}")
    buttons.data_button("⬇️ Download", f"ott go {st['key']}")
    buttons.data_button("❌ Cancel", f"ott cancel {st['key']}")
    return text, buttons.build_menu(4)


class OttDownloader(TaskListener):
    def __init__(self, client, message, is_leech=False, same_dir=None, bulk=None, multi_tag=None, options=""):
        self.message = message
        self.client = client
        super().__init__()
        self.is_leech = is_leech
        self.same_dir = same_dir or {}
        self.bulk = bulk or []
        self.multi_tag = multi_tag
        self.options = options

    @new_task
    async def new_event(self):
        _cleanup_sessions()
        text = (self.message.text or "").split("\n")
        input_list = text[0].split(" ")

        args = {
            "link": "",
            "-q": "",
            "-tm": False,
            "-l": False,
            "-n": "",
            "-z": False,
            "-am": False,
            "-merge": False,
            "-up": "",
            "-rcf": "",
        }
        arg_parser(input_list[1:], args)

        raw_link = (args.get("link") or "").strip()
        if not raw_link and self.message.reply_to_message:
            raw_link = (self.message.reply_to_message.text or "").strip().split()[0]

        if not raw_link or not is_url(raw_link):
            usage = (
                "<b>OTT Downloader (JioHotstar • Prime Video • MX Player • Voot Kids)</b>\n\n"
                "<b>Usage:</b>\n"
                "• <code>/ott &lt;url&gt;</code> (or <code>/jiohotstar</code>, <code>/prime</code>, <code>/mxplayer</code>, <code>/vootkids</code>)\n"
                "• <code>/ottl &lt;url&gt;</code> — Leech directly to Telegram\n"
                "• <code>-q 1080|720|480|best</code> — Set quality\n"
                "• <code>-tm</code> — Open Track Manager before upload\n\n"
                "<b>Cookies:</b> Use <code>/cookiesettings</code> to upload per-platform <code>cookies.txt</code>."
            )
            await send_message(self.message, usage)
            return

        platform = detect_ott_platform(raw_link)
        if not platform:
            await send_message(
                self.message,
                f"{self.tag} Unsupported OTT link. Supported: JioHotstar, Prime Video, MX Player OTT, Voot Kids.",
            )
            return

        self.link = raw_link
        self.name = args["-n"] or ""
        if args.get("-am") or args.get("-merge"):
            self.auto_merge = True
            self.merge_mode = self.user_dict.get("AUTO_MERGE_MODE", "normal")
        self.compress = args["-z"]
        self.up_dest = args["-up"]
        self.rc_flags = args["-rcf"]
        if args["-tm"]:
            self.track_manager = True
        if args["-l"]:
            self.is_leech = True

        self._set_mode_engine()
        await self.get_tag(text)
        await self.before_start()
        if self.is_cancelled:
            return

        # If -q was passed explicitly, start immediately; otherwise show interactive menu
        if args["-q"]:
            helper = OTTHelper(self, platform)
            await helper.add_download(self.link, f"{self.dir}/", quality=args["-q"])
            return

        key = f"{self.user_id}_{self.mid}"
        st = {
            "key": key,
            "user_id": self.user_id,
            "platform": platform,
            "url": self.link,
            "quality": "1080",
            "listener": self,
            "ts": time(),
        }
        _ott_sessions[key] = st
        menu_text, markup = _format_ott_menu(st)
        await send_message(self.message, menu_text, markup)


async def ott_callback(client, query):
    data = (query.data or "").split()
    if len(data) < 3:
        return await query.answer("Invalid action", show_alert=True)
    action, key = data[1], data[2]
    st = _ott_sessions.get(key)
    if not st:
        return await query.answer("Session expired. Send the link again.", show_alert=True)
    if query.from_user and query.from_user.id != st["user_id"]:
        return await query.answer("Not your task!", show_alert=True)

    if action == "q" and len(data) >= 4:
        st["quality"] = data[3]
        menu_text, markup = _format_ott_menu(st)
        await edit_message(query.message, menu_text, markup)
        await query.answer(f"Quality set to {st['quality']}")
    elif action == "cancel":
        _ott_sessions.pop(key, None)
        await query.answer("Cancelled")
        await delete_message(query.message)
    elif action == "go":
        _ott_sessions.pop(key, None)
        await query.answer("Starting OTT download...")
        await delete_message(query.message)
        listener = st["listener"]
        helper = OTTHelper(listener, st["platform"])
        bot_loop.create_task(helper.add_download(st["url"], f"{listener.dir}/", quality=st["quality"]))


async def ott_mirror(client, message):
    bot_loop.create_task(OttDownloader(client, message).new_event())


async def ott_leech(client, message):
    bot_loop.create_task(OttDownloader(client, message, is_leech=True).new_event())
