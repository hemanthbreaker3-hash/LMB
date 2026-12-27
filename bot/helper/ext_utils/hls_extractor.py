"""1DM-style HLS (.m3u8) web page sniffer, range expander, and manifest detail extractor."""

from __future__ import annotations

import asyncio
import base64
import html as _html
import re
from urllib.parse import urljoin, urlparse

import aiohttp

from ... import LOGGER

DEFAULT_HLS_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
)

_LANG_NAMES = {
    "en": "English", "eng": "English",
    "hi": "Hindi", "hin": "Hindi",
    "te": "Telugu", "tel": "Telugu",
    "ta": "Tamil", "tam": "Tamil",
    "ml": "Malayalam", "mal": "Malayalam",
    "kn": "Kannada", "kan": "Kannada",
    "bn": "Bengali", "ben": "Bengali",
    "mr": "Marathi", "mar": "Marathi",
    "gu": "Gujarati", "guj": "Gujarati",
    "pa": "Punjabi", "pan": "Punjabi",
    "ur": "Urdu", "urd": "Urdu",
    "ja": "Japanese", "jpn": "Japanese",
    "ko": "Korean", "kor": "Korean",
    "zh": "Chinese", "zho": "Chinese", "chi": "Chinese",
    "es": "Spanish", "spa": "Spanish",
    "fr": "French", "fra": "French", "fre": "French",
    "de": "German", "deu": "German", "ger": "German",
    "it": "Italian", "ita": "Italian",
    "pt": "Portuguese", "por": "Portuguese",
    "ru": "Russian", "rus": "Russian",
    "ar": "Arabic", "ara": "Arabic",
    "tr": "Turkish", "tur": "Turkish",
    "th": "Thai", "tha": "Thai",
    "vi": "Vietnamese", "vie": "Vietnamese",
    "id": "Indonesian", "ind": "Indonesian",
    "und": "Unknown",
}

_ATTR_RE = re.compile(r'([A-Z0-9-]+)=("([^"]*)"|[^,]*)')
_RANGE_BRACKET_RE = re.compile(r"\[(\d+)-(\d+)\]")
_RANGE_BRACE_RE = re.compile(r"\{(\d+)\.\.(\d+)\}")
_M3U8_URL_RE = re.compile(
    r"""(https?://[^\s"'<>\\`]+\.m3u8(?:[^\s"'<>\\`]*)?)""",
    re.IGNORECASE,
)
_REL_M3U8_RE = re.compile(
    r"""["']((?:/|\.\.?/)[^\s"'<>\\`]+\.m3u8(?:[^\s"'<>\\`]*)?)["']""",
    re.IGNORECASE,
)
_IFRAME_RE = re.compile(
    r"""<iframe[^>]+src=["']([^"']+)["']""",
    re.IGNORECASE,
)
_TITLE_RE = re.compile(r"<title[^>]*>(.*?)</title>", re.IGNORECASE | re.DOTALL)
_B64_RE = re.compile(r"""atob\(\s*["']([A-Za-z0-9+/=]{16,})["']\s*\)""")


def _lang_label(code: str, name: str = "") -> str:
    c = (code or "").strip()
    n = (name or "").strip()
    base = c.lower().split("-", 1)[0] if c else ""
    pretty = n or _LANG_NAMES.get(base) or (c.upper() if c else "Default")
    if c and c.lower() not in pretty.lower():
        return f"{pretty} [{c}]"
    return pretty


def format_bytes(num_bytes: float | int) -> str:
    val = float(num_bytes or 0)
    if val <= 0:
        return "Unknown"
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if val < 1024.0 or unit == "TB":
            return f"{val:.2f} {unit}" if unit != "B" else f"{int(val)} B"
        val /= 1024.0
    return f"{val:.2f} TB"


def format_duration(seconds: float | int) -> str:
    sec = int(round(float(seconds or 0)))
    if sec <= 0:
        return "Live / Unknown"
    h, rem = divmod(sec, 3600)
    m, s = divmod(rem, 60)
    if h:
        return f"{h:02d}:{m:02d}:{s:02d}"
    return f"{m:02d}:{s:02d}"


def format_bitrate(bps: int | float) -> str:
    val = float(bps or 0)
    if val <= 0:
        return "Auto"
    if val >= 1_000_000:
        return f"{val / 1_000_000:.2f} Mbps"
    return f"{val / 1000:.0f} kbps"


def expand_url_ranges(raw_input: str, max_items: int = 100) -> list[str]:
    """Expand single, multiline, or range-syntax URLs (e.g. ep[01-12] or ep{1..12})."""
    if not raw_input:
        return []
    tokens = [
        tok.strip()
        for line in str(raw_input).replace(",", "\n").splitlines()
        for tok in line.split()
        if tok.strip()
    ]
    expanded: list[str] = []
    seen: set[str] = set()
    for tok in tokens:
        if not tok.startswith(("http://", "https://")):
            continue
        m = _RANGE_BRACKET_RE.search(tok) or _RANGE_BRACE_RE.search(tok)
        if m:
            s_raw, e_raw = m.group(1), m.group(2)
            start_n, end_n = int(s_raw), int(e_raw)
            pad = len(s_raw) if s_raw.startswith("0") and len(s_raw) > 1 else 0
            step = 1 if end_n >= start_n else -1
            for n in range(start_n, end_n + step, step):
                num_str = str(n).zfill(pad) if pad else str(n)
                url = tok[: m.start()] + num_str + tok[m.end() :]
                if url not in seen:
                    seen.add(url)
                    expanded.append(url)
                    if len(expanded) >= max_items:
                        return expanded
        else:
            if tok not in seen:
                seen.add(tok)
                expanded.append(tok)
                if len(expanded) >= max_items:
                    return expanded
    return expanded


def _parse_attrs(line: str) -> dict[str, str]:
    attrs: dict[str, str] = {}
    payload = line.split(":", 1)[1] if ":" in line else line
    for m in _ATTR_RE.finditer(payload):
        key = m.group(1).upper()
        val = m.group(3) if m.group(3) is not None else m.group(2).strip()
        attrs[key] = val
    return attrs


def parse_media_playlist_stats(text: str) -> dict:
    """Compute duration, segment count, and encryption from an HLS media playlist."""
    duration = 0.0
    segments = 0
    encryption = "None"
    is_live = True
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        if line.startswith("#EXTINF:"):
            val = line[8:].split(",", 1)[0].strip()
            try:
                duration += float(val)
            except ValueError:
                pass
            segments += 1
        elif line.startswith("#EXT-X-KEY:"):
            attrs = _parse_attrs(line)
            method = attrs.get("METHOD", "NONE").upper()
            if method and method != "NONE":
                encryption = method
        elif line.startswith("#EXT-X-ENDLIST"):
            is_live = False
    return {
        "duration": round(duration, 2),
        "duration_text": format_duration(duration),
        "segments": segments,
        "encryption": encryption,
        "is_live": is_live and segments > 0,
    }


def parse_m3u8_master(text: str, base_url: str) -> dict:
    """Parse an HLS master or media playlist into 1DM-style structured details."""
    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    variants: list[dict] = []
    audio_tracks: list[dict] = []
    subtitles: list[dict] = []
    encryption = "None"

    idx = 0
    while idx < len(lines):
        line = lines[idx]
        if line.startswith("#EXT-X-KEY:"):
            attrs = _parse_attrs(line)
            method = attrs.get("METHOD", "NONE").upper()
            if method and method != "NONE":
                encryption = method
        elif line.startswith("#EXT-X-MEDIA:"):
            attrs = _parse_attrs(line)
            mtype = attrs.get("TYPE", "").upper()
            uri = attrs.get("URI", "")
            abs_uri = urljoin(base_url, uri) if uri else ""
            lang = attrs.get("LANGUAGE", "")
            name = attrs.get("NAME", "")
            item = {
                "id": f"{mtype.lower()}_{len(audio_tracks) if mtype == 'AUDIO' else len(subtitles)}",
                "type": mtype,
                "group_id": attrs.get("GROUP-ID", ""),
                "language": lang or "und",
                "name": name or _lang_label(lang),
                "label": _lang_label(lang, name),
                "channels": attrs.get("CHANNELS", ""),
                "default": attrs.get("DEFAULT", "").upper() == "YES",
                "autoselect": attrs.get("AUTOSELECT", "").upper() == "YES",
                "uri": abs_uri,
            }
            if mtype == "AUDIO":
                audio_tracks.append(item)
            elif mtype == "SUBTITLES":
                subtitles.append(item)
        elif line.startswith("#EXT-X-STREAM-INF:"):
            attrs = _parse_attrs(line)
            next_uri = ""
            j = idx + 1
            while j < len(lines):
                if not lines[j].startswith("#"):
                    next_uri = urljoin(base_url, lines[j])
                    idx = j
                    break
                j += 1
            if next_uri:
                bw = int(attrs.get("AVERAGE-BANDWIDTH") or attrs.get("BANDWIDTH") or 0)
                res = attrs.get("RESOLUTION", "")
                width, height = 0, 0
                if "x" in res.lower():
                    parts = res.lower().split("x", 1)
                    if parts[0].isdigit() and parts[1].isdigit():
                        width, height = int(parts[0]), int(parts[1])
                quality = f"{height}p" if height else (format_bitrate(bw) if bw else "Auto")
                fps = attrs.get("FRAME-RATE", "")
                codecs = attrs.get("CODECS", "")
                variants.append(
                    {
                        "id": f"v_{len(variants)}",
                        "url": next_uri,
                        "quality": quality,
                        "resolution": res or "Auto",
                        "width": width,
                        "height": height,
                        "bandwidth": bw,
                        "bitrate_text": format_bitrate(bw),
                        "fps": fps,
                        "codecs": codecs,
                        "audio_group": attrs.get("AUDIO", ""),
                        "subtitles_group": attrs.get("SUBTITLES", ""),
                        "est_bytes": 0,
                        "est_size": "Unknown",
                    }
                )
        idx += 1

    # Deduplicate & sort video variants highest quality first
    variants.sort(key=lambda v: (v["height"], v["bandwidth"]), reverse=True)
    for new_i, v in enumerate(variants):
        v["id"] = f"v_{new_i}"

    # If this was a direct media playlist (no #EXT-X-STREAM-INF), create a single variant
    media_stats = None
    if not variants and any(ln.startswith("#EXTINF:") for ln in lines):
        media_stats = parse_media_playlist_stats(text)
        variants.append(
            {
                "id": "v_0",
                "url": base_url,
                "quality": "Best",
                "resolution": "Source",
                "width": 0,
                "height": 0,
                "bandwidth": 0,
                "bitrate_text": "Auto",
                "fps": "",
                "codecs": "",
                "audio_group": "",
                "subtitles_group": "",
                "est_bytes": 0,
                "est_size": "Unknown",
            }
        )

    return {
        "is_master": bool(media_stats is None and variants),
        "variants": variants,
        "audio_tracks": audio_tracks,
        "subtitles": subtitles,
        "encryption": (media_stats or {}).get("encryption", encryption),
        "duration": (media_stats or {}).get("duration", 0.0),
        "duration_text": (media_stats or {}).get("duration_text", "Unknown"),
        "segments": (media_stats or {}).get("segments", 0),
        "is_live": (media_stats or {}).get("is_live", False),
    }


def _clean_title(raw_title: str, fallback_url: str) -> str:
    title = _html.unescape(raw_title or "").strip()
    title = re.sub(r"\s+", " ", title)
    title = re.sub(r'[\\/:*?"<>|]+', "", title).strip()
    if title:
        return title[:120]
    parsed = urlparse(fallback_url)
    leaf = (parsed.path.rstrip("/").rsplit("/", 1)[-1] or parsed.netloc or "hls_video").strip()
    leaf = re.sub(r"\.m3u8$", "", leaf, flags=re.IGNORECASE)
    leaf = re.sub(r'[\\/:*?"<>|]+', "", leaf).strip()
    return (leaf or "hls_video")[:120]


def _build_headers(url: str, extra_headers: dict | None = None) -> dict[str, str]:
    headers = {
        "User-Agent": DEFAULT_HLS_UA,
        "Accept": "*/*",
    }
    if extra_headers:
        for k, v in extra_headers.items():
            if k and v:
                headers[str(k).strip()] = str(v).strip()
    parsed = urlparse(url)
    if parsed.scheme and parsed.netloc:
        if not any(k.lower() == "referer" for k in headers):
            headers["Referer"] = f"{parsed.scheme}://{parsed.netloc}/"
        if not any(k.lower() == "origin" for k in headers):
            headers["Origin"] = f"{parsed.scheme}://{parsed.netloc}"
    return headers


async def _fetch_text(session: aiohttp.ClientSession, url: str, headers: dict, timeout: float = 15.0) -> tuple[str, str]:
    try:
        async with session.get(
            url,
            headers=headers,
            timeout=aiohttp.ClientTimeout(total=timeout),
            allow_redirects=True,
            ssl=False,
        ) as resp:
            if resp.status >= 400:
                return "", str(resp.url)
            ctype = (resp.headers.get("Content-Type") or "").lower()
            if any(b in ctype for b in ("video/", "audio/", "image/", "application/octet-stream")):
                return "", str(resp.url)
            raw = await resp.content.read(2 * 1024 * 1024)
            return raw.decode("utf-8", errors="ignore"), str(resp.url)
    except Exception as exc:
        LOGGER.debug("HLS fetch failed for %s: %s", url, exc)
        return "", url


def _sniff_m3u8_candidates(html_text: str, page_url: str) -> list[str]:
    found: list[str] = []
    seen: set[str] = set()
    # Unescape common JS escapes (\/ and \u0026)
    normalized = (
        html_text.replace("\\/", "/")
        .replace("\\u0026", "&")
        .replace("&amp;", "&")
    )

    def _add(u: str):
        u = u.strip().rstrip("\\'\",);")
        if not u:
            return
        abs_u = urljoin(page_url, u)
        if abs_u.startswith(("http://", "https://")) and abs_u not in seen:
            seen.add(abs_u)
            found.append(abs_u)

    for m in _M3U8_URL_RE.finditer(normalized):
        _add(m.group(1))
    for m in _REL_M3U8_RE.finditer(normalized):
        _add(m.group(1))
    for m in _B64_RE.finditer(html_text):
        try:
            dec = base64.b64decode(m.group(1)).decode("utf-8", errors="ignore")
            for um in _M3U8_URL_RE.finditer(dec):
                _add(um.group(1))
        except Exception:
            pass
    return found


async def _inspect_single_m3u8(
    session: aiohttp.ClientSession,
    m3u8_url: str,
    headers: dict,
    title_hint: str = "",
) -> dict | None:
    text, final_url = await _fetch_text(session, m3u8_url, headers)
    if not text or "#EXTM3U" not in text:
        return None
    parsed = parse_m3u8_master(text, final_url)
    # If master playlist, fetch 1 media variant to get exact duration/segments/encryption
    if parsed["is_master"] and parsed["variants"]:
        sample_url = parsed["variants"][0]["url"]
        sample_text, _ = await _fetch_text(session, sample_url, headers, timeout=12.0)
        if sample_text and "#EXTM3U" in sample_text:
            stats = parse_media_playlist_stats(sample_text)
            parsed["duration"] = stats["duration"]
            parsed["duration_text"] = stats["duration_text"]
            parsed["segments"] = stats["segments"]
            parsed["is_live"] = stats["is_live"]
            if stats["encryption"] != "None":
                parsed["encryption"] = stats["encryption"]
            # Estimate file size per variant from bandwidth * duration / 8
            dur = stats["duration"]
            if dur > 0:
                for v in parsed["variants"]:
                    if v["bandwidth"] > 0:
                        est = int((v["bandwidth"] * dur) / 8)
                        v["est_bytes"] = est
                        v["est_size"] = format_bytes(est)

    # Deduplicate audio/subtitle tracks cleanly
    parsed["url"] = final_url
    parsed["title"] = _clean_title(title_hint, final_url)
    parsed["headers"] = {
        k: v
        for k, v in headers.items()
        if k.lower() in ("referer", "origin", "user-agent", "cookie", "authorization")
    }
    return parsed


def _ytdlp_extract_fallback(url: str, headers: dict) -> list[dict]:
    """Fallback extractor via yt-dlp when a webpage hides HLS behind JS/API."""
    try:
        from yt_dlp import YoutubeDL
    except ImportError:
        return []
    opts = {
        "quiet": True,
        "no_warnings": True,
        "skip_download": True,
        "noplaylist": True,
        "http_headers": headers,
        "socket_timeout": 15,
    }
    try:
        with YoutubeDL(opts) as ydl:
            info = ydl.extract_info(url, download=False)
    except Exception as exc:
        LOGGER.debug("yt-dlp HLS fallback failed for %s: %s", url, exc)
        return []
    if not isinstance(info, dict):
        return []
    title = _clean_title(info.get("title") or "", url)
    dur = float(info.get("duration") or 0)
    formats = info.get("formats") or []
    variants = []
    audio_tracks = []
    subtitles = []
    hls_url = info.get("manifest_url") or ""

    for f in formats:
        proto = str(f.get("protocol") or "").lower()
        f_url = f.get("url") or ""
        if not f_url:
            continue
        vcodec = str(f.get("vcodec") or "none")
        acodec = str(f.get("acodec") or "none")
        if vcodec != "none":
            height = int(f.get("height") or 0)
            width = int(f.get("width") or 0)
            tbr = int(float(f.get("tbr") or f.get("vbr") or 0) * 1000)
            est = int(f.get("filesize") or f.get("filesize_approx") or (tbr * dur / 8 if dur and tbr else 0))
            variants.append(
                {
                    "id": f"v_{len(variants)}",
                    "format_id": str(f.get("format_id") or ""),
                    "url": f_url,
                    "quality": f"{height}p" if height else (f.get("format_note") or "Best"),
                    "resolution": f"{width}x{height}" if width and height else "Auto",
                    "width": width,
                    "height": height,
                    "bandwidth": tbr,
                    "bitrate_text": format_bitrate(tbr),
                    "fps": str(f.get("fps") or ""),
                    "codecs": vcodec,
                    "audio_group": "",
                    "subtitles_group": "",
                    "est_bytes": est,
                    "est_size": format_bytes(est),
                    "protocol": proto,
                }
            )
            if not hls_url and ("m3u8" in proto or ".m3u8" in f_url.lower()):
                hls_url = f_url
        elif acodec != "none":
            lang = str(f.get("language") or "und")
            name = str(f.get("format_note") or f.get("language_preference") or "")
            audio_tracks.append(
                {
                    "id": f"audio_{len(audio_tracks)}",
                    "format_id": str(f.get("format_id") or ""),
                    "type": "AUDIO",
                    "group_id": "",
                    "language": lang,
                    "name": name or _lang_label(lang),
                    "label": _lang_label(lang, name),
                    "channels": str(f.get("audio_channels") or ""),
                    "default": len(audio_tracks) == 0,
                    "autoselect": True,
                    "uri": f_url,
                }
            )

    for lang_code, sub_list in (info.get("subtitles") or {}).items():
        if not sub_list:
            continue
        sub_entry = sub_list[0]
        sub_url = sub_entry.get("url") or ""
        if sub_url:
            subtitles.append(
                {
                    "id": f"sub_{len(subtitles)}",
                    "type": "SUBTITLES",
                    "group_id": "",
                    "language": lang_code,
                    "name": sub_entry.get("name") or _lang_label(lang_code),
                    "label": _lang_label(lang_code, sub_entry.get("name") or ""),
                    "channels": "",
                    "default": False,
                    "autoselect": False,
                    "uri": sub_url,
                }
            )

    if not variants:
        return []
    variants.sort(key=lambda v: (v["height"], v["bandwidth"]), reverse=True)
    for i, v in enumerate(variants):
        v["id"] = f"v_{i}"

    return [
        {
            "url": hls_url or url,
            "source_page": url,
            "via_ytdlp": True,
            "title": title,
            "is_master": True,
            "variants": variants,
            "audio_tracks": audio_tracks,
            "subtitles": subtitles,
            "encryption": "None",
            "duration": round(dur, 2),
            "duration_text": format_duration(dur),
            "segments": 0,
            "is_live": bool(info.get("is_live")),
            "headers": {
                k: v
                for k, v in headers.items()
                if k.lower() in ("referer", "origin", "user-agent", "cookie", "authorization")
            },
        }
    ]


async def extract_hls_from_url(url: str, extra_headers: dict | None = None) -> list[dict]:
    """Sniff and extract all HLS streams + 1DM details from a webpage or direct .m3u8 URL."""
    headers = _build_headers(url, extra_headers)
    connector = aiohttp.TCPConnector(limit=16, ssl=False)
    async with aiohttp.ClientSession(connector=connector) as session:
        # 1. Direct .m3u8 check first (try clean headers without fake Referer first if none provided, then origin Referer)
        clean_headers = {"User-Agent": headers.get("User-Agent", DEFAULT_HLS_UA), "Accept": "*/*"}
        has_custom_ref = bool(extra_headers and any(k.lower() == "referer" for k in extra_headers))
        first_hdrs = headers if has_custom_ref else clean_headers
        text, final_url = await _fetch_text(session, url, first_hdrs)
        used_hdrs = first_hdrs
        if (not text or "#EXTM3U" not in text) and not has_custom_ref:
            text2, final_url2 = await _fetch_text(session, url, headers)
            if text2 and ("#EXTM3U" in text2 or not text):
                text, final_url, used_hdrs = text2, final_url2, headers
        if text and "#EXTM3U" in text:
            stream = await _inspect_single_m3u8(session, final_url, used_hdrs)
            if stream:
                stream["source_page"] = url
                return [stream]

        title_hint = ""
        candidates: list[str] = []
        if text:
            tm = _TITLE_RE.search(text)
            if tm:
                title_hint = tm.group(1)
            candidates.extend(_sniff_m3u8_candidates(text, final_url))

            # Scan up to 4 embedded player iframes for hidden .m3u8 links
            iframe_urls = []
            for im in _IFRAME_RE.finditer(text):
                iu = urljoin(final_url, im.group(1).strip())
                if iu.startswith(("http://", "https://")) and iu not in iframe_urls:
                    iframe_urls.append(iu)
                if len(iframe_urls) >= 4:
                    break
            if iframe_urls:
                iframe_headers = dict(headers)
                iframe_headers["Referer"] = final_url
                iframe_pages = await asyncio.gather(
                    *[_fetch_text(session, iu, iframe_headers, timeout=10.0) for iu in iframe_urls],
                    return_exceptions=True,
                )
                for res in iframe_pages:
                    if isinstance(res, tuple) and res[0]:
                        if "#EXTM3U" in res[0]:
                            candidates.append(res[1])
                        else:
                            candidates.extend(_sniff_m3u8_candidates(res[0], res[1]))

        # Deduplicate discovered .m3u8 candidates
        unique_cands = list(dict.fromkeys(candidates))[:20]
        if unique_cands:
            sniff_headers = dict(headers)
            sniff_headers["Referer"] = final_url
            parsed_ref = urlparse(final_url)
            if parsed_ref.scheme and parsed_ref.netloc:
                sniff_headers["Origin"] = f"{parsed_ref.scheme}://{parsed_ref.netloc}"
            results = await asyncio.gather(
                *[
                    _inspect_single_m3u8(session, cu, sniff_headers, title_hint=title_hint)
                    for cu in unique_cands
                ],
                return_exceptions=True,
            )
            streams = [r for r in results if isinstance(r, dict)]
            for s in streams:
                s["source_page"] = url
            if streams:
                return streams

    # 2. Fallback to yt-dlp for JS-rendered / API-protected sites
    return await asyncio.to_thread(_ytdlp_extract_fallback, url, headers)


async def extract_hls_batch(raw_input: str, extra_headers: dict | None = None) -> dict:
    """Extract HLS streams from one URL, multiple URLs, or a numbered URL range."""
    urls = expand_url_ranges(raw_input)
    if not urls:
        return {"urls": [], "streams": [], "error": "No valid http(s) URL found in input."}

    sem = asyncio.Semaphore(6)

    async def _one(u: str):
        async with sem:
            return await extract_hls_from_url(u, extra_headers=extra_headers)

    batches = await asyncio.gather(*[_one(u) for u in urls], return_exceptions=True)
    streams: list[dict] = []
    seen_urls: set[str] = set()
    for batch in batches:
        if isinstance(batch, list):
            for st in batch:
                key = st.get("url") or ""
                if key and key not in seen_urls:
                    seen_urls.add(key)
                    st["stream_idx"] = len(streams)
                    streams.append(st)

    return {
        "urls": urls,
        "streams": streams,
        "error": "" if streams else "No HLS (.m3u8) or downloadable video streams were detected on the provided URL(s).",
    }
