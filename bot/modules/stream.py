from html import escape
from re import compile as re_compile
from secrets import token_urlsafe
from time import time

from pyrogram.enums import ButtonStyle

from .. import LOGGER, user_data
from ..core.config_manager import Config
from ..core.tg_client import TgClient
from ..helper.ext_utils.db_handler import database
from ..helper.ext_utils.links_utils import is_telegram_link, is_url
from ..helper.telegram_helper.bot_commands import BotCommands
from ..helper.telegram_helper.button_build import ButtonMaker
from ..helper.telegram_helper.filters import CustomFilters
from ..helper.telegram_helper.message_utils import (
    delete_links,
    edit_message,
    get_tg_link_message,
    send_message,
)
from ..helper.ext_utils.status_utils import (
    get_raw_time,
    get_readable_file_size,
    get_readable_time,
)
from ..helper.telegram_helper.tg_transfer import media_of

_PLAYABLE = ("video/", "audio/")
_MAX_BATCH = 50
_MAX_BUTTONS = 20
_LABEL = 22
_TOKEN_OK = re_compile(r"^[A-Za-z0-9_-]{4,32}$")
_OFF = (
    "<blockquote><b>Streaming disabled!</b> The bot owner turned off streaming in Module Settings.</blockquote>"
)


def token_of(value):
    if not value:
        return None
    part = value.split("?", 1)[0].split("#", 1)[0].rstrip("/")
    part = part.rsplit("/", 1)[-1]
    if "." in part:
        return None
    return part if _TOKEN_OK.match(part) else None


async def _mint_token(chat_id, msg_id, poster=None, exp=None, pl=None, pi=0):
    if not exp and not poster and not pl:
        existing = await database.find_stream(chat_id, msg_id)
        if existing:
            return existing
    for _ in range(6):
        token = token_urlsafe(5)
        if await database.get_stream(token) is None:
            await database.add_stream(token, chat_id, msg_id, poster, exp, pl, pi)
            return token
    return None


async def _reserve_playlist():
    for _ in range(6):
        token = token_urlsafe(5)
        if await database.get_playlist(token) is None:
            return token
    return None


async def gen_stream_link(chat_id, msg_id):
    if not Config.BASE_URL:
        return None
    try:
        token = await _mint_token(int(chat_id), int(msg_id))
    except Exception as e:
        LOGGER.error(f"stream link generation failed for {chat_id}/{msg_id}: {e}")
        return None
    if not token:
        return None
    base = Config.BASE_URL.rstrip("/")
    return f"{base}/xstrm/{token}", f"{base}/dl/{token}"


async def _dump_copy(message):
    dump = Config.LEECH_LOG_CHAT
    if not dump:
        return message.chat.id, message.id
    raw_dump = str(dump).strip()
    thread_id = None
    if "|" in raw_dump:
        raw_chat, raw_thread = raw_dump.split("|", 1)
        try:
            thread_id = int(raw_thread.strip())
        except (TypeError, ValueError):
            thread_id = None
    else:
        raw_chat = raw_dump
    try:
        dump_id = int(raw_chat.strip())
    except (TypeError, ValueError):
        return message.chat.id, message.id
    if message.chat.id == dump_id:
        return dump_id, message.id
    try:
        kwargs = {
            "chat_id": dump_id,
            "from_chat_id": message.chat.id,
            "message_id": message.id,
            "disable_notification": True,
        }
        if thread_id:
            kwargs["message_thread_id"] = thread_id
        copied = await TgClient.bot.copy_message(**kwargs)
        return dump_id, copied.id
    except Exception as e:
        LOGGER.warning(f"Stream dump copy failed, using source message: {e}")
        return message.chat.id, message.id


def parse_stream_args(parts):
    poster = None
    link = None
    playlist = False
    drop = False
    ttl = 0
    words = []
    urls = []
    want = None
    for part in parts:
        if want == "poster":
            want = None
            if is_telegram_link(part) or is_url(part):
                poster = part
                continue
        elif want == "ttl":
            want = None
            seconds = get_raw_time(part)
            if seconds:
                ttl = seconds
                continue
        if part in ("-t", "-thumb"):
            want = "poster"
            continue
        if part in ("-ttl", "-expire"):
            want = "ttl"
            continue
        if part in ("-pl", "-playlist"):
            playlist = True
            continue
        if part in ("-d", "-del", "-delete"):
            drop = True
            continue
        if is_telegram_link(part):
            if link is None:
                link = part
            continue
        if is_url(part):
            urls.append(part)
            continue
        words.append(part)
    return {
        "link": link,
        "poster": poster,
        "playlist": playlist,
        "delete": drop,
        "ttl": ttl,
        "urls": urls,
        "name": " ".join(words).strip(),
    }


async def _expand(link, user_id=None, user_dict=None):
    payload, _ = await get_tg_link_message(link, user_id=user_id, user_dict=user_dict)
    if not isinstance(payload, list):
        return ([payload] if payload else []), 1
    found = []
    for one in payload[:_MAX_BATCH]:
        try:
            msg, _s = await get_tg_link_message(one, user_id=user_id, user_dict=user_dict)
        except Exception as e:
            LOGGER.debug(f"stream batch skipped {one}: {e}")
            continue
        if msg and not isinstance(msg, list):
            found.append(msg)
    return found, len(payload)


def _playable(media):
    return (getattr(media, "mime_type", "") or "").startswith(_PLAYABLE)


def _short(name, limit=_LABEL):
    name = name or "File"
    return name if len(name) <= limit else name[: limit - 1] + "…"


async def _register(message, poster=None, exp=None, pl=None, pi=0):
    chat_id, msg_id = await _dump_copy(message)
    return await _mint_token(chat_id, msg_id, poster, exp, pl, pi)


def _ready():
    if Config.DISABLE_STREAM:
        return _OFF
    if not (TgClient.stream_bots or TgClient.helper_bots or TgClient.bot):
        return (
            "<blockquote><b>No streaming clients active!</b> Add STREAM_TOKENS, HELPER_TOKENS, or BOT_TOKEN and restart.</blockquote>"
        )
    if not Config.BASE_URL:
        return (
            "<blockquote><b>BASE_URL is not configured!</b> Set BASE_URL in bot settings to generate stream links.</blockquote>"
        )
    return None


def _usage():
    one = BotCommands.StreamCommand[0]
    aliases = ", ".join(f"<code>/{c}</code>" for c in BotCommands.StreamCommand)
    return f"""<b>🎬 Stream & Direct Download Usage</b> ({aliases})

<blockquote><b>How to generate stream links:</b>
• <b>Reply to Media:</b> <code>/{one}</code>
• <b>Telegram Link:</b> <code>/{one} [tg_link]</code>
• <b>Batch Range:</b> <code>/{one} [tg_link]-[last_id]</code>
• <b>Playlist Page:</b> <code>/{one} -pl Name [tg_link]</code>
• <b>Cover Photo:</b> <code>/{one} -t [photo_link] [tg_link]</code>
• <b>Expiring Link:</b> <code>/{one} -ttl 1d2h [tg_link]</code>
• <b>Direct Filehost URL:</b> <code>/dl [http_url]</code>
• <b>Delete Link:</b> <code>/{one} [stream_link] -d</code></blockquote>"""


def _head(title, rows, tag):
    msg = f"<b>🎬 {escape(title)}</b>\n\n"
    body = []
    for label, value in rows:
        body.append(f"• <b>{label}:</b> {value}")
    body.append(f"• <b>User:</b> {tag}")
    msg += f"<blockquote>{'<br>'.join(body)}</blockquote>\n\n"
    return msg


def _done(line):
    return f"<b>✅ Action Performed:</b>\n<blockquote>{line}</blockquote>\n"


async def _delete_link(message, args):
    if not await CustomFilters.sudo("", message):
        await send_message(
            message,
            "<blockquote>Only the owner or sudo users can delete stream links.</blockquote>",
        )
        await delete_links(message)
        return

    target = None
    for cand in args["urls"]:
        target = token_of(cand)
        if target:
            break
    if not target and args["name"]:
        for word in args["name"].split():
            target = token_of(word)
            if target:
                break
    if not target:
        await send_message(
            message,
            f"<blockquote>Pass the stream link to delete:\n<code>/{BotCommands.StreamCommand[0]} [link] -d</code></blockquote>",
        )
        await delete_links(message)
        return

    from ..core.stream_server import forget

    tag = message.from_user.mention(style="html") if message.from_user else "N/A"
    listing = await database.get_playlist(target)
    if listing:
        for tok in listing["items"]:
            await database.rm_stream(tok)
            forget(tok)
        await database.rm_playlist(target)
        forget(target)
        rows = [
            ("Type", "Playlist"),
            ("Links Removed", str(len(listing["items"]))),
        ]
        msg = _head(listing["name"] or target, rows, tag)
        msg += _done("Playlist and associated links removed!")
        await send_message(message, msg)
        await delete_links(message)
        return

    found = await database.get_stream(target)
    await database.rm_stream(target)
    forget(target)
    if found:
        msg = _head(target, [("Type", "Stream link")], tag)
        msg += _done("Stream link deleted successfully!")
    else:
        msg = _head(target, [("Type", "Nothing found")], tag)
        msg += _done("Link not found or already deleted/expired.")
    await send_message(message, msg)
    await delete_links(message)


async def stream_links(_, message):
    parts = (message.text or message.caption or "").split()[1:]
    args = parse_stream_args(parts)
    reply = message.reply_to_message

    if args["delete"]:
        if Config.DISABLE_STREAM:
            await send_message(message, _OFF)
            return
        await _delete_link(message, args)
        return

    if not args["link"] and not reply and args["urls"] and not args["playlist"] and not args["poster"]:
        from ..helper.ext_utils.bot_utils import sync_to_async
        from ..helper.mirror_leech_utils.download_utils.direct_link_generator import direct_link_generator
        raw_url = args["urls"][0]
        status_dl = await send_message(message, "<b>Resolving direct download link...</b>")
        try:
            resolved = await sync_to_async(direct_link_generator, raw_url)
            btns = ButtonMaker()
            if isinstance(resolved, dict) and resolved.get("contents"):
                lines = [f"<b>🔗 Direct Download Links ({len(resolved['contents'])})</b>\n"]
                for idx_c, item in enumerate(resolved["contents"][:20], 1):
                    fname = escape(str(item.get("filename") or f"File {idx_c}"))
                    furl = str(item.get("url") or "")
                    lines.append(f"{idx_c}. <code>{fname}</code>")
                    if furl.startswith(("http://", "https://")):
                        btns.url_button(f"⬇️ {fname[:20]}", furl, style=ButtonStyle.SUCCESS)
                await edit_message(status_dl, "\n".join(lines), btns.build_menu(2))
            elif isinstance(resolved, str) and resolved.startswith(("http://", "https://")):
                btns.url_button("⬇️ Direct Download", resolved, style=ButtonStyle.SUCCESS)
                await edit_message(
                    status_dl,
                    f"<b>🔗 Direct Download Link Ready</b>\n\n<code>{escape(resolved)}</code>",
                    btns.build_menu(1),
                )
            else:
                await edit_message(status_dl, f"<blockquote>Resolved: <code>{escape(str(resolved))}</code></blockquote>")
        except Exception as e:
            await edit_message(status_dl, f"<blockquote>Could not resolve direct link: {escape(str(e))}</blockquote>")
        return
    blocked = _ready()
    if blocked:
        await send_message(message, blocked)
        return

    if not args["link"] and not reply:
        await send_message(message, _usage())
        await delete_links(message)
        return

    status = await send_message(message, "<b>Generating stream links...</b>")

    try:
        if args["link"]:
            uid = message.from_user.id if message.from_user else None
            udict = user_data.get(uid, {}) if uid else {}
            sources, asked = await _expand(args["link"], user_id=uid, user_dict=udict)
        else:
            sources, asked = [reply], 1
    except Exception as e:
        LOGGER.error(f"stream link resolution failed: {e}")
        await edit_message(status, f"<blockquote>Could not resolve link: {e}</blockquote>")
        return

    picked = []
    for msg in sources:
        try:
            picked.append((msg, media_of(msg)))
        except ValueError:
            continue

    if not picked:
        await edit_message(status, "<blockquote>No playable media found in that link!</blockquote>")
        return

    poster = None
    if args["poster"]:
        if is_telegram_link(args["poster"]):
            try:
                pmsg, _s = await get_tg_link_message(args["poster"], user_id=(message.from_user.id if message.from_user else None), user_dict=(user_data.get(message.from_user.id, {}) if message.from_user else {}))
                if pmsg and not isinstance(pmsg, list):
                    poster = await _dump_copy(pmsg)
            except Exception as e:
                LOGGER.error(f"stream poster failed: {e}")
        else:
            poster = args["poster"]

    ttl = args["ttl"]
    exp = int(time() + ttl) if ttl else None

    pl_token = None
    if args["playlist"]:
        pl_token = await _reserve_playlist()
        if not pl_token:
            await edit_message(
                status, "<blockquote>Could not allocate playlist token. Please try again.</blockquote>"
            )
            return

    try:
        minted = []
        for index, (msg, media) in enumerate(picked):
            token = await _register(msg, poster, exp, pl_token, index)
            if token:
                minted.append((token, media))
    except Exception as e:
        LOGGER.error(f"stream link generation failed: {e}")
        await edit_message(status, f"<blockquote>Failed to generate links: {e}</blockquote>")
        return

    if not minted:
        await edit_message(status, "<blockquote>Could not allocate stream links. Please try again.</blockquote>")
        return

    base = Config.BASE_URL.rstrip("/")
    tag = message.from_user.mention(style="html") if message.from_user else "N/A"
    total = sum(getattr(m, "file_size", 0) or 0 for _t, m in minted)
    buttons = ButtonMaker()

    if args["playlist"]:
        title = args["name"] or (
            getattr(minted[0][1], "file_name", "") or "Playlist"
        )
        await database.add_playlist(
            pl_token, title, [t for t, _m in minted], poster, exp
        )
        rows = [
            ("Task Size", get_readable_file_size(total)),
            ("Total Files", f"{len(minted)} of {asked}"),
        ]
        if ttl:
            rows.append(("Expires In", get_readable_time(ttl)))
        page = f"{base}/playlist/{pl_token}"
        msg = _head(title, rows, tag) + _done("Playlist page generated!")
        buttons.url_button("▶️ Open Playlist", page, style=ButtonStyle.PRIMARY)
        buttons.url_button("🔗 Share", f"https://t.me/share/url?url={page}")
        await edit_message(status, msg, buttons.build_menu(2))
        await delete_links(message)
        return

    if len(minted) == 1:
        token, media = minted[0]
        name = getattr(media, "file_name", "") or "Media"
        mime = getattr(media, "mime_type", "") or "unknown"
        watch = f"{base}/xstrm/{token}"
        direct = f"{base}/dl/{token}"
        rows = [
            ("Task Size", get_readable_file_size(total)),
            ("Mime Type", escape(mime)),
        ]
        if ttl:
            rows.append(("Expires In", get_readable_time(ttl)))
        msg = _head(name, rows, tag)
        if _playable(media):
            msg += _done("Stream and download links ready!")
            buttons.url_button("▶️ Stream", watch, style=ButtonStyle.PRIMARY)
        else:
            msg += _done("Media non-streamable in web browser, use direct download.")
        buttons.url_button("⬇️ Download", direct, style=ButtonStyle.SUCCESS)
        buttons.url_button(
            "🔗 Share",
            f"https://t.me/share/url?url={watch if _playable(media) else direct}",
        )
        await edit_message(status, msg, buttons.build_menu(2))
        await delete_links(message)
        return

    shown = minted[:_MAX_BUTTONS]
    rows = [
        ("Task Size", get_readable_file_size(total)),
        ("Total Files", f"{len(minted)} of {asked}"),
    ]
    if ttl:
        rows.append(("Expires In", get_readable_time(ttl)))
    title = getattr(minted[0][1], "file_name", "") or "Stream Links"
    msg = _head(title, rows, tag)
    if len(minted) > len(shown):
        msg += _done(f"Showing first {len(shown)} items. Use <code>-pl</code> flag for single playlist page.")
    else:
        msg += _done("Stream and download links ready!")

    for token, media in shown:
        label = _short(getattr(media, "file_name", ""))
        if _playable(media):
            buttons.url_button(f"S: {label}", f"{base}/xstrm/{token}")
        buttons.url_button(f"D: {label}", f"{base}/dl/{token}")
    await edit_message(status, msg, buttons.build_menu(2))
    await delete_links(message)
