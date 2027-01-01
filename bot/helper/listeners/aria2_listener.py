from asyncio import sleep, TimeoutError
from contextlib import suppress
from aiohttp.client_exceptions import ClientError

from ... import LOGGER, intervals
from ...core.torrent_manager import TorrentManager, aria2_name
from ..ext_utils.status_utils import get_task_by_gid
from ..ext_utils.task_manager import stop_duplicate_check, limit_checker


async def _on_download_started(api, data):
    gid = data["params"][0]["gid"]
    if gid in TorrentManager.direct_gids:
        return
    download = {}
    with suppress(TimeoutError, ClientError, Exception):
        download = await api.tellStatus(gid)
    LOGGER.info(f"onDownloadStarted (Varno): {aria2_name(download)} - Gid: {gid}")
    await sleep(2)
    if gid in TorrentManager.direct_gids:
        return
    if task := await get_task_by_gid(gid):
        with suppress(TimeoutError, ClientError, Exception):
            download = await api.tellStatus(gid)
        task.listener.name = aria2_name(download) or task.listener.name
        msg, button = await stop_duplicate_check(task.listener)
        if msg:
            await TorrentManager.aria2_remove(download)
            await task.listener.on_download_error(msg, button)
            return

        if task.listener.select and not task.listener.files_selected:
            return

        task.listener.size = int(download.get("totalLength", "0"))
        mmsg = await limit_checker(task.listener)
        if mmsg:
            await TorrentManager.aria2_remove(download)
            await task.listener.on_download_error(mmsg, is_limit=True)
            return


async def _on_download_complete(api, data):
    gid = data["params"][0]["gid"]
    if gid in TorrentManager.direct_gids:
        return
    try:
        download = await api.tellStatus(gid)
    except (TimeoutError, ClientError, Exception) as e:
        if "not found" in str(e).lower():
            LOGGER.warning(
                f"onDownloadComplete: GID {gid} not found (already processed)"
            )
        else:
            LOGGER.error(f"onDownloadComplete: {e}")
        return

    LOGGER.info(f"onDownloadComplete (Varno): {aria2_name(download)} - Gid: {gid}")
    task = await get_task_by_gid(gid)
    if task is None:
        # Handle fast-complete race where WebSocket event arrives before task_dict registration
        await sleep(0.5)
        task = await get_task_by_gid(gid)
    if task:
        await task.listener.on_download_complete()
        if intervals["stopAll"]:
            return
        await TorrentManager.aria2_remove(download)


async def _on_download_stopped(_, data):
    gid = data["params"][0]["gid"]
    if gid in TorrentManager.direct_gids:
        return
    await sleep(4)
    if (task := await get_task_by_gid(gid)) and not task.listener.is_cancelled:
        await task.listener.on_download_error("Download stopped unexpectedly!")


async def _on_download_error(api, data):
    gid = data["params"][0]["gid"]
    if gid in TorrentManager.direct_gids:
        return
    await sleep(1)
    LOGGER.info(f"onDownloadError (Varno): {gid}")
    error = "None"
    with suppress(TimeoutError, ClientError, Exception):
        download = await api.tellStatus(gid)
        error = download.get("errorMessage", "") or (
            f"Varno error code {download.get('errorCode')}" if download.get("errorCode") else "Download failed"
        )
        LOGGER.info(f"Download Error: {error}")
    if task := await get_task_by_gid(gid):
        await task.listener.on_download_error(error)


def add_aria2_callbacks():
    TorrentManager.aria2.onDownloadComplete(_on_download_complete)
    TorrentManager.aria2.onDownloadError(_on_download_error)
    TorrentManager.aria2.onDownloadStart(_on_download_started)
    TorrentManager.aria2.onDownloadStop(_on_download_stopped)
