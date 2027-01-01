from asyncio import (
    create_subprocess_exec,
    create_subprocess_shell,
    run_coroutine_threadsafe,
    sleep,
)
from asyncio.subprocess import PIPE
from datetime import datetime
from concurrent.futures import ThreadPoolExecutor
from functools import partial, wraps
from hashlib import sha256
from hmac import new as hmac_new
from os import path as ospath
from re import compile as re_compile, match as re_match
from secrets import token_bytes

from aiofiles import open as aiopen
from aiofiles.os import mkdir
from aiofiles.os import path as aiopath
from niquests import AsyncSession
from pyrogram.enums import ButtonStyle, ChatType
from pyrogram.handlers import MessageHandler

from ... import LOGGER, bot_loop, user_data
from ...core.config_manager import Config
from ..telegram_helper.button_build import ButtonMaker
from .db_handler import database
from .help_messages import (
    CLONE_HELP_DICT,
    MIRROR_HELP_DICT,
)
from .telegraph_helper import telegraph

_SERVICE_PWD_SALT = b"wzmlx_v3_service_pwd_salt"
_PIN_SALT = b"wzmlx_v3_pin_salt"
_PIN_LEN = 4
_PIN_RATE_LIMIT = 5
_PIN_RATE_WINDOW = 60

_cached_secret_bytes = None


def _shared_secret():
    global _cached_secret_bytes
    secret = Config.WEB_ACCESS_PASSWORD
    if not secret:
        if _cached_secret_bytes is None:
            _cached_secret_bytes = token_bytes(32)
        return _cached_secret_bytes
    return secret.encode("utf-8") if isinstance(secret, str) else secret


def derive_service_password(bot_id, service):
    if not bot_id:
        bot_id = "0"
    secret = _shared_secret()
    digest = hmac_new(
        _SERVICE_PWD_SALT,
        f"{bot_id}:{service}".encode("utf-8"),
        sha256,
    )
    digest.update(secret)
    raw = digest.hexdigest()
    return raw[:20] + raw[-4:]


def _resolve_bot_id():
    token = Config.BOT_TOKEN
    if not isinstance(token, str) or not token.strip():
        return "0"
    token = token.strip()
    return (token.split(":", 1)[0] or "0").strip()


def derive_pin(gid, bot_id):
    if not gid:
        return None
    if not bot_id:
        bot_id = "0"
    sig = hmac_new(
        _PIN_SALT,
        f"{gid}|{bot_id}".encode("utf-8"),
        sha256,
    ).hexdigest()
    digits = "".join(c for c in sig if c.isdigit())[:_PIN_LEN]
    if len(digits) < _PIN_LEN:
        digits = (digits + sig).ljust(_PIN_LEN, "0")[:_PIN_LEN]
    return digits


def verify_pin(gid, pin, bot_id):
    if not gid or not pin:
        return False
    if not pin.isdigit() or len(pin) != _PIN_LEN:
        return False
    expected = derive_pin(gid, bot_id)
    if not expected:
        return False
    return (
        hmac_new(_PIN_SALT, expected.encode(), sha256).hexdigest()
        == hmac_new(_PIN_SALT, pin.encode(), sha256).hexdigest()
    )


COMMAND_USAGE = {}

THREAD_POOL_SIZE = max(1, int(__import__("os").environ.get("BOT_THREAD_POOL_SIZE", "256")))
THREAD_POOL = ThreadPoolExecutor(max_workers=THREAD_POOL_SIZE)


class SetInterval:
    def __init__(self, interval, action, *args, **kwargs):
        self.interval = interval
        self.action = action
        self.task = bot_loop.create_task(self._set_interval(*args, **kwargs))

    async def _set_interval(self, *args, **kwargs):
        while True:
            await sleep(self.interval)
            await self.action(*args, **kwargs)

    def cancel(self):
        self.task.cancel()


def _build_command_usage(help_dict, command_key):
    buttons = ButtonMaker()
    cmd_list = list(help_dict.keys())[1:]
    cmd_pages = [cmd_list[i : i + 10] for i in range(0, len(cmd_list), 10)]
    temp_store = []

    for i, page in enumerate(cmd_pages):
        for name in page:
            buttons.data_button(name, f"help {command_key} {name} {i}")
        if len(cmd_pages) > 1:
            if i > 0:
                buttons.data_button("⫷", f"help pre {command_key} {i - 1}", "l_body")
            if i < len(cmd_pages) - 1:
                buttons.data_button("⫸", f"help nex {command_key} {i + 1}", "l_body")
        buttons.data_button("Close", "help close", "footer", style=ButtonStyle.DANGER)
        temp_store.append(buttons.build_menu(2))
        buttons.reset()

    COMMAND_USAGE[command_key] = [help_dict["main"], *temp_store]


def create_help_buttons():
    from .help_messages import CRUNCHY_HELP_DICT, GDL_HELP_DICT, YT_HELP_DICT
    _build_command_usage(MIRROR_HELP_DICT, "mirror")
    _build_command_usage(CLONE_HELP_DICT, "clone")
    _build_command_usage(YT_HELP_DICT, "yt")
    _build_command_usage(CRUNCHY_HELP_DICT, "cr")
    _build_command_usage(GDL_HELP_DICT, "gdl")


def compare_versions(v1, v2):
    try:
        v1, v2 = (
            list(map(int, v.split("-")[0].lstrip("v").split("."))) for v in (v1, v2)
        )
    except (ValueError, IndexError, AttributeError):
        return f"Check Versions Manually | Local: {v1} | Latest: {v2}"
    return (
        "New Version Update is Available! Check Now!"
        if v1 < v2
        else (
            "More Updated! Kindly Contribute in Official"
            if v1 > v2
            else "Already up to date with latest version"
        )
    )


def bt_selection_buttons(id_, message=None):
    gid = id_[:12] if len(id_) > 25 else id_
    bot_id = _resolve_bot_id()
    pin = derive_pin(id_, bot_id)
    buttons = ButtonMaker()
    private = bool(
        message is not None
        and getattr(message, "chat", None) is not None
        and message.chat.type == ChatType.PRIVATE
        and str(Config.BASE_URL).startswith("https://")
    )
    add_open = buttons.web_app_button if private else buttons.url_button
    if Config.WEB_PINCODE:
        add_open(
            "Select Files",
            f"{Config.BASE_URL}/app/files?gid={id_}",
            style=ButtonStyle.PRIMARY,
        )
        buttons.data_button("Pincode", f"sel pin {gid} {pin}")
    else:
        add_open(
            "Select Files",
            f"{Config.BASE_URL}/app/files?gid={id_}&pin={pin}",
            style=ButtonStyle.PRIMARY,
        )
    buttons.data_button(
        "Done Selecting", f"sel done {gid} {id_}", style=ButtonStyle.SUCCESS
    )
    buttons.data_button("Cancel", f"sel cancel {gid}", style=ButtonStyle.DANGER)
    return buttons.build_menu(2)


async def get_telegraph_list(telegraph_content):
    path = [
        (
            await telegraph.create_page(
                title="Mirror-Leech-Bot Drive Search", content=content
            )
        )["path"]
        for content in telegraph_content
    ]
    if len(path) > 1:
        await telegraph.edit_telegraph(path, telegraph_content)
    buttons = ButtonMaker()
    buttons.url_button("🔎 VIEW", f"https://telegra.ph/{path[0]}")
    return buttons.build_menu(1)


def handleIndex(index, lst):
    if not lst:
        return 0
    return index % len(lst)


def _is_link_token(token):
    if not isinstance(token, str):
        return False
    t = token.strip()
    if not t:
        return False
    low = t.lower()
    if low in ("rcl", "gdl") or "://" in low:
        return True
    if low.startswith((
        "http://", "https://", "magnet:", "tg://", "ftp://", "ftps://", "mega:", "www.",
        "mtp:", "tp:", "sa:", "mrcc:", "mt:",
    )):
        return True
    if re_match(r"^[a-zA-Z][a-zA-Z0-9_.-]*:(?:/|\S+)", t):
        return True
    return False


def _is_strict_url_token(token):
    """True only for real URLs/protocols (never false-positives on titles like 'Re:Zero' or 'Part:1')."""
    if not isinstance(token, str):
        return False
    low = token.strip().lower()
    if not low:
        return False
    return "://" in low or low.startswith((
        "http://", "https://", "magnet:", "tg://", "ftp://", "ftps://", "mega:", "www.",
        "mtp:", "tp:", "sa:", "mrcc:", "mt:",
    ))


def arg_parser(items, arg_base):
    if not items:
        return

    i = 0
    total = len(items)

    bool_arg_set = {
        "-b",
        "-e",
        "-z",
        "-s",
        "-j",
        "-d",
        "-sv",
        "-ss",
        "-f",
        "-fd",
        "-fu",
        "-sync",
        "-hl",
        "-doc",
        "-med",
        "-ut",
        "-bt",
        "-yt",
        "-ad",
        "-seedr",
        "-ht",
        "-trackmanager",
        "-tr",
        "-track",
        "-tm",
        "-te",
        "-tc",
        "-en",
        "-tmv",
        "-as",
        "-audosplit",
        "-audiosplit",
        "-bh",
        "-zim",
        "-zipimages",
        "-mv",
        "-am",
        "-merge",
        "-nodump",
        "-ses",
        "-tb",
        "-wvd",
        "-l",
    }
    always_bool_flags = {
        "-s",
        "-j",
        "-f",
        "-fd",
        "-fu",
        "-sync",
        "-hl",
        "-doc",
        "-med",
        "-ut",
        "-bt",
        "-yt",
        "-ad",
        "-bh",
        "-seedr",
        "-ht",
        "-trackmanager",
        "-tr",
        "-track",
        "-tm",
        "-te",
        "-tc",
        "-en",
        "-tmv",
        "-as",
        "-audosplit",
        "-audiosplit",
        "-zim",
        "-zipimages",
        "-mv",
        "-am",
        "-merge",
        "-nodump",
        "-ses",
        "-tb",
        "-wvd",
        "-l",
    }
    optional_val_bool_flags = {"-e", "-z", "-b", "-d", "-sv", "-ss"}

    # DISABLE_BULK / DISABLE_MULTI / DISABLE_SEED are enforced after the loop
    # so the parser cannot overwrite them back to True / user values.

    link_tokens = []

    while i < total:
        part = items[i]

        if part in arg_base:
            if (i + 1 == total and part in bool_arg_set) or (part in always_bool_flags):
                arg_base[part] = True
            elif part in optional_val_bool_flags:
                # -e, -z, -b, -d, -sv, -ss take at most 1 optional non-link, non-flag argument.
                # -sv only consumes <total> or <total:clip> (e.g. 70:5); -ss only consumes an integer count (e.g. 6).
                next_tok = items[i + 1] if i + 1 < total else None
                if next_tok is None or next_tok in arg_base or _is_link_token(next_tok):
                    arg_base[part] = True
                elif part == "-sv" and not re_match(r"^\d+(?::\d+)?$", next_tok):
                    arg_base[part] = True
                elif part == "-ss" and not next_tok.isdigit():
                    arg_base[part] = True
                else:
                    arg_base[part] = next_tok
                    i += 1
            else:
                sub_list = []
                for j in range(i + 1, total):
                    if items[j] in arg_base:
                        if (part == "-c" and items[j] == "-c") or (
                            part == "-gc" and items[j] == "-gc"
                        ):
                            sub_list.append(items[j])
                            continue
                        if part in bool_arg_set and not sub_list:
                            arg_base[part] = True
                            break
                        if not sub_list:
                            break
                        if part == "-ff":
                            check = " ".join(sub_list).strip()
                            if check.startswith("[") and check.endswith("]"):
                                break
                            elif not check.startswith("["):
                                break
                        else:
                            # For -n and all non-ff flags, any next flag cleanly ends the value
                            # (even if the name starts with '[' like '-n [TD] King 2026 -am').
                            break
                    # -id / -i / -sp only ever take 1 token
                    if sub_list and part in ("-id", "-i", "-sp"):
                        break
                    # Stop consuming value tokens if a URL/link appears after a value flag.
                    # For -n / -m (unquoted names), only stop on real URLs so titles like 'Re:Zero' stay intact.
                    if sub_list and part not in ("-opt", "-h"):
                        if part in ("-n", "-m"):
                            if _is_strict_url_token(items[j]):
                                break
                        elif _is_link_token(items[j]):
                            break
                    sub_list.append(items[j])
                if sub_list:
                    if part == "-ff":
                        first_item = sub_list[0]
                        if not first_item.startswith("["):
                            if not isinstance(arg_base[part], set):
                                arg_base[part] = set()
                            for s_item in sub_list:
                                arg_base[part].add(s_item)
                            i += len(sub_list)
                        else:
                            arg_base[part] = " ".join(sub_list)
                            i += len(sub_list)
                    else:
                        joined = " ".join(sub_list)
                        if (
                            part not in ("-opt", "-ff")
                            and len(joined) >= 2
                            and joined[0] == joined[-1]
                            and joined[0] in ('"', "'")
                        ):
                            joined = joined[1:-1]
                        arg_base[part] = joined
                        i += len(sub_list)
                elif part in bool_arg_set:
                    arg_base[part] = True
        else:
            link_tokens.append(part)

        i += 1

    if Config.DISABLE_BULK and "-b" in arg_base:
        arg_base["-b"] = False
    if Config.DISABLE_MULTI and "-i" in arg_base:
        arg_base["-i"] = 0
    if Config.DISABLE_SEED and "-d" in arg_base:
        arg_base["-d"] = False

    if "link" in arg_base and link_tokens and not arg_base["link"]:
        # First token is the primary link; any further URL-like tokens are
        # extra multi links (e.g. `/l -i 2 -m name -e url1 url2`).
        primary = link_tokens[0]
        extras = []
        for tok in link_tokens[1:]:
            if _is_link_token(tok):
                extras.append(tok)
            else:
                # Non-link trailing text stays with primary only when nothing
                # URL-like followed; otherwise ignore noise.
                if not extras:
                    primary = f"{primary} {tok}".strip()
        arg_base["link"] = primary
        if extras:
            arg_base["_extra_links"] = extras


def get_size_bytes(size):
    try:
        size = str(size).strip().lower()
        if "k" in size:
            return int(float(size.split("k")[0]) * 1024)
        elif "m" in size:
            return int(float(size.split("m")[0]) * 1048576)
        elif "g" in size:
            return int(float(size.split("g")[0]) * 1073741824)
        elif "t" in size:
            return int(float(size.split("t")[0]) * 1099511627776)
        elif size.replace(".", "", 1).isdigit():
            return int(float(size))
    except (ValueError, TypeError):
        pass
    return 0


async def get_content_type(url):
    try:
        async with AsyncSession() as client:
            response = await client.head(url, allow_redirects=True)
            return response.headers.get("Content-Type")
    except Exception:
        return None


def update_user_ldata(id_, key, value):
    if isinstance(id_, str) and id_.lstrip("-").isdigit():
        id_ = int(id_)
    user_data.setdefault(id_, {})
    user_data[id_][key] = value


def fetch_drive_cat(user_id, force=False):
    user_dict = user_data.get(user_id, {})
    if (Config.DRIVE_CATEGORY_MODE and user_dict.get("drive_cat_mode", False)) or force:
        return user_dict.get("DRIVE_CAT", {})
    return {}


async def cmd_exec(cmd, shell=False, env=None):
    if shell:
        proc = await create_subprocess_shell(cmd, stdout=PIPE, stderr=PIPE, env=env)
    else:
        proc = await create_subprocess_exec(*cmd, stdout=PIPE, stderr=PIPE, env=env)
    stdout, stderr = await proc.communicate()
    try:
        stdout = stdout.decode().strip()
    except Exception:
        stdout = "Unable to decode the response!"
    try:
        stderr = stderr.decode().strip()
    except Exception:
        stderr = "Unable to decode the error!"
    return stdout, stderr, proc.returncode


def new_thread(func):
    """Schedule an async helper on the bot event loop and return its task."""
    @wraps(func)
    def wrapper(*args, **kwargs):
        return bot_loop.create_task(func(*args, **kwargs))

    return wrapper


def new_task(func):
    @wraps(func)
    async def wrapper(*args, **kwargs):
        task = bot_loop.create_task(func(*args, **kwargs))
        return task

    return wrapper


async def sync_to_async(func, *args, wait=True, **kwargs):
    import asyncio
    pfunc = partial(func, *args, **kwargs)
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        loop = bot_loop
    future = loop.run_in_executor(THREAD_POOL, pfunc)
    return await future if wait else future


def async_to_sync(func, *args, wait=True, **kwargs):
    future = run_coroutine_threadsafe(func(*args, **kwargs), bot_loop)
    return future.result() if wait else future


def loop_thread(func):
    @wraps(func)
    def wrapper(*args, wait=False, **kwargs):
        future = run_coroutine_threadsafe(func(*args, **kwargs), bot_loop)
        return future.result() if wait else future

    return wrapper


def safe_int(value, default=0):
    try:
        return int(value)
    except (ValueError, TypeError):
        return default


def extract_dest_mode(value):
    if not isinstance(value, str):
        return None
    low = value.strip().lower()
    if low.startswith("b:"):
        return "bot"
    if low.startswith("u:"):
        return "user"
    if low.startswith("h:"):
        return "both"
    return None


def parse_dest(value, user_id=None):
    if isinstance(value, int) or not value:
        return value, None
    chat, _, thread = str(value).partition("|")
    chat = chat.strip()
    thread = thread.strip()
    if chat.lstrip("-").isdigit():
        chat = int(chat)
    return chat, int(thread) if thread.isdigit() else None


def dump_chats_for(user_id):
    owned = Config.LEECH_DUMP_CHATS or {}
    mine = user_data.get(user_id, {}).get("LEECH_DUMP_CHATS")
    if not isinstance(mine, dict) or not mine:
        return dict(owned)
    return {**owned, **mine}

class GitInfo:
    def __init__(self):
        self._hash = ""
        self._repo_url = ""
        self._commit_message = ""
        self._commit_time = ""

    async def init(self):
        try:
            self._hash = (await cmd_exec(["git", "rev-parse", "--short", "HEAD"]))[0]
        except Exception:
            self._hash = "unknown"
        try:
            url = (await cmd_exec(["git", "remote", "get-url", "origin"]))[0]
            if url.startswith("https://") and "@" in url:
                url = "https://" + url.split("@", 1)[1]
            self._repo_url = url.rstrip(".git")
        except Exception:
            self._repo_url = ""
        try:
            self._commit_message = (
                await cmd_exec(["git", "log", "-1", "--format=%s"])
            )[0]
        except Exception:
            self._commit_message = ""
        try:
            self._commit_time = (await cmd_exec(["git", "log", "-1", "--format=%ci"]))[
                0
            ]
        except Exception:
            self._commit_time = ""

    def commit_hash(self):
        return self._hash or "unknown"

    def commit_url(self):
        h = self.commit_hash()
        if self._repo_url and h != "unknown":
            return f"{self._repo_url}/commit/{h}"
        return ""

    def commit_msg(self):
        return self._commit_message or ""

    def commit_time(self):
        return self._commit_time or ""

    def commit_date(self):
        if not self._commit_time:
            return ""
        try:
            dt = datetime.strptime(
                self._commit_time.split(" +")[0].split(" -")[0],
                "%Y-%m-%d %H:%M:%S",
            )
            return dt.strftime("%d/%m/%Y (%H:%M)")
        except Exception:
            return self._commit_time


git_info = GitInfo()


async def download_image_url(url):
    path = "Images/"
    if not await aiopath.isdir(path):
        await mkdir(path)
    image_name = url.split("/")[-1].split("?")[0]
    des_dir = ospath.join(path, image_name)
    try:
        async with AsyncSession() as client:
            client.headers.update({"User-Agent": "Mozilla/5.0"})
            resp = await client.get(url, allow_redirects=True, timeout=15)
            if resp.status_code == 200:
                async with aiopen(des_dir, "wb") as f:
                    await f.write(resp.content)
                return des_dir
        LOGGER.error(f"Failed to download image from {url}: status {resp.status_code}")
    except Exception as e:
        LOGGER.error(f"Failed to download image from {url}: {e}")
    return None


async def _fetch_wallpaperflare(client, query, page, seen):
    base_url = "https://www.wallpaperflare.com/search"
    img_pattern = re_compile(
        r'data-src="(https://c4\.wallpaperflare\.com/wallpaper[^"]+)"'
    )
    url = f"{base_url}?wallpaper={query}&width=1280&height=720&page={page}"
    try:
        resp = await client.get(url, allow_redirects=True, timeout=15)
        if resp.status_code != 200:
            return []
        return [m for m in img_pattern.findall(resp.text) if m not in seen]
    except Exception as e:
        LOGGER.warning(f"WallpaperFlare fetch failed [{query} p{page}]: {e}")
        return []


async def _fetch_peapix(client, country, seen):
    url = f"https://peapix.com/bing/feed?country={country}"
    try:
        resp = await client.get(url, allow_redirects=True, timeout=15)
        if resp.status_code != 200:
            LOGGER.warning(f"Peapix fetch failed: status {resp.status_code}")
            return []
        data = resp.json()
        return [
            item["fullUrl"]
            for item in data
            if "fullUrl" in item and item["fullUrl"] not in seen
        ]
    except Exception as e:
        LOGGER.warning(f"Peapix fetch failed: {e}")
        return []


async def _fetch_wallhaven(client, query, page, seen):
    url = f"https://wallhaven.cc/api/v1/search?q={query}&categories=111&purity=100&sorting=relevance&page={page}"
    try:
        resp = await client.get(url, allow_redirects=True, timeout=15)
        if resp.status_code != 200:
            LOGGER.warning(
                f"Wallhaven fetch failed [{query} p{page}]: status {resp.status_code}"
            )
            return []
        data = resp.json()
        return [
            item["path"]
            for item in data.get("data", [])
            if "path" in item and item["path"] not in seen
        ]
    except Exception as e:
        LOGGER.warning(f"Wallhaven fetch failed [{query} p{page}]: {e}")
        return []


async def search_images():
    if not Config.USE_IMAGES:
        return

    LOGGER.info("IMG_SEARCH: Starting background image fetch...")
    sources = (
        Config.IMG_SOURCES
        if isinstance(Config.IMG_SOURCES, list)
        else ["wallpaperflare"]
    )
    query_list = []
    if Config.IMG_SEARCH:
        query_list = [
            q.strip().replace(" ", "+")
            for q in Config.IMG_SEARCH.replace("'", "").replace('"', "").split(",")
            if q.strip()
        ]

    if not query_list:
        if "peapix" not in sources:
            return

    total_pages = max(Config.IMG_PAGE or 1, 1)
    seen = set(Config.IMAGES) if isinstance(Config.IMAGES, list) else set()
    new_images = []

    try:
        async with AsyncSession() as client:
            client.headers.update({"User-Agent": "Mozilla/5.0"})
            if "wallpaperflare" in sources:
                for query in query_list:
                    for page in range(1, total_pages + 1):
                        results = await _fetch_wallpaperflare(client, query, page, seen)
                        for url in results:
                            if url not in seen:
                                seen.add(url)
                                new_images.append(url)

            if "peapix" in sources:
                results = await _fetch_peapix(client, "us", seen)
                for url in results:
                    if url not in seen:
                        seen.add(url)
                        new_images.append(url)

            if "wallhaven" in sources:
                for query in query_list:
                    for page in range(1, total_pages + 1):
                        results = await _fetch_wallhaven(client, query, page, seen)
                        for url in results:
                            if url not in seen:
                                seen.add(url)
                                new_images.append(url)
    except Exception as e:
        LOGGER.error(f"search_images error: {e}")
        return

    if new_images:
        if not isinstance(Config.IMAGES, list):
            Config.IMAGES = []
        Config.IMAGES.extend(new_images)
        Config.STATUS_LIMIT = 2
        LOGGER.info(
            f"IMG_SEARCH: fetched {len(new_images)} new images (total: {len(Config.IMAGES)})"
        )
        if Config.DATABASE_URL:
            await database.update_config(
                {"IMAGES": Config.IMAGES, "STATUS_LIMIT": Config.STATUS_LIMIT}
            )


def _find_command_filters(flt):
    if hasattr(flt, "commands"):
        yield flt
    for attr in ("base", "other"):
        if child := getattr(flt, attr, None):
            yield from _find_command_filters(child)


def _build_command_map():
    from ...core.tg_client import TgClient

    mapping = {}
    for group in TgClient.bot.dispatcher.groups.values():
        for handler in group:
            if not isinstance(handler, MessageHandler):
                continue
            if handler.filters is None:
                continue
            for cmd_filter in _find_command_filters(handler.filters):
                for cmd in cmd_filter.commands:
                    mapping[cmd] = handler.callback
    return mapping


def resolve_command(command_str):
    cmd_name = command_str.strip().lstrip("/").split(maxsplit=1)[0]
    mapping = _build_command_map()
    handler = mapping.get(cmd_name)
    if handler is None and Config.CMD_SUFFIX:
        handler = mapping.get(cmd_name + Config.CMD_SUFFIX)
    if handler is None:
        LOGGER.warning(f"Unknown command '{cmd_name}' (from '{command_str}')")
    return handler




def parse_yt_opt(raw_opt):
    """Safely parse -opt from either a Python dict literal or pipe-separated key:value pairs (with ^ numeric prefix)."""
    if not raw_opt:
        return {}
    if isinstance(raw_opt, dict):
        return raw_opt
    from ast import literal_eval

    text = str(raw_opt).strip()
    if text.startswith("{") and text.endswith("}"):
        val = literal_eval(text)
        if not isinstance(val, dict):
            raise ValueError("yt-dlp/gallery-dl options must be a dict")
        return val
    parsed = {}
    for item in text.split("|"):
        item = item.strip()
        if not item or ":" not in item:
            continue
        k, v = item.split(":", 1)
        k = k.strip()
        v = v.strip()
        if v.startswith("^"):
            num_str = v[1:].strip()
            try:
                v = literal_eval(num_str)
            except Exception:
                try:
                    v = float(num_str)
                except Exception:
                    v = num_str
        elif v in ("True", "true"):
            v = True
        elif v in ("False", "false"):
            v = False
        elif v in ("None", "none"):
            v = None
        parsed[k] = v
    return parsed


def build_multi_options(input_list, primary_link="", extra_links=None):
    """Preserve all command flags (quoted safely) for -i multi-task spawning."""
    from shlex import quote as shlex_quote

    tokens = list(input_list or [])
    if tokens and tokens[0].startswith("/"):
        tokens = tokens[1:]

    skip_links = set()
    if primary_link and isinstance(primary_link, str):
        skip_links.add(primary_link.strip())
    for lk in extra_links or ():
        if isinstance(lk, str) and lk.strip():
            skip_links.add(lk.strip())

    kept = []
    idx = 0
    while idx < len(tokens):
        tok = tokens[idx]
        if tok == "-i":
            idx += 1
            if idx < len(tokens) and tokens[idx].lstrip("-").isdigit():
                idx += 1
            continue
        if tok in skip_links or _is_link_token(tok):
            idx += 1
            continue
        kept.append(shlex_quote(tok))
        idx += 1
    return " ".join(kept)
