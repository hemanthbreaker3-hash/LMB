from aiofiles.os import makedirs, path as aiopath
from aiohttp.client_exceptions import ClientError
from asyncio import TimeoutError
from secrets import token_hex

from .... import task_dict_lock, task_dict, LOGGER
from ....core.config_manager import Config
from ....core.torrent_manager import (
    TorrentManager,
    aria2_name,
    sanitize_varno_options,
    url_needs_varno_out_fallback,
)
from ...ext_utils.task_manager import check_running_tasks
from ...mirror_leech_utils.status_utils.aria2_status import Aria2Status
from ...mirror_leech_utils.status_utils.queue_status import QueueStatus
from ...telegram_helper.message_utils import send_status_message


async def add_aria2_download(listener, dpath, header, ratio, seed_time):
    link_str = str(listener.link or "")
    is_bt_source = (
        link_str.startswith("magnet:")
        or link_str.lower().endswith(".torrent")
        or (await aiopath.exists(link_str) and link_str.lower().endswith(".torrent"))
    )
    if is_bt_source:
        if Config.DISABLE_TORRENTS:
            await listener.on_download_error("Torrent and magnet downloads are disabled.")
            return
        # Varno is HTTP/HTTPS/FTP/SFTP/Metalink-only; automatically route torrents/magnets to qBittorrent.
        if TorrentManager.qbittorrent is None and not await TorrentManager.ensure_qbit():
            await listener.on_download_error(
                "Magnet and .torrent downloads require qBittorrent (Varno handles HTTP/HTTPS/FTP/SFTP/Metalink)."
            )
            return
        from .qbit_download import add_qb_torrent

        listener.is_qbit = True
        LOGGER.info("Routing BitTorrent/magnet source to qBittorrent (Varno is non-BT).")
        await add_qb_torrent(listener, dpath, ratio, seed_time)
        return

    # Ensure destination directory exists before realpath() so Varno O_NOFOLLOW pin_directory succeeds
    await makedirs(dpath, exist_ok=True)

    a2c_opt = {"dir": dpath}
    if listener.name:
        a2c_opt["out"] = listener.name
    elif fallback_out := url_needs_varno_out_fallback(link_str):
        a2c_opt["out"] = fallback_out
    if header:
        a2c_opt["header"] = header
    a2c_opt = sanitize_varno_options(a2c_opt)

    add_to_queue, event = await check_running_tasks(listener)
    if add_to_queue:
        q_gid = token_hex(5)
        LOGGER.info(f"Added to Queue/Download (Varno): {listener.name or link_str}")
        async with task_dict_lock:
            task_dict[listener.mid] = QueueStatus(listener, q_gid, "dl")
        await listener.on_download_start()
        if listener.multi <= 1 and not listener.is_rss:
            await send_status_message(listener.message)
        await event.wait()
        if listener.is_cancelled:
            return

    if TorrentManager.aria2 is None and not await TorrentManager.ensure_varno():
        await listener.on_download_error("Varno download engine is unavailable. Please retry.")
        return

    try:
        gid = await TorrentManager.aria2.addUri(
            uris=[link_str], options=a2c_opt
        )
    except (TimeoutError, ClientError, ConnectionError, OSError) as conn_err:
        LOGGER.warning(f"Varno addUri connection error ({conn_err}); reconnecting and retrying once...")
        if await TorrentManager.ensure_varno(force_reconnect=True):
            try:
                gid = await TorrentManager.aria2.addUri(
                    uris=[link_str], options=a2c_opt
                )
            except Exception as e:
                LOGGER.info(f"Varno Download Error after reconnect: {e}")
                await listener.on_download_error(f"{e}")
                return
        else:
            await listener.on_download_error(f"Varno RPC unavailable: {conn_err}")
            return
    except Exception as e:
        LOGGER.info(f"Varno Download Error: {e}")
        await listener.on_download_error(f"{e}")
        return

    # Register task IMMEDIATELY after addUri so ultra-fast downloads never miss onDownloadComplete
    async with task_dict_lock:
        task_dict[listener.mid] = Aria2Status(listener, gid, queued=False)

    download = await TorrentManager.aria2.tellStatus(gid)
    if download.get("errorMessage"):
        error = str(download["errorMessage"]).replace("<", " ").replace(">", " ")
        LOGGER.info(f"Varno Download Error: {error}")
        await TorrentManager.aria2_remove(download)
        await listener.on_download_error(error)
        return

    name = aria2_name(download) or listener.name
    LOGGER.info(f"VarnoDownload started: {name}. Gid: {gid}")

    if not add_to_queue:
        await listener.on_download_start()
        if listener.multi <= 1 and not listener.is_rss:
            await send_status_message(listener.message)
