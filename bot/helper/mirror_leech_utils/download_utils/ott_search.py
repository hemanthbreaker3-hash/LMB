import requests

UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)

SEARCH_ENDPOINTS = {
    "jiohotstar": "https://search-api.jiohotstar.com/v1/search?q={q}&size=10",
    "mxplayer": "https://api.mxplay.com/v1/web/search?q={q}",
}

# Per-platform URL builders. Adjust the path shape if the site changes.
URL_BUILDERS = {
    "jiohotstar": "https://www.hotstar.com/in/movies/{slug}",
    "mxplayer": "https://www.mxplayer.in/watch/{slug}",
}


def _parse(platform, data):
    out = []
    for item in (data.get("results") or data.get("items") or data.get("contents") or [])[:10]:
        title = item.get("title") or item.get("name") or item.get("assetTitle")
        slug = item.get("slug") or item.get("id") or item.get("contentId")
        if not title or not slug:
            continue
        url = (URL_BUILDERS.get(platform) or "").format(slug=slug)
        if not url:
            continue
        out.append({"platform": platform, "title": str(title), "url": url, "id": str(slug)})
    return out


def search_sync(query):
    """Blocking search across every platform with a configured endpoint."""
    results = []
    for platform, tpl in SEARCH_ENDPOINTS.items():
        try:
            r = requests.get(
                tpl.format(q=requests.utils.quote(query)),
                headers={"User-Agent": UA, "Accept": "application/json"},
                timeout=12,
            )
            results.extend(_parse(platform, r.json()))
        except Exception:
            continue
    return results


async def ott_search(query):
    from ...ext_utils.bot_utils import sync_to_async

    return await sync_to_async(search_sync, query)
