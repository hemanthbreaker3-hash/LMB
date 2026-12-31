from aiofiles.os import remove, path as aiopath
from aiofiles import open as aiopen
from base64 import b64encode
from aiohttp.client_exceptions import ClientError
from asyncio import TimeoutError

from .... import task_dict_lock, task_dict, LOGGER
from ....core.config_manager import Config
from ....core.torrent_manager import TorrentManager, is_metadata, varno_name
from ...ext_utils.bot_utils import bt_selection_buttons
from ...ext_utils.task_manager import check_running_tasks
from ...mirror_leech_utils.status_utils.varno_status import VarnoStatus
from ...telegram_helper.message_utils import send_status_message, send_message


async def add_varno_download(listener, dpath, header, ratio, seed_time):
    is_torrent_input = (
        listener.link.startswith("magnet:")
        or listener.link.endswith(".torrent")
        or await aiopath.exists(listener.link)
    )
    if is_torrent_input:
        if Config.DISABLE_TORRENTS:
            await listener.on_download_error("Torrent and magnet downloads are disabled.")
            return
        # Varno handles high-speed HTTP/HTTPS/FTP/Metalink and excludes BitTorrent/DHT;
        # automatically route magnet links and .torrent files to qBittorrent.
        if await TorrentManager.ensure_qbit():
            from .qbit_download import add_qb_torrent
            LOGGER.info("Routing torrent/magnet task to qBittorrent (LAMBU handles HTTP/HTTPS/Metalink).")
            await add_qb_torrent(listener, dpath, ratio, seed_time)
            return
        await listener.on_download_error(
            "Torrent/magnet downloads require qBittorrent (LAMBU Engine handles HTTP/HTTPS/Metalink), "
            "but qBittorrent is not running."
        )
        return

    a2c_opt = {"dir": dpath}
    if listener.name:
        a2c_opt["out"] = listener.name
    if header:
        a2c_opt["header"] = header

    add_to_queue, event = await check_running_tasks(listener)
    if add_to_queue:
        a2c_opt["pause"] = "true"

    if TorrentManager.varno is None:
        try:
            await TorrentManager.initiate()
        except Exception as e:
            LOGGER.error(f"LAMBU Engine reconnect failed: {e}")
    if TorrentManager.varno is None:
        await listener.on_download_error("LAMBU download engine is not running. Please restart the bot.")
        return

    try:
        gid = await TorrentManager.varno.addUri(
            uris=[listener.link], options=a2c_opt
        )
        download = await TorrentManager.varno.tellStatus(gid)
    except (TimeoutError, ClientError, Exception) as e:
        LOGGER.info(f"LAMBU Download Error: {e}")
        await listener.on_download_error(f"{e}")
        return
    if download.get("errorMessage"):
        error = str(download["errorMessage"]).replace("<", " ").replace(">", " ")
        LOGGER.info(f"LAMBU Download Error: {error}")
        await TorrentManager.varno_remove(download)
        await listener.on_download_error(error)
        return
    if await aiopath.exists(listener.link):
        await remove(listener.link)

    name = varno_name(download)
    async with task_dict_lock:
        task_dict[listener.mid] = VarnoStatus(listener, gid, queued=add_to_queue)
    if add_to_queue:
        LOGGER.info(f"Added to Queue/Download: {name}. Gid: {gid}")
        if (
            (not listener.select or "bittorrent" not in download)
            and listener.multi <= 1
            and not listener.is_rss
        ):
            await send_status_message(listener.message)
    else:
        LOGGER.info(f"LAMBU Download started: {name}. Gid: {gid}")

    await listener.on_download_start()

    if (
        not add_to_queue
        and (not listener.select or not Config.BASE_URL)
        and listener.multi <= 1
        and not listener.is_rss
    ):
        await send_status_message(listener.message)
    elif listener.select and "bittorrent" in download and not is_metadata(download):
        if not add_to_queue:
            await TorrentManager.varno.forcePause(gid)
        SBUTTONS = bt_selection_buttons(gid, listener.message)
        msg = "<b>Download Paused!</b>\n\n<i>Select your files &amp; press <b>Done Selecting</b> to start.</i>"
        await send_message(listener.message, msg, SBUTTONS)

    if add_to_queue:
        await event.wait()
        if listener.is_cancelled:
            return
        async with task_dict_lock:
            task = task_dict[listener.mid]
            task.queued = False
            await task.update()
            new_gid = task.gid()

        await TorrentManager.varno.unpause(new_gid)
        LOGGER.info(f"Start Queued Download from LAMBU: {name}. Gid: {new_gid}")
