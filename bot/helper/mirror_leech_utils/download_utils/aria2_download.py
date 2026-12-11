from aiofiles.os import remove, path as aiopath
from aiofiles import open as aiopen
from base64 import b64encode
from aiohttp import ClientSession, ClientTimeout
from aiohttp.client_exceptions import ClientConnectorError, ClientError, InvalidURL
from asyncio import TimeoutError

from .... import task_dict_lock, task_dict, LOGGER
from ....core.config_manager import Config
from ....core.torrent_manager import TorrentManager, is_metadata, aria2_name
from ...ext_utils.bot_utils import bt_selection_buttons
from ...ext_utils.task_manager import check_running_tasks
from ...mirror_leech_utils.status_utils.aria2_status import Aria2Status
from ...telegram_helper.message_utils import send_status_message, send_message


def _parse_header_dict(header):
    req_headers = {"User-Agent": "Mozilla/5.0"}
    if not header:
        return req_headers
    items = header if isinstance(header, (list, tuple)) else str(header).split("|")
    for raw in items:
        line = str(raw).strip()
        if ":" in line:
            k, v = line.split(":", 1)
            if k.strip():
                req_headers[k.strip()] = v.strip()
    return req_headers


async def _preflight_http_check(url, header):
    if not isinstance(url, str) or not url.startswith(("http://", "https://")):
        return None
    if url.split("?", 1)[0].lower().endswith(".torrent"):
        return None
    req_headers = _parse_header_dict(header)
    timeout = ClientTimeout(total=12, connect=8, sock_connect=8, sock_read=8)
    try:
        async with ClientSession(timeout=timeout) as session:
            async with session.get(url, headers=req_headers, allow_redirects=True) as resp:
                if resp.status >= 400:
                    reason = (resp.reason or "").strip()
                    detail = f"HTTP {resp.status} ({reason})" if reason else f"HTTP {resp.status}"
                    return f"Link is not working: {detail}"
    except InvalidURL:
        return "Link is not working: Invalid URL"
    except ClientConnectorError as e:
        return f"Link is not working: Connection failed ({e})"
    except TimeoutError:
        return None
    except ClientError as e:
        return f"Link is not working: {e}"
    except Exception:
        return None
    return None


async def add_aria2_download(listener, dpath, header, ratio, seed_time):
    if Config.DISABLE_TORRENTS and (
        listener.link.startswith("magnet:") or listener.link.endswith(".torrent")
    ):
        await listener.on_download_error("Torrent and magnet downloads are disabled.")
        return
    a2c_opt = {
        "dir": dpath,
        "split": "16",
        "max-connection-per-server": "16",
        "min-split-size": "1M",
        "auto-file-renaming": "false",
        "piece-length": "1M",
        "disk-cache": "512M",
        "file-allocation": "none",
        "continue": "true",
        "max-tries": "5",
        "retry-wait": "3",
        "connect-timeout": "20",
        "timeout": "60",
        "max-file-not-found": "3",
        "stream-piece-selector": "geom",
    }
    if listener.name:
        a2c_opt["out"] = listener.name
    if header:
        a2c_opt["header"] = header
    if ratio:
        a2c_opt["seed-ratio"] = ratio
    if seed_time:
        a2c_opt["seed-time"] = seed_time
    if TORRENT_TIMEOUT := Config.TORRENT_TIMEOUT:
        a2c_opt["bt-stop-timeout"] = f"{TORRENT_TIMEOUT}"

    if preflight_err := await _preflight_http_check(listener.link, header):
        LOGGER.info(f"Preflight HTTP check failed for {listener.link}: {preflight_err}")
        await listener.on_download_error(preflight_err)
        return

    add_to_queue, event = await check_running_tasks(listener)
    if add_to_queue:
        if listener.link.startswith("magnet:"):
            a2c_opt["pause-metadata"] = "true"
        else:
            a2c_opt["pause"] = "true"

    try:
        if await aiopath.exists(listener.link):
            async with aiopen(listener.link, "rb") as tf:
                torrent = await tf.read()
            encoded = b64encode(torrent).decode()
            params = [encoded, [], a2c_opt]
            gid = await TorrentManager.aria2.jsonrpc("addTorrent", params)
            """gid = await TorrentManager.aria2.add_torrent(path=listener.link, options=a2c_opt)"""
        else:
            gid = await TorrentManager.aria2.addUri(
                uris=[listener.link], options=a2c_opt
            )
    except (TimeoutError, ClientError, Exception) as e:
        LOGGER.info(f"Aria2c Download Error: {e}")
        await listener.on_download_error(f"{e}")
        return
    download = await TorrentManager.aria2.tellStatus(gid)
    if download.get("errorMessage"):
        error = str(download["errorMessage"]).replace("<", " ").replace(">", " ")
        LOGGER.info(f"Aria2c Download Error: {error}")
        await TorrentManager.aria2_remove(download)
        await listener.on_download_error(error)
        return
    if await aiopath.exists(listener.link):
        await remove(listener.link)

    name = aria2_name(download)
    async with task_dict_lock:
        task_dict[listener.mid] = Aria2Status(listener, gid, queued=add_to_queue)
    if add_to_queue:
        LOGGER.info(f"Added to Queue/Download: {name}. Gid: {gid}")
        if (
            (not listener.select or "bittorrent" not in download)
            and listener.multi <= 1
            and not listener.is_rss
        ):
            await send_status_message(listener.message)
    else:
        LOGGER.info(f"Aria2Download started: {name}. Gid: {gid}")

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
            await TorrentManager.aria2.forcePause(gid)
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

        await TorrentManager.aria2.unpause(new_gid)
        LOGGER.info(f"Start Queued Download from Aria2c: {name}. Gid: {new_gid}")
