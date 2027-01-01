from asyncio import TimeoutError, create_subprocess_exec, create_subprocess_shell, gather, sleep, wait_for
from contextlib import suppress
from inspect import iscoroutinefunction
from pathlib import Path
from os import environ, getcwd
from os.path import realpath
import re
from time import time

from aioaria2 import Aria2WebsocketClient
from aiohttp import ClientError
from aioqbt.client import create_client
from tenacity import (
    retry,
    retry_if_exception_type,
    stop_after_attempt,
    wait_exponential,
)

from .. import LOGGER, aria2_options
from ..helper.ext_utils.bot_utils import derive_service_password
from .config_manager import BinConfig, Config

VARNO_PER_DOWNLOAD_OPTIONS = frozenset({
    "dir",
    "out",
    "checksum",
    "check-integrity",
    "header",
    "referer",
    "user-agent",
    "continue",
    "allow-overwrite",
    "auto-file-renaming",
    "split",
    "max-connection-per-server",
    "min-split-size",
    "piece-length",
    "max-download-limit",
    "max-tries",
    "retry-wait",
    "timeout",
    "select-file",
})

VARNO_GLOBAL_OPTIONS = VARNO_PER_DOWNLOAD_OPTIONS | frozenset({
    "max-concurrent-downloads",
    "max-overall-download-limit",
})

_VARNO_FORBIDDEN_HEADERS = frozenset({
    "range",
    "if-range",
    "if-match",
    "accept-encoding",
    "content-length",
    "transfer-encoding",
})


def varno_rpc_secret() -> str:
    """Return the shared loopback RPC secret for Varno (derived deterministically from BOT_TOKEN)."""
    secret = (environ.get("VARNO_RPC_SECRET") or "").strip()
    if not secret:
        secret_file = Path("/tmp/.varno_rpc_secret")
        if secret_file.is_file():
            with suppress(Exception):
                secret = secret_file.read_text(encoding="utf-8").strip()
    if not secret:
        secret = derive_service_password(
            (Config.BOT_TOKEN or "").split(":", 1)[0] or "0",
            "varno",
        )
    environ["VARNO_RPC_SECRET"] = secret
    return secret


def _clean_varno_headers(raw_header):
    items = raw_header if isinstance(raw_header, (list, tuple)) else [raw_header]
    cleaned = []
    for item in items:
        if not item:
            continue
        for line in str(item).replace("\r", "").split("\n"):
            line = line.strip()
            if not line or ":" not in line:
                continue
            hname = line.split(":", 1)[0].strip().lower()
            if hname in _VARNO_FORBIDDEN_HEADERS:
                continue
            cleaned.append(line)
    if not cleaned:
        return None
    return cleaned if len(cleaned) > 1 else cleaned[0]


_VARNO_RESERVED_STEMS = frozenset({
    "CON", "PRN", "AUX", "NUL", "CONIN$", "CONOUT$",
})
_VARNO_BIDI_RE = re.compile(r"[\x00-\x1f\x7f\u061c\u200e\u200f\u202a-\u202e\u2066-\u2069]")


def _resolve_no_symlink_dir(dir_str: str) -> str:
    """Resolve symlinks in dir path so Varno's O_NOFOLLOW pin_directory never hits ELOOP."""
    if not dir_str:
        return dir_str
    try:
        return realpath(dir_str)
    except Exception:
        return dir_str


def sanitize_varno_filename(name: str) -> str:
    """Sanitize a filename/relative path so it strictly passes Varno's input::clean_name()."""
    raw = str(name or "").replace("\\", "/")
    raw = _VARNO_BIDI_RE.sub("", raw)
    # Varno forbids ':' anywhere in out/name
    raw = raw.replace(":", " - ")
    parts = []
    for part in raw.split("/"):
        part = part.strip().rstrip(". ")
        if not part or part in (".", ".."):
            continue
        stem = part.split(".", 1)[0].rstrip().upper()
        is_dev = (
            stem in _VARNO_RESERVED_STEMS
            or (
                (stem.startswith("COM") or stem.startswith("LPT"))
                and len(stem) == 4
                and stem[3] in "0123456789¹²³"
            )
        )
        if is_dev:
            part = f"_{part}"
        parts.append(part)
    return "/".join(parts) if parts else "download.bin"


def url_needs_varno_out_fallback(url_str: str) -> str | None:
    """If the URL's decoded final path segment would be rejected by Varno clean_name(), return a safe out name."""
    from urllib.parse import unquote, urlsplit

    try:
        path = urlsplit(url_str).path or ""
    except Exception:
        return None
    seg = path.rsplit("/", 1)[-1]
    if not seg:
        return None
    decoded = unquote(seg)
    if (
        "/" in decoded
        or ":" in decoded
        or "\\" in decoded
        or decoded.endswith((".", " "))
        or bool(_VARNO_BIDI_RE.search(decoded))
    ):
        return sanitize_varno_filename(decoded)
    stem = decoded.split(".", 1)[0].rstrip().upper()
    if stem in _VARNO_RESERVED_STEMS or (
        (stem.startswith("COM") or stem.startswith("LPT"))
        and len(stem) == 4
        and stem[3] in "0123456789¹²³"
    ):
        return sanitize_varno_filename(decoded)
    return None


def sanitize_varno_options(opts: dict, *, global_scope: bool = False) -> dict:
    """Filter and normalize an options dict so Varno never rejects unsupported legacy aria2 keys."""
    allowed = VARNO_GLOBAL_OPTIONS if global_scope else VARNO_PER_DOWNLOAD_OPTIONS
    clean = {}
    for k, v in (opts or {}).items():
        if k not in allowed or v is None:
            continue
        if k == "header":
            hdr = _clean_varno_headers(v)
            if hdr:
                clean["header"] = hdr
            continue
        sval = str(v).strip()
        if not sval:
            continue
        if k == "dir":
            sval = _resolve_no_symlink_dir(sval)
        elif k == "out":
            sval = sanitize_varno_filename(sval)
        elif k in ("split", "max-connection-per-server", "max-concurrent-downloads"):
            try:
                num = max(1, min(128, int(sval)))
                sval = str(num)
            except ValueError:
                continue
        clean[k] = sval
    return clean


def wrap_with_retry(obj, max_retries=3):
    for attr_name in dir(obj):
        if attr_name.startswith("_"):
            continue

        attr = getattr(obj, attr_name)
        if iscoroutinefunction(attr):
            retry_policy = retry(
                stop=stop_after_attempt(max_retries),
                wait=wait_exponential(multiplier=1, min=1, max=5),
                retry=retry_if_exception_type(
                    (ClientError, TimeoutError, RuntimeError)
                ),
            )
            wrapped = retry_policy(attr)
            setattr(obj, attr_name, wrapped)
    return obj


def _qbit_password():
    return derive_service_password(
        (Config.BOT_TOKEN or "").split(":", 1)[0] or "0",
        "qbit",
    )


async def _connect_aria2(retries=30, delay=1):
    """Wait for the local Varno RPC daemon and authenticate the WebSocket stream."""
    from aioaria2.exceptions import Aria2rpcException

    secret = varno_rpc_secret()
    last_error = None
    for attempt in range(retries):
        client = None
        try:
            # Use IPv4 explicitly; Varno binds loopback 127.0.0.1:6800.
            client = await Aria2WebsocketClient.new(
                "http://127.0.0.1:6800/jsonrpc",
                token=secret,
            )
            # Authenticate WebSocket immediately (Varno requires auth within 15s to subscribe to events).
            ver = await client.getVersion()
            LOGGER.info(f"Connected to Varno RPC v{ver.get('version', 'unknown')}")
            return client
        except (Aria2rpcException, ClientError, OSError, TimeoutError, Exception) as exc:
            last_error = exc
            if client is not None:
                with suppress(Exception):
                    await client.close()
            if attempt + 1 < retries:
                await sleep(min(delay * (attempt + 1), 5))

    raise RuntimeError(
        "Unable to connect to Varno RPC at 127.0.0.1:6800 after "
        f"{retries} attempts. Check that varno is installed and setpkgs.sh "
        f"started it successfully. Last error: {last_error}"
    ) from last_error


_connect_varno = _connect_aria2


async def _connect_qbit(retries=15, delay=1):
    """Wait for local qBittorrent WebUI on 127.0.0.1:8090 instead of failing on startup race."""
    last_error = None
    for attempt in range(retries):
        try:
            client = await create_client("http://127.0.0.1:8090/api/v2/")
            return wrap_with_retry(client)
        except Exception as exc:
            last_error = exc
            if attempt + 1 < retries:
                await sleep(min(delay * (attempt + 1), 3))
    raise RuntimeError(
        f"Unable to connect to qBittorrent WebUI at 127.0.0.1:8090 after {retries} attempts: {last_error}"
    ) from last_error


class TorrentManager:
    aria2 = None
    qbittorrent = None
    direct_gids = set()
    _qbit_process = None
    _last_qbit_restart = 0
    _last_varno_restart = 0
    _restart_debounce = 60

    @classmethod
    async def _auth_qbit(cls):
        if cls.qbittorrent is None:
            return False
        pwd = _qbit_password()
        try:
            await cls.qbittorrent.auth.login("admin", pwd)
            return True
        except Exception:
            return False

    @classmethod
    async def initiate(cls):
        if cls.aria2:
            return
        try:
            cls.aria2 = await _connect_aria2()
            LOGGER.info("Varno initialized successfully.")

            if Config.DISABLE_TORRENTS:
                LOGGER.info("Torrents are disabled.")
                return

            qbit_profile = Path(getcwd()) / "configs" / "qbittorrent"
            (qbit_profile / "qBittorrent" / "config").mkdir(parents=True, exist_ok=True)
            cls._qbit_process = await create_subprocess_exec(
                BinConfig.QBIT_NAME,
                "-d",
                "--confirm-legal-notice",
                "--webui-port=8090",
                f"--profile={qbit_profile}",
            )
            await sleep(2)
            try:
                cls.qbittorrent = await _connect_qbit()
                await cls._auth_qbit()
                LOGGER.info("qBittorrent started on 127.0.0.1:8090!")
            except Exception as qb_err:
                LOGGER.warning(f"qBittorrent WebUI not ready on startup ({qb_err}); continuing without qBittorrent.")
                cls.qbittorrent = None

        except Exception as e:
            LOGGER.error(f"Error during initialization: {e}")
            await cls.close_all()
            raise

    @classmethod
    async def close_all(cls):
        close_tasks = []
        if cls.aria2:
            close_tasks.append(cls.aria2.close())
            cls.aria2 = None
        if cls.qbittorrent:
            close_tasks.append(cls.qbittorrent.close())
            cls.qbittorrent = None
        if close_tasks:
            await gather(*close_tasks)

    @classmethod
    async def ensure_varno(cls, *, force_reconnect: bool = False):
        """Verify Varno RPC WebSocket is alive; auto-reconnect or restart Varno daemon if dropped."""
        if cls.aria2 is not None and not force_reconnect:
            try:
                await wait_for(cls.aria2.getVersion(), timeout=3)
                return True
            except Exception as exc:
                LOGGER.warning(f"Varno RPC health-check failed ({exc}); reconnecting...")
        return await cls._reconnect_varno()

    @classmethod
    async def _reconnect_varno(cls):
        now = time()
        if cls.aria2 is not None:
            with suppress(Exception):
                await cls.aria2.close()
            cls.aria2 = None

        # First try reconnecting to an already-running Varno daemon
        try:
            cls.aria2 = await _connect_aria2(retries=3, delay=1)
        except Exception:
            if now - cls._last_varno_restart < 15:
                return False
            cls._last_varno_restart = now
            LOGGER.warning("Varno daemon unreachable on 127.0.0.1:6800; restarting via setpkgs.sh...")
            try:
                import shutil
                from .cpu import service_cores

                environ["VARNO_RPC_SECRET"] = varno_rpc_secret()
                varno_bin = shutil.which(BinConfig.ARIA2_NAME) or "/usr/local/bin/varno"
                proc = await create_subprocess_shell(
                    f'chmod +x setpkgs.sh && ./setpkgs.sh {varno_bin} "{service_cores()}" {Config.CPU_LIMIT}'
                )
                await wait_for(proc.wait(), timeout=45)
                cls.aria2 = await _connect_aria2(retries=10, delay=1)
            except Exception as exc:
                LOGGER.error(f"Failed to restart/reconnect Varno daemon: {exc}")
                return False

        # Re-bind WebSocket event callbacks and re-apply global options
        with suppress(Exception):
            from ..helper.listeners.aria2_listener import add_aria2_callbacks
            add_aria2_callbacks()
        if aria2_options:
            clean_opts = sanitize_varno_options(aria2_options, global_scope=True)
            if clean_opts:
                with suppress(Exception):
                    await cls.aria2.changeGlobalOption(clean_opts)
        LOGGER.info("Varno RPC WebSocket reconnected and callbacks restored.")
        return True

    @classmethod
    async def ensure_qbit(cls):
        if cls.qbittorrent is None:
            return await cls._start_qbit()
        try:
            await cls.qbittorrent.app.version()
            return True
        except Exception:
            return await cls._start_qbit()

    @classmethod
    async def _start_qbit(cls):
        now = time()
        if now - cls._last_qbit_restart < cls._restart_debounce:
            return False
        cls._last_qbit_restart = now
        LOGGER.info("(Re)starting qBittorrent...")
        try:
            if cls.qbittorrent:
                try:
                    await cls.qbittorrent.close()
                except Exception:
                    pass
                cls.qbittorrent = None
            qbit_profile = Path(getcwd()) / "configs" / "qbittorrent"
            (qbit_profile / "qBittorrent" / "config").mkdir(parents=True, exist_ok=True)
            cls._qbit_process = await create_subprocess_exec(
                BinConfig.QBIT_NAME,
                "-d",
                "--confirm-legal-notice",
                "--webui-port=8090",
                f"--profile={qbit_profile}",
            )
            await sleep(2)
            cls.qbittorrent = await _connect_qbit()
            await cls._auth_qbit()
            LOGGER.info("qBittorrent (re)started successfully")
            return True
        except Exception as e:
            LOGGER.error(f"Failed to (re)start qBittorrent: {e}")
            return False

    @classmethod
    async def aria2_remove(cls, download):
        if not download:
            return
        gid = download.get("gid", "")
        cls.direct_gids.discard(gid)
        if not cls.aria2 or not gid:
            return
        if download.get("status", "") in ["active", "paused", "waiting"]:
            with suppress(Exception):
                await cls.aria2.forceRemove(gid)
        else:
            with suppress(Exception):
                await cls.aria2.removeDownloadResult(gid)

    @classmethod
    async def remove_all(cls):
        await cls.pause_all()
        purge_tasks = []
        if cls.qbittorrent:
            purge_tasks.append(cls.qbittorrent.torrents.delete("all", False))
        if cls.aria2:
            purge_tasks.append(cls.aria2.purgeDownloadResult())
        if purge_tasks:
            with suppress(Exception):
                await gather(*purge_tasks, return_exceptions=True)
        if cls.aria2:
            downloads = []
            with suppress(Exception):
                results = await gather(cls.aria2.tellActive(), cls.aria2.tellWaiting(0, 1000))
                for res in results:
                    downloads.extend(res)
            tasks = [
                cls.aria2.forceRemove(download.get("gid"))
                for download in downloads
                if download.get("gid")
            ]
            if tasks:
                with suppress(Exception):
                    await gather(*tasks, return_exceptions=True)
        cls.direct_gids.clear()

    @classmethod
    async def overall_speed(cls):
        download_speed = 0
        upload_speed = 0
        if cls.aria2:
            with suppress(Exception):
                aria2_speed = await cls.aria2.getGlobalStat()
                download_speed += int(aria2_speed.get("downloadSpeed", "0"))
                upload_speed += int(aria2_speed.get("uploadSpeed", "0"))

        if cls.qbittorrent:
            with suppress(Exception):
                qb_speed = await cls.qbittorrent.transfer.info()
                download_speed += qb_speed.dl_info_speed
                upload_speed += qb_speed.up_info_speed

        return download_speed, upload_speed

    @classmethod
    async def pause_all(cls):
        pause_tasks = []
        if cls.aria2:
            pause_tasks.append(cls.aria2.forcePauseAll())
        if cls.qbittorrent:
            pause_tasks.append(cls.qbittorrent.torrents.stop("all"))
        if pause_tasks:
            with suppress(Exception):
                await gather(*pause_tasks, return_exceptions=True)

    @classmethod
    async def change_aria2_option(cls, key, value):
        if key not in VARNO_GLOBAL_OPTIONS:
            LOGGER.info(f"Skipping unsupported Varno option: {key}")
            return
        if not cls.aria2 and not await cls.ensure_varno():
            return
        sanitized = sanitize_varno_options({key: value}, global_scope=True)
        if not sanitized:
            return
        if key in VARNO_PER_DOWNLOAD_OPTIONS:
            downloads = []
            results = await gather(cls.aria2.tellActive(), cls.aria2.tellWaiting(0, 1000))
            for res in results:
                downloads.extend(res)
            # Varno only allows changeOption on paused/waiting downloads; skip active ones cleanly.
            tasks = [
                cls.aria2.changeOption(download.get("gid"), sanitized)
                for download in downloads
                if download.get("status", "") in ("paused", "waiting")
            ]
            if tasks:
                with suppress(Exception):
                    await gather(*tasks, return_exceptions=True)
        if key not in ["checksum", "index-out", "out", "pause", "select-file"]:
            await cls.aria2.changeGlobalOption(sanitized)
            aria2_options[key] = sanitized[key]


def aria2_name(download_info):
    if "bittorrent" in download_info and download_info["bittorrent"].get("info"):
        return download_info["bittorrent"]["info"]["name"]
    elif download_info.get("files"):
        if download_info["files"][0]["path"].startswith("[METADATA]"):
            return download_info["files"][0]["path"]
        file_path = download_info["files"][0]["path"]
        dir_path = download_info["dir"]
        if file_path.startswith(dir_path):
            parts = Path(file_path[len(dir_path) + 1 :]).parts
            return parts[0] if parts else Path(file_path).name
        else:
            return Path(file_path).name if file_path else ""
    else:
        return ""


def is_metadata(download_info):
    return any(
        f["path"].startswith("[METADATA]") for f in download_info.get("files", [])
    )
