import re

from ..helper.ext_utils.bot_utils import COMMAND_USAGE, new_task
from ..helper.ext_utils.help_messages import (
    CLONE_HELP_DICT,
    CRUNCHY_HELP_DICT,
    GDL_HELP_DICT,
    MIRROR_HELP_DICT,
    YT_HELP_DICT,
    get_help_string,
)
from ..helper.telegram_helper.button_build import ButtonMaker
from ..helper.telegram_helper.message_utils import (
    delete_message,
    edit_message,
    send_message,
)


@new_task
async def arg_usage(_, query):
    data = (query.data or "").split()
    message = query.message
    await query.answer()
    if len(data) < 2:
        return
    if data[1] == "close":
        return await delete_message(message, message.reply_to_message)
    if len(data) < 4:
        return
    try:
        pg_no = int(data[3])
    except ValueError:
        return
    key = {"m": "mirror", "y": "yt", "c": "clone", "cr": "cr", "gdl": "gdl"}.get(
        data[2], data[2]
    )

    if data[1] in ("nex", "pre", "back"):
        pages = COMMAND_USAGE.get(key)
        if not pages:
            return
        btn_idx = pg_no + 1
        if 1 <= btn_idx < len(pages):
            await edit_message(message, pages[0], pages[btn_idx])
    elif data[1] in COMMAND_USAGE:
        info = {
            "mirror": ("m", MIRROR_HELP_DICT),
            "clone": ("c", CLONE_HELP_DICT),
            "yt": ("y", YT_HELP_DICT),
            "cr": ("cr", CRUNCHY_HELP_DICT),
            "gdl": ("gdl", GDL_HELP_DICT),
        }
        entry = info.get(data[1])
        if not entry:
            return
        back_key, help_dict = entry
        help_text = help_dict.get(data[2])
        if not help_text:
            return
        button = ButtonMaker()
        button.data_button("Back", f"help back {back_key} {pg_no}")
        await edit_message(message, help_text, button.build_menu())


@new_task
async def bot_help(_, message):
    lines = []
    for raw_line in get_help_string().splitlines():
        line = raw_line.strip()
        if not line or line.startswith("<blockquote>"):
            continue
        clean = re.sub(r"</?b>", "", line)
        clean = re.sub(r"<[^>]+>", "", clean)
        if ":" in clean and clean.startswith("/"):
            command, description = clean.split(":", 1)
            lines.append(f"<b>{command.strip()}</b>:{description}")
        elif clean:
            lines.append(clean)

    header = (
        "<b>🚀 LMB Help Center</b>\n\n"
        "<i>⚡ Ultra-fast command reference</i>\n\n"
    )
    footer = (
        "\n\n<blockquote>💡 Run a command without arguments to open its detailed options.</blockquote>"
    )

    chunks = []
    current = header
    for line in lines:
        entry = f"• {line}\n"
        if len(current) + len(entry) + len(footer) > 3950 and current != header:
            chunks.append(current.rstrip())
            current = "<b>🚀 LMB Help Center (continued)</b>\n\n"
        current += entry
    chunks.append(current.rstrip() + footer)

    for chunk in chunks:
        await send_message(message, chunk)
