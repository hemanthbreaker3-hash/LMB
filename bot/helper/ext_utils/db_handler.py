from functools import wraps
from importlib import import_module
from time import time
from uuid import uuid4

from aiofiles import open as aiopen
from aiofiles.os import path as aiopath
from pymongo import AsyncMongoClient
from pymongo.errors import AutoReconnect, ConnectionFailure, NetworkTimeout, PyMongoError
from pymongo.server_api import ServerApi

from ... import LOGGER, qbit_options, rss_dict, user_data, var_list
from ...core.config_manager import Config
from ...core.tg_client import TgClient, db_partition_id


def _bot_id():
    if TgClient.ID:
        return str(TgClient.ID)
    return Config.BOT_TOKEN.split(":", 1)[0]



_LOCAL_STREAM_FILE = ".streams_store.json"


def _local_load():
    try:
        from json import load as _jload
        from os.path import isfile as _isfile
        if _isfile(_LOCAL_STREAM_FILE):
            with open(_LOCAL_STREAM_FILE, "r", encoding="utf-8") as fh:
                data = _jload(fh)
                if isinstance(data, dict):
                    return data
    except Exception:
        pass
    return {"streams": {}, "playlists": {}}


def _local_save(data):
    try:
        from json import dump as _jdump
        with open(_LOCAL_STREAM_FILE, "w", encoding="utf-8") as fh:
            _jdump(data, fh)
    except Exception:
        pass


def _expired(doc):
    exp = doc.get("exp")
    return bool(exp) and time() >= exp


def _part():
    if not TgClient.PARTITION:
        TgClient.PARTITION = db_partition_id(_bot_id())
    return TgClient.PARTITION


def _new_uuid():
    return uuid4().hex


def bson_safe(val):
    if val is None or isinstance(val, (bool, int, float, str, bytes, bytearray)):
        return val
    if isinstance(val, (list, tuple, set)):
        return [bson_safe(v) for v in val]
    if isinstance(val, dict):
        out = {}
        for k, v in val.items():
            sk = str(k)
            if sk.startswith("$") or "." in sk:
                sk = sk.lstrip("$").replace(".", "_") or "_"
            out[sk] = bson_safe(v)
        return out
    return str(val)


def _safe_db(default_return=None):
    def decorator(func):
        @wraps(func)
        async def wrapper(self, *args, **kwargs):
            if self._return or self.db is None:
                if Config.DATABASE_URL:
                    await self.connect()
                if self._return or self.db is None:
                    return default_return() if callable(default_return) else default_return
            try:
                return await func(self, *args, **kwargs)
            except (AutoReconnect, ConnectionFailure, NetworkTimeout) as net_err:
                LOGGER.warning(f"MongoDB connection lost in {func.__name__} ({net_err}); reconnecting...")
                await self.connect()
                if not self._return and self.db is not None:
                    try:
                        return await func(self, *args, **kwargs)
                    except Exception as retry_err:
                        LOGGER.warning(f"MongoDB operation {func.__name__} retry failed ({retry_err}); skipping.")
                        return default_return() if callable(default_return) else default_return
                return default_return() if callable(default_return) else default_return
            except Exception as e:
                LOGGER.warning(f"MongoDB operation {func.__name__} failed ({e}); skipping.")
                return default_return() if callable(default_return) else default_return

        return wrapper

    return decorator


def _backup_file_path():
    from os import access, W_OK, path as ospath
    if ospath.isdir("/data") and access("/data", W_OK):
        return "/data/.lmb_db_backup.json"
    return ".lmb_db_backup.json"


def save_local_backup():
    try:
        if Config.DATABASE_URL and not getattr(database, "_settings_loaded", False):
            return
        from json import dump as _jdump
        from os import replace as _os_replace, path as ospath
        bpath = _backup_file_path()
        tmp = f"{bpath}.tmp"
        safe_users = {str(k): bson_safe(v) for k, v in dict(user_data).items() if isinstance(v, dict)}
        safe_rss = {str(k): bson_safe(v) for k, v in dict(rss_dict).items() if isinstance(v, dict)}
        payload = {
            "config": bson_safe(Config.get_all()),
            "users": safe_users,
            "rss": safe_rss,
        }
        with open(tmp, "w", encoding="utf-8") as fh:
            _jdump(payload, fh, ensure_ascii=False)
        _os_replace(tmp, bpath)
    except Exception as exc:
        LOGGER.debug(f"Local backup save skipped: {exc}")


def load_local_backup():
    try:
        from json import load as _jload
        from os import path as ospath
        bpath = _backup_file_path()
        if not ospath.isfile(bpath):
            return None
        with open(bpath, "r", encoding="utf-8") as fh:
            data = _jload(fh)
        return data if isinstance(data, dict) else None
    except Exception as exc:
        LOGGER.debug(f"Local backup load skipped: {exc}")
        return None


class DbManager:
    def __init__(self):
        self._return = True
        self._conn = None
        self.db = None
        self._settings_loaded = False

    async def connect(self):
        try:
            if self._conn is not None:
                try:
                    await self._conn.close()
                except Exception:
                    pass
            database_url = str(Config.DATABASE_URL or "").strip()
            if not database_url:
                self.db = None
                self._return = True
                self._conn = None
                LOGGER.error("DATABASE_URL is empty; MongoDB persistence is disabled.")
                return
            if not database_url.startswith(("mongodb://", "mongodb+srv://")):
                raise ValueError("DATABASE_URL must start with mongodb:// or mongodb+srv://")
            self._conn = AsyncMongoClient(
                database_url,
                server_api=ServerApi("1"),
                serverSelectionTimeoutMS=25000,
                connectTimeoutMS=25000,
                socketTimeoutMS=60000,
                retryWrites=True,
                retryReads=True,
            )
            await self._conn.admin.command("ping")
            self.db = self._conn.wzmlx
            self._return = False
            LOGGER.info("Connected to MongoDB successfully.")
        except (PyMongoError, Exception) as e:
            LOGGER.warning(
                f"MongoDB connection failed or timed out ({e}). Continuing with local config.py settings in memory."
            )
            if self._conn is not None:
                try:
                    await self._conn.close()
                except Exception:
                    pass
            self.db = None
            self._return = True
            self._conn = None


    async def flush_all(self):
        """Persist all in-memory user and RSS records before shutdown/restart."""
        save_local_backup()
        if self._return or self.db is None:
            if Config.DATABASE_URL:
                await self.connect()
        if self._return or self.db is None:
            LOGGER.warning("Skipping database flush: MongoDB is not connected (local backup updated).")
            return False
        failed = False
        for user_id in list(user_data):
            try:
                await self.update_user_data(user_id)
            except Exception as exc:
                failed = True
                LOGGER.error("Could not persist user data for %s: %s", user_id, exc)
        try:
            await self.rss_update_all()
        except Exception as exc:
            failed = True
            LOGGER.error("Could not persist RSS data: %s", exc)
        if failed:
            LOGGER.error("Database flush completed with errors; check the preceding logs.")
            return False
        LOGGER.info("Database flush completed: user settings and RSS data saved.")
        return True

    async def disconnect(self):
        self._return = True
        if self._conn is not None:
            try:
                await self._conn.close()
            except Exception:
                pass
        self._conn = None
        self.db = None

    @_safe_db()
    async def update_deploy_config(self):
        try:
            settings = import_module("config")
        except ModuleNotFoundError:
            settings = None
        valid_keys = set(var_list) | set(Config.get_all().keys())
        config_file = {}
        if settings is not None:
            for key, value in vars(settings).items():
                if key.startswith("__"):
                    continue
                ukey = key.upper()
                if ukey in valid_keys:
                    config_file[ukey] = bson_safe(value.strip() if isinstance(value, str) else value)
        await self.db.settings.deployConfig.replace_one(
            {"_id": _part()}, config_file, upsert=True
        )

    @_safe_db()
    async def update_config(self, dict_):
        save_local_backup()
        safe_dict = bson_safe(dict_ or {})
        if not safe_dict:
            return
        await self.db.settings.config.update_one(
            {"_id": _part()}, {"$set": safe_dict}, upsert=True
        )

    @_safe_db()
    async def update_aria2(self, key, value):
        await self.db.settings.aria2c.update_one(
            {"_id": _part()}, {"$set": {str(key): bson_safe(value)}}, upsert=True
        )

    @_safe_db()
    async def update_qbittorrent(self, key, value):
        await self.db.settings.qbittorrent.update_one(
            {"_id": _part()}, {"$set": {str(key): bson_safe(value)}}, upsert=True
        )

    @_safe_db()
    async def save_qbit_settings(self):
        await self.db.settings.qbittorrent.update_one(
            {"_id": _part()}, {"$set": bson_safe(qbit_options)}, upsert=True
        )

    @_safe_db()
    async def update_private_file(self, path):
        db_path = path.replace(".", "__")
        if await aiopath.exists(path):
            async with aiopen(path, "rb+") as pf:
                pf_bin = await pf.read()
            await self.db.settings.files.update_one(
                {"_id": _part()}, {"$set": {db_path: pf_bin}}, upsert=True
            )
            if path == "config.py":
                await self.update_deploy_config()
        else:
            await self.db.settings.files.update_one(
                {"_id": _part()}, {"$unset": {db_path: ""}}, upsert=True
            )

    @_safe_db()
    async def update_nzb_config(self):
        if not await aiopath.exists("configs/sabnzbd/SABnzbd.ini"):
            return
        async with aiopen("configs/sabnzbd/SABnzbd.ini", "rb+") as pf:
            nzb_conf = await pf.read()
        await self.db.settings.nzb.replace_one(
            {"_id": _part()}, {"SABnzbd__ini": nzb_conf}, upsert=True
        )

    @_safe_db()
    async def update_user_data(self, user_id):
        if isinstance(user_id, str) and user_id.lstrip("-").isdigit():
            uid_key = int(user_id)
            raw_data = user_data.get(uid_key) or user_data.get(user_id) or {}
        else:
            uid_key = user_id
            raw_data = user_data.get(uid_key, {})
        data = bson_safe(dict(raw_data))
        data.pop("_id", None)
        binary_keys = (
            "THUMBNAIL",
            "RCLONE_CONFIG",
            "TOKEN_PICKLE",
            "USER_COOKIE_FILE",
            "INTRO_SUB_IMAGE",
        )
        for key in binary_keys:
            data.pop(key, None)
        pipeline = [
            {
                "$replaceRoot": {
                    "newRoot": {
                        "$mergeObjects": [
                            data,
                            {
                                "$arrayToObject": {
                                    "$filter": {
                                        "input": {"$objectToArray": "$$ROOT"},
                                        "as": "field",
                                        "cond": {"$in": ["$$field.k", list(binary_keys)]},
                                    }
                                }
                            },
                        ]
                    }
                }
            }
        ]
        save_local_backup()
        if Config.DATABASE_URL and not getattr(self, "_settings_loaded", False):
            # Never run destructive $replaceRoot before initial DB load completes
            if data:
                await self.db.users[_part()].update_one({"_id": uid_key}, {"$set": data}, upsert=True)
            return
        try:
            await self.db.users[_part()].update_one({"_id": uid_key}, pipeline, upsert=True)
        except PyMongoError:
            if data:
                await self.db.users[_part()].update_one({"_id": uid_key}, {"$set": data}, upsert=True)
            else:
                await self.db.users[_part()].update_one({"_id": uid_key}, {"$setOnInsert": {"_id": uid_key}}, upsert=True)

    @_safe_db()
    async def update_user_doc(self, user_id, key, path=""):
        if path:
            async with aiopen(path, "rb+") as doc:
                doc_bin = await doc.read()
            await self.db.users[_part()].update_one(
                {"_id": user_id}, {"$set": {key: doc_bin}}, upsert=True
            )
        else:
            await self.db.users[_part()].update_one(
                {"_id": user_id}, {"$unset": {key: ""}}, upsert=True
            )

    @_safe_db()
    async def rss_update_all(self):
        for user_id in list(rss_dict.keys()):
            await self.db.rss[_part()].replace_one(
                {"_id": user_id}, bson_safe(rss_dict[user_id]), upsert=True
            )

    @_safe_db()
    async def rss_update(self, user_id):
        await self.db.rss[_part()].replace_one(
            {"_id": user_id}, bson_safe(rss_dict[user_id]), upsert=True
        )

    @_safe_db()
    async def rss_delete(self, user_id):
        await self.db.rss[_part()].delete_one({"_id": user_id})

    @_safe_db()
    async def add_incomplete_task(
        self, cid, link, tag, command="", user_id=0, reply_to_msg_id=0, dump_msg_id=0
    ):
        await self.db.tasks[_part()].update_one(
            {"link": link},
            {
                "$setOnInsert": {
                    "_id": _new_uuid(),
                    "cid": cid,
                    "tag": tag,
                    "link": link,
                    "command": command,
                    "user_id": user_id,
                    "reply_to_msg_id": reply_to_msg_id,
                    "dump_msg_id": dump_msg_id,
                }
            },
            upsert=True,
        )

    @_safe_db()
    async def update_task_dump_msg(self, link, dump_chat, dump_msg_id):
        await self.db.tasks[_part()].update_one(
            {"link": link},
            {"$set": {"dump_msg_id": dump_msg_id, "dump_chat": dump_chat}},
        )

    async def add_stream(
        self, token, chat_id, msg_id, poster=None, exp=None, pl=None, pi=0
    ):
        doc = {"cid": int(chat_id), "mid": int(msg_id)}
        if isinstance(poster, str):
            doc["purl"] = poster
        elif poster:
            doc["pcid"] = int(poster[0])
            doc["pmid"] = int(poster[1])
        if exp:
            doc["exp"] = int(exp)
        if pl:
            doc["pl"] = pl
            doc["pi"] = int(pi)
        if self._return or self.db is None:
            data = _local_load()
            data["streams"][token] = doc
            _local_save(data)
            return
        try:
            await self.db.streams[_part()].update_one({"_id": token}, {"$set": doc}, upsert=True)
        except Exception as e:
            LOGGER.warning(f"MongoDB operation add_stream failed ({e}); using local fallback.")
            data = _local_load()
            data["streams"][token] = doc
            _local_save(data)
        return

    @_safe_db(default_return=None)
    async def get_stream_art(self, token):
        doc = await self.db.streams[_part()].find_one({"_id": token})
        if not doc:
            return None
        if _expired(doc):
            await self.rm_stream(token)
            return None
        if doc.get("purl"):
            return ("url", doc["purl"])
        if doc.get("pcid") and doc.get("pmid"):
            return ("tg", (doc["pcid"], doc["pmid"]))
        return None

    @_safe_db(default_return=None)
    async def get_stream_nav(self, token):
        doc = await self.db.streams[_part()].find_one({"_id": token})
        if doc and _expired(doc):
            await self.rm_stream(token)
            return None
        if doc and doc.get("pl"):
            return (doc["pl"], int(doc.get("pi") or 0))
        owner = await self.db.playlists[_part()].find_one({"items": token})
        if not owner:
            return None
        if _expired(owner):
            await self.rm_playlist(owner["_id"])
            return None
        items = owner.get("items") or []
        return (owner["_id"], items.index(token) if token in items else 0)

    async def find_stream(self, chat_id, msg_id):
        if not (self._return or self.db is None):
            try:
                doc = await self.db.streams[_part()].find_one(
                    {"cid": int(chat_id), "mid": int(msg_id), "exp": {"$exists": False}}
                )
                if doc:
                    return doc["_id"]
            except Exception as e:
                LOGGER.warning(f"MongoDB operation find_stream failed ({e}); checking local fallback.")
        data = _local_load()
        for tok, doc in data.get("streams", {}).items():
            if doc.get("cid") == int(chat_id) and doc.get("mid") == int(msg_id) and not doc.get("exp"):
                return tok
        return None

    async def get_stream(self, token):
        doc = None
        if not (self._return or self.db is None):
            try:
                doc = await self.db.streams[_part()].find_one({"_id": token})
            except Exception as e:
                LOGGER.warning(f"MongoDB operation get_stream failed ({e}); checking local fallback.")
        if doc is None:
            doc = _local_load().get("streams", {}).get(token)
        if not doc:
            return None
        if _expired(doc):
            await self.rm_stream(token)
            return None
        return (doc["cid"], doc["mid"])

    async def rm_stream(self, token):
        data = _local_load()
        if token in data.get("streams", {}):
            data["streams"].pop(token, None)
            _local_save(data)
        if not (self._return or self.db is None):
            try:
                await self.db.streams[_part()].delete_one({"_id": token})
            except Exception as e:
                LOGGER.warning(f"MongoDB operation rm_stream failed ({e}).")

    @_safe_db()
    async def add_playlist(self, token, name, items, poster=None, exp=None):
        doc = {"name": name or "", "items": list(items)}
        doc["purl"] = poster if isinstance(poster, str) else None
        doc["pcid"] = int(poster[0]) if poster and not isinstance(poster, str) else None
        doc["pmid"] = int(poster[1]) if poster and not isinstance(poster, str) else None
        if exp:
            doc["exp"] = int(exp)
        await self.db.playlists[_part()].update_one(
            {"_id": token},
            {"$set": doc},
            upsert=True,
        )

    @_safe_db(default_return=None)
    async def get_playlist(self, token):
        doc = await self.db.playlists[_part()].find_one({"_id": token})
        if not doc:
            return None
        if _expired(doc):
            await self.rm_playlist(token)
            return None
        return {
            "name": doc.get("name") or "",
            "items": doc.get("items") or [],
            "purl": doc.get("purl"),
            "pcid": doc.get("pcid"),
            "pmid": doc.get("pmid"),
        }

    @_safe_db()
    async def rm_playlist(self, token):
        await self.db.playlists[_part()].delete_one({"_id": token})

    @_safe_db()
    async def save_plugin(self, name, state):
        doc = {k: v for k, v in (state or {}).items() if k != "_id"}
        await self.db.plugins[_part()].update_one(
            {"_id": name}, {"$set": doc}, upsert=True
        )

    @_safe_db(default_return=dict)
    async def get_plugins(self):
        out = {}
        async for doc in self.db.plugins[_part()].find({}):
            name = doc.pop("_id")
            out[name] = doc
        return out

    @_safe_db()
    async def set_plugin_enabled(self, name, enabled):
        await self.db.plugins[_part()].update_one(
            {"_id": name}, {"$set": {"enabled": bool(enabled)}}, upsert=True
        )

    @_safe_db()
    async def save_plugin_config(self, name, config):
        await self.db.plugins[_part()].update_one(
            {"_id": name}, {"$set": {"config": config or {}}}, upsert=True
        )

    @_safe_db()
    async def rm_plugin(self, name):
        await self.db.plugins[_part()].delete_one({"_id": name})

    @_safe_db(default_return=list)
    async def get_pm_uids(self):
        return [doc["_id"] async for doc in self.db.pm_users[_part()].find({})]

    @_safe_db()
    async def set_pm_users(self, user_id):
        if not bool(await self.db.pm_users[_part()].find_one({"_id": user_id})):
            await self.db.pm_users[_part()].insert_one({"_id": user_id})
            LOGGER.info(f"New PM User Added : {user_id}")

    @_safe_db()
    async def rm_pm_user(self, user_id):
        await self.db.pm_users[_part()].delete_one({"_id": user_id})

    @_safe_db()
    async def rm_complete_task(self, link):
        await self.db.tasks[_part()].delete_one({"link": link})

    @_safe_db(default_return=dict)
    async def get_incomplete_tasks(self):
        notifier_dict = {}
        if await self.db.tasks[_part()].find_one():
            rows = self.db.tasks[_part()].find({})
            async for row in rows:
                link = row.get("link") or row.get("_id")
                if not link:
                    continue
                cid = row["cid"]
                tag = row["tag"]
                task_data = {
                    "link": link,
                    "command": row.get("command", ""),
                    "user_id": row.get("user_id", 0),
                    "reply_to_msg_id": row.get("reply_to_msg_id", 0),
                    "dump_msg_id": row.get("dump_msg_id", 0),
                    "dump_chat": row.get("dump_chat", 0),
                }
                if cid in notifier_dict:
                    if tag in notifier_dict[cid]:
                        notifier_dict[cid][tag].append(task_data)
                    else:
                        notifier_dict[cid][tag] = [task_data]
                else:
                    notifier_dict[cid] = {tag: [task_data]}
        return notifier_dict

    @_safe_db()
    async def drop_incomplete_tasks(self):
        await self.db.tasks[_part()].drop()

    @_safe_db()
    async def register_cleanup_path(self, path, task_mid=None, kind="task"):
        """Persist a task/temp path in MongoDB so it is never forgotten across crashes or restarts."""
        if not path:
            return
        from os import path as ospath
        norm = ospath.abspath(str(path))
        doc = {
            "_id": norm,
            "path": norm,
            "mid": str(task_mid or ""),
            "kind": str(kind or "task"),
            "status": "active",
            "updated_at": time(),
        }
        await self.db.cleanup[_part()].replace_one({"_id": norm}, doc, upsert=True)

    @_safe_db()
    async def mark_cleanup_pending(self, path, reason="done"):
        """Mark a tracked path as pending erasure before deletion so mid-delete crashes still finish cleaning."""
        if not path:
            return
        from os import path as ospath
        norm = ospath.abspath(str(path))
        await self.db.cleanup[_part()].update_one(
            {"_id": norm},
            {
                "$set": {
                    "path": norm,
                    "status": "pending",
                    "reason": str(reason or "done"),
                    "updated_at": time(),
                }
            },
            upsert=True,
        )

    @_safe_db()
    async def unregister_cleanup_path(self, path):
        """Remove a tracked path from MongoDB only after it is confirmed erased from disk."""
        if not path:
            return
        from os import path as ospath
        norm = ospath.abspath(str(path))
        await self.db.cleanup[_part()].delete_one({"_id": norm})

    @_safe_db(default_return=list)
    async def get_cleanup_paths(self):
        """Return all persisted cleanup records for this bot instance."""
        rows = []
        cursor = self.db.cleanup[_part()].find({})
        async for row in cursor:
            rows.append(row)
        return rows

    @_safe_db()
    async def trunc_table(self, name):
        await self.db[name][_part()].drop()


database = DbManager()
