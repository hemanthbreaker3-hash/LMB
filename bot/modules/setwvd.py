import os
import shutil

from .. import LOGGER
from ..core.config_manager import Config
from ..helper.ext_utils.bot_utils import new_task
from ..helper.telegram_helper.message_utils import send_message


@new_task
async def set_wvd_handler(_, message):
    """
    Usage: /setwvd jiohotstar (reply to a .wvd file)
           /setwvd vootkids (reply to a .wvd file)
           /setwvd crunchyroll (reply to a .wvd file)
           /setwvd generic (reply to a .wvd file)
    """
    parts = (message.text or "").split()
    if len(parts) < 2:
        await send_message(
            message,
            "<b>Usage:</b> Reply to a <code>.wvd</code> file with:\n"
            "<code>/setwvd jiohotstar</code>\n"
            "<code>/setwvd vootkids</code>\n"
            "<code>/setwvd crunchyroll</code>\n"
            "<code>/setwvd generic</code>",
        )
        return

    ott_type = parts[1].strip().lower()
    reply = message.reply_to_message
    if not reply or not reply.document:
        await send_message(message, "Please reply to a <code>.wvd</code> document with this command.")
        return

    doc_name = str(reply.document.file_name or "")
    if not doc_name.lower().endswith(".wvd"):
        await send_message(message, "Please reply to a valid <code>.wvd</code> file.")
        return

    dest_map = {
        "jiohotstar": ("devices/jiohotstar.wvd", "WVD_JIOHOTSTAR"),
        "hotstar": ("devices/jiohotstar.wvd", "WVD_JIOHOTSTAR"),
        "vootkids": ("devices/vootkids.wvd", "WVD_VOOTKIDS"),
        "voot": ("devices/vootkids.wvd", "WVD_VOOTKIDS"),
        "crunchyroll": ("devices/crunchyroll.wvd", "WVD_CRUNCHYROLL"),
        "generic": ("devices/default.wvd", None),
        "default": ("devices/default.wvd", None),
    }
    if ott_type not in dest_map:
        await send_message(
            message,
            "Invalid OTT type. Use: <code>jiohotstar</code>, <code>vootkids</code>, <code>crunchyroll</code>, or <code>generic</code>.",
        )
        return

    dest_file, cfg_key = dest_map[ott_type]
    os.makedirs(os.path.dirname(dest_file), exist_ok=True)
    try:
        dl_path = await reply.download()
        if not dl_path or not os.path.isfile(dl_path):
            await send_message(message, "❌ Failed to download the <code>.wvd</code> file.")
            return
        shutil.move(dl_path, dest_file)
        from ..helper.ext_utils.db_handler import database
        cfg_updates = {}
        if cfg_key:
            setattr(Config, cfg_key, dest_file)
            cfg_updates[cfg_key] = dest_file
        if ott_type == "crunchyroll":
            Config.CRUNCHYROLL_WVD = dest_file
            cfg_updates["CRUNCHYROLL_WVD"] = dest_file
        if cfg_updates:
            await database.update_config(cfg_updates)
        await database.update_private_file(dest_file)
        await send_message(message, f"✅ Successfully set <b>{ott_type}</b> WVD to <code>{dest_file}</code>")
    except Exception as e:
        LOGGER.error(f"Failed to save WVD file for {ott_type}: {e}")
        await send_message(message, f"❌ Failed to save the WVD file: <code>{e}</code>")
