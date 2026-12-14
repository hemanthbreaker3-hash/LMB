from asyncio import sleep
from os import environ

from aiofiles import open as aiopen
from aiofiles.os import path as aiopath

from ... import LOGGER, bot_loop
from ...core.config_manager import Config


TUNNEL_URL_FILE = environ.get("TUNNEL_URL_FILE", "/data/tunnel_url.txt")


async def _read_tunnel_url():
    candidates = []
    for cand in (environ.get("TUNNEL_URL_FILE", ""), TUNNEL_URL_FILE, "/data/tunnel_url.txt", ".tunnel_url.txt"):
        if cand and cand not in candidates:
            candidates.append(cand)
    for cand in candidates:
        try:
            if not await aiopath.isfile(cand):
                continue
            async with aiopen(cand, "r") as f:
                url = (await f.read()).strip()
            if url.startswith(("https://", "http://")):
                return url
        except Exception as e:
            LOGGER.warning(f"tunnel_monitor: read failed ({cand}): {e}")
    return None


async def _tunnel_monitor_loop():
    LOGGER.info("tunnel_monitor: started")
    while True:
        try:
            url = await _read_tunnel_url()
            cur = (getattr(Config, "BASE_URL", "") or "").strip()
            can_update = (
                not cur
                or "trycloudflare.com" in cur
                or cur.startswith(("http://127.0.0.1", "http://localhost", "http://0.0.0.0"))
            )
            if url and can_update and cur != url:
                Config.BASE_URL = url
                await _persist_base_url(url)
                LOGGER.info(f"tunnel_monitor: BASE_URL = {url}")
        except Exception as e:
            LOGGER.error(f"tunnel_monitor: {e}")
        await sleep(5)


async def _persist_base_url(url: str):
    environ["BASE_URL"] = url
    if getattr(Config, "DATABASE_URL", ""):
        try:
            from .db_handler import database
            await database.update_config({"BASE_URL": url})
        except Exception as e:
            LOGGER.debug(f"tunnel_monitor: DB persist skipped: {e}")


async def apply_tunnel_url_once():
    url = await _read_tunnel_url()
    cur = (getattr(Config, "BASE_URL", "") or "").strip()
    if url and (
        not cur
        or "trycloudflare.com" in cur
        or cur.startswith(("http://127.0.0.1", "http://localhost", "http://0.0.0.0"))
    ):
        Config.BASE_URL = url
        await _persist_base_url(url)
        LOGGER.info(f"tunnel_monitor: initial BASE_URL = {url}")
    return url


def start_tunnel_monitor():
    bot_loop.create_task(_tunnel_monitor_loop())
    LOGGER.info("tunnel_monitor: background monitor started")
