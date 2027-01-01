import sys
from asyncio import create_subprocess_shell, gather, sleep
from importlib import import_module
from os import environ, path as ospath, getenv

from aiofiles import open as aiopen
from aiofiles.os import makedirs, remove, path as aiopath
from aioshutil import rmtree


from .. import (
    LOGGER,
    bot_loop,
    aria2_options,
    auth_chats,
    categories_dict,
    drives_ids,
    drives_names,
    index_urls,
    list_drives_dict,
    shortener_dict,
    var_list,
    user_data,
    excluded_extensions,
    included_extensions,
    nzb_options,
    qbit_options,
    rss_dict,
    sabnzbd_client,
    sudo_users,
)
from ..helper.ext_utils.bot_utils import cmd_exec, derive_service_password
from ..helper.ext_utils.deprecations import Deprecations
from ..helper.ext_utils.db_handler import bson_safe, database, load_local_backup, save_local_backup
from .config_manager import Config, BinConfig
from .tg_client import TgClient, db_partition_id
from .torrent_manager import TorrentManager


def _qbit_password():
    return derive_service_password(
        (Config.BOT_TOKEN or "").split(":", 1)[0] or "0",
        "qbit",
    )


async def update_qb_options():
    LOGGER.info("Get qBittorrent options from server")
    if not TorrentManager.qbittorrent:
        LOGGER.warning(
            "qBittorrent is not initialized. Skipping qBittorrent options update."
        )
        return
    pwd = _qbit_password()
    if not qbit_options:
        opt = await TorrentManager.qbittorrent.app.preferences()
        qbit_options.update(opt)
        del qbit_options["listen_port"]
        for k in list(qbit_options.keys()):
            if k.startswith("rss"):
                del qbit_options[k]
        qbit_options["web_ui_password"] = pwd
        await TorrentManager.qbittorrent.app.set_preferences({"web_ui_password": pwd})
        await TorrentManager._auth_qbit()
    else:
        if qbit_options.get("web_ui_password") in ("admin", "admin1", ""):
            qbit_options["web_ui_password"] = pwd
        await TorrentManager.qbittorrent.app.set_preferences(qbit_options)
        await TorrentManager._auth_qbit()


async def update_aria2_options():
    LOGGER.info("Get Varno options from server")
    if not TorrentManager.aria2:
        LOGGER.warning("Varno is not initialized. Skipping Varno options update.")
        return
    from .torrent_manager import sanitize_varno_options

    speed_opts = {
        "max-concurrent-downloads": "8",
        "split": "16",
        "max-connection-per-server": "16",
        "min-split-size": "1M",
        "piece-length": "1M",
        "continue": "true",
    }
    if not aria2_options:
        op = await TorrentManager.aria2.getGlobalOption()
        aria2_options.update(op)
    if str(aria2_options.get("min-split-size", "")).upper().endswith("K"):
        aria2_options["min-split-size"] = "1M"
    for k, v in speed_opts.items():
        aria2_options.setdefault(k, v)
    try:
        if int(aria2_options.get("max-concurrent-downloads", "8")) > 8:
            aria2_options["max-concurrent-downloads"] = "8"
    except (TypeError, ValueError):
        aria2_options["max-concurrent-downloads"] = "8"
    clean_opts = sanitize_varno_options(aria2_options, global_scope=True)
    aria2_options.clear()
    aria2_options.update(clean_opts)
    try:
        await TorrentManager.aria2.changeGlobalOption(clean_opts)
    except Exception as e:
        LOGGER.warning(f"Varno bulk changeGlobalOption failed ({e}); applying valid options individually")
        for k, v in list(clean_opts.items()):
            try:
                await TorrentManager.aria2.changeGlobalOption({k: v})
            except Exception:
                pass


async def update_nzb_options():
    if Config.DISABLE_NZB or not Config.USENET_SERVERS:
        return
    LOGGER.info("Get SABnzbd options from server")
    retries = 10
    for i in range(retries):
        try:
            no = (await sabnzbd_client.get_config())["config"]["misc"]
            nzb_options.update(no)
            break
        except Exception as e:
            if i == retries - 1:
                LOGGER.error(
                    f"Failed to get SABnzbd options after {retries} retries: {e}"
                )
                return
            LOGGER.warning(f"SABnzbd not ready, retrying ({i + 1}/{retries}): {e}")
            await sleep(2)


def _restore_from_local_backup():
    backup = load_local_backup()
    if not backup:
        return False
    restored = False
    cfg = backup.get("config")
    if isinstance(cfg, dict) and cfg:
        try:
            Config.load_dict(cfg)
            restored = True
        except Exception as exc:
            LOGGER.warning(f"Local backup config restore skipped: {exc}")
    users = backup.get("users")
    if isinstance(users, dict) and users:
        for raw_uid, udata in users.items():
            if not isinstance(udata, dict):
                continue
            uid = int(raw_uid) if str(raw_uid).lstrip("-").isdigit() else raw_uid
            Deprecations.migrate_user(udata)
            user_data[uid] = udata
        restored = True
    rss = backup.get("rss")
    if isinstance(rss, dict) and rss:
        for raw_uid, rdata in rss.items():
            if isinstance(rdata, dict):
                uid = int(raw_uid) if str(raw_uid).lstrip("-").isdigit() else raw_uid
                rss_dict[uid] = rdata
        restored = True
    if restored:
        LOGGER.info("Restored settings & user data from local backup.")
    return restored


async def load_settings():
    if not Config.DATABASE_URL:
        LOGGER.error(
            "DATABASE_URL is empty. MongoDB persistence is disabled; configure a valid "
            "mongodb:// or mongodb+srv:// URL in the DATABASE_URL environment variable."
        )
        _restore_from_local_backup()
        return
    # Connect first (with progressive retry for cold-start DNS/TLS blips).
    _delays = (2, 3, 5, 8)
    for attempt in range(5):
        await database.connect()
        if database.db is not None:
            break
        if attempt < len(_delays):
            await sleep(_delays[attempt])
    if database.db is None:
        LOGGER.error(
            "DATABASE_URL is configured but MongoDB is unavailable. "
            "Restoring from local backup if available; database-backed persistence is paused."
        )
        _restore_from_local_backup()
        return
    if database.db is not None:
        try:
            if TgClient.PARTITION:
                PART = str(TgClient.PARTITION)
            else:
                BOT_ID = Config.BOT_TOKEN.split(":", 1)[0]
                PART = db_partition_id(BOT_ID)
                TgClient.PARTITION = PART
            deploy_filter = {"_id": PART}
            config_file = {}
            try:
                from importlib import util as _imp_util
                from pathlib import Path as _Path
                _cfg_path = _Path(__file__).resolve().parents[2] / "config.py"
                if _cfg_path.is_file():
                    _spec = _imp_util.spec_from_file_location("_cdmlx_deploy_snapshot", _cfg_path)
                    if _spec and _spec.loader:
                        _cfg_mod = _imp_util.module_from_spec(_spec)
                        _spec.loader.exec_module(_cfg_mod)
                        _valid_keys = set(var_list) | set(Config.get_all().keys())
                        for _k, _v in vars(_cfg_mod).items():
                            if not _k.startswith("__") and _k.upper() in _valid_keys:
                                config_file[_k.upper()] = bson_safe(_v.strip() if isinstance(_v, str) else _v)
            except Exception as exc:
                LOGGER.warning(f"Could not load root config.py snapshot: {exc}")
            for key, value in environ.items():
                if key in var_list and str(value).strip() != "":
                    config_file[key] = value.strip() if isinstance(value, str) else value

            old_config = await database.db.settings.deployConfig.find_one(
                deploy_filter, {"_id": 0}
            )

            results = await gather(
                database.db.settings.config.find_one(deploy_filter, {"_id": 0}),
                database.db.settings.files.find_one(deploy_filter, {"_id": 0}),
                database.db.settings.aria2c.find_one(deploy_filter, {"_id": 0}),
                database.db.settings.qbittorrent.find_one(deploy_filter, {"_id": 0})
                if not Config.DISABLE_TORRENTS
                else sleep(0),
                database.db.settings.nzb.find_one(deploy_filter, {"_id": 0}),
                database.db.users[PART].find_one(),
                database.db.rss[PART].find_one(),
            )

            (
                config_dict,
                pf_dict,
                a2c_options,
                qbit_opt,
                nzb_opt,
                user_exists,
                rss_exists,
            ) = results

            if old_config is None:
                await database.db.settings.deployConfig.replace_one(
                    deploy_filter, config_file, upsert=True
                )
                config_dict = config_dict or {}
                for k, v in config_file.items():
                    if v is not None:
                        config_dict.setdefault(k, v)
            elif old_config != config_file:
                LOGGER.info(
                    "Updating.. Deploy Config changed, merging new config.py values"
                )
                config_dict = config_dict or {}
                for k, v in config_file.items():
                    if k not in old_config:
                        if v is not None:
                            config_dict.setdefault(k, v)
                    elif old_config.get(k) != v:
                        if v not in (None, "", [], {}):
                            config_dict[k] = v
                await database.db.settings.deployConfig.replace_one(
                    deploy_filter, config_file, upsert=True
                )
            else:
                LOGGER.info("Updating.. Saved Config imported from MongoDB")
                config_dict = config_dict or {}

            if config_dict:
                Config.load_dict(config_dict)
            else:
                Config.load_config()
                Config.load_env()
            Config.validate_required()

            if pf_dict:
                for key, value in pf_dict.items():
                    if value:
                        if key == "config__py":
                            continue
                        file_ = key.replace("__", ".")
                        async with aiopen(file_, "wb+") as f:
                            await f.write(value)

            if a2c_options:
                aria2_options.update(a2c_options)

            if qbit_opt:
                qbit_options.update(qbit_opt)

            if nzb_opt:
                if await aiopath.exists("configs/sabnzbd/SABnzbd.ini.bak"):
                    await remove("configs/sabnzbd/SABnzbd.ini.bak")
                for key, value in nzb_opt.items():
                    if value:
                        file_ = key.replace("__", ".")
                        async with aiopen(f"configs/sabnzbd/{file_}", "wb+") as f:
                            await f.write(value)
                LOGGER.info("Loaded.. Sabnzbd Data from MongoDB")

            if user_exists:
                async def _iter_user_rows():
                    try:
                        cursor = database.db.users[PART].find({}, batch_size=10)
                        async for r in cursor:
                            yield r
                    except Exception as u_err:
                        LOGGER.warning(f"Full users import timed out/failed ({u_err}); retrying without binary blobs...")
                        try:
                            cursor2 = database.db.users[PART].find(
                                {},
                                {
                                    "THUMBNAIL": 0,
                                    "RCLONE_CONFIG": 0,
                                    "TOKEN_PICKLE": 0,
                                    "USER_COOKIE_FILE": 0,
                                    "INTRO_SUB_IMAGE": 0,
                                },
                                batch_size=25,
                            )
                            async for r in cursor2:
                                yield r
                        except Exception as u_err2:
                            LOGGER.warning(f"Users import retry also failed ({u_err2}); keeping existing user_data.")

                async for row in _iter_user_rows():
                    raw_uid = row["_id"]
                    uid = int(raw_uid) if isinstance(raw_uid, str) and raw_uid.lstrip("-").isdigit() else raw_uid
                    del row["_id"]
                    paths = {
                        "THUMBNAIL": f"thumbnails/{uid}.jpg",
                        "RCLONE_CONFIG": f"rclone/{uid}.conf",
                        "TOKEN_PICKLE": f"tokens/{uid}.pickle",
                        "USER_COOKIE_FILE": f"cookies/{uid}/cookies.txt",
                        "INTRO_SUB_IMAGE": f"intro_sub/{uid}_intro.png",
                    }

                    async def save_file(file_path, content):
                        dir_path = ospath.dirname(file_path)
                        if not await aiopath.exists(dir_path):
                            await makedirs(dir_path)
                        if file_path.startswith("cookies/") and file_path.endswith(".txt"):
                            async with aiopen(file_path, "wb") as f:
                                if isinstance(content, str):
                                    content = content.encode("utf-8")
                                await f.write(content)
                        else:
                            async with aiopen(file_path, "wb+") as f:
                                if isinstance(content, str):
                                    content = content.encode("utf-8")
                                await f.write(content)

                    for key, path in paths.items():
                        val = row.get(key)
                        if isinstance(val, (bytes, bytearray, str)) and val:
                            await save_file(path, val)
                            row[key] = path
                        elif isinstance(val, str) and val:
                            row[key] = val
                    if isinstance(row.get("SOCIAL_COOKIE_DATA"), dict):
                        sc_files = dict(row.get("SOCIAL_COOKIE_FILES") or {})
                        for plat, content in row["SOCIAL_COOKIE_DATA"].items():
                            if content:
                                sc_path = f"cookies/{uid}/social_{plat}.txt"
                                await save_file(sc_path, content)
                                sc_files[plat] = sc_path
                        row["SOCIAL_COOKIE_FILES"] = sc_files
                    Deprecations.migrate_user(row)
                    user_data[uid] = row
                LOGGER.info("Users Data has been imported from MongoDB")

            if rss_exists:
                try:
                    rss_rows = await database.db.rss[PART].find({}).to_list(length=None)
                except Exception as r_err:
                    LOGGER.warning(f"RSS import failed ({r_err}); skipping.")
                    rss_rows = []
                for row in rss_rows:
                    user_id = row["_id"]
                    del row["_id"]
                    rss_dict[user_id] = row
                LOGGER.info("RSS data has been imported from MongoDB")
            database._settings_loaded = True
            save_local_backup()
        except Exception as e:
            LOGGER.warning(
                f"Failed to load settings from MongoDB ({e}); restoring local backup / config.py settings."
            )
            await database.disconnect()
            if not _restore_from_local_backup():
                Config.load_config()
                Config.load_env()
            Config.validate_required()


async def save_settings():
    if database.db is None:
        if Config.DATABASE_URL:
            await database.connect()
        if database.db is None:
            save_local_backup()
            return
    if Config.DATABASE_URL and not getattr(database, "_settings_loaded", False):
        # Never overwrite existing MongoDB settings or local backup if initial load_settings failed.
        try:
            part = str(TgClient.PARTITION or db_partition_id(TgClient.ID or (Config.BOT_TOKEN or "").split(":", 1)[0]))
            existing = await database.db.settings.config.find_one({"_id": part}, {"_id": 1})
            if existing is not None:
                LOGGER.warning("Skipping save_settings overwrite because initial DB load had not completed; loading from DB instead.")
                await load_settings()
                await update_variables()
                return
            await load_settings()
            await update_variables()
            if not getattr(database, "_settings_loaded", False):
                return
        except Exception:
            return
    save_local_backup()
    try:
        config_file = bson_safe(Config.get_all())
        if TgClient.PARTITION:
            PART = str(TgClient.PARTITION)
        else:
            PART = db_partition_id(TgClient.ID)
            TgClient.PARTITION = PART
        deploy_filter = {"_id": PART}
        await database.db.settings.config.update_one(
            deploy_filter, {"$set": config_file}, upsert=True
        )
        if await database.db.settings.aria2c.find_one(deploy_filter) is None:
            await database.db.settings.aria2c.update_one(
                deploy_filter, {"$set": bson_safe(aria2_options)}, upsert=True
            )
        if await database.db.settings.qbittorrent.find_one(deploy_filter) is None:
            await database.save_qbit_settings()
        if (
            await database.db.settings.nzb.find_one(deploy_filter) is None
            and await aiopath.exists("configs/sabnzbd/SABnzbd.ini")
        ):
            async with aiopen("configs/sabnzbd/SABnzbd.ini", "rb+") as pf:
                nzb_conf = await pf.read()
            await database.db.settings.nzb.update_one(
                deploy_filter, {"$set": {"SABnzbd__ini": nzb_conf}}, upsert=True
            )
        await database.flush_all()
    except Exception as e:
        LOGGER.warning(f"Failed to save settings to MongoDB ({e}); continuing in memory.")


async def update_variables():
    if (
        not Config.LEECH_SPLIT_SIZE
        or int(Config.LEECH_SPLIT_SIZE) > TgClient.MAX_SPLIT_SIZE
        or int(Config.LEECH_SPLIT_SIZE) in (2_000_000_000, 2_097_152_000, 4_000_000_000)
    ):
        Config.LEECH_SPLIT_SIZE = TgClient.MAX_SPLIT_SIZE

    if Config.AUTHORIZED_CHATS:
        aid = Config.AUTHORIZED_CHATS.split()
        for id_ in aid:
            chat_id, *thread_ids = id_.split("|")
            chat_id = int(chat_id.strip())
            if thread_ids:
                thread_ids = list(map(lambda x: int(x.strip()), thread_ids))
                auth_chats[chat_id] = thread_ids
            else:
                auth_chats[chat_id] = []

    if Config.SUDO_USERS:
        import re as _re
        sudo_users.clear()
        for id_ in _re.split(r"[,\s]+", str(Config.SUDO_USERS).strip()):
            if id_.strip().lstrip("-").isdigit():
                uid_val = int(id_.strip())
                if uid_val not in sudo_users:
                    sudo_users.append(uid_val)

    if Config.INCLUDED_EXTENSIONS:
        included_extensions.clear()
        for x in str(Config.INCLUDED_EXTENSIONS).split():
            x = x.strip().lower().lstrip(".")
            if x:
                included_extensions.append(f".{x}")
    if Config.EXCLUDED_EXTENSIONS:
        fx = Config.EXCLUDED_EXTENSIONS.split()
        for x in fx:
            x = x.lstrip(".")
            excluded_extensions.append(x.strip().lower())

    if Config.GDRIVE_ID:
        drives_names.append("Main")
        drives_ids.append(Config.GDRIVE_ID)
        index_urls.append(Config.INDEX_URL)
        list_drives_dict["Main"] = {
            "drive_id": Config.GDRIVE_ID,
            "index_link": Config.INDEX_URL,
        }
        categories_dict["Root"] = {
            "drive_id": Config.GDRIVE_ID,
            "index_link": Config.INDEX_URL,
        }

    if await aiopath.exists("list_drives.txt"):
        async with aiopen("list_drives.txt", "r+") as f:
            lines = await f.readlines()
            for line in lines:
                temp = line.split()
                drives_ids.append(temp[1])
                drives_names.append(temp[0].replace("_", " "))
                if len(temp) > 2:
                    index_urls.append(temp[2])
                else:
                    index_urls.append("")

                sep = 2 if temp[-1].startswith("http") else 1
                tmp = line.strip().rsplit(maxsplit=sep)
                name = "Main Custom" if tmp[0].casefold() == "Main" else tmp[0]
                list_drives_dict[name] = {
                    "drive_id": tmp[1],
                    "index_link": (tmp[2] if sep == 2 else ""),
                }

    if await aiopath.exists("shortener.txt"):
        async with aiopen("shortener.txt", "r+") as f:
            lines = await f.readlines()
            for line in lines:
                temp = line.strip().split(maxsplit=1)
                if len(temp) == 2:
                    shortener_dict[temp[0].strip().lower()] = temp[1].strip()

    if await aiopath.exists("categories.txt"):
        async with aiopen("categories.txt", "r+") as f:
            lines = await f.readlines()
            for line in lines:
                sep = 2 if line.strip().split()[-1].startswith("http") else 1
                temp = line.strip().rsplit(maxsplit=sep)
                name = "Root Custom" if temp[0].casefold() == "Root" else temp[0]
                categories_dict[name] = {
                    "drive_id": temp[1],
                    "index_link": (temp[2] if sep == 2 else ""),
                }


async def load_configurations():
    if not await aiopath.exists(".netrc"):
        async with aiopen(".netrc", "w"):
            pass

    from .cpu import service_cores

    import os, shutil
    from .torrent_manager import varno_rpc_secret

    os.environ["VARNO_RPC_SECRET"] = varno_rpc_secret()
    varno_bin = (
        shutil.which(BinConfig.ARIA2_NAME)
        or ("/usr/local/bin/varno" if await aiopath.exists("/usr/local/bin/varno") else BinConfig.ARIA2_NAME)
    )
    sab_bin = shutil.which(BinConfig.SABNZBD_NAME) or ("/usr/bin/sabnzbdplus" if await aiopath.exists("/usr/bin/sabnzbdplus") else BinConfig.SABNZBD_NAME)
    cmd = f'chmod 600 .netrc && (cp .netrc "${{HOME:-/root}}/.netrc" 2>/dev/null || true) && chmod +x setpkgs.sh && ./setpkgs.sh {varno_bin} "{service_cores()}" {Config.CPU_LIMIT}'
    if not Config.DISABLE_NZB:
        cmd += f" {sab_bin}"
    rc = await (await create_subprocess_shell(cmd)).wait()
    if rc != 0:
        LOGGER.error(f"setpkgs.sh exited with code {rc}; check Varno/SABnzbd startup logs.")

    if await aiopath.exists("cfg.zip"):
        if await aiopath.exists("/JDownloader/cfg"):
            await rmtree("/JDownloader/cfg", ignore_errors=True)
        await cmd_exec(["7z", "x", "cfg.zip", "-o/JDownloader"])

    if await aiopath.exists("accounts.zip"):
        if await aiopath.exists("accounts"):
            await rmtree("accounts", ignore_errors=True)
        await cmd_exec(["7z", "x", "-o.", "-aoa", "accounts.zip", "accounts/*.json"])
        await cmd_exec(["chmod", "-R", "777", "accounts"])
        await remove("accounts.zip")

    if not await aiopath.exists("accounts"):
        Config.USE_SERVICE_ACCOUNTS = False

    await TorrentManager.initiate()

    if Config.DISABLE_TORRENTS or not TorrentManager.qbittorrent:
        LOGGER.info("Skipping qBittorrent preferences sync (disabled or unavailable).")
    else:
        try:
            await TorrentManager.qbittorrent.app.set_preferences(qbit_options)
        except Exception as e:
            LOGGER.error(f"Failed to configure qBittorrent: {e}")
        await TorrentManager._auth_qbit()

    from ..helper.ext_utils.tunnel_monitor import apply_tunnel_url_once

    await apply_tunnel_url_once()

    PORT = getenv("PORT", "") or getenv("port", "") or getenv("BASE_URL_PORT", "") or getenv("base_url_port", "") or str(getattr(Config, "BASE_URL_PORT", "") or "8080")
    if str(PORT).isdigit():
        Config.BASE_URL_PORT = int(PORT)
    if PORT:
        access_pwd = getenv("WEB_ACCESS_PASSWORD", "") or Config.WEB_ACCESS_PASSWORD
        if not access_pwd:
            from secrets import token_bytes

            access_pwd = token_bytes(32).hex()
            Config.WEB_ACCESS_PASSWORD = access_pwd
        env = f"WEB_ACCESS_PASSWORD={access_pwd} "
        bot_loop.create_task(cmd_exec(
            f"{env}{sys.executable} -m gunicorn -k uvicorn.workers.UvicornWorker -w 1 web.wserver:app --bind 0.0.0.0:{PORT}",
            shell=True,
        ))
        bot_loop.create_task(cmd_exec(f"{sys.executable} cron_boot.py", shell=True))

    if Config.DISABLE_STREAM:
        LOGGER.info("Streaming is disabled. Skipping stream server.")
    else:
        from .stream_server import spawn_stream_server

        spawn_stream_server()


