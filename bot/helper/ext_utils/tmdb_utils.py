import re
from asyncio import Lock, sleep
from io import BytesIO
from os import path as ospath
from time import time
from urllib.parse import unquote

from aiofiles.os import makedirs
from aiohttp import ClientSession, ClientTimeout
from PIL import Image

from ... import LOGGER
from ...core.config_manager import Config
from .bot_utils import sync_to_async

TMDB_SEARCH_URL = "https://api.themoviedb.org/3/search/multi"
TMDB_IMAGE_URL = "https://image.tmdb.org/t/p/w780"
ANILIST_GRAPHQL_URL = "https://graphql.anilist.co"

_QUALITY_TAGS = re.compile(
    r"\b(?:\d{3,4}p|4k|x26[45]|h\.?26[45]|hevc|avc|xvid|divx|aac\d?|ac3|eac3|ddp?\d(?:\.\d)?"
    r"|dts(?:-hd)?|truehd|atmos|hdr\d*|10-?bit|8-?bit|web-?dl|web-?rip|blu-?ray|bd-?rip"
    r"|br-?rip|hd-?rip|dvd-?rip|hdts|cam-?rip|hdtv|remux|repack|esubs?|msubs?|subbed"
    r"|dubbed|multi[\s_-]*audio|dual[\s_-]*audio|uncut|hindi|tamil|telugu|malayalam|kannada"
    r"|japanese|eng(?:lish)?|flac|opus|dsnp|amzn|hmax|hotstar|mkv|mp4|m4v|avi|webm|mpe?g|rar|zip|7z|part\d+)\b",
    re.IGNORECASE,
)
_SITE_PREFIX = re.compile(
    r"^\W*(?:www\.)?[\w-]+\.(?:com|net|org|xyz|me|in|to|co|cc|info|tv|link|app|online"
    r"|site|club|work|icu|top|vip|pro|party|fun|cam|lol|sbs|ws)"
    r"(?:\s*[-–—]+\s*|\s+)",
    re.IGNORECASE,
)

_poster_cache = {}
_thumb_file_cache = {}
_fetch_locks = {}


class _Resp:
    def __init__(self, status, data):
        self.status = status
        self.data = data


async def _get(client, url, params, headers):
    async with client.get(url, params=params, headers=headers) as r:
        data = await r.json(content_type=None) if r.status == 200 else {}
        return _Resp(r.status, data)


def _tidy(title):
    title = re.sub(r"\s-+\s", " ", title)
    return re.sub(r"\s+", " ", title).strip(" -_.")


def _final_clean(title):
    base = re.sub(r"[\[\](){}]", " ", title)
    return _tidy(_QUALITY_TAGS.sub(" ", base)) or _tidy(base)


def clean_poster_title(raw_title):
    title = unquote(str(raw_title or "")).replace("\\", "/")
    title = re.sub(r"!?\[[^\]]*\]\(https?://[^)]+\)", " ", title)
    title = re.sub(r"<a\b[^>]*>.*?</a>", " ", title, flags=re.IGNORECASE | re.DOTALL)
    title = title.rsplit("/", 1)[-1]
    title = re.sub(r"https?://\S+", " ", title)
    title = re.sub(r"\b(?:t|telegram)\.me/\S+", " ", title, flags=re.IGNORECASE)
    title = re.sub(r"\[[^\]]*\]", " ", title)
    title = re.sub(r"[\[\](){}]", " ", title)
    title = re.sub(r"\.\w{2,4}$", "", title)
    title = _SITE_PREFIX.sub("", title)
    title = re.sub(r"\bwww\S*", " ", title, flags=re.IGNORECASE)
    title = title.replace("_", " ")
    if _QUALITY_TAGS.search(title):
        title = re.sub(r"-\w+$", "", title)
    title = title.replace(".", " ")
    title = re.sub(r"\s+", " ", title).strip()
    title = re.sub(r"^[^\w\s]+", "", title, flags=re.UNICODE).strip()

    for pattern in (
        r"(?<!\w)S0*\d{1,2}\s?E\d{1,3}(?!\w)",
        r"\bSeason\s+\d{1,2}\b",
        r"(?<!\w)S0*\d{1,2}(?!\w)",
        r"(?<!\w)(?:E|EP|EPISODE)\s?\d{1,4}(?:\s*-\s*\d{1,4})?(?!\w)",
    ):
        marker = re.search(pattern, title, re.IGNORECASE)
        if marker:
            head = title[: marker.start()].strip()
            tail = title[marker.end() :].strip()
            title = head if len(head) > 1 else tail
            return _final_clean(title), None

    years = list(re.finditer(r"\b(?:19|20)\d{2}\b", title))
    if years:
        last = years[-1]
        head = title[: last.start()].strip()
        tail = title[last.end() :].strip()
        return _final_clean(head if len(head) > 1 else tail), last.group(0)

    return _final_clean(title), None


def _pick_image(images, as_doc, lang="en"):
    """The user's language first, then English, then images without text."""
    backdrops = images.get("backdrops", [])
    posters = images.get("posters", [])

    def by(items, code):
        return [i for i in items if i.get("iso_639_1") == code]

    langs = [lang, "en"] if lang != "en" else ["en"]
    if as_doc:
        order = [by(posters, c) for c in langs] + [
            by(posters, None),
            posters,
            *(by(backdrops, c) for c in langs),
            by(backdrops, None),
        ]
    else:
        order = [by(backdrops, c) for c in langs] + [
            by(backdrops, None),
            backdrops,
            *(by(posters, c) for c in langs),
            posters,
        ]

    for group in order:
        if group:
            return group[0]["file_path"]
    return None


def _tmdb_token():
    return str(getattr(Config, "TMDB_ACCESS_TOKEN", "") or "").strip()


def user_lang(user):
    """Two-letter language of a Telegram user, English when unknown."""
    code = str(getattr(user, "language_code", "") or "en").lower()
    return code.split("-")[0][:2] or "en"


async def _get_anilist_poster_link(title, year=None, as_doc=False):
    query = """
    query ($search: String) {
      Media(search: $search, type: ANIME) {
        bannerImage
        coverImage {
          extraLarge
          large
        }
        seasonYear
      }
    }
    """
    try:
        async with ClientSession(timeout=ClientTimeout(total=15)) as client:
            async with client.post(
                ANILIST_GRAPHQL_URL,
                json={"query": query, "variables": {"search": title}},
                headers={"Content-Type": "application/json", "Accept": "application/json"},
            ) as r:
                if r.status != 200:
                    return None
                data = await r.json(content_type=None)
                media = (data.get("data") or {}).get("Media")
                if not media:
                    return None
                cover = media.get("coverImage") or {}
                banner = media.get("bannerImage")
                if as_doc:
                    return cover.get("extraLarge") or cover.get("large") or banner
                return banner or cover.get("extraLarge") or cover.get("large")
    except Exception as e:
        LOGGER.debug(f"AniList poster lookup failed for '{title}': {e}")
        return None


async def get_tmdb_poster_link(title, year=None, as_doc=False, lang="en"):
    token = _tmdb_token()
    if not token:
        return await _get_anilist_poster_link(title, year=year, as_doc=as_doc)

    headers = {"accept": "application/json"}
    params = {
        "query": title,
        "include_adult": "false",
        "language": lang,
        "page": "1",
    }
    if len(token) < 50:
        params["api_key"] = token
    else:
        headers["Authorization"] = f"Bearer {token}"

    for attempt in range(3):
        try:
            async with ClientSession(timeout=ClientTimeout(total=20)) as client:
                resp = await _get(client, TMDB_SEARCH_URL, params, headers)
                if resp.status == 401:
                    LOGGER.warning("TMDb authentication failed, check TMDB_ACCESS_TOKEN")
                    break
                if resp.status >= 500:
                    await sleep(1.5)
                    continue
                if resp.status != 200:
                    LOGGER.warning(f"TMDb returned {resp.status} for '{title}'")
                    break

                results = [
                    r
                    for r in resp.data.get("results", [])
                    if r.get("media_type") != "person"
                ]
                if not results:
                    LOGGER.info(f"No TMDb results for '{title}', trying AniList fallback")
                    break

                first = results[0]
                if year:
                    for result in results:
                        date = (
                            result.get("release_date")
                            or result.get("first_air_date")
                            or ""
                        )
                        if date.startswith(year):
                            first = result
                            break
                media_type = first.get("media_type", "movie")

                img_params = {"include_image_language": f"{lang},en,null"}
                if len(token) < 50:
                    img_params["api_key"] = token
                img_resp = await _get(
                    client,
                    f"https://api.themoviedb.org/3/{media_type}/{first['id']}/images",
                    img_params,
                    headers,
                )
                if img_resp.status == 200:
                    path = _pick_image(img_resp.data, as_doc, lang)
                    if path:
                        return f"{TMDB_IMAGE_URL}{path}"

                backdrop = first.get("backdrop_path")
                poster = first.get("poster_path")
                fallback = (poster or backdrop) if as_doc else (backdrop or poster)
                if fallback:
                    return f"{TMDB_IMAGE_URL}{fallback}"
                break
        except Exception as e:
            LOGGER.warning(f"TMDb request failed ({attempt + 1}/3): {e}")
            await sleep(1)

    return await _get_anilist_poster_link(title, year=year, as_doc=as_doc)


def get_auto_cover(thumb):
    """Full quality cover saved next to an auto thumbnail."""
    if thumb and ospath.basename(thumb) == "auto_thumb.jpg":
        cover = ospath.join(ospath.dirname(thumb), "auto_cover.jpg")
        if ospath.exists(cover):
            return cover
    return None


async def get_auto_thumbnail(filename, as_doc=False, lang="en"):
    """Poster/backdrop from TMDb (with AniList fallback) as a cached Telegram-ready jpg."""
    title, year = clean_poster_title(ospath.basename(str(filename or "")).removeprefix("SAMPLE."))
    if len(title) < 2:
        return None
    key = (title.lower(), year, bool(as_doc), lang)

    cached_out = _thumb_file_cache.get(key)
    if cached_out and ospath.isfile(cached_out):
        return cached_out

    lock = _fetch_locks.get(key)
    if lock is None:
        if len(_fetch_locks) > 200:
            _fetch_locks.clear()
        lock = Lock()
        _fetch_locks[key] = lock

    async with lock:
        cached_out = _thumb_file_cache.get(key)
        if cached_out and ospath.isfile(cached_out):
            return cached_out

        poster_url = _poster_cache.get(key)
        if not poster_url:
            poster_url = await get_tmdb_poster_link(title, year, as_doc, lang)
            if not poster_url:
                return None
            if len(_poster_cache) > 200:
                _poster_cache.clear()
            _poster_cache[key] = poster_url
        LOGGER.info(f"Auto thumbnail for '{title}': {poster_url}")
        try:
            async with ClientSession(timeout=ClientTimeout(total=45)) as client:
                async with client.get(poster_url) as r:
                    if r.status != 200:
                        return None
                    raw = await r.read()
            des_dir = ospath.join("thumbnails", f"auto_{int(time() * 1000)}")
            await makedirs(des_dir, exist_ok=True)
            output = ospath.join(des_dir, "auto_thumb.jpg")
            cover = ospath.join(des_dir, "auto_cover.jpg")

            def _save():
                from os import replace as os_replace
                tmp_cover = f"{cover}.tmp"
                tmp_output = f"{output}.tmp"
                with Image.open(BytesIO(raw)) as img:
                    img = img.convert("RGB")
                    if max(img.size) > 4096:
                        img.thumbnail((4096, 4096), Image.LANCZOS)
                    img.save(tmp_cover, "JPEG", quality=95, optimize=True)
                    os_replace(tmp_cover, cover)
                    thumb = img.copy()
                    thumb.thumbnail((320, 320), Image.LANCZOS)
                    for quality in (95, 90, 85, 75):
                        thumb.save(tmp_output, "JPEG", quality=quality, optimize=True)
                        if ospath.getsize(tmp_output) < 200 * 1024:
                            break
                    os_replace(tmp_output, output)

            await sync_to_async(_save)
            if len(_thumb_file_cache) > 200:
                _thumb_file_cache.clear()
            _thumb_file_cache[key] = output
            return output
        except Exception as e:
            LOGGER.warning(f"Auto thumbnail download failed: {e}")
            return None
