"""OTT catalogue search and artwork helpers.

Searches public OTT catalogues (JustWatch GraphQL for India, MX Player public
web search API, and public provider title-page metadata) and downloads artwork
safely for Telegram delivery. No DRM handling.
"""

from html import unescape
from io import BytesIO
import json
import re
from urllib.parse import quote_plus, urlparse

import requests

UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)

PLATFORM_LABELS = {
    "jiohotstar": "JioHotstar",
    "primevideo": "Prime Video",
    "mxplayer": "MX Player",
    "vootkids": "Voot Kids",
    "netflix": "Netflix",
}

PLATFORM_SEARCH_URLS = {
    "jiohotstar": "https://www.hotstar.com/in/search?q={q}",
    "primevideo": "https://www.primevideo.com/search/ref=atv_nb_sr?phrase={q}",
    "mxplayer": "https://www.mxplayer.in/search/{q}",
    "vootkids": "https://www.vootkids.com/search?q={q}",
    "netflix": "https://www.netflix.com/search?q={q}",
}

PLATFORM_REFERERS = {
    "jiohotstar": "https://www.hotstar.com/",
    "primevideo": "https://www.primevideo.com/",
    "mxplayer": "https://www.mxplayer.in/",
    "vootkids": "https://www.vootkids.com/",
    "netflix": "https://www.netflix.com/",
}

# JustWatch India provider package short names & domain hints mapped to canonical keys.
_JUSTWATCH_PACKAGES = {
    "jiohotstar": ("jhs", "hst", "dnp", "jio"),
    "primevideo": ("amp", "prv"),
    "mxplayer": ("mxp",),
    "vootkids": ("vot", "jio"),
    "netflix": ("nfx",),
}

_JUSTWATCH_NAME_HINTS = {
    "jiohotstar": ("jiohotstar", "hotstar", "disney+ hotstar", "disney plus hotstar", "jiocinema"),
    "primevideo": ("amazon prime video", "prime video", "amazon video"),
    "mxplayer": ("mx player", "amazon mx player"),
    "vootkids": ("voot kids", "voot"),
    "netflix": ("netflix",),
}

_DOMAIN_PLATFORM_HINTS = (
    ("jiohotstar", ("jiohotstar.com", "hotstar.com", "jiocinema.com")),
    ("primevideo", ("primevideo.com", "amazon.in", "amazon.com", "amazon.co.uk")),
    ("mxplayer", ("mxplayer.in", "mxplay.com")),
    ("vootkids", ("vootkids.com", "voot.com")),
    ("netflix", ("netflix.com",)),
)

_JUSTWATCH_GRAPHQL_URL = "https://apis.justwatch.com/graphql"
_JUSTWATCH_SEARCH_QUERY = """
query GetSearchTitles(
  $country: Country!
  $language: Language!
  $first: Int!
  $filter: TitleFilter
) {
  popularTitles(country: $country, first: $first, filter: $filter) {
    edges {
      node {
        id
        objectType
        content(country: $country, language: $language) {
          title
          originalReleaseYear
          fullPath
          posterUrl
          backdrops {
            backdropUrl
          }
        }
        offers(country: $country, platform: WEB) {
          monetizationType
          presentationType
          standardWebURL
          package {
            shortName
            clearName
          }
        }
      }
    }
  }
}
"""

_MX_SEARCH_URL = (
    "https://api.mxplay.com/v1/web/search/result"
    "?query={q}&device-density=2&platform=com.mxplay.desktop"
    "&content-languages=hi,en,ta,te,ml,kn"
)
_MX_CDN_BASE = "https://qqcdnpictest.mxplay.com/"


def _platform_from_url(url: str) -> str:
    host = (urlparse(str(url or "")).hostname or "").lower()
    if host.startswith("www."):
        host = host[4:]
    for platform, domains in _DOMAIN_PLATFORM_HINTS:
        if any(host == d or host.endswith("." + d) for d in domains):
            return platform
    return ""


def _platform_from_jw_offer(offer: dict) -> str:
    if not isinstance(offer, dict):
        return ""
    pkg = offer.get("package") or {}
    short = str(pkg.get("shortName") or "").strip().lower()
    clear = str(pkg.get("clearName") or "").strip().lower()
    url = str(offer.get("standardWebURL") or "").strip()

    # Check explicit domain first so Voot / Hotstar / Prime links map accurately.
    by_domain = _platform_from_url(url)
    if by_domain:
        return by_domain
    for platform, hints in _JUSTWATCH_NAME_HINTS.items():
        if any(h in clear for h in hints):
            return platform
    for platform, shorts in _JUSTWATCH_PACKAGES.items():
        if short in shorts:
            return platform
    return ""


def _resolve_jw_image(template_path: str, profile: str = "s718") -> str:
    if not template_path or not isinstance(template_path, str):
        return ""
    path = template_path.strip()
    if not path:
        return ""
    path = path.replace("{profile}", profile).replace("{format}", "jpg")
    if path.startswith("http://") or path.startswith("https://"):
        return path
    if not path.startswith("/"):
        path = "/" + path
    return f"https://images.justwatch.com{path}"


def _image_urls(value):
    """Extract provider-supplied artwork URLs from nested catalogue API data."""
    found = []
    image_keys = {
        "image", "images", "poster", "posterurl", "poster_url", "thumbnail",
        "thumbnailurl", "thumbnail_url", "backdrop", "backdropurl",
        "backdrop_url", "landscape", "portrait", "cover", "coverimage",
        "cover_image", "heroimage", "hero_image", "artwork", "src", "url",
        "imageinfo",
    }

    def walk(obj):
        if isinstance(obj, dict):
            for key, val in obj.items():
                normalized = re.sub(r"[^a-z]", "", str(key).lower())
                if normalized in image_keys:
                    if isinstance(val, str) and val.startswith(("https://", "http://")):
                        found.append(val)
                    elif isinstance(val, (dict, list)):
                        walk(val)
                elif isinstance(val, (dict, list)):
                    walk(val)
        elif isinstance(obj, list):
            for val in obj:
                walk(val)

    walk(value)
    result = []
    for url in found:
        if url not in result and not re.search(r"logo|avatar|icon|favicon|sprite", url, re.I):
            result.append(url)
    return result[:12]


def _justwatch_search_sync(query: str, selected_platforms: list[str], limit: int = 20) -> list[dict]:
    """Query JustWatch public GraphQL catalogue for India OTT availability."""
    packages = []
    for p in selected_platforms:
        for code in _JUSTWATCH_PACKAGES.get(p, ()):
            if code not in packages:
                packages.append(code)

    flt = {"searchQuery": query}
    if packages:
        flt["packages"] = packages

    payload = {
        "operationName": "GetSearchTitles",
        "variables": {
            "country": "IN",
            "language": "en",
            "first": max(15, limit),
            "filter": flt,
        },
        "query": _JUSTWATCH_SEARCH_QUERY,
    }
    try:
        resp = requests.post(
            _JUSTWATCH_GRAPHQL_URL,
            json=payload,
            headers={
                "User-Agent": UA,
                "Content-Type": "application/json",
                "Accept": "application/json",
                "Origin": "https://www.justwatch.com",
                "Referer": "https://www.justwatch.com/",
            },
            timeout=12,
        )
        resp.raise_for_status()
        data = resp.json()
    except (requests.RequestException, ValueError, TypeError):
        return []

    edges = (
        (data.get("data") or {})
        .get("popularTitles", {})
        .get("edges")
        or []
    )
    selected_set = set(selected_platforms)
    out = []
    seen = set()

    for edge in edges:
        node = (edge or {}).get("node") or {}
        content = node.get("content") or {}
        title = str(content.get("title") or "").strip()
        if not title:
            continue
        year = content.get("originalReleaseYear")
        obj_type = str(node.get("objectType") or "").upper()
        media_type = "Show" if obj_type == "SHOW" else ("Movie" if obj_type == "MOVIE" else "")

        images = []
        poster = _resolve_jw_image(content.get("posterUrl") or "", "s718")
        if poster:
            images.append(poster)
        for bd in (content.get("backdrops") or [])[:4]:
            bd_url = _resolve_jw_image((bd or {}).get("backdropUrl") or "", "s1440")
            if bd_url and bd_url not in images:
                images.append(bd_url)

        offers = node.get("offers") or []
        matched_platforms = {}
        for offer in offers:
            plat = _platform_from_jw_offer(offer)
            if not plat or plat not in selected_set:
                continue
            offer_url = str(offer.get("standardWebURL") or "").strip()
            if not offer_url.startswith(("http://", "https://")):
                continue
            # Prefer flatrate/free offers over rent/buy when multiple exist.
            monet = str(offer.get("monetizationType") or "").upper()
            priority = 0 if monet in ("FLATRATE", "FREE", "ADS") else 1
            prev = matched_platforms.get(plat)
            if prev is None or priority < prev[0]:
                matched_platforms[plat] = (priority, offer_url)

        for plat, (_, offer_url) in matched_platforms.items():
            dedup = (plat, offer_url)
            if dedup in seen:
                continue
            seen.add(dedup)
            out.append({
                "platform": plat,
                "title": title,
                "year": str(year) if year else "",
                "media_type": media_type,
                "url": offer_url,
                "image_urls": list(images),
                "source": "justwatch",
            })
            if len(out) >= limit:
                return out

    return out


def _mxplayer_search_sync(query: str, limit: int = 12) -> list[dict]:
    """Query MX Player's public web search endpoint."""
    try:
        resp = requests.get(
            _MX_SEARCH_URL.format(q=quote_plus(query)),
            headers={
                "User-Agent": UA,
                "Accept": "application/json",
                "Origin": "https://www.mxplayer.in",
                "Referer": "https://www.mxplayer.in/",
            },
            timeout=10,
        )
        resp.raise_for_status()
        data = resp.json()
    except (requests.RequestException, ValueError, TypeError):
        return []

    raw_items = []
    if isinstance(data, dict):
        for sec in data.get("sections") or []:
            if isinstance(sec, dict) and isinstance(sec.get("items"), list):
                raw_items.extend(sec["items"])
        for key in ("items", "results", "data"):
            val = data.get(key)
            if isinstance(val, list):
                raw_items.extend(val)

    out = []
    seen = set()
    for item in raw_items:
        if not isinstance(item, dict):
            continue
        title = str(item.get("title") or item.get("name") or "").strip()
        if not title:
            continue
        share = str(item.get("shareUrl") or item.get("webUrl") or item.get("url") or "").strip()
        if share and share.startswith("/"):
            share = f"https://www.mxplayer.in{share}"
        if not share.startswith(("http://", "https://")):
            continue
        if share in seen:
            continue
        seen.add(share)

        imgs = []
        for info in item.get("imageInfo") or []:
            if isinstance(info, dict):
                u = str(info.get("url") or "").strip()
                if u:
                    if not u.startswith(("http://", "https://")):
                        u = _MX_CDN_BASE + u.lstrip("/")
                    if u not in imgs:
                        imgs.append(u)
        for u in _image_urls(item):
            if u not in imgs:
                imgs.append(u)

        year = ""
        release = str(item.get("releaseDate") or "")
        if m := re.search(r"(19|20)\d{2}", release):
            year = m.group(0)

        item_type = str(item.get("type") or "").lower()
        media_type = "Show" if item_type in ("tvshow", "show", "series") else ("Movie" if item_type == "movie" else "")

        out.append({
            "platform": "mxplayer",
            "title": title,
            "year": year,
            "media_type": media_type,
            "url": share,
            "image_urls": imgs[:8],
            "source": "mxplayer",
        })
        if len(out) >= limit:
            break
    return out


def _primevideo_html_search_sync(query: str, limit: int = 8) -> list[dict]:
    """Lightweight public HTML search fallback for Prime Video."""
    url = PLATFORM_SEARCH_URLS["primevideo"].format(q=quote_plus(query))
    try:
        resp = requests.get(
            url,
            headers={
                "User-Agent": UA,
                "Accept": "text/html,application/xhtml+xml",
                "Accept-Language": "en-IN,en;q=0.9",
            },
            timeout=10,
        )
        resp.raise_for_status()
        html = resp.text[:1_500_000]
    except requests.RequestException:
        return []

    out = []
    seen = set()
    # Match Prime Video /detail/<ID> links with title attributes or nearby alt text.
    for m in re.finditer(
        r'href=["\'](/detail/[A-Za-z0-9]+)[^"\']*["\'][^>]*?(?:aria-label|title)=["\']([^"\']{2,120})["\']',
        html,
        re.I,
    ):
        path, title = m.group(1), unescape(m.group(2)).strip()
        full_url = f"https://www.primevideo.com{path}"
        if full_url in seen or title.lower() in ("play", "watch now", "details", "prime video"):
            continue
        seen.add(full_url)
        out.append({
            "platform": "primevideo",
            "title": title,
            "year": "",
            "media_type": "",
            "url": full_url,
            "image_urls": [],
            "source": "primevideo_html",
        })
        if len(out) >= limit:
            break
    return out


def provider_page_images_sync(url, limit=8):
    """Read public artwork metadata from the selected OTT title page itself."""
    if not isinstance(url, str) or not url.startswith(("https://", "http://")):
        return []
    platform = _platform_from_url(url)
    headers = {
        "User-Agent": UA,
        "Accept": "text/html,application/xhtml+xml",
        "Accept-Language": "en-IN,en;q=0.9",
    }
    if platform in PLATFORM_REFERERS:
        headers["Referer"] = PLATFORM_REFERERS[platform]
    try:
        response = requests.get(url, headers=headers, timeout=12, allow_redirects=True)
        response.raise_for_status()
        html = response.text[:2_500_000]
    except requests.RequestException:
        return []

    patterns = [
        r'<meta[^>]+(?:property|name)=["\']og:image(?::secure_url)?["\'][^>]+content=["\']([^"\']+)',
        r'<meta[^>]+content=["\']([^"\']+)["\'][^>]+(?:property|name)=["\']og:image(?::secure_url)?["\']',
        r'<meta[^>]+(?:name|property)=["\']twitter:image(?::src)?["\'][^>]+content=["\']([^"\']+)',
        r'<meta[^>]+content=["\']([^"\']+)["\'][^>]+(?:name|property)=["\']twitter:image(?::src)?["\']',
    ]
    found = []
    for pattern in patterns:
        for value in re.findall(pattern, html, re.I):
            value = unescape(value).replace("&amp;", "&").strip()
            if value.startswith("//"):
                value = "https:" + value
            if (
                value.startswith(("https://", "http://"))
                and value not in found
                and not re.search(r"logo|avatar|icon|favicon|brand", value, re.I)
            ):
                found.append(value)

    for block in re.findall(
        r'<script[^>]+type=["\']application/ld\+json["\'][^>]*>(.*?)</script>',
        html,
        re.I | re.S,
    ):
        try:
            for u in _image_urls(json.loads(block)):
                if u not in found:
                    found.append(u)
        except (ValueError, TypeError):
            continue

    return found[:limit]


def itunes_gallery_sync(title: str, limit: int = 4) -> list[str]:
    """Public iTunes Search API artwork fallback (no API key required)."""
    if not title:
        return []
    try:
        r = requests.get(
            "https://itunes.apple.com/search",
            params={"term": title, "country": "IN", "media": "movie", "limit": 4},
            headers={"User-Agent": UA},
            timeout=8,
        )
        r.raise_for_status()
        results = r.json().get("results") or []
    except (requests.RequestException, ValueError, TypeError):
        results = []

    if not results:
        try:
            r = requests.get(
                "https://itunes.apple.com/search",
                params={"term": title, "country": "IN", "media": "tvShow", "limit": 4},
                headers={"User-Agent": UA},
                timeout=8,
            )
            r.raise_for_status()
            results = r.json().get("results") or []
        except (requests.RequestException, ValueError, TypeError):
            results = []

    urls = []
    for item in results:
        art = str(item.get("artworkUrl100") or "").strip()
        if art:
            hi = re.sub(r"/\d+x\d+bb\.", "/1200x1200bb.", art)
            if hi not in urls:
                urls.append(hi)
        if len(urls) >= limit:
            break
    return urls


def tmdb_gallery_sync(title, limit=6):
    """Fetch public TMDb poster/backdrop image URLs for a catalogue title."""
    try:
        from ....core.config_manager import Config
        token = str(getattr(Config, "TMDB_ACCESS_TOKEN", "") or "").strip()
    except Exception:
        token = ""
    if not token:
        return []
    headers = {"accept": "application/json", "User-Agent": UA}
    params = {"query": title, "include_adult": "false", "language": "en-US", "page": 1}
    if len(token) < 50:
        params["api_key"] = token
    else:
        headers["Authorization"] = f"Bearer {token}"
    try:
        r = requests.get(
            "https://api.themoviedb.org/3/search/multi",
            params=params,
            headers=headers,
            timeout=12,
        )
        r.raise_for_status()
        items = [x for x in r.json().get("results", []) if x.get("media_type") in ("movie", "tv")]
        if not items:
            return []
        item = items[0]
        image_params = {"include_image_language": "en,hi,te,ta,null"}
        if len(token) < 50:
            image_params["api_key"] = token
        r = requests.get(
            f"https://api.themoviedb.org/3/{item['media_type']}/{item['id']}/images",
            params=image_params,
            headers=headers,
            timeout=12,
        )
        r.raise_for_status()
        data = r.json()
        urls = []
        for kind in ("posters", "backdrops"):
            for image in data.get(kind, []):
                path = image.get("file_path")
                if path:
                    urls.append((kind, f"https://image.tmdb.org/t/p/w780{path}"))
                if len(urls) >= limit:
                    return urls
        return urls
    except (requests.RequestException, ValueError, TypeError, KeyError):
        return []


def provider_gallery_sync(item, limit=8):
    """Combine artwork supplied by OTT search results, title page metadata, and fallbacks."""
    urls = []
    for u in item.get("image_urls") or []:
        if isinstance(u, str) and u.startswith(("http://", "https://")) and u not in urls:
            urls.append(u)

    page_url = item.get("url")
    if page_url and not item.get("search_only"):
        for u in provider_page_images_sync(page_url, limit):
            if u not in urls:
                urls.append(u)

    title = str(item.get("title") or "").strip()
    if len(urls) < 2 and title:
        for _, u in tmdb_gallery_sync(title, limit):
            if u not in urls:
                urls.append(u)
    if not urls and title:
        for u in itunes_gallery_sync(title, min(4, limit)):
            if u not in urls:
                urls.append(u)

    return urls[:limit]


async def provider_gallery(item, limit=8):
    from ...ext_utils.bot_utils import sync_to_async
    return await sync_to_async(provider_gallery_sync, item, limit)


def download_image_bytes_sync(url: str, platform: str = "", idx: int = 1) -> BytesIO | None:
    """Download an artwork URL and convert WebP/non-JPEG formats to JPEG for Telegram."""
    if not isinstance(url, str) or not url.startswith(("http://", "https://")):
        return None
    headers = {
        "User-Agent": UA,
        "Accept": "image/jpeg,image/png,image/webp,image/*,*/*;q=0.8",
    }
    referer = PLATFORM_REFERERS.get(platform) or (
        "https://www.justwatch.com/" if "justwatch.com" in url else ""
    )
    if referer:
        headers["Referer"] = referer
    try:
        resp = requests.get(url, headers=headers, timeout=15, allow_redirects=True)
        resp.raise_for_status()
        raw = resp.content
        if not raw or len(raw) < 512:
            return None
        ctype = (resp.headers.get("Content-Type") or "").lower()
        if ctype and not ("image" in ctype or "octet-stream" in ctype):
            return None
    except requests.RequestException:
        return None

    # Convert WebP/AVIF/RGBA images to RGB JPEG so Telegram never rejects them.
    try:
        from PIL import Image
        with Image.open(BytesIO(raw)) as img:
            if img.width < 80 or img.height < 80:
                return None
            out = BytesIO()
            if img.mode not in ("RGB", "L"):
                img = img.convert("RGB")
            img.save(out, format="JPEG", quality=90, optimize=True)
            out.seek(0)
            out.name = f"ott_artwork_{idx}.jpg"
            return out
    except Exception:
        # If Pillow cannot decode (or isn't needed for standard JPEG/PNG), pass raw bytes.
        if raw[:3] == b"\xff\xd8\xff" or raw[:8] == b"\x89PNG\r\n\x1a\n":
            buf = BytesIO(raw)
            buf.name = f"ott_artwork_{idx}.jpg" if raw[:3] == b"\xff\xd8\xff" else f"ott_artwork_{idx}.png"
            return buf
        return None


async def download_image_bytes(url: str, platform: str = "", idx: int = 1) -> BytesIO | None:
    from ...ext_utils.bot_utils import sync_to_async
    return await sync_to_async(download_image_bytes_sync, url, platform, idx)


def search_sync(query, platforms=None, limit=25):
    """Return OTT catalogue matches across selected platforms."""
    q = str(query or "").strip()
    if not q:
        return []
    selected = [p for p in (platforms or list(PLATFORM_SEARCH_URLS)) if p in PLATFORM_SEARCH_URLS]
    if not selected:
        selected = list(PLATFORM_SEARCH_URLS)

    results = []
    seen = set()

    def _add(items):
        for item in items:
            key = (item.get("platform"), item.get("url"))
            if key in seen:
                continue
            seen.add(key)
            results.append(item)

    # 1. JustWatch India GraphQL covers all 5 platforms with deep links & artwork.
    _add(_justwatch_search_sync(q, selected, limit=limit))

    # 2. MX Player native public web search API (supplement or fallback).
    if "mxplayer" in selected:
        mx_count = sum(1 for r in results if r.get("platform") == "mxplayer")
        if mx_count < 5:
            _add(_mxplayer_search_sync(q, limit=10))

    # 3. Prime Video HTML fallback if JustWatch returned no Prime results.
    if "primevideo" in selected:
        pv_count = sum(1 for r in results if r.get("platform") == "primevideo")
        if pv_count == 0:
            _add(_primevideo_html_search_sync(q, limit=8))

    return results[:limit]


async def ott_search(query, platforms=None, limit=25):
    from ...ext_utils.bot_utils import sync_to_async
    return await sync_to_async(search_sync, query, platforms, limit)


def platform_search_url(platform, query):
    template = PLATFORM_SEARCH_URLS.get(platform)
    return template.format(q=quote_plus(str(query or "").strip())) if template else ""


async def tmdb_gallery(title, limit=6):
    from ...ext_utils.bot_utils import sync_to_async
    return await sync_to_async(tmdb_gallery_sync, title, limit)
