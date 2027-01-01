from aiofiles.os import makedirs
from asyncio import sleep, TimeoutError
from time import time
from aiohttp.client_exceptions import ClientError

from ... import LOGGER
from ...core.torrent_manager import (
    TorrentManager,
    aria2_name,
    sanitize_varno_options,
)


class DirectListener:
    def __init__(self, path, listener, a2c_opt):
        self.listener = listener
        self._path = path
        self._a2c_opt = a2c_opt
        self._proc_bytes = 0
        self._failed = 0
        self._start_time = time()
        self.download_task = None
        self.name = self.listener.name

    @property
    def processed_bytes(self):
        if self.download_task:
            return self._proc_bytes + int(
                self.download_task.get("completedLength", "0")
            )
        return self._proc_bytes

    @property
    def speed(self):
        if self.download_task and (
            speed := int(self.download_task.get("downloadSpeed", "0"))
        ):
            return speed
        return self.processed_bytes / max(time() - self._start_time, 1)

    async def download(self, contents):
        self.is_downloading = True
        if TorrentManager.aria2 is None and not await TorrentManager.ensure_varno():
            await self.listener.on_download_error("Varno download engine is unavailable.")
            return

        for content in contents:
            if self.listener.is_cancelled:
                break
            target_dir = f"{self._path}/{content['path']}" if content.get("path") else self._path
            await makedirs(target_dir, exist_ok=True)

            item_opt = dict(self._a2c_opt)
            item_opt["dir"] = target_dir
            filename = content["filename"]
            item_opt["out"] = filename
            clean_opt = sanitize_varno_options(item_opt)
            gid = None
            try:
                gid = await TorrentManager.aria2.addUri(
                    uris=[content["url"]], options=clean_opt, position=0
                )
                TorrentManager.direct_gids.add(gid)
            except (TimeoutError, ClientError, ConnectionError, OSError) as conn_err:
                if await TorrentManager.ensure_varno(force_reconnect=True):
                    try:
                        gid = await TorrentManager.aria2.addUri(
                            uris=[content["url"]], options=clean_opt, position=0
                        )
                        TorrentManager.direct_gids.add(gid)
                    except Exception as e:
                        self._failed += 1
                        LOGGER.error(f"Unable to download {filename} due to: {e}")
                        continue
                else:
                    self._failed += 1
                    LOGGER.error(f"Unable to download {filename} due to: {conn_err}")
                    continue
            except Exception as e:
                self._failed += 1
                LOGGER.error(f"Unable to download {filename} due to: {e}")
                continue

            try:
                self.download_task = await TorrentManager.aria2.tellStatus(gid)
                while True:
                    if self.listener.is_cancelled:
                        if self.download_task:
                            await TorrentManager.aria2_remove(self.download_task)
                        break
                    self.download_task = await TorrentManager.aria2.tellStatus(gid)
                    status = self.download_task.get("status", "")
                    if error_message := self.download_task.get("errorMessage"):
                        self._failed += 1
                        LOGGER.error(
                            f"Unable to download {aria2_name(self.download_task) or filename} due to: {error_message}"
                        )
                        await TorrentManager.aria2_remove(self.download_task)
                        break
                    elif status == "complete":
                        self._proc_bytes += int(self.download_task.get("totalLength", "0"))
                        await TorrentManager.aria2_remove(self.download_task)
                        break
                    elif status in ("error", "removed"):
                        self._failed += 1
                        LOGGER.error(
                            f"Unable to download {aria2_name(self.download_task) or filename}: status={status}"
                        )
                        await TorrentManager.aria2_remove(self.download_task)
                        break
                    await sleep(1)
            finally:
                if gid:
                    TorrentManager.direct_gids.discard(gid)
                self.download_task = None
        if self.listener.is_cancelled:
            return
        if self._failed == len(contents):
            await self.listener.on_download_error("All files are failed to download!")
            return
        await self.listener.on_download_complete()
        return

    async def cancel_task(self):
        self.listener.is_cancelled = True
        LOGGER.info(f"Cancelling Download: {self.listener.name}")
        await self.listener.on_download_error("Download Cancelled by User!")
        if self.download_task:
            await TorrentManager.aria2_remove(self.download_task)
