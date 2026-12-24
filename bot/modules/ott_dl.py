from html import escape
from secrets import token_hex
from time import time

from pyrogram.types import InputMediaPhoto

from .. import LOGGER, bot_loop
from ..core.config_manager import Config
from ..helper.ext_utils.bot_utils import arg_parser, new_task
from ..helper.ext_utils.links_utils import detect_ott_platform, is_url
from ..helper.listeners.task_listener import TaskListener
from ..helper.mirror_leech_utils.download_utils.ott_download import (
    OTT_LABELS,
    OTTHelper,
)
from ..helper.mirror_leech_utils.download_utils.ott_search import (
    download_image_bytes,
    ott_search,
    platform_search_url,
    provider_gallery,
)
from ..helper.telegram_helper.bot_commands import BotCommands
from ..helper.telegram_helper.button_build import ButtonMaker
from ..helper.telegram_helper.message_utils import (
    delete_message,
    edit_message,
    send_message,
)

_ott_sessions = {}
_fetch_sessions = {}

_ALL_PLATFORMS = ("jiohotstar", "primevideo", "mxplayer", "vootkids", "netflix")

_FETCH_PLATFORMS = (
    ("all", "🌐 All OTTs"),
    ("jiohotstar", "JioHotstar"),
    ("primevideo", "Prime Video"),
    ("mxplayer", "MX Player"),
    ("vootkids", "Voot Kids"),
    ("netflix", "Netflix"),
)

_COMMAND_PLATFORMS = {
    "jiohotstar": "jiohotstar",
    "hotstar": "jiohotstar",
    "jiohotstarleech": "jiohotstar",
    "hotstarleech": "jiohotstar",
    "prime": "primevideo",
    "primevideo": "primevideo",
    "primeleech": "primevideo",
    "primevideoleech": "primevideo",
    "mx": "mxplayer",
    "mxplayer": "mxplayer",
    "mxleech": "mxplayer",
    "mxplayerleech": "mxplayer",
    "voot": "vootkids",
    "vootkids": "vootkids",
    "vootleech": "vootkids",
    "vootkidsleech": "vootkids",
    "netflix": "netflix",
    "netflixleech": "netflix",
}


def _get_user_id(obj) -> int:
    user = getattr(obj, "from_user", None)
    if user and getattr(user, "id", None):
        return int(user.id)
    sender_chat = getattr(obj, "sender_chat", None)
    if sender_chat and getattr(sender_chat, "id", None):
        return int(sender_chat.id)
    return 0


def _primary_cmd(attr_name: str, fallback: str) -> str:
    val = getattr(BotCommands, attr_name, None)
    if isinstance(val, list) and val:
        return str(val[0])
    if isinstance(val, str) and val:
        return val
    return fallback


def _cleanup_sessions():
    now = time()
    for store in (_ott_sessions, _fetch_sessions):
        stale = [k for k, v in store.items() if now - v.get("ts", 0) > 1800]
        for k in stale:
            store.pop(k, None)


def _command_platform(message) -> str | None:
    raw = (getattr(message, "text", None) or "").strip()
    if not raw:
        return None
    token = raw.split(maxsplit=1)[0].split("@", 1)[0].lstrip("/").lower()
    if token in _COMMAND_PLATFORMS:
        return _COMMAND_PLATFORMS[token]
    suffix = str(getattr(Config, "CMD_SUFFIX", "") or "").strip().lower()
    if suffix and token.endswith(suffix):
        stripped = token[: -len(suffix)]
        return _COMMAND_PLATFORMS.get(stripped)
    return None


def _extract_reply_text(message) -> str:
    reply = getattr(message, "reply_to_message", None)
    if not reply:
        return ""
    return (getattr(reply, "text", None) or getattr(reply, "caption", None) or "").strip()


def _format_item_label(item: dict, include_platform: bool = False) -> str:
    title = str(item.get("title") or "Untitled").strip()
    year = str(item.get("year") or "").strip()
    mtype = str(item.get("media_type") or "").strip()
    parts = [title]
    meta = " · ".join(x for x in (year, mtype) if x)
    if meta:
        parts.append(f"({meta})")
    text = " ".join(parts)
    if include_platform:
        plat = OTT_LABELS.get(item.get("platform", ""), item.get("platform", ""))
        if plat:
            text = f"[{plat}] {text}"
    return text[:58]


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


def _build_fetch_platform_menu(query: str, key: str):
    buttons = ButtonMaker()
    for platform, label in _FETCH_PLATFORMS:
        buttons.data_button(label, f"fetch p {key} {platform}")
    buttons.data_button("❌ Close", f"fetch x {key}", "footer")
    text = (
        f"<b>🎬 OTT Availability &amp; Artwork:</b> <code>{escape(query)}</code>\n\n"
        f"Select an OTT service below to search its catalogue and fetch poster/backdrop images."
    )
    return text, buttons.build_menu(2)


async def _run_ott_search_ui(message, query: str, platforms: list[str], user_id: int):
    _cleanup_sessions()
    ott_cmd = _primary_cmd("OttCommand", "ott")
    ottl_cmd = _primary_cmd("OttLeechCommand", "ottl")
    status = await send_message(
        message, f"🔎 Searching OTT catalogues for <b>{escape(query)}</b>..."
    )
    results = await ott_search(query, platforms, limit=25)
    buttons = ButtonMaker()
    added = set()
    include_plat = len(platforms) > 1
    for item in results[:10]:
        key = (item["platform"], item["url"])
        if key in added:
            continue
        added.add(key)
        buttons.url_button(_format_item_label(item, include_platform=include_plat), item["url"])

    # Store a fetch session so the user can jump straight to poster/backdrop artwork.
    fkey = f"{user_id}_{token_hex(3)}"
    _fetch_sessions[fkey] = {
        "query": query,
        "user_id": user_id,
        "ts": time(),
        "by_platform": {"all": results} if len(platforms) > 1 else {platforms[0]: results},
        "platform": "all" if len(platforms) > 1 else platforms[0],
        "results": results,
        "page": 0,
    }
    if results:
        buttons.data_button("🖼 Fetch Posters & Backdrops", f"fetch p {fkey} {'all' if len(platforms) > 1 else platforms[0]}", "footer")

    for platform in platforms:
        url = platform_search_url(platform, query)
        if url:
            buttons.url_button(f"🔎 {OTT_LABELS.get(platform, platform)}", url, "footer")

    if not added:
        await edit_message(
            status,
            f"<b>OTT Search:</b> <code>{escape(query)}</code>\n\n"
            f"No indexed catalogue matches returned right now. Open a provider search link below to copy the title URL.",
            buttons.build_menu(1),
        )
    else:
        await edit_message(
            status,
            f"<b>🔎 OTT Search Results:</b> <code>{escape(query)}</code>\n"
            f"Found <b>{len(added)}</b> match(es). Open a title link, then send its URL with "
            f"<code>/{ott_cmd}</code> or <code>/{ottl_cmd}</code> (or tap <b>Fetch Posters</b> below).",
            buttons.build_menu(1),
        )


@new_task
async def ott_search_command(client, message):
    try:
        await _ott_search_command_impl(client, message)
    except Exception as exc:
        LOGGER.exception("OTT search command failed")
        await send_message(message, f"⚠️ OTT search error: <code>{escape(str(exc)[:300])}</code>")


async def _ott_search_command_impl(client, message):
    _cleanup_sessions()
    parts = (message.text or "").split(maxsplit=1)
    query = parts[1].strip() if len(parts) > 1 else ""
    if not query:
        query = _extract_reply_text(message)
    if not query:
        cmd = _primary_cmd("OttSearchCommand", "otts")
        return await send_message(
            message,
            f"<b>Usage:</b> <code>/{cmd} title name</code> (or reply to a title)\n"
            f"Searches JioHotstar, Prime Video, MX Player, Voot Kids &amp; Netflix catalogues.",
        )
    await _run_ott_search_ui(message, query, list(_ALL_PLATFORMS), _get_user_id(message))


@new_task
async def fetch_command(client, message):
    try:
        await _fetch_command_impl(client, message)
    except Exception as exc:
        LOGGER.exception("Fetch command failed")
        await send_message(message, f"⚠️ Fetch error: <code>{escape(str(exc)[:300])}</code>")


async def _fetch_command_impl(client, message):
    _cleanup_sessions()
    parts = (message.text or "").split(maxsplit=1)
    query = parts[1].strip() if len(parts) > 1 else ""
    if not query:
        query = _extract_reply_text(message)
    if not query:
        cmd = _primary_cmd("FetchCommand", "fetch")
        return await send_message(
            message,
            f"<b>Usage:</b> <code>/{cmd} title name</code> (or reply to a title)",
        )
    uid = _get_user_id(message)
    key = f"{uid}_{token_hex(3)}"
    _fetch_sessions[key] = {
        "query": query,
        "user_id": uid,
        "ts": time(),
        "by_platform": {},
        "results": [],
        "platform": "",
        "page": 0,
    }
    text, markup = _build_fetch_platform_menu(query, key)
    await send_message(message, text, markup)


async def _fetch_show_page(query: str, platform: str, key: str, page: int, message, force_refresh: bool = False):
    session = _fetch_sessions.get(key)
    if not session:
        cmd = _primary_cmd("FetchCommand", "fetch")
        return await edit_message(message, f"Search expired. Run <code>/{cmd}</code> again.")

    session["ts"] = time()
    by_plat = session.setdefault("by_platform", {})
    if force_refresh or platform not in by_plat:
        label = dict(_FETCH_PLATFORMS).get(platform, platform)
        await edit_message(
            message,
            f"🔎 Searching <b>{escape(label)}</b> for <code>{escape(query)}</code>...",
        )
        target_platforms = list(_ALL_PLATFORMS) if platform == "all" else [platform]
        results = await ott_search(query, target_platforms, limit=25)
        if not results and platform != "all":
            url = platform_search_url(platform, query)
            if url:
                results = [
                    {
                        "platform": platform,
                        "title": query,
                        "year": "",
                        "media_type": "",
                        "url": url,
                        "image_urls": [],
                        "search_only": True,
                    }
                ]
        by_plat[platform] = results
    else:
        results = by_plat[platform]

    session["results"] = results
    session["platform"] = platform
    label = dict(_FETCH_PLATFORMS).get(platform, platform)

    if not results:
        buttons = ButtonMaker()
        buttons.data_button("⬅️ Back to OTTs", f"fetch b {key}", "footer")
        buttons.data_button("❌ Close", f"fetch x {key}", "footer")
        return await edit_message(
            message,
            f"No indexed catalogue results found on <b>{escape(label)}</b> for <code>{escape(query)}</code>.",
            buttons.build_menu(2),
        )

    per_page = 5
    total_pages = max(1, (len(results) + per_page - 1) // per_page)
    page = max(0, min(page, total_pages - 1))
    session["page"] = page
    start = page * per_page

    buttons = ButtonMaker()
    include_plat = platform == "all"
    for idx, item in enumerate(results[start : start + per_page], start):
        buttons.data_button(_format_item_label(item, include_platform=include_plat), f"fetch i {key} {idx}")

    if page > 0:
        buttons.data_button("‹ Prev", f"fetch g {key} {page - 1}", "footer")
    if page + 1 < total_pages:
        buttons.data_button("Next ›", f"fetch g {key} {page + 1}", "footer")
    buttons.data_button("⬅️ OTTs", f"fetch b {key}", "footer")
    buttons.data_button("❌ Close", f"fetch x {key}", "footer")

    note = (
        "Direct provider search fallback — select to fetch title artwork."
        if len(results) == 1 and results[0].get("search_only")
        else "Select a title to fetch its poster &amp; backdrop images."
    )
    await edit_message(
        message,
        f"<b>{escape(label)} results for:</b> <code>{escape(query)}</code>\n"
        f"Page <b>{page + 1}/{total_pages}</b> ({len(results)} match(es)).\n"
        f"<i>{note}</i>",
        buttons.build_menu(1),
    )


@new_task
async def fetch_callback(client, query):
    _cleanup_sessions()
    data = (query.data or "").split()
    if len(data) < 3:
        return await query.answer("Invalid action.", show_alert=True)
    action, key = data[1], data[2]
    state = _fetch_sessions.get(key)
    if not state:
        cmd = _primary_cmd("FetchCommand", "fetch")
        return await query.answer(f"Search expired. Run /{cmd} again.", show_alert=True)
    uid = _get_user_id(query)
    if state.get("user_id") and uid and uid != state["user_id"]:
        return await query.answer("This search belongs to another user.", show_alert=True)

    if action == "i":
        if len(data) < 4:
            return await query.answer("Result unavailable.", show_alert=True)
        try:
            idx = int(data[3])
            item = state["results"][idx]
        except (ValueError, IndexError, KeyError):
            return await query.answer("Result unavailable.", show_alert=True)
        await query.answer("Fetching artwork...")
        title = str(item.get("title") or state["query"])
        plat = str(item.get("platform") or state.get("platform") or "")
        plat_label = OTT_LABELS.get(plat, plat or "OTT")
        page_url = str(item.get("url") or "")

        await edit_message(
            query.message,
            f"⏳ Fetching poster &amp; backdrop artwork for <b>{escape(title)}</b> ({escape(plat_label)})...",
        )

        gallery = await provider_gallery(item, 8)
        media_files = []
        for i, image_url in enumerate(gallery, 1):
            buf = await download_image_bytes(image_url, platform=plat, idx=i)
            if buf is not None:
                media_files.append((image_url, buf))

        sent_count = 0
        caption = f"<b>{escape(title)}</b> ({escape(plat_label)})"
        if page_url:
            caption += f"\n{escape(page_url)}"

        if len(media_files) >= 2:
            try:
                album = [
                    InputMediaPhoto(media=buf, caption=caption if idx_m == 0 else "")
                    for idx_m, (_, buf) in enumerate(media_files[:8])
                ]
                await client.send_media_group(
                    chat_id=query.message.chat.id,
                    media=album,
                    reply_to_message_id=query.message.id,
                )
                sent_count = len(album)
            except Exception as exc:
                LOGGER.warning(f"OTT fetch album send failed, falling back to single photos: {exc}")

        if sent_count == 0:
            for _, buf in media_files[:6]:
                try:
                    buf.seek(0)
                    await query.message.reply_photo(
                        photo=buf,
                        caption=caption if sent_count == 0 else f"<b>{escape(title)}</b> — artwork #{sent_count + 1}",
                    )
                    sent_count += 1
                except Exception as exc:
                    LOGGER.debug(f"OTT fetch photo send skipped: {exc}")
                    continue

        nav = ButtonMaker()
        if page_url:
            nav.url_button(f"🔗 Open on {plat_label}", page_url)
        nav.data_button("⬅️ Back to Results", f"fetch g {key} {state.get('page', 0)}", "footer")
        nav.data_button("🔄 OTTs", f"fetch b {key}", "footer")
        nav.data_button("❌ Close", f"fetch x {key}", "footer")

        if sent_count > 0:
            await edit_message(
                query.message,
                f"<b>{escape(title)}</b> ({escape(plat_label)})\n"
                f"{escape(page_url)}\n\n"
                f"✅ Sent <b>{sent_count}</b> poster/backdrop image(s).",
                nav.build_menu(1),
            )
        else:
            await edit_message(
                query.message,
                f"<b>{escape(title)}</b> ({escape(plat_label)})\n"
                f"{escape(page_url)}\n\n"
                f"⚠️ No downloadable poster/backdrop images were exposed for this title right now.",
                nav.build_menu(1),
            )
        return

    await query.answer()
    if action == "x":
        _fetch_sessions.pop(key, None)
        return await delete_message(query.message)
    if action == "b":
        text, markup = _build_fetch_platform_menu(state["query"], key)
        return await edit_message(query.message, text, markup)
    if action == "p" and len(data) >= 4:
        return await _fetch_show_page(state["query"], data[3], key, 0, query.message)
    if action == "g" and len(data) >= 4:
        try:
            page = max(0, int(data[3]))
        except ValueError:
            page = 0
        return await _fetch_show_page(
            state["query"], state.get("platform", "all"), key, page, query.message
        )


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

    async def new_event(self):
        try:
            await self._run_event()
        except Exception as exc:
            LOGGER.exception("OTT command failed")
            await send_message(self.message, f"⚠️ OTT command error: <code>{escape(str(exc)[:300])}</code>")

    async def _run_event(self):
        _cleanup_sessions()
        raw_text = (self.message.text or "").strip()
        text = raw_text.split("\n")
        input_list = text[0].split()

        args = {
            "link": "",
            "-q": "",
            "-tm": False,
            "-te": False,
            "-trim": "",
            "-nodump": False,
            "-l": False,
            "-n": "",
            "-z": False,
            "-am": False,
            "-merge": False,
            "-mv": False,
            "-up": "",
            "-rcf": "",
        }
        arg_parser(input_list[1:], args)

        raw_link = (args.get("link") or "").strip()
        if not raw_link:
            reply_text = _extract_reply_text(self.message)
            if reply_text:
                first_tok = reply_text.split()[0]
                if is_url(first_tok):
                    raw_link = first_tok

        if not raw_link or not is_url(raw_link):
            query = " ".join(input_list[1:]).strip()
            if not query:
                reply_text = _extract_reply_text(self.message)
                if reply_text and not is_url(reply_text.split()[0]):
                    query = reply_text
            if query:
                target = _command_platform(self.message)
                platforms = [target] if target else list(_ALL_PLATFORMS)
                await _run_ott_search_ui(self.message, query, platforms, _get_user_id(self.message))
                return

            ott_cmd = _primary_cmd("OttCommand", "ott")
            ottl_cmd = _primary_cmd("OttLeechCommand", "ottl")
            otts_cmd = _primary_cmd("OttSearchCommand", "otts")
            fetch_cmd = _primary_cmd("FetchCommand", "fetch")
            cookie_cmd = _primary_cmd("CookieSettingsCommand", "cookiesettings")
            _sfx = str(getattr(Config, "CMD_SUFFIX", "") or "").strip()
            usage = (
                "<b>📺 OTT Downloader, Search &amp; Artwork</b>\n"
                "<i>JioHotstar • Prime Video • MX Player • Voot Kids • Netflix (search/fetch)</i>\n\n"
                f"<b>🔎 Search:</b> <code>/{otts_cmd} title</code>, <code>/{ott_cmd} title</code>, or <code>/{ottl_cmd} title</code>\n"
                f"Provider aliases: <code>/jiohotstar{_sfx}</code>, <code>/prime{_sfx}</code>, <code>/mxplayer{_sfx}</code>, <code>/vootkids{_sfx}</code>, <code>/netflix{_sfx}</code>\n\n"
                f"<b>🖼 Posters &amp; Backdrops:</b> <code>/{fetch_cmd} title</code>\n\n"
                f"<b>⬇️ Download:</b> <code>/{ott_cmd} &lt;url&gt;</code> or <code>/{ottl_cmd} &lt;url&gt;</code>\n"
                "• <code>-q 1080|720|480|best</code> — Set quality\n"
                "• <code>-tm</code> — Open Track Manager before upload\n"
                "• <code>-n name</code> — Custom filename · <code>-z</code> — Zip\n\n"
                f"<b>🍪 Cookies:</b> Use <code>/{cookie_cmd}</code> to upload per-platform <code>cookies.txt</code>."
            )
            await send_message(self.message, usage)
            return

        if "netflix.com" in raw_link.lower():
            fetch_cmd = _primary_cmd("FetchCommand", "fetch")
            await send_message(
                self.message,
                f"ℹ️ Netflix links are supported for catalogue search &amp; artwork only (<code>/{fetch_cmd} title</code>). "
                f"Downloads are supported for JioHotstar, Prime Video, MX Player OTT, and Voot Kids.",
            )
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
        self.merge_videos = bool(args.get("-mv", False))
        if args.get("-am") or args.get("-merge"):
            self.auto_merge = True
            self.merge_mode = self.user_dict.get("AUTO_MERGE_MODE", "normal")
        self.compress = args["-z"]
        self.up_dest = args["-up"]
        self.rc_flags = args["-rcf"]
        if args["-tm"]:
            self.track_manager = True
        self.trim_arg = str(args.get("-trim", "") or "").strip()
        self.no_dump = bool(args.get("-nodump", False))
        if args.get("-te", False):
            self.te_requested = True
            from ..helper.video_utils.te_menu import choose_te_extract_kinds
            self.te_extract_kinds = await choose_te_extract_kinds(
                self.client, self.message, self.user_id
            )
            if not self.te_extract_kinds or getattr(self, "is_cancelled", False):
                await send_message(self.message, "<blockquote>Track Extract (-te) cancelled or timed out; download was not started.</blockquote>")
                return
        if args["-l"]:
            self.is_leech = True

        self._set_mode_engine()
        await self.get_tag(text)
        await self.before_start()
        if self.is_cancelled:
            return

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


@new_task
async def ott_callback(client, query):
    _cleanup_sessions()
    data = (query.data or "").split()
    if len(data) < 3:
        return await query.answer("Invalid action", show_alert=True)
    action, key = data[1], data[2]
    st = _ott_sessions.get(key)
    if not st:
        return await query.answer("Session expired. Send the link again.", show_alert=True)
    uid = _get_user_id(query)
    if st.get("user_id") and uid and uid != st["user_id"]:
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
        bot_loop.create_task(
            helper.add_download(st["url"], f"{listener.dir}/", quality=st["quality"])
        )


async def ott_mirror(client, message):
    bot_loop.create_task(OttDownloader(client, message).new_event())


async def ott_leech(client, message):
    bot_loop.create_task(OttDownloader(client, message, is_leech=True).new_event())
