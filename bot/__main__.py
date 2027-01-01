# ruff: noqa: E402

import sys
import faulthandler
from sys import stderr
from logging import FileHandler, getLogger

faulthandler.enable(file=stderr, all_threads=True)

from .core.config_manager import Config

Config.load()

from datetime import datetime
from logging import Formatter
from time import localtime

from pytz import timezone

from . import LOGGER, bot_loop

for _h in getLogger().handlers:
    if isinstance(_h, FileHandler):
        try:
            faulthandler.enable(file=_h.stream.fileno(), all_threads=True)
        except Exception:
            pass
        break
from .core.tg_client import TgClient
from .helper.ext_utils.crash_reporter import (
    send_unhandled_exception,
    send_async_exception,
)

sys.excepthook = send_unhandled_exception

_clean_task = None


async def main():
    from asyncio import gather

    from .core.startup import (
        load_configurations,
        load_settings,
        save_settings,
        update_aria2_options,
        update_nzb_options,
        update_qb_options,
        update_variables,
    )

    await load_settings()

    if not Config.DISABLE_NZB:
        from bot import _sabnzbd_key, _update_sabnzbd_ini, sabnzbd_client

        derived_key = _sabnzbd_key()
        _update_sabnzbd_ini(derived_key)
        sabnzbd_client._default_params["apikey"] = derived_key
        from .helper.ext_utils.db_handler import database

        await database.update_nzb_config()

    from .helper.telegram_helper.bot_commands import BotCommands

    BotCommands.refresh_commands()

    try:
        tz = timezone(Config.TIMEZONE)
    except Exception:
        from pytz import utc

        tz = utc

    def changetz(*args):
        try:
            return datetime.now(tz).timetuple()
        except Exception:
            return localtime()

    Formatter.converter = changetz

    await gather(
        TgClient.start_bot(),
        TgClient.start_user(),
        TgClient.start_helper_bots(),
        TgClient.start_helper_users(),
        TgClient.start_stream_bots(),
    )
    # Load persisted bot settings before deriving limits from the active
    # Telegram account. Running these concurrently can race: the database
    # loader may restore the legacy 2 GB split size after premium migration.
    await load_configurations()
    await update_variables()
    BotCommands.refresh_commands()

    await gather(
        update_qb_options(),
        update_aria2_options(),
        update_nzb_options(),
    )
    from .core.jdownloader_booter import jdownloader
    from .helper.ext_utils.bot_utils import git_info, search_images
    from .helper.ext_utils.files_utils import clean_all
    from .helper.ext_utils.telegraph_helper import telegraph
    from .helper.mirror_leech_utils.rclone_utils.serve import rclone_serve_booter
    from .modules import (
        get_packages_version,
        initiate_search_tools,
        start_tmv_monitors,
    )

    await save_settings()
    await git_info.init()
    if not Config.DISABLE_JD:
        bot_loop.create_task(jdownloader.boot())
    global _clean_task
    _clean_task = bot_loop.create_task(clean_all())
    bot_loop.create_task(initiate_search_tools())
    bot_loop.create_task(get_packages_version())
    bot_loop.create_task(telegraph.create_account())
    bot_loop.create_task(rclone_serve_booter())
    bot_loop.create_task(search_images())
    bot_loop.create_task(start_tmv_monitors())


from .helper.ext_utils.bot_utils import THREAD_POOL
bot_loop.set_default_executor(THREAD_POOL)
bot_loop.run_until_complete(main())


def _handle_asyncio_exception(loop, context):
    exc = context.get("exception")
    if exc and isinstance(exc, (KeyError, ValueError)):
        msg = str(exc)
        msg_lower = msg.lower()
        if "unknown constructor" in msg_lower or "server sent an unknown" in msg_lower:
            LOGGER.warning(f"Pyrogram schema mismatch (tg side): {msg}")
            return
    send_async_exception(context)
    loop.default_exception_handler(context)


bot_loop.set_exception_handler(_handle_asyncio_exception)

from .core.handlers import add_handlers
from .helper.ext_utils.bot_utils import create_help_buttons
from .helper.listeners.aria2_listener import add_aria2_callbacks

add_aria2_callbacks()
create_help_buttons()
bot_loop.run_until_complete(add_handlers())

from .modules import restart_notification

if _clean_task is not None:
    try:
        bot_loop.run_until_complete(_clean_task)
    except Exception as e:
        LOGGER.error(f"clean_all error: {e}")
try:
    from .helper.ext_utils.files_utils import reconcile_mongodb_cleanup, sweep_orphan_storage
    bot_loop.run_until_complete(reconcile_mongodb_cleanup(startup=True))
    bot_loop.run_until_complete(sweep_orphan_storage(min_age_seconds=0, thumb_max_age=3600, tmp_max_age=0))
except Exception as e:
    LOGGER.error(f"startup VPS cleanup error: {e}")
try:
    bot_loop.run_until_complete(restart_notification())
except Exception as e:
    LOGGER.error(f"restart_notification error: {e}")

from .helper.ext_utils.range_utils import resume_range_tasks_on_startup

try:
    bot_loop.run_until_complete(resume_range_tasks_on_startup())
except Exception as e:
    LOGGER.error(f"resume_range_tasks error: {e}")

from .helper.ext_utils.tunnel_monitor import start_tunnel_monitor

start_tunnel_monitor()

from .core.plugin_manager import get_plugin_manager
from .modules.plugin_manager import register_plugin_commands

plugin_manager = get_plugin_manager()
plugin_manager.bot = TgClient.bot
register_plugin_commands()
bot_loop.run_until_complete(plugin_manager.boot())
from .core.handlers import register_bot_commands
bot_loop.run_until_complete(register_bot_commands())

from .helper.ext_utils.mem_guard import monitor as memory_monitor

memory_monitor.start()
from .helper.ext_utils.files_utils import vps_janitor_loop
bot_loop.create_task(vps_janitor_loop())

from pyrogram.filters import regex
from pyrogram.handlers import CallbackQueryHandler

from .core.handlers import add_handlers
from .helper.ext_utils.bot_utils import new_task
from .helper.telegram_helper.filters import CustomFilters
from .helper.telegram_helper.message_utils import (
    delete_message,
    edit_message,
    send_message,
)


@new_task
async def restart_sessions_confirm(_, query):
    if not await CustomFilters.sudo("", query):
        return await query.answer("Only Owner or Sudo users can restart sessions!", show_alert=True)
    data = (query.data or "").split()
    if len(data) < 2 or data[1] not in ("confirm", "cancel"):
        return await query.answer("Invalid session restart action.", show_alert=True)
    await query.answer()
    message = query.message
    if message is None:
        return
    if data[1] == "confirm":
        reply_to = message.reply_to_message or message.chat.id
        restart_message = await send_message(
            reply_to, "<b>🔄 Restarting user sessions...</b>\n\nPlease wait."
        )
        await delete_message(message)
        try:
            await TgClient.reload()
            from .core.handlers import get_dispatcher_groups
            _groups = get_dispatcher_groups(TgClient.bot)
            before = {g: len(hs) for g, hs in _groups.items()}
            await add_handlers()
            _groups = get_dispatcher_groups(TgClient.bot)
            for group, old_count in before.items():
                if group in _groups:
                    _groups[group] = _groups[group][old_count:]
            TgClient.bot.add_handler(
                CallbackQueryHandler(
                    restart_sessions_confirm,
                    filters=regex("^sessionrestart") & CustomFilters.sudo,
                )
            )
            try:
                from .core.plugin_manager import get_plugin_manager
                from .modules.plugin_manager import register_plugin_commands

                _pm = get_plugin_manager()
                _pm.bot = TgClient.bot
                register_plugin_commands()
                for _rec in _pm.list_plugins():
                    _rec.handlers = []
                    _rec.registered = False
                    if _rec.enabled:
                        _pm._attach(_rec)
            except Exception as _pe:
                LOGGER.error(f"Plugin re-registration after session restart failed: {_pe}")
            if restart_message:
                await edit_message(restart_message, "<b>✅ User sessions restarted successfully.</b>")
        except Exception:
            LOGGER.exception("User session restart failed")
            if restart_message:
                await edit_message(
                    restart_message,
                    "<b>❌ User session restart failed.</b>\n\nCheck the bot logs for details.",
                )
    else:
        await delete_message(message)


TgClient.bot.add_handler(
    CallbackQueryHandler(
        restart_sessions_confirm,
        filters=regex("^sessionrestart") & CustomFilters.sudo,
    )
)

from .helper.ext_utils.bot_utils import derive_service_password

_bot_id = (Config.BOT_TOKEN or "").split(":", 1)[0] or "0"
qbit_pwd = derive_service_password(_bot_id, "qbit")
nzb_pwd = derive_service_password(_bot_id, "sabnzbd")
LOGGER.info(f"Web UI: qBittorrent: /qbit/?pass={qbit_pwd}")
LOGGER.info(f"Web UI: SABnzbd: /nzb/?pass={nzb_pwd}")

async def _periodic_db_backup():
    from asyncio import sleep as _asleep
    from .core.startup import save_settings
    while True:
        await _asleep(300)
        try:
            await save_settings()
        except Exception as _exc:
            LOGGER.debug(f"Periodic DB backup skipped: {_exc}")


bot_loop.create_task(_periodic_db_backup())

try:
    import signal as _signal

    async def _graceful_db_shutdown(sig_name):
        LOGGER.info(f"Received {sig_name}; flushing settings and database before exit...")
        try:
            from .core.startup import save_settings
            from .helper.ext_utils.db_handler import database
            await save_settings()
            await database.disconnect()
        except Exception as _exc:
            LOGGER.warning(f"Graceful shutdown DB flush error: {_exc}")
        bot_loop.stop()

    import warnings as _warnings
    with _warnings.catch_warnings():
        _warnings.simplefilter("ignore", DeprecationWarning)
        for _sig in (_signal.SIGTERM, _signal.SIGINT):
            try:
                bot_loop.add_signal_handler(
                    _sig, lambda s=_sig.name: bot_loop.create_task(_graceful_db_shutdown(s))
                )
            except NotImplementedError:
                pass
except Exception:
    pass

LOGGER.info("LMB Client(s) & Services Started !")
bot_loop.run_forever()
