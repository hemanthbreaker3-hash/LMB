"""OTT catalogue search helpers. Search only public catalogue pages/APIs; no DRM handling."""
from urllib.parse import quote_plus
import requests
import re
import json
from html import unescape

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36")

PLATFORM_SEARCH_URLS = {
    "jiohotstar": "https://www.hotstar.com/in/search?q={q}",
    "primevideo": "https://www.primevideo.com/search/ref=atv_nb_sr?phrase={q}",
    "mxplayer": "https://www.mxplayer.in/search/{q}",
    "vootkids": "https://www.vootkids.com/search?q={q}",
    "netflix": "https://www.netflix.com/search?q={q}",
}
SEARCH_ENDPOINTS = {
    "jiohotstar": "https://search-api.jiohotstar.com/v1/search?q={q}&size=10",
    "mxplayer": "https://api.mxplay.com/v1/web/search?q={q}",
}


def _image_urls(value):
    """Extract provider-supplied artwork URLs from nested catalogue API data."""
    found = []
    image_keys = {
        "image", "images", "poster", "posterurl", "poster_url", "thumbnail",
        "thumbnailurl", "thumbnail_url", "backdrop", "backdropurl",
        "backdrop_url", "landscape", "portrait", "cover", "coverimage",
        "cover_image", "heroimage", "hero_image", "artwork", "src", "url",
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
        if url not in result and not re.search(r"logo|avatar|icon", url, re.I):
            result.append(url)
    return result[:12]


def _parse(platform, data):
    out = []
    if isinstance(data, dict):
        items = data.get("results") or data.get("items") or data.get("contents") or data.get("data") or []
    else:
        items = []
    if isinstance(items, dict):
        items = items.get("items") or items.get("results") or []
    for item in items[:10] if isinstance(items, list) else []:
        if not isinstance(item, dict):
            continue
        title = item.get("title") or item.get("name") or item.get("assetTitle")
        url = item.get("url") or item.get("permalink") or item.get("webUrl")
        slug = item.get("slug") or item.get("id") or item.get("contentId")
        if not url and slug:
            if platform == "jiohotstar":
                url = f"https://www.hotstar.com/in/{slug}"
            elif platform == "mxplayer":
                url = f"https://www.mxplayer.in/{slug}"
        if title and isinstance(url, str) and url.startswith("http"):
            out.append({
                "platform": platform,
                "title": str(title),
                "url": url,
                "image_urls": _image_urls(item),
            })
    return out


def provider_page_images_sync(url, limit=8):
    """Read public artwork metadata from the selected OTT title page itself."""
    if not isinstance(url, str) or not url.startswith(("https://", "http://")):
        return []
    try:
        response = requests.get(
            url, headers={"User-Agent": UA, "Accept": "text/html,application/xhtml+xml"},
            timeout=12, allow_redirects=True,
        )
        response.raise_for_status()
        html = response.text[:2_500_000]
    except requests.RequestException:
        return []
    patterns = [
        r'<meta[^>]+(?:property|name)=["\']og:image["\'][^>]+content=["\']([^"\']+)',
        r'<meta[^>]+content=["\']([^"\']+)["\'][^>]+(?:property|name)=["\']og:image["\']',
        r'<meta[^>]+(?:name|property)=["\']twitter:image(?::src)?["\'][^>]+content=["\']([^"\']+)',
        r'<meta[^>]+content=["\']([^"\']+)["\'][^>]+(?:name|property)=["\']twitter:image(?::src)?["\']',
    ]
    found = []
    for pattern in patterns:
        for value in re.findall(pattern, html, re.I):
            value = unescape(value).replace("&amp;", "&")
            if value.startswith("//"):
                value = "https:" + value
            if value.startswith(("https://", "http://")) and value not in found:
                found.append(value)
    for block in re.findall(r'<script[^>]+type=["\']application/ld\+json["\'][^>]*>(.*?)</script>',
                            html, re.I | re.S):
        try:
            found.extend(_image_urls(json.loads(block)))
        except (ValueError, TypeError):
            continue
    return found[:limit]


def provider_gallery_sync(item, limit=8):
    """Combine artwork supplied by OTT search results and its public title page."""
    urls = list(item.get("image_urls") or [])
    page_url = item.get("url")
    if page_url:
        for url in provider_page_images_sync(page_url, limit):
            if url not in urls:
                urls.append(url)
    return urls[:limit]


async def provider_gallery(item, limit=8):
    from ...ext_utils.bot_utils import sync_to_async
    return await sync_to_async(provider_gallery_sync, item, limit)


def search_sync(query, platforms=None):
    """Return catalogue matches where a public endpoint is available."""
    selected = list(platforms or PLATFORM_SEARCH_URLS)
    results = []
    for platform in selected:
        endpoint = SEARCH_ENDPOINTS.get(platform)
        if not endpoint:
            continue
        try:
            response = requests.get(
                endpoint.format(q=quote_plus(query)),
                headers={"User-Agent": UA, "Accept": "application/json"}, timeout=10,
            )
            response.raise_for_status()
            results.extend(_parse(platform, response.json()))
        except (requests.RequestException, ValueError, TypeError):
            continue
    return results[:10]


async def ott_search(query, platforms=None):
    from ...ext_utils.bot_utils import sync_to_async
    return await sync_to_async(search_sync, query, platforms)


def platform_search_url(platform, query):
    template = PLATFORM_SEARCH_URLS.get(platform)
    return template.format(q=quote_plus(query)) if template else ""


def tmdb_gallery_sync(title, limit=6):
    """Fetch public TMDb poster/backdrop image URLs for a catalogue title."""
    from ....core.config_manager import Config
    token = str(getattr(Config, "TMDB_ACCESS_TOKEN", "") or "").strip()
    if not token:
        return []
    headers = {"accept": "application/json"}
    params = {"query": title, "include_adult": "false", "language": "en-US", "page": 1}
    if len(token) < 50:
        params["api_key"] = token
    else:
        headers["Authorization"] = f"Bearer {token}"
    try:
        r = requests.get("https://api.themoviedb.org/3/search/multi",
                         params=params, headers=headers, timeout=12)
        r.raise_for_status()
        items = [x for x in r.json().get("results", []) if x.get("media_type") in ("movie", "tv")]
        if not items:
            return []
        item = items[0]
        if item.get("media_type") == "person":
            return []
        image_params = {"include_image_language": "en,null"}
        if len(token) < 50:
            image_params["api_key"] = token
        r = requests.get(
            f"https://api.themoviedb.org/3/{item['media_type']}/{item['id']}/images",
            params=image_params, headers=headers, timeout=12,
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


async def tmdb_gallery(title, limit=6):
    from ...ext_utils.bot_utils import sync_to_async
    return await sync_to_async(tmdb_gallery_sync, title, limit)
