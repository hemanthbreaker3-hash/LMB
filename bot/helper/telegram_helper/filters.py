from time import time

from pyrogram.filters import create
from pyrogram.enums import ChatType

from ... import auth_chats, sudo_users, user_data
from ...core.config_manager import Config


def _source_message(update):
    return getattr(update, "message", None) or update


def _chat_context(update):
    message = _source_message(update)
    chat = getattr(message, "chat", None)
    if chat is None:
        return None, None
    thread_id = (
        message.message_thread_id
        if getattr(message, "is_topic_message", False)
        else None
    )
    return chat.id, thread_id


def is_owner_id(uid):
    try:
        return int(uid) == int(Config.OWNER_ID or 0) and int(uid) != 0
    except (TypeError, ValueError):
        return False


def is_sudo_id(uid):
    if is_owner_id(uid) or uid in sudo_users:
        return True
    if uid in user_data and user_data[uid].get("SUDO"):
        return True
    raw_sudo = getattr(Config, "SUDO_USERS", "")
    if raw_sudo:
        if isinstance(raw_sudo, (list, tuple, set)):
            tokens = raw_sudo
        else:
            tokens = str(raw_sudo).replace(",", " ").split()
        for tok in tokens:
            try:
                if int(str(tok).strip()) == int(uid):
                    return True
            except (TypeError, ValueError):
                continue
    return False


class CustomFilters:
    async def owner_filter(self, _, update):
        user = update.from_user or update.sender_chat
        return bool(user and is_owner_id(user.id))

    owner = create(owner_filter)

    async def authorized_user(self, _, update):
        user = update.from_user or update.sender_chat
        if not user:
            return False
        uid = user.id
        chat_id, thread_id = _chat_context(update)
        chat_threads = user_data[chat_id].get("thread_ids", []) if chat_id in user_data else []
        return bool(
            is_sudo_id(uid)
            or (
                uid in user_data
                and (
                    user_data[uid].get("AUTH", False)
                    or user_data[uid].get("SUDO", False)
                )
            )
            or (
                chat_id in user_data
                and user_data[chat_id].get("AUTH", False)
                and (
                    not chat_threads
                    or thread_id is None
                    or thread_id in chat_threads
                )
            )
            or uid in auth_chats
            or chat_id in auth_chats
            and (
                auth_chats[chat_id]
                and thread_id
                and thread_id in auth_chats[chat_id]
                or not auth_chats[chat_id]
            )
        )

    authorized = create(authorized_user)

    async def authorized_usetting(self, _, update):
        chat = getattr(_source_message(update), "chat", None)
        if chat and chat.type == ChatType.PRIVATE:
            return True
        user = update.from_user or update.sender_chat
        if not user:
            return False
        uid = user.id
        is_exists = False
        if await CustomFilters.authorized("", update):
            is_exists = True
        elif chat:
            for channel_id in user_data:
                if not (
                    (user_data[channel_id].get("AUTH") or user_data[channel_id].get("is_auth"))
                    and str(channel_id).startswith("-100")
                ):
                    continue
                try:
                    from .tg_utils import chat_info
                    if await (await chat_info(str(channel_id))).get_member(uid):
                        is_exists = True
                        break
                except Exception:
                    continue
        return is_exists

    authorized_uset = create(authorized_usetting)

    async def sudo_user(self, _, update):
        user = update.from_user or update.sender_chat
        return bool(user and is_sudo_id(user.id))

    sudo = create(sudo_user)

    async def blacklisted_user(self, _, update):
        user = update.from_user or update.sender_chat
        if not user:
            return False
        uid = user.id
        if uid not in user_data:
            return False
        bl = user_data[uid].get("BLACKLIST", False)
        if not bl:
            return False
        if bl is True:
            return True
        if isinstance(bl, (int, float)):
            if bl > time():
                return True
            user_data[uid]["BLACKLIST"] = False
            return False
        return False

    blacklisted = create(blacklisted_user)
