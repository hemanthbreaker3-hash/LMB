import os
import re
import time
from pathlib import Path
from ast import literal_eval
from cbgram import Client
from pyrogram import enums
from pyrogram.errors import FloodWait, PeerIdInvalid, ChannelInvalid
from ..helper.ext_utils.flood_guard import note_floodwait, wait_if_needed
from asyncio import Lock, gather, sleep
from hashlib import sha256
from inspect import signature
from contextlib import suppress

from .. import LOGGER, bot_loop
from .config_manager import Config

# Pyrogram's file-backed SQLite sessions must live in a real, writable path.
# The old VPS path (/usr/src/app) exists in some containers but not on Ubuntu VPS.
SESSION_STORAGE_DIR = Path(
    os.environ.get("CBGRAM_SESSION_DIR") or os.environ.get("WZGRAM_SESSION_DIR") or str(Path(__file__).resolve().parents[2] / ".sessions")
).expanduser().resolve()
SESSION_STORAGE_DIR.mkdir(parents=True, exist_ok=True)
try:
    SESSION_STORAGE_DIR.chmod(0o700)
except OSError:
    pass

# cbgram + cbcrypto Rust performance defaults (https://cbgram.pages.dev/).
# CBGRAM_RUST_CORE=1 routes MTProto crypto (AES-IGE/AES-CTR) and file
# transfers (save_file / download_media) through compiled Rust cbcrypto.
# CBGRAM_UVLOOP=1 enables uvloop on Linux and macOS.
os.environ.setdefault("CBGRAM_RUST_CORE", "1")
os.environ.setdefault("CBGRAM_RUST_AUTH", "1")
os.environ.setdefault("CBGRAM_UVLOOP", "1")
os.environ.setdefault("CBGRAM_NATIVE_TL", "1")
os.environ.setdefault("CBGRAM_PIPELINE", "1")
os.environ.setdefault("CBGRAM_PIPELINE_CONNS", "8")
os.environ.setdefault("CBGRAM_PIPELINE_SOCKETS", "8")
os.environ.setdefault("CBGRAM_PIPELINE_THREADS", "8")
os.environ.setdefault("CBGRAM_PIPELINE_PREFETCH", "32")
os.environ.setdefault("CBGRAM_PIPELINE_BLOCK_MIB", "4")
os.environ.setdefault("CBGRAM_DL_PARALLEL", "1")
os.environ.setdefault("CBGRAM_DL_ADAPTIVE", "1")
os.environ.setdefault("CBGRAM_WARM_DCS", "1")
os.environ.setdefault("CBGRAM_SLOW_START", "1")
os.environ.setdefault("CBGRAM_SOCKET_BUFFER", "4194304")
os.environ.setdefault("CBCRYPTO_MAX_SOCKETS", "16")
os.environ.setdefault("CBCRYPTO_MIN_CONNS", "8")
# Max-throughput Telegram MTProto defaults for cbgram>=3.1.11 + cbcrypto>=0.8.4 Rust core:
os.environ.setdefault("CBGRAM_MAX_CONCURRENT", "32")
os.environ.setdefault("CBGRAM_WORKERS", "64")
os.environ.setdefault("CBGRAM_UPLOAD_WORKERS_BOT", "8")
os.environ.setdefault("CBGRAM_UPLOAD_WORKERS_USER", "12")
os.environ.setdefault("CBGRAM_UPLOAD_WORKERS_PREMIUM", "16")
os.environ.setdefault("CBGRAM_UPLOAD_POOL_BOT", "4")
os.environ.setdefault("CBGRAM_UPLOAD_POOL_USER", "8")
os.environ.setdefault("CBGRAM_UPLOAD_POOL_PREMIUM", "12")
os.environ.setdefault("CBGRAM_DL_WORKERS_BOT", "8")
os.environ.setdefault("CBGRAM_DL_WORKERS_USER", "12")
os.environ.setdefault("CBGRAM_DL_WORKERS_PREMIUM", "16")
os.environ.setdefault("CBGRAM_DL_POOL_BOT", "4")
os.environ.setdefault("CBGRAM_DL_POOL_USER", "8")
os.environ.setdefault("CBGRAM_DL_POOL_PREMIUM", "12")

_DB_PARTITION_SALT = b"wzmlx_v3_db_partition_salt"

#  MiB = 2_097_152_000 bytes  (~2.00 GB)
#   Premium           : 4000 MiB = 4_194_304_000 bytes  (~4.00 GB)
# Using decimal 4_000_000_000 caused ~3.8 GiB files to split into
# 3.73 GB + ~80 MB remainder. 4000 MiB keeps them as ONE file.
TELEGRAM_PREMIUM_MAX_BYTES = 4_194_304_000   # 4000 MiB — Telegram Premium max
PREMIUM_PART_BYTES = 4_194_304_000           # split size when Premium session is active
BOT_MAX_BYTES = 2_097_152_000                # 2000 MiB — bot / non-premium max
PREMIUM_MAX_BYTES = TELEGRAM_PREMIUM_MAX_BYTES
PREMIUM_CHUNK_BYTES = PREMIUM_PART_BYTES


def db_partition_id(bot_id):
    raw = sha256(_DB_PARTITION_SALT + str(bot_id).encode("utf-8")).hexdigest()
    return f"p_{raw[:24]}"


class TgClient:
    _lock = Lock()
    _hlock = Lock()
    _ulock = Lock()
    _slock = Lock()

    bot = None
    user = None
    helper_bots = {}
    helper_loads = {}
    helper_users = {}
    helper_user_loads = {}
    stream_bots = {}
    stream_loads = {}
    user_bots = {}
    personal_users = {}
    _verified_peers = set()
    _personal_locks = {}

    BNAME = ""
    ID = 0
    PARTITION = ""
    IS_PREMIUM_USER = False
    TELEGRAM_PREMIUM_MAX_BYTES = TELEGRAM_PREMIUM_MAX_BYTES
    PREMIUM_PART_BYTES = PREMIUM_PART_BYTES
    BOT_MAX_BYTES = BOT_MAX_BYTES
    PREMIUM_MAX_BYTES = PREMIUM_MAX_BYTES
    PREMIUM_CHUNK_BYTES = PREMIUM_CHUNK_BYTES
    MAX_SPLIT_SIZE = BOT_MAX_BYTES

    @classmethod
    def pick_least_loaded(cls, prefer_premium: bool = False):
        """
        Fair round-robin / least-loaded helper selection so every user gets
        comparable download & upload speed under high concurrency.
        Returns (client, kind) where kind is "user" | "huser" | "hbot" | "bot".
        """
        candidates = []
        # Premium / user sessions first when large files need them
        if prefer_premium and cls.user is not None:
            candidates.append((cls.user, "user", 0))
        for no, client in (cls.helper_users or {}).items():
            load = int(cls.helper_user_loads.get(no, 0) or 0)
            is_prem = bool(getattr(client, "_is_premium_cached", False))
            if prefer_premium and not is_prem:
                continue
            candidates.append((client, "huser", load))
        if not prefer_premium:
            for no, client in (cls.helper_bots or {}).items():
                load = int(cls.helper_loads.get(no, 0) or 0)
                candidates.append((client, "hbot", load))
            if cls.bot is not None:
                candidates.append((cls.bot, "bot", 0))
            if cls.user is not None:
                candidates.append((cls.user, "user", 0))
        if not candidates:
            return cls.bot, "bot"
        # Least load, then stable order
        candidates.sort(key=lambda x: (x[2], x[1], id(x[0])))
        client, kind, _ = candidates[0]
        # Bump load counter for fairness
        if kind == "huser":
            for no, c in cls.helper_users.items():
                if c is client:
                    cls.helper_user_loads[no] = int(cls.helper_user_loads.get(no, 0) or 0) + 1
                    break
        elif kind == "hbot":
            for no, c in cls.helper_bots.items():
                if c is client:
                    cls.helper_loads[no] = int(cls.helper_loads.get(no, 0) or 0) + 1
                    break
        return client, kind

    @classmethod
    def release_load(cls, client) -> None:
        """Decrement load counter after a transfer finishes."""
        if client is None:
            return
        for no, c in (cls.helper_users or {}).items():
            if c is client:
                cls.helper_user_loads[no] = max(0, int(cls.helper_user_loads.get(no, 0) or 0) - 1)
                return
        for no, c in (cls.helper_bots or {}).items():
            if c is client:
                cls.helper_loads[no] = max(0, int(cls.helper_loads.get(no, 0) or 0) - 1)
                return

    @staticmethod
    def sanitize_proxy(proxy):
        if not isinstance(proxy, dict) or not proxy:
            return None
        p = dict(proxy)
        scheme = str(p.get("scheme") or "").lower()
        if not scheme:
            scheme = "socks5"
        elif scheme in ("socks5h", "socks4a"):
            scheme = scheme[:-1]
        p["scheme"] = scheme
        if not p.get("hostname") or not p.get("port"):
            return None
        try:
            p["port"] = int(p["port"])
        except (ValueError, TypeError):
            return None
        return p

    @staticmethod
    async def warm_peer_cache(client, limit=250):
        """Warm in-memory MTProto peer storage from the account's recent dialogs."""
        if client is None or not hasattr(client, "get_dialogs"):
            return
        try:
            count = 0
            async for _ in client.get_dialogs(limit=limit):
                count += 1
                if count >= limit:
                    break
        except Exception as exc:
            LOGGER.debug("Dialog cache warm-up skipped/partial for client: %s", exc)

    @classmethod
    async def ensure_peer(cls, client, chat_id, fallback_client=None):
        """Ensure `client` can resolve `chat_id` in its MTProto peer table."""
        if client is None or not chat_id:
            return False

        target = chat_id
        if isinstance(target, str):
            stripped = target.strip()
            if stripped.lstrip("-").isdigit():
                target = int(stripped)
            else:
                target = stripped

        peer_key = (id(client), target)
        if peer_key in cls._verified_peers:
            return True

        # Self peer shortcut for user accounts
        me = getattr(client, "me", None)
        if me and isinstance(target, int) and target == getattr(me, "id", None):
            with suppress(Exception):
                await client.resolve_peer("me")
                return True

        try:
            await client.resolve_peer(target)
            cls._verified_peers.add(peer_key)
            return True
        except Exception:
            pass

        try:
            await client.get_chat(target)
            cls._verified_peers.add(peer_key)
            return True
        except Exception:
            pass

        # If target is a public @username or fallback_client knows its @username, resolve via username
        if fallback_client is not None and fallback_client is not client:
            try:
                fb_chat = await fallback_client.get_chat(target)
                uname = getattr(fb_chat, "username", None)
                if uname:
                    await client.get_chat(f"@{uname.lstrip('@')}")
                    return True
            except Exception:
                pass

        # Warm dialogs for user sessions and retry resolution
        if isinstance(target, int) and hasattr(client, "get_dialogs"):
            try:
                async for dialog in client.get_dialogs():
                    peer_chat = getattr(dialog, "chat", None)
                    if peer_chat and peer_chat.id == target:
                        return True
            except Exception as exc:
                LOGGER.debug("Could not scan dialogs for %s: %s", target, exc)

            try:
                await client.resolve_peer(target)
                return True
            except Exception:
                pass

        return False

    @classmethod
    def is_client_premium(cls, client):
        if client is None:
            return False
        me = getattr(client, "me", None)
        if me is not None and getattr(me, "is_premium", None) is not None:
            return bool(me.is_premium)
        if client is cls.user:
            return bool(cls.IS_PREMIUM_USER)
        return bool(getattr(client, "_is_premium_cached", False))

    @classmethod
    def has_premium_session(cls, user_id=None, user_dict=None):
        if cls.user is not None and cls.is_client_premium(cls.user):
            return True
        for huser in (cls.helper_users or {}).values():
            if cls.is_client_premium(huser):
                return True
        return False

    @classmethod
    def max_split_size_for_user(cls, user_id=None, user_dict=None):
        if cls.has_premium_session(user_id=user_id, user_dict=user_dict):
            return TELEGRAM_PREMIUM_MAX_BYTES
        return cls.MAX_SPLIT_SIZE

    @staticmethod
    def _install_fast_upload(client):
        """Enable cbgram native cbcrypto Rust upload engine and pre-warm home DC media session."""
        if client is None or getattr(client, "_cb_fast_upload_installed", False):
            return client

        async def warm_fast_upload_sessions(pool_size=None):
            try:
                storage = getattr(client, "storage", None)
                media_sessions = getattr(client, "media_sessions", None)
                if storage is None or not isinstance(media_sessions, dict):
                    return None
                dc_id = await storage.dc_id()
                existing = media_sessions.get(dc_id)
                if existing is not None and getattr(existing, "is_started", None) and existing.is_started.is_set():
                    return existing
                from pyrogram.session import Session
                ak = await storage.auth_key()
                tm = await storage.test_mode()
                sess = Session(client, dc_id, ak, tm, is_media=True)
                await sess.start()
                media_sessions[dc_id] = sess
                return sess
            except Exception:
                return None

        async def _close_media_sessions():
            media_sessions = getattr(client, "media_sessions", None)
            if isinstance(media_sessions, dict):
                for s in list(media_sessions.values()):
                    try:
                        await s.stop()
                    except Exception:
                        pass
                media_sessions.clear()
            return None

        client.warm_fast_upload_sessions = warm_fast_upload_sessions
        client._close_fast_upload_sessions = _close_media_sessions
        client._cb_fast_upload_installed = True
        try:
            import cbgram as _cbgram_pkg
            import cbcrypto
            _cb_ver = getattr(_cbgram_pkg, "__version__", "3.1.11")
            _cc_ver = getattr(cbcrypto, "__version__", "0.8.4")
            _cb_backend = cbcrypto.backend() if hasattr(cbcrypto, "backend") else "active"
        except Exception:
            _cb_ver, _cc_ver, _cb_backend = "unknown", "unknown", "unavailable"
        LOGGER.info(
            "LAMBU cbgram v%s + cbcrypto v%s ready "
            "(rust_core=%s pipeline=%s backend=%s, uvloop=%s, max_concurrent=%s, workers=%s)",
            _cb_ver,
            _cc_ver,
            os.environ.get("CBGRAM_RUST_CORE", "1"),
            os.environ.get("CBGRAM_PIPELINE", "1"),
            _cb_backend,
            os.environ.get("CBGRAM_UVLOOP", "1"),
            os.environ.get("CBGRAM_MAX_CONCURRENT", "32"),
            os.environ.get("CBGRAM_WORKERS", "64"),
        )
        return client

    @classmethod
    def cbtgClient(cls, *args, proxy=None, **kwargs):
        kwargs["api_id"] = Config.TELEGRAM_API
        kwargs["api_hash"] = Config.TELEGRAM_HASH
        kwargs["proxy"] = (Config.TG_PROXY if proxy is None else proxy) or None
        kwargs["parse_mode"] = enums.ParseMode.HTML
        # Use persistent SQLite storage in a dedicated writable directory for bot tokens,
        # and in-memory storage for string sessions so replacing USER_SESSION_STRING never
        # collides with a stale on-disk .session file.
        kwargs.setdefault("workdir", str(SESSION_STORAGE_DIR))
        kwargs["in_memory"] = bool(kwargs.get("session_string"))
        kwargs.setdefault("no_updates", True)
        # Auto-sleep only for very short waits; longer FloodWaits are handled by the
        # per-account coordinator so healthy clients keep transferring at full speed.
        kwargs.setdefault("sleep_threshold", 30)
        no_updates = bool(kwargs.get("no_updates", True))
        cfg_workers = max(8, int(os.environ.get("CBGRAM_WORKERS", "64")))
        # Helper / transfer-only clients (no_updates=True) don't need 64 update dispatcher tasks.
        eff_workers = min(16, cfg_workers) if no_updates else cfg_workers
        # DC-optimal concurrency via cbgram + cbcrypto Rust core.
        for param, value in {
            "max_concurrent_transmissions": max(
                1, min(64, int(os.environ.get("CBGRAM_MAX_CONCURRENT", "32")))
            ),
            "workers": eff_workers,
            "upload_workers": max(4, min(32, int(os.environ.get("CBGRAM_UPLOAD_WORKERS", "12")))),
            "download_workers": max(4, min(32, int(os.environ.get("CBGRAM_DOWNLOAD_WORKERS", "12")))),
            "sleep_threshold": kwargs.get("sleep_threshold", 30),
            "skip_updates": False,
            "flood_control": True,
            "auto_no_updates": no_updates,
            "fetch_stories": False,
            "fetch_stickers": False,
        }.items():
            if param in signature(Client.__init__).parameters:
                kwargs[param] = value
        return Client(*args, **kwargs)

    wztgClient = cbtgClient

    @classmethod
    def _parse_proxies(cls, raw):
        if not raw:
            return []
        proxies = []
        for line in raw.split("\n"):
            line = line.strip()
            if not line:
                proxies.append(None)
                continue
            try:
                parsed = literal_eval(line)
                proxies.append(cls.sanitize_proxy(parsed) if isinstance(parsed, dict) else None)
            except (ValueError, SyntaxError):
                proxies.append(None)
        return proxies

    @classmethod
    async def _retry_hclient(cls, no, b_token, delay, proxy=None):
        await sleep(delay)
        try:
            hbot = cls.cbtgClient(
                f"LAMBU-HBot{no}",
                bot_token=b_token,
                no_updates=True,
                proxy=proxy,
            )
            await hbot.start()
            cls._install_fast_upload(hbot)
            bot_loop.create_task(hbot.warm_fast_upload_sessions())
            LOGGER.info(f"Helper Bot [@{hbot.me.username}] Started!")
            cls.helper_bots[no], cls.helper_loads[no] = hbot, 0
        except FloodWait as e:
            LOGGER.warning(f"Helper Bot{no} FloodWait: Retrying in {e.value}s...")
            try:
                bot_loop.create_task(note_floodwait(e.value, account=f"hbot{no}"))
            except Exception:
                pass
            bot_loop.create_task(cls._retry_hclient(no, b_token, e.value, proxy))
        except Exception as e:
            LOGGER.error(f"Failed to start helper bot {no} from HELPER_TOKENS. {e}")

    @classmethod
    async def start_hclient(cls, no, b_token, proxy=None):
        try:
            hbot = cls.cbtgClient(
                f"LAMBU-HBot{no}",
                bot_token=b_token,
                no_updates=True,
                proxy=proxy,
            )
            await hbot.start()
            cls._install_fast_upload(hbot)
            bot_loop.create_task(hbot.warm_fast_upload_sessions())
            LOGGER.info(f"Helper Bot [@{hbot.me.username}] Started!")
            cls.helper_bots[no], cls.helper_loads[no] = hbot, 0
        except FloodWait as e:
            LOGGER.warning(
                f"Helper Bot{no} FloodWait: Retrying in {e.value}s (non-blocking)..."
            )
            try:
                bot_loop.create_task(note_floodwait(e.value, account=f"hbot{no}"))
            except Exception:
                pass
            bot_loop.create_task(cls._retry_hclient(no, b_token, e.value, proxy))
        except Exception as e:
            LOGGER.error(f"Failed to start helper bot {no} from HELPER_TOKENS. {e}")
            cls.helper_bots.pop(no, None)

    @classmethod
    async def start_helper_bots(cls):
        if not Config.HELPER_TOKENS:
            return
        tokens = list(dict.fromkeys(t.strip() for t in re.split(r"[,\s]+", str(Config.HELPER_TOKENS)) if t.strip()))
        if not tokens:
            return
        LOGGER.info("Generating helper client from HELPER_TOKENS")
        bot_proxies = cls._parse_proxies(Config.HELPER_BOT_PROXIES)
        async with cls._hlock:
            await gather(
                *(
                    cls.start_hclient(
                        no,
                        b_token,
                        bot_proxies[no - 1]
                        if bot_proxies and no - 1 < len(bot_proxies)
                        else None,
                    )
                    for no, b_token in enumerate(tokens, start=1)
                )
            )

    @classmethod
    async def _retry_sclient(cls, no, b_token, delay, proxy=None):
        await sleep(delay)
        try:
            sbot = cls.cbtgClient(
                f"LAMBU-SBot{no}",
                bot_token=b_token,
                no_updates=True,
                proxy=proxy,
            )
            await sbot.start()
            LOGGER.info(f"Stream Bot [@{sbot.me.username}] Started!")
            cls.stream_bots[no], cls.stream_loads[no] = sbot, 0
        except FloodWait as e:
            LOGGER.warning(f"Stream Bot{no} FloodWait: Retrying in {e.value}s...")
            bot_loop.create_task(cls._retry_sclient(no, b_token, e.value, proxy))
        except Exception as e:
            LOGGER.error(f"Failed to start stream bot {no} from STREAM_TOKENS. {e}")

    @classmethod
    async def start_sclient(cls, no, b_token, proxy=None):
        try:
            sbot = cls.cbtgClient(
                f"LAMBU-SBot{no}",
                bot_token=b_token,
                no_updates=True,
                proxy=proxy,
            )
            await sbot.start()
            LOGGER.info(f"Stream Bot [@{sbot.me.username}] Started!")
            cls.stream_bots[no], cls.stream_loads[no] = sbot, 0
        except FloodWait as e:
            LOGGER.warning(
                f"Stream Bot{no} FloodWait: Retrying in {e.value}s (non-blocking)..."
            )
            bot_loop.create_task(cls._retry_sclient(no, b_token, e.value, proxy))
        except Exception as e:
            LOGGER.error(f"Failed to start stream bot {no} from STREAM_TOKENS. {e}")
            cls.stream_bots.pop(no, None)

    @classmethod
    async def start_stream_bots(cls):
        if not Config.STREAM_TOKENS:
            return
        tokens = [t.strip() for t in re.split(r"[,\s]+", Config.STREAM_TOKENS) if t.strip()]
        if not tokens:
            return
        LOGGER.info("Generating stream client from STREAM_TOKENS")
        async with cls._slock:
            await gather(
                *(
                    cls.start_sclient(no, b_token)
                    for no, b_token in enumerate(tokens, start=1)
                )
            )

    @classmethod
    async def _retry_huser(cls, no, session_string, delay, proxy=None):
        await sleep(delay)
        try:
            huser = cls.cbtgClient(
                f"LAMBU-HUser{no}",
                session_string=session_string,
                sleep_threshold=60,
                no_updates=True,
                proxy=proxy,
            )
            await huser.start()
            me = huser.me or await huser.get_me()
            huser._is_premium_cached = bool(getattr(me, "is_premium", False))
            uname = me.username or me.first_name
            LOGGER.info(f"Helper User [{uname}] Started! Premium={huser._is_premium_cached}")
            cls._install_fast_upload(huser)
            bot_loop.create_task(huser.warm_fast_upload_sessions())
            cls.helper_users[no], cls.helper_user_loads[no] = huser, 0
            if huser._is_premium_cached and not cls.IS_PREMIUM_USER:
                cls.IS_PREMIUM_USER = True
                cls.MAX_SPLIT_SIZE = TELEGRAM_PREMIUM_MAX_BYTES
            bot_loop.create_task(cls.warm_peer_cache(huser))
        except FloodWait as e:
            LOGGER.warning(f"Helper User{no} FloodWait: Retrying in {e.value}s...")
            bot_loop.create_task(cls._retry_huser(no, session_string, e.value, proxy))
        except Exception as e:
            LOGGER.error(f"Failed to start helper user {no} from HELPER_STRINGS. {e}")

    @classmethod
    async def start_huser(cls, no, session_string, proxy=None):
        try:
            huser = cls.cbtgClient(
                f"LAMBU-HUser{no}",
                session_string=session_string,
                sleep_threshold=60,
                no_updates=True,
                proxy=proxy,
            )
            await huser.start()
            me = huser.me or await huser.get_me()
            huser._is_premium_cached = bool(getattr(me, "is_premium", False))
            uname = me.username or me.first_name
            LOGGER.info(f"Helper User [{uname}] Started! Premium={huser._is_premium_cached}")
            cls._install_fast_upload(huser)
            bot_loop.create_task(huser.warm_fast_upload_sessions())
            cls.helper_users[no], cls.helper_user_loads[no] = huser, 0
            if huser._is_premium_cached and not cls.IS_PREMIUM_USER:
                cls.IS_PREMIUM_USER = True
                cls.MAX_SPLIT_SIZE = TELEGRAM_PREMIUM_MAX_BYTES
            bot_loop.create_task(cls.warm_peer_cache(huser))
        except FloodWait as e:
            LOGGER.warning(
                f"Helper User{no} FloodWait: Retrying in {e.value}s (non-blocking)..."
            )
            bot_loop.create_task(cls._retry_huser(no, session_string, e.value, proxy))
        except Exception as e:
            LOGGER.error(f"Failed to start helper user {no} from HELPER_STRINGS. {e}")
            cls.helper_users.pop(no, None)

    @classmethod
    async def start_helper_users(cls):
        if not Config.HELPER_STRINGS:
            return
        sessions = [s.strip() for s in re.split(r"[,\s]+", Config.HELPER_STRINGS) if s.strip()]
        if not sessions:
            return
        LOGGER.info("Generating helper client from HELPER_STRINGS")
        user_proxies = cls._parse_proxies(Config.HELPER_USER_PROXIES)
        async with cls._ulock:
            await gather(
                *(
                    cls.start_huser(
                        no,
                        session_string,
                        user_proxies[no - 1]
                        if user_proxies and no - 1 < len(user_proxies)
                        else None,
                    )
                    for no, session_string in enumerate(sessions, start=1)
                )
            )

    @classmethod
    async def start_bot(cls):
        LOGGER.info("Generating client from BOT_TOKEN")
        cls.ID = Config.BOT_TOKEN.split(":", 1)[0]
        cls.PARTITION = db_partition_id(cls.ID)
        cls.bot = cls.cbtgClient(
            f"LAMBU-Bot{cls.ID}",
            bot_token=Config.BOT_TOKEN,
            workdir=str(SESSION_STORAGE_DIR),
            no_updates=False,
        )
        while True:
            try:
                await cls.bot.start()
                break
            except FloodWait as e:
                LOGGER.warning(f"FloodWait: Sleeping for {e.value} seconds...")
                await sleep(e.value)
        cls.BNAME = cls.bot.me.username
        cls.ID = Config.BOT_TOKEN.split(":", 1)[0]
        cls._install_fast_upload(cls.bot)
        try:
            await cls.bot.warm_fast_upload_sessions()
        except Exception:
            pass
        try:
            from ..helper.telegram_helper.emoji_utils import sync_bot_premium_emojis
            await sync_bot_premium_emojis(cls.bot)
        except Exception as exc:
            LOGGER.debug("Premium emoji sync skipped: %s", exc)
        LOGGER.info(f"LAMBU Bot : [@{cls.BNAME}] Started!")

    @classmethod
    def _sync_split_size_with_premium(cls):
        try:
            cur_split = int(getattr(Config, "LEECH_SPLIT_SIZE", 0) or 0)
        except (TypeError, ValueError):
            cur_split = 0
        if cls.IS_PREMIUM_USER:
            cls.MAX_SPLIT_SIZE = TELEGRAM_PREMIUM_MAX_BYTES
            if (
                cur_split in (0, 2_000_000_000, BOT_MAX_BYTES, 2_147_483_648, 4_000_000_000)
                or cur_split > TELEGRAM_PREMIUM_MAX_BYTES
            ):
                Config.LEECH_SPLIT_SIZE = TELEGRAM_PREMIUM_MAX_BYTES
        else:
            cls.MAX_SPLIT_SIZE = BOT_MAX_BYTES
            if cur_split <= 0 or cur_split > BOT_MAX_BYTES or cur_split == 2_000_000_000:
                Config.LEECH_SPLIT_SIZE = BOT_MAX_BYTES

    @classmethod
    async def _retry_user(cls, delay):
        await sleep(delay)
        try:
            cls.user = cls.cbtgClient(
                "LAMBU-User",
                session_string=Config.USER_SESSION_STRING.strip(),
                sleep_threshold=60,
                no_updates=True,
            )
            await cls.user.start()
            me = None
            with suppress(Exception):
                me = await cls.user.get_me()
                if me is not None:
                    cls.user.me = me
            if me is None:
                me = getattr(cls.user, "me", None)
            is_user_prem = bool(getattr(me, "is_premium", False))
            cls.user._is_premium_cached = is_user_prem
            cls.IS_PREMIUM_USER = is_user_prem or any(
                cls.is_client_premium(u) for u in (cls.helper_users or {}).values()
            )
            cls._sync_split_size_with_premium()
            uname = me.username or me.first_name
            LOGGER.info(
                "LAMBU User : [%s] Started! Premium=%s upload_limit=%s bytes",
                uname, cls.IS_PREMIUM_USER, cls.MAX_SPLIT_SIZE,
            )
            bot_loop.create_task(cls.warm_peer_cache(cls.user))
        except FloodWait as e:
            LOGGER.warning(f"User client FloodWait: Retrying in {e.value}s...")
            bot_loop.create_task(cls._retry_user(e.value))
        except Exception as e:
            LOGGER.error(f"Failed to start client from USER_SESSION_STRING. {e}")
            cls.user = None
            cls.IS_PREMIUM_USER = any(
                cls.is_client_premium(u) for u in (cls.helper_users or {}).values()
            )
            cls._sync_split_size_with_premium()

    @classmethod
    async def start_user(cls):
        session_str = str(getattr(Config, "USER_SESSION_STRING", "") or "").strip()
        if session_str:
            LOGGER.info("Generating client from USER_SESSION_STRING")
            for _sf in SESSION_STORAGE_DIR.glob("LAMBU-User.session*"):
                with suppress(OSError):
                    _sf.unlink()
            try:
                if cls.user is not None:
                    with suppress(Exception):
                        if hasattr(cls.user, "_close_fast_upload_sessions"):
                            await cls.user._close_fast_upload_sessions()
                        await cls.user.stop()
                cls.user = cls.cbtgClient(
                    "LAMBU-User",
                    session_string=session_str,
                    sleep_threshold=60,
                    no_updates=True,
                )
                await cls.user.start()
                cls._install_fast_upload(cls.user)
                try:
                    await cls.user.warm_fast_upload_sessions()
                except Exception:
                    pass
                me = None
                with suppress(Exception):
                    me = await cls.user.get_me()
                    if me is not None:
                        cls.user.me = me
                if me is None:
                    me = getattr(cls.user, "me", None)
                is_user_prem = bool(getattr(me, "is_premium", False))
                cls.user._is_premium_cached = is_user_prem
                cls.IS_PREMIUM_USER = is_user_prem or any(
                    cls.is_client_premium(u) for u in (cls.helper_users or {}).values()
                )
                cls._sync_split_size_with_premium()
                uname = me.username or me.first_name
                LOGGER.info(
                    "LAMBU User : [%s] Started! Premium=%s upload_limit=%s bytes",
                    uname, cls.IS_PREMIUM_USER, cls.MAX_SPLIT_SIZE,
                )
                bot_loop.create_task(cls.warm_peer_cache(cls.user))
            except FloodWait as e:
                LOGGER.warning(
                    f"User client FloodWait: Retrying in {e.value}s (non-blocking)..."
                )
                bot_loop.create_task(cls._retry_user(e.value))
            except Exception as e:
                LOGGER.error(f"Failed to start client from USER_SESSION_STRING. {e}")
                cls.user = None
                cls.IS_PREMIUM_USER = any(
                    cls.is_client_premium(u) for u in (cls.helper_users or {}).values()
                )
                cls._sync_split_size_with_premium()
        else:
            if cls.user is not None:
                with suppress(Exception):
                    if hasattr(cls.user, "_close_fast_upload_sessions"):
                        await cls.user._close_fast_upload_sessions()
                    await cls.user.stop()
            cls.user = None
            cls.IS_PREMIUM_USER = any(
                cls.is_client_premium(u) for u in (cls.helper_users or {}).values()
            )
            cls._sync_split_size_with_premium()

    @classmethod
    async def ensure_user_client(cls):
        """Ensure TgClient.user is connected when USER_SESSION_STRING is configured."""
        session_str = str(getattr(Config, "USER_SESSION_STRING", "") or "").strip()
        if not session_str:
            return None
        if cls.user is not None and getattr(cls.user, "is_connected", False):
            return cls.user
        async with cls._ulock:
            if cls.user is not None and getattr(cls.user, "is_connected", False):
                return cls.user
            await cls.start_user()
            return cls.user

    @classmethod
    async def get_personal_user(cls, user_id, session_string):
        """Return a cached per-user Telegram user client for the optional personal session."""
        if not session_string or not str(session_string).strip():
            return None
        try:
            user_id = int(user_id)
        except (TypeError, ValueError):
            return None
        session_clean = str(session_string).strip()
        existing = cls.personal_users.get(user_id)
        if (
            existing
            and getattr(existing, "is_connected", False)
            and getattr(existing, "_session_str_hash", None) == sha256(session_clean.encode("utf-8")).hexdigest()
        ):
            return existing
        lock = cls._personal_locks.setdefault(user_id, Lock())
        async with lock:
            existing = cls.personal_users.get(user_id)
            sess_hash = sha256(session_clean.encode("utf-8")).hexdigest()
            if (
                existing
                and getattr(existing, "is_connected", False)
                and getattr(existing, "_session_str_hash", None) == sess_hash
            ):
                return existing
            if existing:
                with suppress(Exception):
                    if hasattr(existing, "_close_fast_upload_sessions"):
                        await existing._close_fast_upload_sessions()
                    await existing.stop()
                cls.personal_users.pop(user_id, None)
            name = f"LAMBU-PUser-{user_id}"
            client = cls.cbtgClient(
                name,
                session_string=session_clean,
                sleep_threshold=60,
                no_updates=True,
            )
            try:
                await client.start()
                me = await client.get_me()
                client.me = me
                client._is_premium_cached = bool(getattr(me, "is_premium", False))
                client._session_str_hash = sess_hash
                cls._install_fast_upload(client)
                bot_loop.create_task(client.warm_fast_upload_sessions())
                cls.personal_users[user_id] = client
                LOGGER.info(
                    "Personal user session [%s] started as @%s (Premium=%s)",
                    user_id,
                    me.username or me.first_name,
                    client._is_premium_cached,
                )
                bot_loop.create_task(cls.warm_peer_cache(client))
                return client
            except Exception as e:
                LOGGER.error(f"Failed to start personal user session [{user_id}]: {e}")
                with suppress(Exception):
                    if hasattr(client, "_close_fast_upload_sessions"):
                        await client._close_fast_upload_sessions()
                    await client.stop()
                cls.personal_users.pop(user_id, None)
                return None

    @classmethod
    async def stop_personal_user(cls, user_id):
        try:
            user_id = int(user_id)
        except (TypeError, ValueError):
            return
        client = cls.personal_users.pop(user_id, None)
        if client:
            with suppress(Exception):
                if hasattr(client, "_close_fast_upload_sessions"):
                    await client._close_fast_upload_sessions()
                await client.stop()

    @classmethod
    async def reset_personal_user(cls, user_id):
        await cls.stop_personal_user(user_id)
        cls._personal_locks.pop(int(user_id), None)

    @classmethod
    async def get_user_bots(cls, user_id, bot_tokens):
        """Start valid user bots and cache them by token, not list position.

        Index-based cache keys can accidentally reuse Bot 2's live client as
        Bot 1 after a token is deleted/reordered. Token fingerprints keep each
        connected client tied to the exact token that created it.
        """
        if not isinstance(bot_tokens, list):
            return {}
        user_id = int(user_id)
        res = {}
        valid_keys = set()
        async with cls._hlock:
            for idx, raw_token in enumerate(bot_tokens):
                token = raw_token.strip() if isinstance(raw_token, str) else ""
                if not token or ":" not in token or len(token) < 20:
                    continue
                fingerprint = sha256(token.encode("utf-8")).hexdigest()
                key = (user_id, fingerprint)
                valid_keys.add(key)
                cli = cls.user_bots.get(key)
                if cli is not None and getattr(cli, "is_connected", False):
                    res[idx] = cli
                    continue
                if cli is not None:
                    cls.user_bots.pop(key, None)
                    with suppress(Exception):
                        if hasattr(cli, "_close_fast_upload_sessions"):
                            await cli._close_fast_upload_sessions()
                        await cli.stop()
                try:
                    cli = cls.cbtgClient(
                        f"LAMBU-UserBot-{user_id}-{fingerprint[:12]}",
                        bot_token=token,
                        no_updates=True,
                    )
                    await cli.start()
                    cls._install_fast_upload(cli)
                    bot_loop.create_task(cli.warm_fast_upload_sessions())
                    cls.user_bots[key] = cli
                    res[idx] = cli
                except Exception as e:
                    LOGGER.error(
                        "Failed to start user bot token %s for user %s: %s",
                        idx + 1, user_id, e,
                    )
            # Stop stale cached clients when tokens are removed or replaced.
            for key, cli in list(cls.user_bots.items()):
                if key[0] == user_id and key not in valid_keys:
                    cls.user_bots.pop(key, None)
                    with suppress(Exception):
                        if hasattr(cli, "_close_fast_upload_sessions"):
                            await cli._close_fast_upload_sessions()
                        await cli.stop()
        return res

    @classmethod
    async def stop(cls):
        cls._verified_peers.clear()
        from ..helper.telegram_helper.tg_transfer import close_shared_pools
        with suppress(Exception):
            await close_shared_pools()
        async with cls._lock:
            clients = []
            for c in [cls.bot, cls.user, *cls.helper_bots.values(), *cls.helper_users.values(), *cls.stream_bots.values(), *cls.personal_users.values()]:
                if c and hasattr(c, "_close_fast_upload_sessions"):
                    with suppress(Exception):
                        await c._close_fast_upload_sessions()
            if cls.bot:
                clients.append(cls.bot.stop())
                cls.bot = None
            if cls.user:
                clients.append(cls.user.stop())
                cls.user = None
            if cls.helper_bots:
                clients.extend(h_bot.stop() for h_bot in cls.helper_bots.values())
                cls.helper_bots = {}
            if cls.helper_users:
                clients.extend(h_user.stop() for h_user in cls.helper_users.values())
                cls.helper_users = {}
            if cls.stream_bots:
                clients.extend(s_bot.stop() for s_bot in cls.stream_bots.values())
                cls.stream_bots = {}
            if cls.personal_users:
                clients.extend(p_user.stop() for p_user in cls.personal_users.values())
                cls.personal_users = {}
            if clients:
                await gather(*clients, return_exceptions=True)
            LOGGER.info("All Client(s) stopped")

    @classmethod
    async def reload(cls):
        cls._verified_peers.clear()
        from ..helper.telegram_helper.tg_transfer import close_shared_pools
        with suppress(Exception):
            await close_shared_pools()
        async with cls._lock:
            for c in [cls.bot, cls.user, *cls.helper_bots.values(), *cls.helper_users.values(), *cls.stream_bots.values()]:
                if c and hasattr(c, "_close_fast_upload_sessions"):
                    with suppress(Exception):
                        await c._close_fast_upload_sessions()
            await cls.bot.restart()
            if cls.user:
                await cls.user.restart()
                bot_loop.create_task(cls.warm_peer_cache(cls.user))
            if cls.helper_bots:
                await gather(*[h_bot.restart() for h_bot in cls.helper_bots.values()])
            if cls.helper_users:
                await gather(
                    *[h_user.restart() for h_user in cls.helper_users.values()]
                )
            if cls.stream_bots:
                await gather(*[s_bot.restart() for s_bot in cls.stream_bots.values()])
            LOGGER.info("All Client(s) restarted")
