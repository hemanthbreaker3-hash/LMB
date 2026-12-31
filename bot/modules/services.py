from asyncio import gather
from html import escape
from pyrogram.enums import ButtonStyle
from time import monotonic, time
from uuid import uuid4
from re import match
from os import getenv

from aiofiles import open as aiopen
from cloudscraper import create_scraper
from pyrogram.types import InlineKeyboardButton as _InlineKeyboardButton, InlineKeyboardMarkup

from .. import LOGGER, auth_chats, user_data
from ..core.config_manager import Config
from ..core.tg_client import TgClient
from ..helper.ext_utils.bot_utils import new_task, update_user_ldata
from ..helper.ext_utils.links_utils import decode_slink
from ..helper.ext_utils.status_utils import get_readable_time
from ..helper.ext_utils.db_handler import database
from ..helper.languages import Language
from ..helper.telegram_helper.bot_commands import BotCommands
from ..helper.telegram_helper.button_build import ButtonMaker
from ..helper.telegram_helper.filters import CustomFilters
from ..helper.telegram_helper.tg_utils import (
    chat_info, is_verification_enabled, verification_timeout, make_verification_link,
)
from ..helper.telegram_helper.message_utils import (
    delete_message,
    edit_message,
    edit_reply_markup,
    send_file,
    send_message,
)



from ..helper.telegram_helper.button_build import random_button_style

def InlineKeyboardButton(*args, **kwargs):
    """Build a button with a random Telegram-native colour unless explicitly styled."""
    kwargs.setdefault("style", random_button_style())
    from ..helper.telegram_helper.button_build import style_button_text
    if args:
        args = (style_button_text(args[0]),) + args[1:]
    elif 'text' in kwargs:
        kwargs['text'] = style_button_text(kwargs['text'])
    return _InlineKeyboardButton(*args, **kwargs)

async def _build_start_buttons():
    buttons = ButtonMaker()
    lang = Language()

    # Allow start-menu links and labels to be customized via environment
    # variables. These values are also persisted by deploy.vps for systemd.
    repo_url = getenv("START_REPO_URL", "https://github.com/abhinai2244/CBML").strip()
    repo_label = getenv("START_REPO_BUTTON", lang.START_BUTTON1).strip() or lang.START_BUTTON1
    updates_url = getenv("START_UPDATE_URL", "").strip()
    updates_label = getenv("START_UPDATE_BUTTON", lang.START_BUTTON2).strip() or lang.START_BUTTON2
    dev_url = getenv("START_DEV_URL", "").strip()
    dev_label = getenv("START_DEV_BUTTON", "LAMBU").strip() or "LAMBU"

    if repo_url:
        buttons.url_button(repo_label, repo_url, "header")
    if updates_url:
        buttons.url_button(updates_label, updates_url, "header")

    chat_ids = list(auth_chats.keys())
    if Config.AUTHORIZED_CHATS:
        for raw_id in Config.AUTHORIZED_CHATS.split():
            cid = raw_id.split("|")[0].strip()
            try:
                cid_int = int(cid)
                if cid_int not in chat_ids:
                    chat_ids.append(cid_int)
            except ValueError:
                pass

    if chat_ids:
        tasks = [chat_info(cid) for cid in chat_ids]
        chats = await gather(*tasks, return_exceptions=True)
        for idx, (cid, chat) in enumerate(zip(chat_ids, chats), 1):
            if isinstance(chat, Exception) or chat is None:
                title = f"Auth Chat {idx}"
                link = f"https://t.me/c/{str(cid)[4:]}" if str(cid).startswith("-100") else None
            else:
                title = getattr(chat, "title", None) or f"Auth Chat {idx}"
                if getattr(chat, "username", None):
                    link = f"https://t.me/{chat.username}"
                elif getattr(chat, "invite_link", None):
                    link = chat.invite_link
                elif str(cid).startswith("-100"):
                    link = f"https://t.me/c/{str(cid)[4:]}"
                else:
                    link = None

            if link:
                buttons.url_button(title, link, position="default")

    if dev_url:
        buttons.url_button(
            dev_label,
            dev_url,
            position="footer",
            style=ButtonStyle.DANGER,
        )

    return buttons.build_menu(b_cols=3, h_cols=2, f_cols=1)


@new_task
async def start(_, message):
    # Telegram normally supplies from_user for /start, but guard malformed or
    # channel-originated updates so one unusual update cannot break the handler.
    if not message or not getattr(message, "from_user", None):
        return
    userid = message.from_user.id
    user_name = message.from_user.first_name or "User"
    # Some synthetic, edited, or non-command updates can reach this handler
    # without Pyrogram's parsed command list. Normalize it once to avoid
    # TypeError: object of type 'NoneType' has no len().
    command = getattr(message, "command", None) or []
    # Deep-link payloads can be missing from `message.command` in some
    # Pyrogram/filter combinations (especially when command_suffix is enabled).
    # Read the raw /start payload as a reliable fallback.
    raw_text = (getattr(message, "text", None) or getattr(message, "caption", None) or "").strip()
    verify_deep_link = bool(
        len(command) > 1 and str(command[1]).split("@", 1)[0].lower() == "verify"
    ) or bool(match(r"^/start(?:@[A-Za-z0-9_]+)?\s+verify(?:\s|$)", raw_text, flags=0 | __import__("re").IGNORECASE))
    try:
        reply_markup = await _build_start_buttons()
    except Exception as exc:
        LOGGER.exception("Could not build /start menu: %s", exc)
        reply_markup = None

    # Deep link used by the API manager's group-to-DM button. Accept the
    # plain payload and future api_* payloads, and always open the manager in DM.
    if len(command) > 1 and command[1].split("_", 1)[0].lower() == "api":
        from .api_manager import api_command
        return await api_command(_, message)

    # The verification hand-off for users who have not started the bot yet.
    # Telegram opens this deep link only after the user taps Start; then we can
    # safely generate/send the actual shortlink in this private chat.
    if verify_deep_link:
        if not is_verification_enabled():
            return await send_message(message, "✅ Verification is currently disabled. You can use the bot without verification.")
        link, already_verified = await make_verification_link(userid)
        if already_verified:
            data = user_data.get(userid, user_data.get(str(userid), {}))
            validity = verification_timeout(userid)
            if validity < 0:
                remaining_text = "Unlimited (until revoked)"
            else:
                try:
                    elapsed = max(0, int(time() - float(data.get("VERIFY_TIME", time()))))
                except (TypeError, ValueError, OverflowError):
                    elapsed = 0
                remaining = max(0, validity - elapsed)
                remaining_text = get_readable_time(remaining) + " remaining"
            return await send_message(message, f"✅ <b>You are already verified.</b>\n<b>Time remaining:</b> <code>{escape(remaining_text)}</code>")
        btn = ButtonMaker()
        btn.url_button("🔐 Complete Verification", link, "header", style=ButtonStyle.SUCCESS)
        validity = verification_timeout(userid)
        validity_text = "Unlimited (until revoked)" if validity < 0 else get_readable_time(validity)
        return await send_message(
            message,
            "<b>🔐 Verification link ready</b>\n\nTap below to open the verification shortlink.\n"
            f"<b>Access validity after verification:</b> <code>{escape(validity_text)}</code>",
            btn.build_menu(1),
        )

    if len(command) > 1 and command[1] in ("wzmlx", "htrx"):
        await delete_message(message)
    else:
        # Prefer the raw Telegram /start payload as it is the authoritative
        # value for deep links; command parsing can vary with suffixes and
        # bot mentions. This prevents a completed verification redirect from
        # falling through to the ordinary welcome/start message.
        payload = str(command[1]).strip() if len(command) > 1 else ""
        raw_match = match(r"^/start(?:@[A-Za-z0-9_]+)?\s+(\S+)", raw_text, flags=__import__("re").IGNORECASE)
        if raw_match:
            payload = raw_match.group(1).strip()
        if payload and payload.lower() == "gensession":
            if await CustomFilters.sudo(_, message):
                from .gensession import gen_session_cmd
                return await gen_session_cmd(_, message)
            return await send_message(message, "<blockquote>Only Owner or Sudo users can generate a session string.</blockquote>")
        if payload and payload.lower() != "start":
            try:
                decrypted_url = decode_slink(payload)
            except Exception:
                decrypted_url = ""
        else:
            decrypted_url = ""
        if decrypted_url and Config.MEDIA_STORE and decrypted_url.startswith("file"):
            raw_pair = decrypted_url[4:]
            if "&&" in raw_pair:
                chat_id, msg_id = raw_pair.split("&&", 1)
                LOGGER.info(f"Copying message from {chat_id} & {msg_id} to {userid}")
                return await TgClient.bot.copy_message(
                    chat_id=userid,
                    from_chat_id=int(chat_id) if match(r"^-?\d+$", chat_id) else chat_id,
                    message_id=int(msg_id),
                    disable_notification=True,
                )
        elif decrypted_url and is_verification_enabled():
            # A completed verification shortlink returns the user here with an
            # encoded token. Activate it immediately instead of showing the
            # normal /start welcome message or requiring a second button click.
            try:
                input_token, pre_uid = decrypted_url.split("&&", 1)
                if int(pre_uid) != userid:
                    return await send_message(
                        message,
                        "<blockquote><b>This verification link belongs to another user.</b>\nPlease generate your own verification link.</blockquote>",
                    )
            except (ValueError, TypeError):
                return await send_message(message, "⚠️ Invalid verification link. Please request a new one with /verify.")

            data = user_data.get(userid, {})
            if not data.get("VERIFY_TOKEN") or data["VERIFY_TOKEN"] != input_token:
                return await send_message(
                    message,
                    "<blockquote><b>This verification link has expired or was already used.</b>\nPlease request a fresh link with /verify.</blockquote>",
                )
            if Config.LOGIN_PASS and data["VERIFY_TOKEN"].casefold() == Config.LOGIN_PASS.casefold():
                return await send_message(message, "<blockquote><b>Bot already logged in via password.</b></blockquote>")

            update_user_ldata(userid, "VERIFY_TOKEN", str(uuid4()))
            update_user_ldata(userid, "VERIFY_TIME", time())
            if Config.DATABASE_URL:
                await database.update_user_data(userid)
            validity_seconds = verification_timeout(userid)
            validity_text = "Unlimited (until revoked)" if validity_seconds < 0 else get_readable_time(validity_seconds)
            return await send_message(
                message,
                "✅ <b>You’re verified!</b>\n\n"
                f"Your access is verified for <code>{escape(validity_text)}</code>.\n"
                "You are all set to start! 🎉",
            )

    help_cmd = BotCommands.HelpCommand[0] if isinstance(BotCommands.HelpCommand, list) else BotCommands.HelpCommand
    from ..version import get_version
    ver_tag = escape(get_version())
    if await CustomFilters.authorized(_, message):
        start_string = (
            f"<b>✨ Welcome, {escape(user_name)}!</b>\n"
            f"<blockquote>⚡ <b>𝐋𝐀𝐌𝐁𝐔 — 𝐇𝐈𝐆𝐇-𝐒𝐏𝐄𝐄𝐃 𝐌𝐈𝐑𝐑𝐎𝐑 &amp; 𝐋𝐄𝐄𝐂𝐇 𝐁𝐎𝐓</b> <code>{ver_tag}</code>\n"
            f"Mirror and leech direct links, HLS streams, torrents, NZB, and cloud files at full speed.\n"
            f"🎬 Media · 📁 Archives · ☁️ Cloud · 📡 MoviPlayer HLS</blockquote>\n"
            f"<b>🚀 Quick Start</b>\n"
            f"• Commands &amp; guides: /{help_cmd}\n"
            f"• Select an authorized chat below to launch a task.\n\n"
            f"<i>Powered by LAMBU Engine &amp; cbgram MTProto (cbcrypto Rust).</i>"
        )
        await send_message(message, start_string, reply_markup, photo="IMAGES")
    elif Config.BOT_PM:
        start_string = (
            f"<b>✨ Welcome, {escape(user_name)}!</b>\n"
            f"<blockquote>⚡ <b>𝐋𝐀𝐌𝐁𝐔 — 𝐇𝐈𝐆𝐇-𝐒𝐏𝐄𝐄𝐃 𝐌𝐈𝐑𝐑𝐎𝐑 &amp; 𝐋𝐄𝐄𝐂𝐇 𝐁𝐎𝐓</b> <code>{ver_tag}</code>\n"
            f"📥 Completed files and cloud links will be delivered straight to this chat.\n"
            f"🚀 Ready for your next transfer?</blockquote>\n"
            f"<b>🧭 Get Started</b>\n"
            f"• Send /{help_cmd} to explore all commands and flags.\n"
            f"• Join an authorized chat below to start a task.\n\n"
            f"<i>Fast, clean, and reliable — LAMBU {ver_tag}.</i>"
        )
        await send_message(
            message,
            start_string,
            reply_markup,
            photo="IMAGES",
        )
    else:
        start_string = (
            f"<b>✨ Welcome to LAMBU, {escape(user_name)}!</b> <code>{ver_tag}</code>\n"
            f"<blockquote>⚡ Mirror and leech files, torrents, and streams to Telegram or cloud storage.\n"
            f"🔒 <b>Private chat access is currently restricted</b> on this instance.</blockquote>\n"
            f"<b>🌐 How to Continue</b>\n"
            f"• Join an authorized chat below and start your task there.\n"
            f"• Send /{help_cmd} for command details.\n\n"
            f"<i>Powered by LAMBU {ver_tag}.</i>"
        )
        await send_message(
            message,
            start_string,
            reply_markup,
            photo="IMAGES",
        )
    await database.set_pm_users(userid)


@new_task
async def start_cb(_, query):
    user_id = query.from_user.id
    data = query.data.split()
    if len(data) < 3 or data[0] != "start":
        return await query.answer("Invalid request!", show_alert=True)
    input_token = data[2]
    u_data = user_data.get(user_id, {})

    if input_token == "activated":
        return await query.answer("Already activated!", show_alert=True)
    elif "VERIFY_TOKEN" not in u_data or u_data["VERIFY_TOKEN"] != input_token:
        return await query.answer("Already used! Please generate a new one.", show_alert=True)

    update_user_ldata(user_id, "VERIFY_TOKEN", str(uuid4()))
    update_user_ldata(user_id, "VERIFY_TIME", time())
    if Config.DATABASE_URL:
        await database.update_user_data(user_id)
    validity_seconds = verification_timeout(user_id)
    validity_text = (
        "Unlimited (until revoked)"
        if validity_seconds < 0
        else get_readable_time(validity_seconds)
    )
    confirmation = f"✅ <b>Verified successfully!</b>\nYour access is verified for <code>{escape(validity_text)}</code>."
    await query.answer(f"Verified for {validity_text}", show_alert=True)
    try:
        await send_message(query.message, confirmation)
    except Exception as exc:
        LOGGER.debug("Could not send verification confirmation for %s: %s", user_id, exc)

    if query.message and query.message.reply_markup and len(query.message.reply_markup.inline_keyboard) > 1:
        kb = query.message.reply_markup.inline_keyboard[1:]
        kb.insert(
            0,
            [InlineKeyboardButton("✅ Activated", callback_data="start pass activated", style=ButtonStyle.SUCCESS)],
        )
        await edit_reply_markup(query.message, InlineKeyboardMarkup(kb))


@new_task
async def login(_, message):
    if Config.LOGIN_PASS is None:
        return await send_message(message, "<blockquote>Login password feature is not enabled.</blockquote>")
    elif len(message.command) > 1:
        user_id = message.from_user.id
        input_pass = message.command[1]

        if user_data.get(user_id, {}).get("VERIFY_TOKEN", "") == Config.LOGIN_PASS:
            return await send_message(
                message, "<blockquote>Already logged in! No need to login again.</blockquote>"
            )

        if input_pass.casefold() != Config.LOGIN_PASS.casefold():
            return await send_message(
                message, "<blockquote>Incorrect password! Please try again.</blockquote>"
            )

        update_user_ldata(user_id, "VERIFY_TOKEN", Config.LOGIN_PASS)
        if Config.DATABASE_URL:
            await database.update_user_data(user_id)
        return await send_message(
            message, "<blockquote><b>Logged in successfully!</b> You can now use the bot.</blockquote>"
        )
    else:
        await send_message(
            message, "<b>🔑 Bot Login Usage Guide</b>\n\n<blockquote><code>/login [password]</code></blockquote>"
        )


@new_task
async def ping(_, message):
    start_time = monotonic()
    reply = await send_message(message, "<b>Pinging bot server...</b>")
    end_time = monotonic()
    await edit_message(
        reply, f"<b>🏓 Pong!</b>\n<blockquote><b>Latency:</b> <code>{int((end_time - start_time) * 1000)} ms</code></blockquote>"
    )


def _flush_logs():
    from logging import getLogger
    for h in getLogger().handlers:
        try:
            h.flush()
        except Exception:
            pass


@new_task
async def log(_, message):
    _flush_logs()
    uid = message.from_user.id
    buttons = ButtonMaker()
    buttons.data_button("Log Disp", f"log {uid} disp")
    buttons.data_button("Web Log", f"log {uid} web")
    buttons.data_button("Close", f"log {uid} close", style=ButtonStyle.DANGER)
    from os import path as _ospath
    if not _ospath.exists("log.txt") or _ospath.getsize("log.txt") == 0:
        await send_message(message, "📜 <b>Log file is currently empty.</b>", buttons.build_menu(2))
        return
    await send_file(message, "log.txt", buttons=buttons.build_menu(2))


@new_task
async def log_cb(_, query):
    data = query.data.split()
    message = query.message
    user_id = query.from_user.id
    if user_id != int(data[1]):
        await query.answer("This menu is not for you!", show_alert=True)
    elif data[2] == "close":
        await query.answer()
        await delete_message(message, message.reply_to_message)
    elif data[2] == "disp":
        await query.answer("Fetching log file...")
        _flush_logs()
        try:
            async with aiopen("log.txt", "r", encoding="utf-8", errors="replace") as f:
                content = await f.read()
        except FileNotFoundError:
            await send_message(message, "📜 <b>Log file not found.</b>")
            return

        if not content.strip():
            await send_message(message, "📜 <b>Log file is currently empty.</b>")
            return

        def parse(line):
            parts = line.split("] [", 1)
            return f"[{parts[1]}" if len(parts) > 1 else line

        try:
            res, total = [], 0
            for line in reversed(content.splitlines()):
                esc_line = escape(parse(line))
                if total + len(esc_line) + 1 > 3200:
                    if not res:
                        res.append(esc_line[-3200:])
                    break
                res.append(esc_line)
                total += len(esc_line) + 1
            log_content = "\n".join(reversed(res))
            text = f"<b>📜 Recent Log Entries ({len(res)} lines)</b>\n\n<blockquote expandable>{log_content}</blockquote>"

            btn = ButtonMaker()
            btn.data_button("Close", f"log {user_id} close", style=ButtonStyle.DANGER)
            await send_message(message, text, btn.build_menu(1))
            await edit_reply_markup(message, None)
        except Exception as err:
            LOGGER.error(f"TG Log Display Error: {str(err)}")
    elif data[2] == "web":
        _flush_logs()
        try:
            async with aiopen("log.txt", "r", encoding="utf-8", errors="replace") as f:
                content = await f.read()
        except FileNotFoundError:
            await query.answer("Log file not found!", show_alert=True)
            return
        if not content.strip():
            await query.answer("Log file is empty!", show_alert=True)
            return

        paste_url = None
        try:
            async with __import__("aiohttp").ClientSession() as session:
                async with session.post(
                    "https://paste.rs/", data=content.encode("utf-8"), timeout=15
                ) as resp:
                    if resp.status in (200, 201):
                        paste_url = (await resp.text()).strip()
        except Exception:
            paste_url = None

        if not paste_url:
            try:
                async with __import__("aiohttp").ClientSession() as session:
                    async with session.post(
                        "https://dpaste.com/api/v2/",
                        data={"content": content[-200000:], "syntax": "text", "expiry_days": 7},
                        timeout=15,
                    ) as resp:
                        if resp.status in (200, 201):
                            paste_url = (await resp.text()).strip()
            except Exception:
                paste_url = None

        if paste_url and paste_url.startswith("http"):
            await query.answer("Web log ready!")
            btn = ButtonMaker()
            btn.url_button("📨 Open Web Log", paste_url, style=ButtonStyle.PRIMARY)
            await edit_reply_markup(message, btn.build_menu(1))
        else:
            await query.answer("Web paste failed! Use Log Disp instead.", show_alert=True)
