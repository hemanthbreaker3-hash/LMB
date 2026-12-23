from html import escape
from time import time
from secrets import token_hex

from .. import LOGGER, bot_loop
from ..helper.ext_utils.bot_utils import arg_parser, new_task
from ..helper.ext_utils.links_utils import detect_ott_platform, is_url
from ..helper.listeners.task_listener import TaskListener
from ..helper.mirror_leech_utils.download_utils.ott_search import (
    ott_search, platform_search_url, provider_gallery
)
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
_fetch_sessions = {}


def _cleanup_sessions():
    now = time()
    stale = [k for k, v in _ott_sessions.items() if now - v.get("ts", 0) > 1800]
    for k in stale:
        _ott_sessions.pop(k, None)


_COMMAND_PLATFORMS = {
    "jiohotstar": "jiohotstar", "hotstar": "jiohotstar",
    "prime": "primevideo", "primevideo": "primevideo",
    "mx": "mxplayer", "mxplayer": "mxplayer",
    "voot": "vootkids", "vootkids": "vootkids",
    "netflix": "netflix", "netflixleech": "netflix",
}


def _command_platform(message):
    token = (message.text or "").split(maxsplit=1)[0].split("@", 1)[0].lstrip("/").lower()
    return _COMMAND_PLATFORMS.get(token)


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


_FETCH_PLATFORMS = (
    ("jiohotstar", "JioHotstar"),
    ("primevideo", "Prime Video"),
    ("mxplayer", "MX Player"),
    ("vootkids", "Voot Kids"),
    ("netflix", "Netflix"),
)


async def fetch_command(client, message):
    query = " ".join((message.text or "").split()[1:]).strip()
    if not query:
        return await send_message(message, "Usage: <code>/fetch title name</code>")
    key = f"{message.from_user.id}_{token_hex(3)}"
    status = await send_message(message, f"Searching OTT catalogues for <b>{escape(query)}</b>...")
    _fetch_sessions[key] = {"query": query, "user_id": message.from_user.id, "ts": time()}
    buttons = ButtonMaker()
    for platform, label in _FETCH_PLATFORMS:
        buttons.data_button(label, f"fetch p {key} {platform}")
    buttons.data_button("Close", f"fetch x {key}", "footer")
    await edit_message(status,
        f"<b>OTT availability:</b> {escape(query)}\\nSelect a service to view indexed results. "
        "Services without a public searchable endpoint will open their official catalogue search.",
        buttons.build_menu(2))


async def _fetch_show_page(query, platform, key, page, message):
    session = _fetch_sessions.get(key)
    if not session:
        return await message.reply_text("Search expired. Run /fetch again.")
    results = await ott_search(query, [platform])
    session["results"] = results
    session["platform"] = platform
    session["page"] = page
    label = dict(_FETCH_PLATFORMS).get(platform, platform)
    if not results:
        # Some services expose no stable public catalogue API. Keep the provider
        # selectable and let the user fetch artwork for the searched title.
        url = platform_search_url(platform, query)
        if url:
            results = [{"platform": platform, "title": query, "url": url, "search_only": True}]
            session["results"] = results
        else:
            buttons = ButtonMaker()
            buttons.data_button("Back to OTTs", f"fetch b {key}", "footer")
            return await edit_message(message,
                f"No public catalogue results are available for <b>{escape(label)}</b>.",
                buttons.build_menu(1))
    per_page = 5
    total_pages = (len(results) + per_page - 1) // per_page
    start = page * per_page
    buttons = ButtonMaker()
    for idx, item in enumerate(results[start:start + per_page], start):
        title = str(item.get("title") or query)
        buttons.data_button(title[:48], f"fetch i {key} {idx}")
    if page > 0:
        buttons.data_button("‹ Previous", f"fetch g {key} {page-1}", "footer")
    if page + 1 < total_pages:
        buttons.data_button("Next ›", f"fetch g {key} {page+1}", "footer")
    buttons.data_button("Back to OTTs", f"fetch b {key}", "footer")
    await edit_message(message,
        f"<b>{escape(label)} results for:</b> {escape(query)}\\nPage {page+1}/{total_pages}. "
        "Select a title to fetch its poster and backdrop images. Some providers show an official search link when no public API is available.",
        buttons.build_menu(1))


async def fetch_callback(client, query):
    data = (query.data or "").split()
    if len(data) < 3:
        return await query.answer("Invalid action", show_alert=True)
    action, key = data[1], data[2]
    state = _fetch_sessions.get(key)
    if not state:
        return await query.answer("Search expired. Run /fetch again.", show_alert=True)
    if query.from_user and query.from_user.id != state["user_id"]:
        return await query.answer("This search belongs to another user.", show_alert=True)
    await query.answer()
    if action == "x":
        _fetch_sessions.pop(key, None)
        return await delete_message(query.message)
    if action == "b":
        buttons = ButtonMaker()
        for platform, label in _FETCH_PLATFORMS:
            buttons.data_button(label, f"fetch p {key} {platform}")
        buttons.data_button("Close", f"fetch x {key}", "footer")
        return await edit_message(query.message,
            f"<b>OTT availability:</b> {escape(state['query'])}\\nSelect a service.",
            buttons.build_menu(2))
    if action == "p" and len(data) >= 4:
        return await _fetch_show_page(state["query"], data[3], key, 0, query.message)
    if action == "g" and len(data) >= 4:
        try:
            page = max(0, int(data[3]))
        except ValueError:
            page = 0
        return await _fetch_show_page(state["query"], state.get("platform", ""), key, page, query.message)
    if action == "i" and len(data) >= 4:
        try:
            idx = int(data[3])
            item = state["results"][idx]
        except (ValueError, IndexError, KeyError):
            return await query.answer("Result unavailable.", show_alert=True)
        title = str(item.get("title") or state["query"])
        gallery = await provider_gallery(item, 8)
        await edit_message(query.message,
            f"<b>{escape(title)}</b>\\n{escape(item.get('url', ''))}\\n\\n"
            f"OTT-page artwork: {len(gallery)} image(s) found.")
        for image_url in gallery:
            try:
                await query.message.reply_photo(
                    photo=image_url,
                    caption=f"{escape(title)} — artwork from the selected OTT page",
                )
            except Exception:
                continue
        if not gallery:
            await query.message.reply_text(
                "This OTT page did not expose public poster/backdrop image URLs. "
                "No TMDb images or substitute artwork were used.")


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
            query = " ".join(input_list[1:]).strip()
            if query:
                # A provider-specific alias searches only that service; /ott and /ottl search all.
                target = _command_platform(self.message)
                platforms = [target] if target else ["jiohotstar", "primevideo", "mxplayer", "vootkids", "netflix"]
                status = await send_message(self.message, f"🔎 Searching OTT catalogues for <b>{escape(query)}</b>...")
                results = await ott_search(query, platforms)
                buttons = ButtonMaker()
                added = set()
                for item in results[:8]:
                    key = (item["platform"], item["url"])
                    if key in added:
                        continue
                    added.add(key)
                    label = f"{OTT_LABELS.get(item['platform'], item['platform'])}: {item['title']}"[:60]
                    buttons.url_button(label, item["url"])
                # Always provide the provider's own search page, including providers without
                # a stable public catalogue-search API. These are catalogue links, not downloads.
                for platform in platforms:
                    url = platform_search_url(platform, query)
                    if url:
                        buttons.url_button(f"Search {OTT_LABELS.get(platform, platform)}", url, "footer")
                if not added:
                    await edit_message(status, f"No indexed catalogue matches. Use the provider search links below for <b>{escape(query)}</b>.", buttons.build_menu(1))
                else:
                    await edit_message(status, f"<b>OTT Search:</b> {escape(query)}\nOpen a catalogue result, then send its title URL with /ott or /ottl to start a task.", buttons.build_menu(1))
                return
            usage = (
                "<b>OTT Downloader & Search (JioHotstar • Prime Video • MX Player • Voot Kids • Netflix search)</b>\n\n"
                "<b>Search:</b> <code>/ott anime name</code> or <code>/ottl anime name</code>\n"
                "Provider-specific: <code>/jiohotstar query</code>, <code>/prime query</code>, <code>/mxplayer query</code>, <code>/vootkids query</code>, <code>/netflix query</code>\n\n"
                "<b>Download:</b> <code>/ott &lt;url&gt;</code> or <code>/ottl &lt;url&gt;</code>\n"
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
                f"{self.tag} Unsupported OTT link. Supported for downloads: JioHotstar, Prime Video, MX Player OTT, Voot Kids. Netflix is catalogue-search only.",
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
