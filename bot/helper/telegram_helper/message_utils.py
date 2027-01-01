import re
from asyncio import sleep, gather
from random import choice
from re import match as re_match
from time import time, monotonic as _monotonic
import json
import aiohttp

from pyrogram.types import Message, InputMediaPhoto, ReplyParameters
from pyrogram.enums import ButtonStyle, ParseMode
from pyrogram.errors import (
    FloodWait,
    MessageIdInvalid,
    MessageNotModified,
    MessageEmpty,
    MessageTooLong,
    MessageDeleteForbidden,
    ReplyMarkupInvalid,
    PhotoInvalidDimensions,
    WebpageCurlFailed,
    WebpageMediaEmpty,
    MediaEmpty,
    MediaCaptionTooLong,
    EntityBoundsInvalid,
    PeerIdInvalid,
)

try:
    from pyrogram.errors import FloodPremiumWait
except ImportError:
    FloodPremiumWait = FloodWait

from ... import (
    LOGGER,
    bot_cache,
    categories_dict,
    intervals,
    status_dict,
    task_dict_lock,
    user_data,
)
from ...core.config_manager import Config
from ...core.tg_client import TgClient
from ..ext_utils.bot_utils import SetInterval, download_image_url, fetch_drive_cat
from ..ext_utils.exceptions import TgLinkException
from ..ext_utils.status_utils import get_readable_message
from .button_build import ButtonMaker
from .emoji_utils import apply_premium_emojis, strip_premium_emojis


async def send_message(message, text, buttons=None, block=True, photo=None, **kwargs):
    text = apply_premium_emojis(text) if isinstance(text, str) else apply_premium_emojis(str(text))
    img_photo = choice(Config.IMAGES) if (photo == "IMAGES" and Config.USE_IMAGES and Config.IMAGES) else (None if photo == "IMAGES" else photo)
    try:
        if img_photo:
            try:
                if isinstance(message, Message):
                    return await message.reply_photo(
                        photo=img_photo,
                        caption=text,
                        reply_parameters=ReplyParameters(message_id=message.id),
                        reply_markup=buttons,
                        disable_notification=True,
                        **kwargs,
                    )
                return await TgClient.bot.send_photo(
                    chat_id=message,
                    photo=img_photo,
                    caption=text,
                    reply_markup=buttons,
                    disable_notification=True,
                    **kwargs,
                )
            except FloodWait as f:
                LOGGER.warning(str(f))
                if not block:
                    return str(f)
                await sleep(f.value * 1.2)
                return await send_message(message, text, buttons, block, photo)
            except MediaCaptionTooLong:
                return await send_message(
                    message,
                    strip_premium_emojis(text)[:1020] + "...",
                    buttons,
                    block,
                    photo,
                )
            except (
                PhotoInvalidDimensions,
                WebpageCurlFailed,
                WebpageMediaEmpty,
                MediaEmpty,
            ):
                try:
                    des_dir = await download_image_url(img_photo)
                    if des_dir:
                        msg = await send_message(message, text, buttons, block, des_dir)
                        from aiofiles.os import remove as aioremove

                        await aioremove(des_dir)
                        return msg
                except Exception:
                    LOGGER.error("Failed to send fallback photo", exc_info=True)
                return
            except Exception:
                LOGGER.error("Error while sending photo", exc_info=True)
                return
        if not isinstance(text, str):
            text = str(text)

        if isinstance(message, Message):
            try:
                return await message.reply(
                    text=text,
                    reply_parameters=ReplyParameters(message_id=message.id),
                    disable_web_page_preview=True,
                    disable_notification=True,
                    reply_markup=buttons,
                    **kwargs,
                )
            except MessageIdInvalid:
                return await TgClient.bot.send_message(
                    chat_id=message.chat.id,
                    text=text,
                    disable_web_page_preview=True,
                    disable_notification=True,
                    reply_markup=buttons,
                    **kwargs,
                )
        from ..ext_utils.bot_utils import parse_dest
        target_chat, target_thread = parse_dest(message)
        if target_thread and "message_thread_id" not in kwargs:
            kwargs["message_thread_id"] = target_thread
        return await TgClient.bot.send_message(
            chat_id=target_chat,
            text=text,
            disable_web_page_preview=True,
            disable_notification=True,
            reply_markup=buttons,
            **kwargs,
        )
    except FloodWait as f:
        LOGGER.warning(str(f))
        if not block:
            return str(f)
        await sleep(f.value * 1.2)
        return await send_message(message, text, buttons, block, photo, **kwargs)
    except ReplyMarkupInvalid as rmi:
        LOGGER.warning(str(rmi))
        return await send_message(message, text, None, block, photo, **kwargs)
    except MessageTooLong:
        return await send_message(message, text[:4096], buttons, block, photo, **kwargs)
    except (MessageEmpty, EntityBoundsInvalid):
        cleaned = strip_premium_emojis(text)
        if cleaned != text:
            return await send_message(message, cleaned, buttons, block, photo, **kwargs)
        return await send_message(message, text, buttons, block, photo, parse_mode=ParseMode.DISABLED, **kwargs)
    except PeerIdInvalid:
        LOGGER.warning(f"PeerIdInvalid when sending message to {message}")
        return None
    except ConnectionError:
        return
    except Exception as e:
        LOGGER.error(str(e), exc_info=True)
        return str(e)


async def edit_message(message, text, buttons=None, block=True, photo=None):
    text = apply_premium_emojis(text) if isinstance(text, str) else apply_premium_emojis(str(text))
    img_photo = choice(Config.IMAGES) if (photo == "IMAGES" and Config.USE_IMAGES and Config.IMAGES) else (None if photo == "IMAGES" else photo)
    if message is None:
        return "MESSAGE_ID_INVALID"
    if isinstance(message, _BotApiMessage):
        try:
            payload = {
                "chat_id": int(message.chat.id),
                "message_id": int(message.id),
                "text": _safe_html_truncate(text, 4096),
                "parse_mode": "HTML",
                "link_preview_options": {"is_disabled": True},
            }
            kb = _rich_markup(buttons)
            if kb:
                payload["reply_markup"] = kb
            await _bot_api_call("editMessageText", payload)
            message.text = text
            return message
        except _RichMessageGoneError:
            return "MESSAGE_ID_INVALID"
        except Exception as e:
            LOGGER.debug("Bot API edit_message fallback (%s)", e)
    try:
        if not isinstance(text, str):
            text = str(text)
        if getattr(message, "media", None):
            caption_text = text[:1020] + "..." if len(text) > 1024 else text
            if img_photo:
                try:
                    return await message.edit_media(
                        InputMediaPhoto(img_photo, caption_text), reply_markup=buttons
                    )
                except (
                    PhotoInvalidDimensions,
                    WebpageCurlFailed,
                    WebpageMediaEmpty,
                    MediaEmpty,
                ):
                    des_dir = await download_image_url(img_photo)
                    if des_dir:
                        msg = await message.edit_media(
                            InputMediaPhoto(des_dir, caption_text), reply_markup=buttons
                        )
                        from aiofiles.os import remove as aioremove

                        await aioremove(des_dir)
                        return msg
                    return await message.edit_caption(
                        caption=caption_text, reply_markup=buttons
                    )
            return await message.edit_caption(caption=caption_text, reply_markup=buttons)

        msg_text = text[:4090] + "..." if len(text) > 4096 else text
        return await message.edit(
            text=msg_text,
            disable_web_page_preview=True,
            reply_markup=buttons,
        )
    except (MessageNotModified, MessageEmpty):
        return message
    except MessageIdInvalid:
        return "MESSAGE_ID_INVALID"
    except EntityBoundsInvalid:
        cleaned = strip_premium_emojis(text)
        if cleaned != text:
            return await edit_message(message, cleaned, buttons, block, photo)
    except ReplyMarkupInvalid as rmi:
        LOGGER.warning(str(rmi))
        return await edit_message(message, text, None, block, photo)
    except FloodWait as f:
        LOGGER.warning(str(f))
        if not block:
            return str(f)
        await sleep(f.value * 1.2)
        return await edit_message(message, text, buttons, block, photo)
    except OSError:
        return
    except Exception as e:
        if "REPLY_MARKUP_TOO_LONG" in str(e):
            LOGGER.warning("ReplyMarkupTooLong in edit_message; retrying without markup")
            return await edit_message(message, text, None, block, photo)
        LOGGER.error(str(e), exc_info=True)
        return str(e)


async def edit_reply_markup(message, buttons):
    try:
        return await message.edit_reply_markup(reply_markup=buttons)
    except MessageNotModified:
        pass
    except FloodWait as f:
        LOGGER.warning(str(f))
        await sleep(f.value * 1.2)
        return await edit_reply_markup(message, buttons)
    except OSError:
        return
    except Exception as e:
        LOGGER.error(str(e), exc_info=True)
        return str(e)


async def send_file(message, file, caption="", buttons=None):
    caption = apply_premium_emojis(caption) if caption else caption
    try:
        return await message.reply_document(
            document=file,
            reply_parameters=ReplyParameters(message_id=message.id),
            caption=caption,
            disable_notification=True,
            reply_markup=buttons,
        )
    except FloodWait as f:
        LOGGER.warning(str(f))
        await sleep(f.value * 1.2)
        return await send_file(message, file, caption)
    except ConnectionError:
        return
    except Exception as e:
        LOGGER.error(str(e), exc_info=True)
        return str(e)


async def send_rss(text, chat_id, thread_id):
    text = apply_premium_emojis(text) if isinstance(text, str) else text
    try:
        return await TgClient.bot.send_message(
            chat_id=chat_id,
            text=text,
            disable_web_page_preview=True,
            message_thread_id=thread_id,
            disable_notification=True,
        )
    except (FloodWait, FloodPremiumWait) as f:
        LOGGER.warning(str(f))
        await sleep(f.value * 1.2)
        return await send_rss(text, chat_id, thread_id)
    except ConnectionError:
        return
    except Exception as e:
        LOGGER.error(str(e), exc_info=True)
        return str(e)


async def delete_message(*args):
    tasks = [msg.delete() for msg in args if msg is not None and hasattr(msg, "delete") and callable(msg.delete)]
    if not tasks:
        return
    results = await gather(*tasks, return_exceptions=True)
    for result in results:
        if isinstance(result, MessageDeleteForbidden):
            pass
        elif isinstance(result, Exception):
            LOGGER.error(result)


async def delete_links(message):
    if Config.DELETE_LINKS:
        await delete_message(message, message.reply_to_message)


async def auto_delete_message(*args, stime=90):
    await sleep(stime)
    await delete_message(*args)


async def clear_status_message(sid):
    """Remove one cached status board and stop its refresh interval."""
    async with task_dict_lock:
        state = status_dict.pop(sid, None)
        interval = intervals["status"].pop(sid, None)
        if interval:
            interval.cancel()
    if state and state.get("message"):
        await delete_message(state["message"])


def _pop_chat_status_messages(chat_id, exclude_sid=None):
    """Caller must hold task_dict_lock. Pop all status entries displayed in chat_id."""
    old_msgs = []
    target_chat = int(chat_id)
    for k, st in list(status_dict.items()):
        if exclude_sid is not None and k == exclude_sid:
            continue
        m = st.get("message") if isinstance(st, dict) else None
        m_chat = getattr(getattr(m, "chat", None), "id", None)
        if m_chat is not None and int(m_chat) == target_chat:
            status_dict.pop(k, None)
            if interval := intervals["status"].pop(k, None):
                interval.cancel()
            old_msgs.append(m)
    return old_msgs


async def clear_chat_status_messages(chat_id, exclude_sid=None):
    """Remove every cached status card currently living in chat_id."""
    async with task_dict_lock:
        old_msgs = _pop_chat_status_messages(chat_id, exclude_sid=exclude_sid)
    for old_m in old_msgs:
        await delete_message(old_m)


async def delete_status():
    async with task_dict_lock:
        for key, data in list(status_dict.items()):
            try:
                await delete_message(data["message"])
                del status_dict[key]
                if interval := intervals["status"].pop(key, None):
                    interval.cancel()
            except Exception as e:
                LOGGER.error(str(e))


def _parse_single_tg_link(link: str):
    if link.startswith(
        (
            "https://t.me/",
            "https://telegram.me/",
            "https://telegram.dog/",
            "https://telegram.space/",
        )
    ):
        private = False
        msg = re_match(
            r"https:\/\/(t\.me|telegram\.me|telegram\.dog|telegram\.space)\/(?:c\/)?([^\/]+)(?:\/[^\/]+)?\/([0-9-]+)",
            link,
        )
    else:
        private = True
        msg = re_match(
            r"tg:\/\/(openmessage)\?user_id=([0-9]+)&message_id=([0-9-]+)", link
        )

    if not msg:
        raise TgLinkException(f"Invalid Telegram link: {link}")

    chat = msg[2]
    msg_id = msg[3]

    if "-" in msg_id:
        parts = msg_id.split("-")
        if len(parts) == 2 and parts[0].isdigit() and parts[1].isdigit():
            start_id, end_id = int(parts[0]), int(parts[1])
            if start_id <= end_id:
                msg_ids = list(range(start_id, end_id + 1))
            else:
                msg_ids = list(range(start_id, end_id - 1, -1))
        else:
            raise TgLinkException(f"Invalid Telegram range link: {link}")
    else:
        if msg_id.isdigit():
            msg_ids = int(msg_id)
        else:
            raise TgLinkException(f"Invalid Telegram message ID in link: {link}")

    if chat.isdigit():
        chat = int(chat) if private else int(f"-100{chat}")

    return chat, msg_ids, private


def parse_tg_link(link: str):
    from re import findall as re_findall
    link = link.strip()
    urls = re_findall(
        r"(?:https?:\/\/(?:t\.me|telegram\.me|telegram\.dog|telegram\.space)\/(?:c\/)?[^\/\s]+\/(?:[^\/\s]+\/)?[0-9]+|tg:\/\/openmessage\?[^\s]+)",
        link,
    )
    if len(urls) >= 2:
        chat1, id1, priv1 = _parse_single_tg_link(urls[0])
        chat2, id2, priv2 = _parse_single_tg_link(urls[1])
        if chat1 != chat2:
            raise TgLinkException("Chat ID mismatch in range links!")
        start_id = id1[0] if isinstance(id1, list) else id1
        end_id = id2[0] if isinstance(id2, list) else id2
        if start_id <= end_id:
            msg_ids = list(range(start_id, end_id + 1))
        else:
            msg_ids = list(range(start_id, end_id - 1, -1))
        return chat1, msg_ids, priv1 or priv2

    return _parse_single_tg_link(link)


async def get_tg_link_message(link, range_mode="normal", user_id=None, user_dict=None):
    chat, msg_ids, private = parse_tg_link(link)
    is_range = isinstance(msg_ids, list)

    if is_range and range_mode == "each":
        links_list = []
        for mid in msg_ids:
            if private or (isinstance(chat, int) and str(chat).startswith("-100")):
                cid = str(chat)[4:] if str(chat).startswith("-100") else str(chat)
                links_list.append(f"https://t.me/c/{cid}/{mid}")
            else:
                links_list.append(f"https://t.me/{chat}/{mid}")
        return links_list, "bot"

    # 1. Try bot session first (works for public channels and private chats where bot is member)
    bot_err = None
    if TgClient.bot is not None:
        try:
            messages = await TgClient.bot.get_messages(chat_id=chat, message_ids=msg_ids)
            if is_range:
                if not isinstance(messages, list):
                    messages = [messages]
                valid_msgs = [m for m in messages if m and not getattr(m, "empty", False)]
                if valid_msgs:
                    return valid_msgs, "bot"
            else:
                if messages and not getattr(messages, "empty", False):
                    return messages, "bot"
        except Exception as e:
            bot_err = e

    # 2. Fallback to Bot Settings USER_SESSION_STRING (TgClient.user)
    bot_user = await TgClient.ensure_user_client()
    # 3. Fallback to Misc Settings personal session (for channel access / reference retrieval only)
    personal_user = None
    if user_id is not None:
        try:
            from ... import user_data
            uid = int(user_id)
            data = user_dict if isinstance(user_dict, dict) else user_data.get(uid, {})
            session_string = data.get("TELEGRAM_SESSION_STRING") if data else None
            session_mode = data.get("TELEGRAM_SESSION_MODE", "both") if data else "disabled"
            if session_string and session_mode != "disabled":
                personal_user = await TgClient.get_personal_user(uid, session_string)
        except Exception as e:
            LOGGER.warning(f"Failed to initialize personal Telegram session for user {user_id}: {e}")

    session_candidates = []
    for cand, label in ((bot_user, "bot_user"), (personal_user, "personal_user")):
        if cand is not None and all(c is not cand for c, _ in session_candidates):
            session_candidates.append((cand, label))

    if not session_candidates:
        if bot_err and not private:
            raise bot_err
        raise TgLinkException(
            "🔐 Private Telegram link requires a configured session string. "
            "Configure USER_SESSION_STRING in Bot Settings or set a session string in Misc Settings."
        )

    last_err = bot_err
    for sess_client, label in session_candidates:
        try:
            await TgClient.ensure_peer(sess_client, chat, fallback_client=TgClient.bot)
            user_messages = await sess_client.get_messages(chat_id=chat, message_ids=msg_ids)
            if is_range:
                if not isinstance(user_messages, list):
                    user_messages = [user_messages]
                valid_msgs = [m for m in user_messages if m and not getattr(m, "empty", False)]
                if valid_msgs:
                    if label == "personal_user":
                        LOGGER.info(f"Resolved {link} via personal session fallback for user {user_id}")
                    return valid_msgs, "user"
            else:
                if user_messages and not getattr(user_messages, "empty", False):
                    if label == "personal_user":
                        LOGGER.info(f"Resolved {link} via personal session fallback for user {user_id}")
                    return user_messages, "user"
        except Exception as e:
            last_err = e

    raise TgLinkException(
        f"🔒 You do not have access to this Telegram chat/message. ERROR: {last_err or 'Message not found or empty!'}"
    )


_RICH_SESSION = None
_RICH_COOLDOWN = {}
_RICH_SUPPORTED = True


class _RichTransientError(RuntimeError):
    pass


class _RichMessageGoneError(RuntimeError):
    pass


async def _get_rich_session():
    global _RICH_SESSION
    if _RICH_SESSION is None or _RICH_SESSION.closed:
        connector = aiohttp.TCPConnector(limit=16, ttl_dns_cache=300)
        timeout = aiohttp.ClientTimeout(total=30, connect=10)
        _RICH_SESSION = aiohttp.ClientSession(connector=connector, timeout=timeout)
    return _RICH_SESSION


async def _rich_api(method, payload):
    """Call Telegram Bot API Rich Messages methods (Bot API 10.1+)."""
    from time import monotonic as _monotonic
    token = Config.BOT_TOKEN
    global _RICH_SUPPORTED
    if not _RICH_SUPPORTED:
        raise _RichTransientError("Rich API unsupported on this Bot API server")
    if not token:
        raise RuntimeError("BOT_TOKEN is not configured")
    chat_key = str(payload.get("chat_id", ""))
    until = _RICH_COOLDOWN.get(chat_key, 0.0)
    now = _monotonic()
    if until > now:
        raise _RichTransientError(f"Rich API cooling down for {until - now:.1f}s")
    url = f"https://api.telegram.org/bot{token}/{method}"
    session = await _get_rich_session()
    try:
        async with session.post(url, json=payload) as response:
            data = await response.json(content_type=None)
    except (TimeoutError, aiohttp.ClientError) as e:
        raise _RichTransientError(str(e) or type(e).__name__) from e
    if not data.get("ok"):
        desc = data.get("description", f"{method} failed")
        code = data.get("error_code")
        if code == 429:
            retry = float((data.get("parameters") or {}).get("retry_after") or 5)
            if chat_key:
                _RICH_COOLDOWN[chat_key] = _monotonic() + retry + 0.5
            raise _RichTransientError(desc)
        low_desc = desc.lower()
        if "message is not modified" in low_desc:
            return {"not_modified": True}
        if "message to edit not found" in low_desc or "message can't be edited" in low_desc:
            raise _RichMessageGoneError(desc)
        if code == 404 or "method not found" in low_desc or "rich_message" in low_desc:
            _RICH_SUPPORTED = False
            raise _RichTransientError(desc)
        raise RuntimeError(desc)
    return data.get("result")


def _rich_markup(markup):
    """Convert a Pyrogram inline keyboard to Bot API JSON, including styles."""
    if not markup:
        return None

    def _nested_value(field, value):
        if field == "web_app":
            return {"url": getattr(value, "url", value)}
        if field == "login_url":
            keys = ("url", "forward_text", "bot_username", "request_write_access", "request_phone_number")
            return {key: getattr(value, key) for key in keys if getattr(value, key, None) is not None}
        if field == "switch_inline_query_chosen_chat":
            keys = ("query", "allow_user_chats", "allow_bot_chats", "allow_group_chats", "allow_channel_chats")
            return {key: getattr(value, key) for key in keys if getattr(value, key, None) is not None}
        if field == "copy_text":
            return {"text": getattr(value, "text", value)}
        if field == "callback_game":
            return {}
        return value

    rows = []
    fields = (
        "url", "callback_data", "web_app", "login_url", "switch_inline_query",
        "switch_inline_query_current_chat", "switch_inline_query_chosen_chat",
        "callback_game", "pay", "copy_text",
    )
    for row in getattr(markup, "inline_keyboard", []):
        converted = []
        for button in row:
            item = {"text": str(button.text)}
            style = getattr(button, "style", None)
            if style is not None:
                style = getattr(style, "value", style)
                s_low = str(style).lower()
                if s_low in {"primary", "success", "danger"}:
                    item["style"] = s_low
            else:
                # Normalize mathematical bold uppercase sans-serif (U+1D5D4..U+1D5ED) back to ASCII for matching
                raw_t = "".join(
                    chr(ord(c) - 0x1D5D4 + 65) if 0x1D5D4 <= ord(c) <= 0x1D5ED else c
                    for c in str(button.text)
                )
                txt_low = raw_t.lower()
                if any(w in txt_low for w in ("cancel", "stop", "abort", "delete", "close")):
                    item["style"] = "danger"
                elif any(w in txt_low for w in ("save", "done", "confirm", "start")):
                    item["style"] = "success"
                elif any(w in txt_low for w in ("refresh", "prev", "next", "tasks", "status", "page")):
                    item["style"] = "primary"
            icon_id = getattr(button, "icon_custom_emoji_id", None)
            if icon_id:
                item["icon_custom_emoji_id"] = str(icon_id)
            for field in fields:
                value = getattr(button, field, None)
                if value is not None:
                    try:
                        item[field] = _nested_value(field, value)
                    except (AttributeError, TypeError, ValueError):
                        # Do not fail the entire status board on a non-standard button type.
                        continue
                    break
            if len(item) > 1:
                converted.append(item)
        if converted:
            rows.append(converted)
    return {"inline_keyboard": rows} if rows else None


def _rich_status_html(text):
    """Preserve every intended line break in Telegram's Rich Message HTML.

    The regular Bot API HTML fallback receives literal newlines; the Rich
    Messages renderer needs explicit HTML break elements to avoid collapsing
    adjacent status fields into one visual line.
    """
    html_txt = str(text).replace("\r\n", "\n").replace("\r", "\n").replace("\n", "<br>")
    return html_txt[:32760] + "..." if len(html_txt) > 32768 else html_txt


class _BotApiMessage:
    """Lightweight Message shim returned from direct Telegram Bot API calls (zero extra get_messages RTT)."""
    def __init__(self, chat_id: int, message_id: int, text: str = ""):
        self.id = int(message_id)
        self.message_id = int(message_id)
        self.text = text
        self.empty = False
        self.chat = type("_Chat", (), {"id": int(chat_id)})()
        self._client = TgClient.bot

    async def delete(self):
        return await TgClient.bot.delete_messages(self.chat.id, self.id)

    async def edit_text(self, text, reply_markup=None, parse_mode=None, disable_web_page_preview=True):
        return await TgClient.bot.edit_message_text(
            chat_id=self.chat.id,
            message_id=self.id,
            text=text,
            parse_mode=parse_mode or ParseMode.HTML,
            reply_markup=reply_markup,
            disable_web_page_preview=disable_web_page_preview,
        )



_TG_HTML_TAG_RE = re.compile(r"<(/?)(b|strong|i|em|u|ins|s|strike|del|code|pre|a|blockquote|tg-spoiler|tg-emoji)(?:\s[^>]*)?>", re.I)


def _safe_html_truncate(text: str, max_len: int = 4096) -> str:
    """Truncate Telegram Bot API HTML safely without leaving unclosed or half-cut tags."""
    if not text or len(text) <= max_len:
        return text
    limit = max(64, max_len - 64)
    cut = text[:limit]
    # Avoid cutting inside an incomplete HTML tag or entity
    last_lt = cut.rfind("<")
    last_gt = cut.rfind(">")
    if last_lt > last_gt:
        cut = cut[:last_lt]
    last_amp = cut.rfind("&")
    last_semi = cut.rfind(";")
    if last_amp > last_semi and len(cut) - last_amp < 10:
        cut = cut[:last_amp]
    stack = []
    for m in _TG_HTML_TAG_RE.finditer(cut):
        is_close = bool(m.group(1))
        tag = m.group(2).lower()
        if is_close:
            if tag in stack:
                while stack:
                    popped = stack.pop()
                    if popped == tag:
                        break
        else:
            stack.append(tag)
    closing = "".join(f"</{t}>" for t in reversed(stack))
    return cut.rstrip() + "…" + closing


async def _bot_api_call(method: str, payload: dict):
    """Call official https://core.telegram.org/bots/api endpoint directly."""
    token = getattr(Config, "BOT_TOKEN", "")
    if not token:
        raise RuntimeError("BOT_TOKEN is not configured")
    url = f"https://api.telegram.org/bot{token}/{method}"
    session = await _get_rich_session()
    async with session.post(url, json=payload) as response:
        data = await response.json(content_type=None)
    if not data.get("ok"):
        desc = str(data.get("description") or f"{method} failed")
        code = data.get("error_code")
        low = desc.lower()
        if "message is not modified" in low:
            return {"not_modified": True}
        if "message to edit not found" in low or "message can't be edited" in low:
            raise _RichMessageGoneError(desc)
        if code == 429:
            retry = float((data.get("parameters") or {}).get("retry_after") or 3)
            _RICH_COOLDOWN[str(payload.get("chat_id", ""))] = _monotonic() + retry + 0.5
            raise _RichTransientError(desc)
        raise RuntimeError(desc)
    return data.get("result")


async def _send_rich_status(chat_id, text, markup=None, reply_to=None):
    """Send status instantly via official Telegram Bot API (styled buttons + HTML), with MTProto fallback."""
    chat_id = int(chat_id)
    text = apply_premium_emojis(str(text))
    payload = {
        "chat_id": chat_id,
        "text": _safe_html_truncate(text, 4096),
        "parse_mode": "HTML",
        "link_preview_options": {"is_disabled": True},
        "disable_notification": True,
    }
    keyboard = _rich_markup(markup)
    if keyboard:
        payload["reply_markup"] = keyboard
    if reply_to:
        payload["reply_parameters"] = {"message_id": int(reply_to), "allow_sending_without_reply": True}

    try:
        result = await _bot_api_call("sendMessage", payload)
        if isinstance(result, dict) and result.get("message_id"):
            return _BotApiMessage(chat_id, int(result["message_id"]), text)
    except Exception as e:
        # Retry once without button style field if the Telegram client/server rejects style
        if "style" in str(e).lower() and keyboard:
            try:
                stripped = {"inline_keyboard": [[{k: v for k, v in b.items() if k != "style"} for b in r] for r in keyboard.get("inline_keyboard", [])]}
                payload["reply_markup"] = stripped
                result = await _bot_api_call("sendMessage", payload)
                if isinstance(result, dict) and result.get("message_id"):
                    return _BotApiMessage(chat_id, int(result["message_id"]), text)
            except Exception as e2:
                LOGGER.debug("Bot API sendMessage retry without style failed: %s", e2)
        LOGGER.debug("Bot API instant status send failed (%s); using MTProto fallback", e)

    reply_parameters = ReplyParameters(message_id=int(reply_to)) if reply_to else None
    return await TgClient.bot.send_message(
        chat_id=chat_id,
        text=_safe_html_truncate(text, 4096),
        parse_mode=ParseMode.HTML,
        reply_markup=markup,
        reply_parameters=reply_parameters,
        disable_web_page_preview=True,
        disable_notification=True,
    )


async def _edit_rich_status(message, text, markup=None):
    """Edit status via official Telegram Bot API (styled buttons + HTML), with MTProto/replace fallback."""
    text = apply_premium_emojis(str(text))
    chat_id = int(message.chat.id)
    msg_id = int(message.id)
    payload = {
        "chat_id": chat_id,
        "message_id": msg_id,
        "text": _safe_html_truncate(text, 4096),
        "parse_mode": "HTML",
        "link_preview_options": {"is_disabled": True},
    }
    keyboard = _rich_markup(markup)
    if keyboard:
        payload["reply_markup"] = keyboard

    try:
        await _bot_api_call("editMessageText", payload)
        message.text = text
        return message
    except _RichMessageGoneError:
        return await _send_rich_status(chat_id, text, markup)
    except Exception as e:
        if "style" in str(e).lower() and keyboard:
            try:
                stripped = {"inline_keyboard": [[{k: v for k, v in b.items() if k != "style"} for b in r] for r in keyboard.get("inline_keyboard", [])]}
                payload["reply_markup"] = stripped
                await _bot_api_call("editMessageText", payload)
                message.text = text
                return message
            except _RichMessageGoneError:
                return await _send_rich_status(chat_id, text, markup)
            except Exception:
                pass
        LOGGER.debug("Bot API editMessageText failed (%s); using MTProto fallback", e)

    try:
        updated = await edit_message(message, _safe_html_truncate(text, 4096), markup)
        if updated is None:
            message.text = text
            return message
        if not isinstance(updated, str):
            updated.text = text
            return updated
    except Exception:
        LOGGER.warning("Regular status edit failed; replacing the status message", exc_info=True)

    replacement = await _send_rich_status(chat_id, text, markup)
    await delete_message(message)
    return replacement


async def update_status_message(sid, force=False):
    if intervals["stopAll"]:
        return
    async with task_dict_lock:
        if not status_dict.get(sid):
            if obj := intervals["status"].get(sid):
                obj.cancel()
                del intervals["status"][sid]
            return
        if not force and time() - status_dict[sid]["time"] < 3:
            return
        status_dict[sid]["time"] = time()
        page_no = status_dict[sid]["page_no"]
        status = status_dict[sid]["status"]
        is_user = status_dict[sid]["is_user"]
        page_step = status_dict[sid]["page_step"]
        text, buttons = await get_readable_message(
            sid, is_user, page_no, status, page_step
        )
        if text is None:
            old_state = status_dict.pop(sid, None)
            if obj := intervals["status"].pop(sid, None):
                obj.cancel()
            if old_state and old_state.get("message"):
                await delete_message(old_state["message"])
            return
        if text != status_dict[sid]["message"].text:
            try:
                message = await _edit_rich_status(status_dict[sid]["message"], text, buttons)
            except Exception:
                LOGGER.error("Status edit failed after Rich Message and HTML fallbacks", exc_info=True)
                return
            if isinstance(message, str):
                if message.startswith("Telegram says: [40"):
                    del status_dict[sid]
                    if obj := intervals["status"].get(sid):
                        obj.cancel()
                        del intervals["status"][sid]
                else:
                    LOGGER.error(
                        f"Status with id: {sid} haven't been updated. Error: {message}"
                    )
                return
            message.text = text
            status_dict[sid]["message"] = message
            status_dict[sid]["time"] = time()


async def send_status_message(msg, user_id=0, force_new=False):
    if intervals["stopAll"]:
        return
    chat_id = msg.chat.id if isinstance(msg, Message) else int(msg)
    sid = user_id or chat_id
    is_user = bool(user_id)
    old_to_delete = []
    async with task_dict_lock:
        if sid in status_dict:
            # Only throttle automatic/non-forced refreshes; explicit /status always deletes old & sends new.
            if not force_new and time() - status_dict[sid].get("time", 0) < 3:
                return
            page_no = status_dict[sid]["page_no"]
            status = status_dict[sid]["status"]
            page_step = status_dict[sid]["page_step"]
            text, buttons = await get_readable_message(
                sid, is_user, page_no, status, page_step
            )
            if text is None:
                old_state = status_dict.pop(sid, None)
                if obj := intervals["status"].pop(sid, None):
                    obj.cancel()
                if old_state and old_state.get("message"):
                    old_to_delete.append(old_state["message"])
                old_to_delete.extend(_pop_chat_status_messages(chat_id, exclude_sid=sid))
                return_early = True
            else:
                return_early = False

            if not return_early:
                if not force_new and status_dict[sid].get("message"):
                    try:
                        edited = await _edit_rich_status(status_dict[sid]["message"], text, buttons)
                    except Exception:
                        LOGGER.error("Status edit failed after Rich Message and HTML fallbacks", exc_info=True)
                        return
                    if not isinstance(edited, str):
                        edited.text = text
                        status_dict[sid]["message"] = edited
                        status_dict[sid]["time"] = time()
                        return

                old_message = status_dict[sid].get("message")
                if old_message:
                    old_to_delete.append(old_message)
                old_to_delete.extend(_pop_chat_status_messages(chat_id, exclude_sid=sid))
                try:
                    message = await _send_rich_status(chat_id, text, buttons, msg.id if isinstance(msg, Message) else None)
                except Exception:
                    LOGGER.error("Status send failed after Rich Message and HTML fallbacks", exc_info=True)
                    return
                if not message or isinstance(message, str):
                    LOGGER.error(
                        f"Status with id: {sid} haven't been sent. Error: {message}"
                    )
                    return
                message.text = text
                status_dict[sid].update({"message": message, "time": time()})
        else:
            text, buttons = await get_readable_message(sid, is_user)
            if text is None:
                old_to_delete.extend(_pop_chat_status_messages(chat_id))
                return_early = True
            else:
                return_early = False
                # Always remove any prior status card living in the same DM/chat (e.g., different sid/user).
                old_to_delete.extend(_pop_chat_status_messages(chat_id))
                try:
                    message = await _send_rich_status(chat_id, text, buttons, msg.id if isinstance(msg, Message) else None)
                except Exception:
                    LOGGER.error("Status send failed after Rich Message and HTML fallbacks", exc_info=True)
                    return
                if not message or isinstance(message, str):
                    LOGGER.error(
                        f"Status with id: {sid} haven't been sent. Error: {message}"
                    )
                    return
                message.text = text
                status_dict[sid] = {
                    "message": message,
                    "time": time(),
                    "page_no": 1,
                    "page_step": 1,
                    "status": "All",
                    "is_user": is_user,
                }
        if not return_early and not intervals["status"].get(sid) and not is_user:
            intervals["status"][sid] = SetInterval(
                Config.STATUS_UPDATE_INTERVAL, update_status_message, sid
            )

    # Delete all superseded status messages in this chat/DM cleanly (deduplicated by message id)
    seen_ids = set()
    for old_m in old_to_delete:
        key = (getattr(getattr(old_m, "chat", None), "id", None), getattr(old_m, "id", None))
        if key in seen_ids:
            continue
        seen_ids.add(key)
        await delete_message(old_m)


async def open_category_btns(message):
    user_id = message.from_user.id
    msg_id = message.id
    buttons = ButtonMaker()
    cat_name = None
    dcats = fetch_drive_cat(user_id)
    default_id = user_data.get(user_id, {}).get("GDRIVE_ID") or Config.GDRIVE_ID
    default_index = user_data.get(user_id, {}).get("INDEX_URL") or Config.INDEX_URL
    merged = {
        "Default": {"drive_id": default_id, "index_link": default_index},
        **dcats,
        **categories_dict,
    }
    for i, name in enumerate(merged):
        if i == 0:
            cat_name = name
        buttons.data_button(
            f"{'✓' if i == 0 else ''} {name}",
            f"scat {user_id} {msg_id} {name.replace(' ', '_')}",
        )
    buttons.data_button(
        "Cancel", f"scat {user_id} {msg_id} scancel", "footer", style=ButtonStyle.DANGER
    )
    buttons.data_button(
        "Done (60)",
        f"scat {user_id} {msg_id} sdone",
        "footer",
        style=ButtonStyle.SUCCESS,
    )
    prompt = await send_message(
        message,
        f"<b>📁 Select Upload Category</b>\n\n"
        f"<blockquote>• <b>Upload Category:</b> <code>{cat_name or 'None'}</code>\n"
        f"• <b>Timeout:</b> 60 sec</blockquote>",
        buttons.build_menu(3),
    )
    start_time = time()
    bot_cache[msg_id] = [None, None, False, False, start_time]
    while time() - start_time <= 60:
        await sleep(0.5)
        if bot_cache[msg_id][2] or bot_cache[msg_id][3]:
            break
    drive_id, index_link, _, is_cancelled, __ = bot_cache[msg_id]
    if not is_cancelled:
        await delete_message(prompt)
    else:
        await edit_message(prompt, "<b>Task Cancelled</b>")
    del bot_cache[msg_id]
    return drive_id, index_link, is_cancelled


async def open_drive_clean(message):
    user_id = message.from_user.id
    msg_id = message.id
    buttons = ButtonMaker()
    dcats = fetch_drive_cat(user_id)
    default_id = user_data.get(user_id, {}).get("GDRIVE_ID") or Config.GDRIVE_ID
    default_index = user_data.get(user_id, {}).get("INDEX_URL") or Config.INDEX_URL
    merged = {
        "Default": {"drive_id": default_id, "index_link": default_index},
        **dcats,
        **categories_dict,
    }
    first_cat = None
    for i, name in enumerate(merged):
        if i == 0:
            first_cat = name
        buttons.data_button(
            f"{'✓' if i == 0 else ''} {name}",
            f"gdccat {user_id} {msg_id} {name.replace(' ', '_')}",
        )
    buttons.data_button(
        "Cancel",
        f"gdccat {user_id} {msg_id} ccancel",
        position="footer",
        style=ButtonStyle.DANGER,
    )
    prompt = await send_message(
        message,
        f"<b>🧹 Select Drive Category to Clean</b>\n\n"
        f"<blockquote>• <b>Category:</b> <code>{first_cat or 'None'}</code>\n"
        f"• <b>Timeout:</b> 60 sec</blockquote>",
        buttons.build_menu(3),
    )
    start_time = time()
    bot_cache[msg_id] = [None, False, False, start_time, None]
    while time() - start_time <= 60:
        await sleep(0.5)
        if bot_cache[msg_id][1] or bot_cache[msg_id][2]:
            break
    drive_id = bot_cache[msg_id][0]
    is_cancelled = bot_cache[msg_id][1]
    cat_name = bot_cache[msg_id][4]
    if not is_cancelled:
        await delete_message(prompt)
    else:
        await edit_message(prompt, "<b>Task Cancelled</b>")
    del bot_cache[msg_id]
    return drive_id, is_cancelled, cat_name


async def open_dump_chat_btns(message, dump_chats, invalid_name=None):
    user_id = message.from_user.id
    msg_id = message.id
    cache_key = f"sdump_{msg_id}"
    buttons = ButtonMaker()
    dump_names = list(dump_chats)
    selected_name = dump_names[0] if dump_names else None
    for i, name in enumerate(dump_names):
        buttons.data_button(
            f"{'✓️' if i == 0 else ''} {name}",
            f"sdump {user_id} {msg_id} {i}",
        )
    buttons.data_button(
        "Cancel",
        f"sdump {user_id} {msg_id} scancel",
        "footer",
        style=ButtonStyle.DANGER,
    )
    buttons.data_button(
        "Done (60)",
        f"sdump {user_id} {msg_id} sdone",
        "footer",
        style=ButtonStyle.SUCCESS,
    )
    invalid_hint = (
        f"\n\n<b>Unknown dump:</b> <code>{invalid_name}</code>" if invalid_name else ""
    )
    prompt = await send_message(
        message,
        f"<b>Select the dump chat for this task</b>{invalid_hint}\n\n"
        f"<i><b>Dump Chat:</b></i> <code>{selected_name or 'None'}</code>\n\n"
        f"<b>Timeout:</b> 60 sec",
        buttons.build_menu(3),
    )
    start_time = time()
    bot_cache[cache_key] = [
        dump_chats.get(selected_name),
        False,
        False,
        start_time,
        dump_chats,
    ]
    while time() - start_time <= 60:
        await sleep(0.5)
        if bot_cache[cache_key][1] or bot_cache[cache_key][2]:
            break
    up_dest, _, is_cancelled, _start, _chats = bot_cache[cache_key]
    if not is_cancelled:
        await delete_message(prompt)
    else:
        await edit_message(prompt, "<b>Task Cancelled</b>")
    del bot_cache[cache_key]
    return up_dest, is_cancelled
