from asyncio import (
    create_subprocess_exec,
    gather,
    sleep,
    wait_for,
)
from asyncio.subprocess import PIPE
from datetime import datetime
from html import escape
from importlib import reload as reload_module
import os
from os import execl as osexecl
import signal
import sys
from sys import executable

from aiofiles import open as aiopen
from aiofiles.os import path as aiopath, remove
from pytz import timezone
from pyrogram.enums import ButtonStyle, ParseMode

from bot.version import get_version

from .. import LOGGER, intervals, sabnzbd_client, scheduler
from ..core.config_manager import Config, BinConfig
from ..core.jdownloader_booter import jdownloader
from ..core.tg_client import TgClient
from ..core.torrent_manager import TorrentManager
from ..helper.ext_utils.bot_utils import (
    THREAD_POOL,
    new_task,
    resolve_command,
)
from ..helper.ext_utils.db_handler import database
from ..helper.listeners.mega_listener import mega_cleanup
from ..helper.telegram_helper import button_build
from ..helper.telegram_helper.filters import CustomFilters
from ..helper.telegram_helper.message_utils import (
    delete_message,
    send_message,
)


def _now_tz():
    try:
        if Config.TIMEZONE:
            return datetime.now(timezone(Config.TIMEZONE))
    except Exception:
        pass
    return datetime.now()


async def _safe_send_restart_msg(chat_id, text, reply_to_id=None, disable_notification=False):
    """Send a restart status message reliably without failing on deleted reply targets."""
    if not chat_id or not TgClient.bot:
        return None
    kwargs = {
        "chat_id": chat_id,
        "text": text,
        "parse_mode": ParseMode.HTML,
        "disable_web_page_preview": True,
        "disable_notification": disable_notification,
    }
    if reply_to_id:
        try:
            return await TgClient.bot.send_message(
                reply_to_message_id=reply_to_id,
                **kwargs,
            )
        except Exception as e:
            LOGGER.debug(f"Restart status reply failed ({e}); retrying without reply_to")
    try:
        return await TgClient.bot.send_message(**kwargs)
    except Exception as e:
        LOGGER.error(f"Restart status send failed for {chat_id}: {e}")
        return None


async def _run_cmd_with_kill(cmd, timeout=45.0, env=None):
    """Run a subprocess and terminate/kill it cleanly if it times out."""
    proc = await create_subprocess_exec(
        *cmd,
        stdout=PIPE,
        stderr=PIPE,
        env=env,
    )
    try:
        stdout, stderr = await wait_for(proc.communicate(), timeout=timeout)
        return (
            stdout.decode(errors="ignore").strip(),
            stderr.decode(errors="ignore").strip(),
            proc.returncode,
        )
    except Exception:
        try:
            proc.terminate()
            await wait_for(proc.wait(), timeout=2.0)
        except Exception:
            try:
                proc.kill()
                await wait_for(proc.wait(), timeout=2.0)
            except Exception:
                pass
        raise


def _cleanup_child_daemons():
    """Terminate lingering downloader/web helper processes without killing self or cloudflared."""
    my_pid = os.getpid()
    raw_names = [
        "gunicorn",
        BinConfig.ARIA2_NAME,
        BinConfig.QBIT_NAME,
        BinConfig.FFMPEG_NAME,
        BinConfig.RCLONE_NAME,
        BinConfig.SABNZBD_NAME,
        "java",
        "7z",
    ]
    targets = {os.path.basename(str(n)).strip().lower() for n in raw_names if str(n).strip()}
    if not targets:
        return

    matched_pids = []
    proc_root = "/proc"
    if os.path.isdir(proc_root):
        for entry in os.listdir(proc_root):
            if not entry.isdigit():
                continue
            pid = int(entry)
            if pid == my_pid or pid <= 1:
                continue
            try:
                with open(f"{proc_root}/{pid}/cmdline", "rb") as f:
                    raw = f.read()
                if not raw:
                    continue
                parts = [p.decode(errors="ignore") for p in raw.split(b"\x00") if p]
                if not parts:
                    continue
                cmdline_lower = " ".join(parts).lower()
                if "cloudflared" in cmdline_lower:
                    continue
                exe_name = os.path.basename(parts[0]).lower()
                is_match = exe_name in targets
                if not is_match and "gunicorn" in targets and "gunicorn" in cmdline_lower:
                    # Only match gunicorn running this bot's web server
                    is_match = "web.wserver" in cmdline_lower or "wserver:app" in cmdline_lower
                if is_match:
                    matched_pids.append(pid)
            except Exception:
                continue

    if not matched_pids:
        return

    for pid in matched_pids:
        try:
            os.kill(pid, signal.SIGTERM)
        except OSError:
            pass

    # Brief grace period so gunicorn/aria2/qbit release bound ports cleanly
    import time
    deadline = time.monotonic() + 1.5
    alive = set(matched_pids)
    while alive and time.monotonic() < deadline:
        for pid in list(alive):
            try:
                os.kill(pid, 0)
            except OSError:
                alive.discard(pid)
        if alive:
            time.sleep(0.1)

    for pid in alive:
        try:
            os.kill(pid, signal.SIGKILL)
        except OSError:
            pass


def _cancel_interval(obj):
    if obj and hasattr(obj, "cancel"):
        try:
            obj.cancel()
        except Exception as e:
            LOGGER.debug(f"Restart interval cancel skipped: {e}")


@new_task
async def restart_bot(_, message):
    """Show an explicit, safe confirmation before a soft, full, or update+restart."""
    args = (message.text or "").split()[1:]
    allowed = {"-s", "--soft", "-u", "--update"}
    unknown = [arg for arg in args if arg not in allowed]
    if unknown:
        from ..helper.telegram_helper.bot_commands import BotCommands
        _rcmd = (
            BotCommands.RestartCommand[0]
            if isinstance(BotCommands.RestartCommand, list)
            else BotCommands.RestartCommand
        )
        await send_message(
            message,
            f"<b>🔄 Restart Options</b>\n\n"
            f"<blockquote>"
            f"• <code>/{_rcmd}</code> — clean process restart\n"
            f"• <code>/{_rcmd} -s</code> — soft reload modules\n"
            f"• <code>/{_rcmd} -u</code> — run update.py &amp; restart"
            f"</blockquote>\n"
            f"Unknown option: <code>{escape(unknown[0])}</code>",
        )
        return

    if any(arg in ("-s", "--soft") for arg in args):
        mode = "soft"
        title = "Soft Module Reload"
        detail = (
            "Python modules will be reloaded in place. Active downloads may continue, "
            "and no packages or git files will be overwritten."
        )
    elif any(arg in ("-u", "--update") for arg in args):
        mode = "update"
        title = "Update & Full Restart"
        detail = (
            "The bot will save settings, stop daemons, run update.py (with timeout protection), "
            "and replace the running process cleanly."
        )
    else:
        mode = "hard"
        title = "Full Process Restart"
        detail = (
            "The bot will save settings, stop helper daemons cleanly, preserve your local code, "
            "and replace the running process in place."
        )

    buttons = button_build.ButtonMaker()
    buttons.data_button("✅ Confirm", f"botrestart confirm {mode}", style=ButtonStyle.SUCCESS)
    buttons.data_button("✖ Cancel", "botrestart cancel", style=ButtonStyle.DANGER)
    await send_message(
        message,
        f"<b>🔄 {title}</b>\n\n<blockquote>{detail}</blockquote>\nChoose an action below to continue.",
        buttons.build_menu(2),
    )


@new_task
async def restart_sessions(_, message):
    buttons = button_build.ButtonMaker()
    buttons.data_button("✅ Yes, Restart", "sessionrestart confirm", style=ButtonStyle.SUCCESS)
    buttons.data_button("✖ No, Cancel", "sessionrestart cancel", style=ButtonStyle.DANGER)
    button = buttons.build_menu(2)
    await send_message(
        message,
        "<b>🔄 Confirm User Sessions Restart</b>\n\n<blockquote>Are you sure you want to restart user account sessions?</blockquote>",
        button,
    )


def _restart_header(now, is_restart_chat=False):
    title = "Restart Completed Successfully!" if is_restart_chat else "Bot Process Restarted!"
    return (
        f"<b>🚀 {title}</b>\n\n"
        f"<blockquote>• <b>Date:</b> {now.strftime('%d/%m/%Y')}\n"
        f"• <b>Time:</b> {now.strftime('%I:%M:%S %p')}\n"
        f"• <b>TimeZone:</b> {Config.TIMEZONE}\n"
        f"• <b>Branch:</b> {Config.UPSTREAM_BRANCH}\n"
        f"• <b>Version:</b> {get_version()}</blockquote>"
    )


async def _send_msg(cid, msg):
    try:
        await TgClient.bot.send_message(
            chat_id=cid,
            text=msg,
            parse_mode=ParseMode.HTML,
            disable_web_page_preview=True,
            disable_notification=True,
        )
    except Exception as e:
        LOGGER.error(f"Restart notify failed for {cid}: {e}")


async def notify_owner_and_sudos(event_type="Started"):
    from .. import sudo_users
    recipients = set()
    if Config.OWNER_ID:
        try:
            recipients.add(int(Config.OWNER_ID))
        except (ValueError, TypeError):
            pass
    for uid in sudo_users:
        try:
            recipients.add(int(uid))
        except (ValueError, TypeError):
            pass

    if not recipients:
        return

    now = _now_tz()
    text = (
        f"<b>🤖 Bot Notification: {escape(str(event_type))}!</b>\n\n"
        f"<blockquote>• <b>Date:</b> {now.strftime('%d/%m/%Y')}\n"
        f"• <b>Time:</b> {now.strftime('%I:%M:%S %p')}\n"
        f"• <b>TimeZone:</b> {Config.TIMEZONE}\n"
        f"• <b>Branch:</b> {Config.UPSTREAM_BRANCH}\n"
        f"• <b>Version:</b> {get_version()}</blockquote>"
    )

    tasks = [_send_msg(uid, text) for uid in recipients]
    try:
        await wait_for(gather(*tasks, return_exceptions=True), timeout=8.0)
    except Exception as e:
        LOGGER.debug(f"Restart owner/sudo notification timed out: {e}")


async def restart_notification():
    is_restarted = await aiopath.isfile(".restartmsg")
    chat_id, msg_id = 0, 0
    if is_restarted:
        try:
            async with aiopen(".restartmsg", "r") as f:
                raw = await f.read()
            parts = raw.split()
            if len(parts) >= 2:
                chat_id, msg_id = int(parts[0]), int(parts[1])
        except Exception as e:
            LOGGER.warning(f"Could not read .restartmsg: {e}")
            chat_id, msg_id = 0, 0
        finally:
            try:
                await remove(".restartmsg")
            except Exception:
                pass

    now = _now_tz()

    if Config.DATABASE_URL and (Config.INC_TASK_NOTIFY or Config.INC_TASK_RESUME):
        if notifier_dict := await database.get_incomplete_tasks():
            try:
                if Config.INC_TASK_RESUME:
                    await _resume_tasks(notifier_dict)
                if Config.INC_TASK_NOTIFY:
                    await _notify_tasks(notifier_dict, chat_id, now)
            finally:
                await database.drop_incomplete_tasks()

    if is_restarted:
        done_text = _restart_header(now, is_restart_chat=True)
        edited = False
        if chat_id and msg_id:
            try:
                await TgClient.bot.edit_message_text(
                    chat_id=chat_id,
                    message_id=msg_id,
                    text=done_text,
                    parse_mode=ParseMode.HTML,
                    disable_web_page_preview=True,
                )
                edited = True
            except Exception as e:
                LOGGER.warning(f"Could not edit restart message ({chat_id}/{msg_id}): {e}")
        if not edited and chat_id:
            await _safe_send_restart_msg(chat_id, done_text, disable_notification=True)
        await notify_owner_and_sudos("Restarted Successfully")
    else:
        await notify_owner_and_sudos("Started Successfully")


async def _notify_tasks(notifier_dict, restart_chat_id, now):
    for cid, data in notifier_dict.items():
        is_restart_chat = cid == restart_chat_id
        header = _restart_header(now, is_restart_chat)
        msg = header + "\n\n<b>⚠️ Incomplete Tasks Detected:</b>"
        for tag, tasks in data.items():
            entry = f"\n<blockquote><b>User:</b> {tag}\n<b>Tasks:</b>"
            for index, task in enumerate(tasks, start=1):
                link = task.get("link", "")
                entry += f" {index}. <a href='{link}'>Link</a> |"
            entry += "</blockquote>"
            if len((msg + entry).encode()) > 4000:
                await _send_msg(cid, msg)
                msg = header
            msg += entry
        if msg:
            await _send_msg(cid, msg)


async def _resume_tasks(notifier_dict):
    for cid, data in notifier_dict.items():
        for tag, tasks in data.items():
            for task in tasks:
                command = task.get("command", "")
                user_id = task.get("user_id", 0)
                reply_to_msg_id = task.get("reply_to_msg_id", 0)
                dump_msg_id = task.get("dump_msg_id", 0)
                dump_chat = task.get("dump_chat", 0)
                if not command or not user_id:
                    continue
                try:
                    user = await TgClient.bot.get_users(user_id)
                except Exception as e:
                    LOGGER.warning(f"Resume: cannot get user {user_id}: {e}")
                    continue
                handler = resolve_command(command)
                if handler is None:
                    continue
                try:
                    msg = await TgClient.bot.send_message(
                        chat_id=cid,
                        text=command,
                        disable_notification=True,
                    )
                    msg.text = command
                    msg.from_user = user
                    if reply_to_msg_id:
                        try:
                            reply_msg = await TgClient.bot.get_messages(
                                chat_id=cid, message_ids=reply_to_msg_id
                            )
                            if reply_msg:
                                msg.reply_to_message = reply_msg
                        except Exception as e:
                            LOGGER.warning(
                                f"Resume: cannot fetch reply msg {reply_to_msg_id}: {e}"
                            )
                    if not msg.reply_to_message and dump_msg_id and dump_chat:
                        try:
                            dump_msg = await TgClient.bot.get_messages(
                                chat_id=dump_chat, message_ids=dump_msg_id
                            )
                            if dump_msg:
                                msg.reply_to_message = dump_msg
                        except Exception as e:
                            LOGGER.warning(
                                f"Resume: cannot fetch dump msg {dump_msg_id}: {e}"
                            )
                    await handler(TgClient.bot, msg)
                    await sleep(1)
                except Exception as e:
                    LOGGER.error(f"Resume: failed for '{command}' in {cid}: {e}")


@new_task
async def confirm_restart(_, query):
    if not await CustomFilters.sudo("", query):
        return await query.answer("Only Owner or Sudo users can confirm restart!", show_alert=True)
    data = (query.data or "").split()
    if len(data) < 2:
        return await query.answer("Invalid restart action.", show_alert=True)
    await query.answer()

    message = query.message
    if message is None:
        return
    chat_id = message.chat.id if message.chat else 0
    reply_to = message.reply_to_message
    reply_to_id = reply_to.id if reply_to else None

    if data[1] != "confirm":
        await delete_message(message)
        return

    if len(data) < 3 or data[2] not in ("soft", "hard", "update"):
        await delete_message(message)
        return await send_message(
            reply_to or message,
            "<blockquote>Invalid restart mode. Run /restart again.</blockquote>",
        )

    mode = data[2]
    await delete_message(message)

    if mode == "soft":
        intervals["stopAll"] = True
        restart_msg = await _safe_send_restart_msg(
            chat_id,
            "<b>🔄 Reloading bot modules...</b>\n\nPlease wait.",
            reply_to_id=reply_to_id,
        )
        await notify_owner_and_sudos("Soft Reloading")
        try:
            await _runtime_reload()
            result_text = (
                "<b>✅ Soft Reload Completed</b>\n\n"
                + _restart_header(_now_tz())
            )
            await notify_owner_and_sudos("Soft Reload Completed")
        except Exception:
            LOGGER.exception("Soft reload failed")
            result_text = (
                "<b>❌ Soft Reload Failed</b>\n\n"
                "<blockquote>The bot could not reload all modules. "
                "Check the bot logs; use <code>/restart</code> for a full process restart.</blockquote>"
            )
        finally:
            intervals["stopAll"] = False
        if restart_msg:
            try:
                await TgClient.bot.edit_message_text(
                    chat_id=restart_msg.chat.id,
                    message_id=restart_msg.id,
                    text=result_text,
                    parse_mode=ParseMode.HTML,
                    disable_web_page_preview=True,
                )
            except Exception as e:
                LOGGER.error(f"Could not update soft-reload status message: {e}")
        return

    # Full process restart ("hard" or "update")
    intervals["stopAll"] = True
    try:
        label = "Updating &amp; restarting bot process..." if mode == "update" else "Restarting bot process..."
        restart_message = await _safe_send_restart_msg(
            chat_id,
            f"<b>🔄 {label}</b>\n\nPlease wait.",
            reply_to_id=reply_to_id,
        )

        # Save .restartmsg immediately so even if shutdown hits an error, next boot edits it.
        if restart_message and getattr(restart_message, "chat", None) and getattr(restart_message, "id", None):
            try:
                async with aiopen(".restartmsg", "w") as f:
                    await f.write(f"{restart_message.chat.id}\n{restart_message.id}\n")
            except Exception:
                LOGGER.exception("Restart: could not save .restartmsg")

        await notify_owner_and_sudos(
            "Updating & Restarting" if mode == "update" else "Going to Shut Down / Restart"
        )

        # Persist every in-memory setting before replacing this process.
        try:
            from ..core.startup import save_settings

            await wait_for(save_settings(), timeout=10.0)
            await wait_for(database.disconnect(), timeout=5.0)
        except Exception:
            LOGGER.exception("Restart: database flush/close failed; continuing safely")

        _cancel_interval(intervals.get("qb"))
        _cancel_interval(intervals.get("jd"))
        _cancel_interval(intervals.get("nzb"))
        if st := intervals.get("status"):
            for intvl in list(st.values()):
                _cancel_interval(intvl)

        try:
            if scheduler.running:
                scheduler.shutdown(wait=False)
        except Exception:
            LOGGER.debug("Restart: scheduler shutdown skipped")

        # Cleanup external integrations with strict timeouts so restart can never hang.
        try:
            await wait_for(mega_cleanup(), timeout=5.0)
        except Exception:
            LOGGER.exception("Restart: Mega cleanup failed; continuing restart")

        sabnzbd_task = None
        jd_task = None
        try:
            if not Config.DISABLE_NZB and sabnzbd_client.LOGGED_IN:
                sabnzbd_task = gather(
                    sabnzbd_client.pause_all(),
                    sabnzbd_client.delete_job("all", True),
                    sabnzbd_client.purge_all(True),
                    sabnzbd_client.delete_history("all", delete_files=True),
                    return_exceptions=True,
                )
        except Exception:
            pass
        try:
            if not Config.DISABLE_JD and jdownloader.is_connected:
                jd_task = gather(
                    jdownloader.device.downloadcontroller.stop_downloads(),
                    jdownloader.device.linkgrabber.clear_list(),
                    jdownloader.device.downloads.cleanup(
                        "DELETE_ALL",
                        "REMOVE_LINKS_AND_DELETE_FILES",
                        "ALL",
                    ),
                    return_exceptions=True,
                )
        except Exception:
            pass

        try:
            await wait_for(TorrentManager.remove_all(), timeout=5.0)
        except Exception:
            pass
        try:
            await wait_for(TorrentManager.close_all(), timeout=5.0)
        except Exception:
            pass

        if sabnzbd_task is not None:
            try:
                await wait_for(sabnzbd_task, timeout=5.0)
            except Exception:
                pass
            try:
                await wait_for(sabnzbd_client.close(), timeout=3.0)
            except Exception:
                pass
        if jd_task is not None:
            try:
                await wait_for(jd_task, timeout=5.0)
            except Exception:
                pass
            try:
                await wait_for(jdownloader.close(), timeout=3.0)
            except Exception:
                pass

        try:
            await wait_for(TgClient.stop(), timeout=8.0)
        except Exception:
            LOGGER.exception("Restart: Telegram client shutdown failed; continuing restart")

        # Only run update.py when explicitly requested via /restart -u
        if mode == "update":
            try:
                upd_env = dict(os.environ)
                upd_env.setdefault("SKIP_PACKAGE_UPDATE", "1")
                _, upd_err, upd_rc = await _run_cmd_with_kill(
                    [executable, "update.py", "--skip-packages"],
                    timeout=60.0,
                    env=upd_env,
                )
                if upd_rc != 0:
                    LOGGER.warning(f"Restart: update.py exited with {upd_rc}: {upd_err[:300]}")
            except Exception:
                LOGGER.exception("Restart: update.py failed or timed out; continuing restart")

        # Stop lingering helper/web processes cleanly (excluding self and cloudflared)
        try:
            _cleanup_child_daemons()
        except Exception:
            LOGGER.exception("Restart: daemon cleanup failed; continuing restart")

        # Shut down thread pool only at the very end, right before exec
        try:
            THREAD_POOL.shutdown(wait=False, cancel_futures=True)
        except TypeError:
            THREAD_POOL.shutdown(wait=False)
        except Exception:
            LOGGER.exception("Restart: thread-pool shutdown failed; continuing restart")

        LOGGER.warning("Restart: replacing supervised process with %s -u -m bot", executable)
        sys.stdout.flush()
        sys.stderr.flush()
        osexecl(executable, executable, "-u", "-m", "bot")
    except Exception:
        LOGGER.exception("Restart: fatal error before exec; exiting so supervisor restarts")
        sys.stdout.flush()
        sys.stderr.flush()
        os._exit(1)


async def _runtime_reload():
    import sys as _sys

    modules_to_reload = [
        "bot.helper.ext_utils.bot_utils",
        "bot.helper.ext_utils.help_messages",
        "bot.helper.telegram_helper.message_utils",
        "bot.helper.telegram_helper.button_build",
        "bot.helper.telegram_helper.filters",
        "bot.helper.telegram_helper.bot_commands",
        "bot.modules.bot_settings",
        "bot.modules.plugin_manager",
        "bot.modules.cancel_task",
        "bot.modules.chat_permission",
        "bot.modules.clone",
        "bot.modules.exec",
        "bot.modules.file_selector",
        "bot.modules.force_start",
        "bot.modules.gd_count",
        "bot.modules.gd_delete",
        "bot.modules.gd_clean",
        "bot.modules.gd_search",
        "bot.modules.help",
        "bot.modules.images",
        "bot.modules.category_select",
        "bot.modules.broadcast",
        "bot.modules.mirror_leech",
        "bot.modules.restart",
        "bot.modules.rss",
        "bot.modules.search",
        "bot.modules.services",
        "bot.modules.shell",
        "bot.modules.stats",
        "bot.modules.status",
        "bot.modules.users_settings",
        "bot.modules.ytdlp",
        "bot.modules.gallery_dl",
        "bot.modules.leech_del",
        "bot.modules.nzb_search",
        "bot.helper.common",
        "bot.modules.join",
        "bot.modules.taskm",
        "bot.modules.tmv",
        "bot.modules.gensession",
    ]

    for mod_name in modules_to_reload:
        if mod_name in _sys.modules:
            try:
                reload_module(_sys.modules[mod_name])
            except Exception as e:
                LOGGER.error(f"Reload failed for {mod_name}: {e}")

    try:
        import bot.modules as _bm

        reload_module(_bm)
    except Exception as e:
        LOGGER.error(f"Reload failed for bot.modules: {e}")

    try:
        import bot.core.handlers as _bh

        reload_module(_bh)
    except Exception as e:
        LOGGER.error(f"Reload failed for bot.core.handlers: {e}")

    try:
        before = {g: len(hs) for g, hs in TgClient.bot.dispatcher.handlers.items()}
    except Exception:
        before = {}

    try:
        from bot.core.handlers import add_handlers

        await add_handlers()
    except Exception as e:
        LOGGER.error(f"Handler re-registration failed: {e}")
        return

    for group, old_count in before.items():
        if group in TgClient.bot.dispatcher.handlers:
            TgClient.bot.dispatcher.handlers[group] = TgClient.bot.dispatcher.handlers[
                group
            ][old_count:]

    # Re-attach restart_sessions_confirm so /restartses buttons keep working after soft reload.
    try:
        from pyrogram.filters import regex
        from pyrogram.handlers import CallbackQueryHandler
        import __main__ as _main

        _rsc = getattr(_main, "restart_sessions_confirm", None)
        if _rsc is not None:
            TgClient.bot.add_handler(
                CallbackQueryHandler(
                    _rsc,
                    filters=regex("^sessionrestart") & CustomFilters.sudo,
                )
            )
    except Exception as e:
        LOGGER.error(f"sessionrestart handler re-registration failed: {e}")

    try:
        from bot.core.plugin_manager import get_plugin_manager
        from bot.modules.plugin_manager import register_plugin_commands

        manager = get_plugin_manager()
        manager.bot = TgClient.bot
        register_plugin_commands()
        for rec in manager.list_plugins():
            rec.handlers = []
            rec.registered = False
            if rec.enabled:
                manager._attach(rec)
        from bot.core.handlers import register_bot_commands
        await register_bot_commands()
    except Exception as e:
        LOGGER.error(f"Plugin re-registration failed: {e}")
