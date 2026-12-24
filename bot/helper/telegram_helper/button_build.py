from pyrogram.types import InlineKeyboardButton, InlineKeyboardMarkup, WebAppInfo
from pyrogram.enums import ButtonStyle
import random

URL_SCHEMES = ("http://", "https://", "tg://")

_SMALL_CAPS_LOWER = "ᴀʙᴄᴅᴇꜰɢʜɪᴊᴋʟᴍɴᴏᴘǫʀꜱᴛᴜᴠᴡxʏᴢ"
_SMALL_CAPS_TRANS = str.maketrans(
    "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ",
    _SMALL_CAPS_LOWER + _SMALL_CAPS_LOWER,
)


def _normalize_styled_ascii(ch):
    """Normalize mathematical bold/sans-serif Latin letters back to plain ASCII."""
    o = ord(ch)
    for base in (0x1D400, 0x1D5D4, 0x1D5A0, 0x1D608):
        if base <= o < base + 26:
            return chr(ord("a") + (o - base))
        if base + 26 <= o < base + 52:
            return chr(ord("a") + (o - (base + 26)))
    return ch


def style_button_text(text):
    """Style Telegram button labels in clean, neat tiny small-caps while preserving emojis, digits, and symbols."""
    s = str(text or "")
    if not s:
        return s
    normalized = "".join(_normalize_styled_ascii(ch) for ch in s)
    return normalized.translate(_SMALL_CAPS_TRANS)


def semantic_button_style(label="", style=None):
    """Return consistent Telegram Bot API button style (primary/success/danger)."""
    if style in (ButtonStyle.DANGER, ButtonStyle.SUCCESS, ButtonStyle.PRIMARY):
        return style
    if isinstance(style, str):
        s_low = style.strip().lower()
        if s_low == "danger":
            return ButtonStyle.DANGER
        if s_low == "success":
            return ButtonStyle.SUCCESS
        if s_low == "primary":
            return ButtonStyle.PRIMARY
    txt = str(label or "").lower()
    if any(w in txt for w in (
        "cancel", "stop", "abort", "delete", "remove", "reset", "close",
        "clear", "reject", "ban", "kick", "disable", "off", "drop",
    )):
        return ButtonStyle.DANGER
    if any(w in txt for w in (
        "save", "done", "confirm", "start", "apply", "upload", "enable",
        "accept", "continue", "add", "submit", "ok", "yes", "✓", "✅",
    )):
        return ButtonStyle.SUCCESS
    return ButtonStyle.PRIMARY


def random_button_style():
    """Kept for backwards compatibility; returns primary Bot API button style."""
    return ButtonStyle.PRIMARY


def _btn_style(style=None, label=""):
    return semantic_button_style(label=label, style=style)


def valid_url(link):
    text = str(link or "").strip()
    if not text.lower().startswith(URL_SCHEMES):
        return ""
    rest = text.split("://", 1)[1]
    if not rest or rest.startswith(("/", "?", "#")):
        return ""
    if any(ch.isspace() for ch in text):
        return ""
    return text


class ButtonMaker:
    def __init__(self):
        self.buttons = {
            "default": [],
            "header": [],
            "f_body": [],
            "l_body": [],
            "footer": [],
        }

    def url_button(self, key, link, position=None, style=None):
        safe = valid_url(link)
        if not safe:
            from ... import LOGGER

            LOGGER.warning(f"dropping button {key!r} with unusable url {link!r}")
            return self
        self.buttons[position if position in self.buttons else "default"].append(
            InlineKeyboardButton(text=style_button_text(key), url=safe, style=_btn_style(style, key))
        )
        return self

    def web_app_button(self, key, link, position=None, style=None):
        self.buttons[position if position in self.buttons else "default"].append(
            InlineKeyboardButton(
                text=style_button_text(key), web_app=WebAppInfo(url=link), style=_btn_style(style, key)
            )
        )
        return self

    def data_button(self, key, data, position=None, style=None):
        btn_data = data
        if isinstance(btn_data, str):
            encoded = btn_data.encode("utf-8")
            if len(encoded) > 64:
                from ... import LOGGER

                LOGGER.error(
                    f"Callback data exceeds 64 bytes limit ({len(encoded)}): {btn_data}"
                )
                btn_data = encoded[:64].decode("utf-8", errors="ignore")
        self.buttons[position if position in self.buttons else "default"].append(
            InlineKeyboardButton(text=style_button_text(key), callback_data=btn_data, style=_btn_style(style, key))
        )
        return self

    def build_menu(self, b_cols=1, h_cols=8, fb_cols=2, lb_cols=2, f_cols=8):
        def chunk(lst, n):
            step = max(1, n)
            return [lst[i : i + step] for i in range(0, len(lst), step)]

        menu = chunk(self.buttons["default"], b_cols)
        menu = (
            chunk(self.buttons["header"], h_cols) if self.buttons["header"] else []
        ) + menu
        for key, cols in (("f_body", fb_cols), ("l_body", lb_cols), ("footer", f_cols)):
            if self.buttons[key]:
                menu += chunk(self.buttons[key], cols)
        return InlineKeyboardMarkup(menu)

    def reset(self):
        for key in self.buttons:
            self.buttons[key].clear()
        return self
