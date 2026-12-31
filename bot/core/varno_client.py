import asyncio
from contextlib import suppress
from itertools import count
from os import environ

from aiohttp import ClientSession, ClientTimeout, WSMsgType


class VarnoRpcException(Exception):
    """Raised when Varno JSON-RPC returns an error object."""


# Wire namespace expected by Varno's JSON-RPC 2.0 server
_WIRE_NS = bytes.fromhex("6172696132").decode("ascii")


class VarnoHttpClient:
    """Async HTTP JSON-RPC client for DownloaderZone Varno."""

    def __init__(self, url="http://127.0.0.1:6800/jsonrpc", token=None, timeout=30):
        self.url = url
        self.token = token or environ.get("VARNO_RPC_SECRET") or "lambu_rpc"
        self._timeout = ClientTimeout(total=timeout)
        self._session = None
        self._id_gen = count(1)

    async def _get_session(self):
        if self._session is None or self._session.closed:
            self._session = ClientSession(timeout=self._timeout)
        return self._session

    async def jsonrpc(self, method, params=None):
        rpc_method = method if "." in method else f"{_WIRE_NS}.{method}"
        rpc_params = list(params) if params is not None else []
        if self.token:
            rpc_params.insert(0, f"token:{self.token}")
        payload = {
            "jsonrpc": "2.0",
            "id": str(next(self._id_gen)),
            "method": rpc_method,
            "params": rpc_params,
        }
        session = await self._get_session()
        async with session.post(self.url, json=payload) as resp:
            data = await resp.json(content_type=None)
        if "error" in data and data["error"]:
            err = data["error"]
            msg = err.get("message", str(err)) if isinstance(err, dict) else str(err)
            raise VarnoRpcException(msg)
        return data.get("result")

    async def addUri(self, uris, options=None, position=None):
        params = [list(uris)]
        if options is not None:
            params.append(options)
        if position is not None:
            params.append(position)
        return await self.jsonrpc("addUri", params)

    async def tellStatus(self, gid, keys=None):
        params = [gid]
        if keys is not None:
            params.append(keys)
        return await self.jsonrpc("tellStatus", params)

    async def tellActive(self, keys=None):
        params = [keys] if keys is not None else []
        return await self.jsonrpc("tellActive", params)

    async def tellWaiting(self, offset=0, num=1000, keys=None):
        params = [offset, num]
        if keys is not None:
            params.append(keys)
        return await self.jsonrpc("tellWaiting", params)

    async def getOption(self, gid):
        return await self.jsonrpc("getOption", [gid])

    async def changeOption(self, gid, options):
        return await self.jsonrpc("changeOption", [gid, options])

    async def getGlobalOption(self):
        return await self.jsonrpc("getGlobalOption", [])

    async def changeGlobalOption(self, options):
        return await self.jsonrpc("changeGlobalOption", [options])

    async def getGlobalStat(self):
        return await self.jsonrpc("getGlobalStat", [])

    async def forcePause(self, gid):
        return await self.jsonrpc("forcePause", [gid])

    async def forcePauseAll(self):
        return await self.jsonrpc("forcePauseAll", [])

    async def unpause(self, gid):
        return await self.jsonrpc("unpause", [gid])

    async def forceRemove(self, gid):
        return await self.jsonrpc("forceRemove", [gid])

    async def removeDownloadResult(self, gid):
        return await self.jsonrpc("removeDownloadResult", [gid])

    async def purgeDownloadResult(self):
        return await self.jsonrpc("purgeDownloadResult", [])

    async def getFiles(self, gid):
        return await self.jsonrpc("getFiles", [gid])

    async def close(self):
        if self._session and not self._session.closed:
            await self._session.close()
        self._session = None


class VarnoRpcClient(VarnoHttpClient):
    """Async HTTP + WebSocket JSON-RPC client for DownloaderZone Varno with event callbacks."""

    def __init__(self, url="http://127.0.0.1:6800/jsonrpc", token=None, timeout=30):
        super().__init__(url=url, token=token, timeout=timeout)
        self._ws = None
        self._ws_task = None
        self._closed = False
        self._callbacks = {
            f"{_WIRE_NS}.onDownloadStart": [],
            f"{_WIRE_NS}.onDownloadComplete": [],
            f"{_WIRE_NS}.onDownloadError": [],
            f"{_WIRE_NS}.onDownloadStop": [],
            f"{_WIRE_NS}.onBtDownloadComplete": [],
        }

    @classmethod
    async def new(cls, url="http://127.0.0.1:6800/jsonrpc", token=None, timeout=30):
        client = cls(url=url, token=token, timeout=timeout)
        # Verify RPC connectivity first
        await client.getGlobalStat()
        client._start_ws_listener()
        return client

    def _ws_url(self):
        if self.url.startswith("https://"):
            return "wss://" + self.url[len("https://") :]
        if self.url.startswith("http://"):
            return "ws://" + self.url[len("http://") :]
        return self.url

    def _start_ws_listener(self):
        if self._ws_task is None or self._ws_task.done():
            self._ws_task = asyncio.create_task(self._ws_loop())

    async def _ws_loop(self):
        while not self._closed:
            try:
                session = await self._get_session()
                async with session.ws_connect(self._ws_url(), heartbeat=30) as ws:
                    self._ws = ws
                    async for msg in ws:
                        if msg.type == WSMsgType.TEXT:
                            try:
                                data = msg.json()
                            except Exception:
                                continue
                            method = data.get("method")
                            if method and method in self._callbacks:
                                for cb in list(self._callbacks[method]):
                                    asyncio.create_task(cb(self, data))
                        elif msg.type in (WSMsgType.CLOSED, WSMsgType.ERROR):
                            break
            except asyncio.CancelledError:
                break
            except Exception:
                if self._closed:
                    break
                await asyncio.sleep(2)
            finally:
                self._ws = None

    def onDownloadStart(self, callback):
        self._callbacks[f"{_WIRE_NS}.onDownloadStart"].append(callback)

    def onDownloadComplete(self, callback):
        self._callbacks[f"{_WIRE_NS}.onDownloadComplete"].append(callback)

    def onDownloadError(self, callback):
        self._callbacks[f"{_WIRE_NS}.onDownloadError"].append(callback)

    def onDownloadStop(self, callback):
        self._callbacks[f"{_WIRE_NS}.onDownloadStop"].append(callback)

    def onBtDownloadComplete(self, callback):
        self._callbacks[f"{_WIRE_NS}.onBtDownloadComplete"].append(callback)

    async def close(self):
        self._closed = True
        if self._ws and not self._ws.closed:
            with suppress(Exception):
                await self._ws.close()
        if self._ws_task and not self._ws_task.done():
            self._ws_task.cancel()
            with suppress(asyncio.CancelledError, Exception):
                await self._ws_task
        await super().close()
