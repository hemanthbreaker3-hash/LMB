import re
from os import path as ospath

_B_START = r"(?<![A-Za-z0-9])"
_B_END = r"(?![A-Za-z0-9])"

_QUALITY_REGEX = re.compile(
    rf"{_B_START}(4320p|2160p|1440p|1080p|720p|576p|540p|480p|360p|240p|4k|uhd|fhd|hd|bluray|blu-ray|web-dl|web_dl|webdl|webrip|web-rip|hdtv|dvdrip|hdrip|brrip|remux){_B_END}",
    re.IGNORECASE,
)
_RESOLUTION_REGEX = re.compile(
    rf"{_B_START}(4320p|2160p|1440p|1080p|720p|576p|540p|480p|360p|240p|4k){_B_END}",
    re.IGNORECASE,
)
_SEASON_EPISODE_REGEX = re.compile(
    rf"{_B_START}(?:S(\d{{1,2}})[ ._-]*E[Pp]?(\d{{1,3}})|Season[ ._-]*(\d{{1,2}})[ ._-]*(?:Episode|Ep|E)[ ._-]*(\d{{1,3}})|(\d{{1,2}})x(\d{{1,3}})){_B_END}",
    re.IGNORECASE,
)
_SEASON_REGEX = re.compile(
    rf"{_B_START}(?:S(\d{{1,2}})|Season[ ._-]*(\d{{1,2}})|(\d{{1,2}})(?:st|nd|rd|th)[ ._-]*Season){_B_END}",
    re.IGNORECASE,
)
_EPISODE_REGEX = re.compile(
    rf"{_B_START}(?:EP?[ ._-]*(\d{{1,3}})|Episode[ ._-]*(\d{{1,3}})){_B_END}",
    re.IGNORECASE,
)
_CODEC_REGEX = re.compile(
    rf"{_B_START}(x264|x265|h\.?264|h\.?265|hevc|av1|vp9|10bit|8bit|12bit|hdr10\+|hdr10|hdr|dv|dolby[ ._-]*vision){_B_END}",
    re.IGNORECASE,
)
_AUDIO_REGEX = re.compile(
    rf"{_B_START}(aac|ac3|eac3|ddp5\.?1|dd5\.?1|dd\+|dts-hd|dts|truehd|atmos|flac|mp3|opus|2\.0|5\.1|7\.1|dual[ ._-]*audio|multi[ ._-]*audio|multi){_B_END}",
    re.IGNORECASE,
)
_YEAR_REGEX = re.compile(rf"{_B_START}((?:19|20)\d{{2}}){_B_END}")
_LANGUAGE_REGEX = re.compile(
    rf"{_B_START}(hindi|english|tamil|telugu|malayalam|kannada|bengali|marathi|punjabi|gujarati|odia|japanese|korean|chinese|spanish|french|german|italian|portuguese|russian|arabic|turkish|multi|dual|esub|msub|sub){_B_END}",
    re.IGNORECASE,
)
_RELEASE_NOISE_REGEX = re.compile(
    rf"{_B_START}(dsnp|amzn|nf|hmax|hotstar|jiohotstar|jc|jiocinema|zee5|sonyliv|voot|mx|mxplayer|cr|crunchyroll|web|dl|rip|bluray|blu-ray|hdrip|brrip|remux|esub|msub|sub|subs|multi|dual|audio|part|size|gb|mb|mkv|mp4|avi|webm|ddp|aac|ac3|eac3|season|episode|ep){_B_END}",
    re.IGNORECASE,
)


def _quality_from_details(details):
    """Read resolution from Telegram/ffprobe-style metadata without assuming a schema."""
    if not isinstance(details, dict):
        return None
    keys = ("height", "video_height", "videoHeight", "width", "video_width",
            "resolution", "quality", "video", "streams", "metadata")
    values = []

    def visit(obj, depth=0):
        if depth > 5:
            return
        if isinstance(obj, dict):
            for key, value in obj.items():
                if str(key).lower() in keys:
                    if isinstance(value, (int, float, str)):
                        values.append((str(key).lower(), value))
                    elif isinstance(value, (dict, list, tuple)):
                        visit(value, depth + 1)
                elif isinstance(value, (dict, list, tuple)):
                    visit(value, depth + 1)
        elif isinstance(obj, (list, tuple)):
            for value in obj:
                visit(value, depth + 1)

    visit(details)
    heights = []
    for key, value in values:
        text = str(value).strip()
        match = _RESOLUTION_REGEX.search(text)
        if match:
            return match.group(1)
        match = _QUALITY_REGEX.search(text)
        if match:
            return match.group(1)
        if key in ("height", "video_height") or (key == "resolution" and "x" not in text.lower()):
            try:
                number = int(float(text))
                if 100 <= number <= 10000:
                    heights.append(number)
            except (TypeError, ValueError):
                pass
        if key == "resolution":
            match = re.search(r"\d{2,5}\s*[x×]\s*(\d{2,5})", text, re.I)
            if match:
                heights.append(int(match.group(1)))
    if heights:
        height = max(heights)
        for threshold, label in ((3000, "4320p"), (1800, "2160p"), (1200, "1440p"),
                                 (900, "1080p"), (650, "720p"), (500, "576p"),
                                 (450, "480p"), (300, "360p"), (200, "240p")):
            if height >= threshold:
                return label
    return None


def extract_media_metadata(filename: str, caption: str = "", file_details: dict = None) -> dict:
    if file_details is None:
        file_details = {}

    combined_text = f"{filename}\n{caption}"
    base_name, ext = ospath.splitext(filename)
    ext = ext.lstrip(".")

    metadata = {
        "TITLE": None,
        "SEASON": None,
        "EPISODE": None,
        "QUALITY": None,
        "YEAR": None,
        "LANGUAGE": None,
        "CODEC": None,
        "AUDIO": None,
        "GROUP": None,
        "EXT": ext if ext else None,
    }

    # 1. Season & Episode
    se_match = _SEASON_EPISODE_REGEX.search(combined_text)
    if se_match:
        s_num = se_match.group(1) or se_match.group(3) or se_match.group(5)
        e_num = se_match.group(2) or se_match.group(4) or se_match.group(6)
        if s_num is not None:
            metadata["SEASON"] = f"S{int(s_num):02d}"
        if e_num is not None:
            metadata["EPISODE"] = f"E{int(e_num):02d}"

    if not metadata["SEASON"]:
        s_match = _SEASON_REGEX.search(combined_text)
        if s_match:
            s_num = s_match.group(1) or s_match.group(2) or s_match.group(3)
            if s_num:
                metadata["SEASON"] = f"S{int(s_num):02d}"

    if not metadata["EPISODE"]:
        e_match = _EPISODE_REGEX.search(combined_text)
        if e_match:
            e_num = e_match.group(1) or e_match.group(2)
            if e_num:
                metadata["EPISODE"] = f"E{int(e_num):02d}"

    # 2. Quality
    q_match = _RESOLUTION_REGEX.search(combined_text) or _QUALITY_REGEX.search(combined_text)
    if q_match:
        metadata["QUALITY"] = q_match.group(1)
    else:
        metadata["QUALITY"] = _quality_from_details(file_details)

    # 3. Codec
    c_match = _CODEC_REGEX.search(combined_text)
    if c_match:
        metadata["CODEC"] = c_match.group(1)

    # 4. Audio
    a_match = _AUDIO_REGEX.search(combined_text)
    if a_match:
        metadata["AUDIO"] = a_match.group(1)

    # 5. Year
    y_match = _YEAR_REGEX.search(combined_text)
    if y_match:
        metadata["YEAR"] = y_match.group(1)

    # 6. Languages (collect all unique matches in order)
    langs_found = []
    seen_langs = set()
    for m in _LANGUAGE_REGEX.finditer(combined_text):
        tok = m.group(1).strip()
        low = tok.lower()
        if low in ("multi", "dual", "esub", "msub", "sub"):
            continue
        if low not in seen_langs:
            seen_langs.add(low)
            langs_found.append(tok.capitalize())
    if langs_found:
        metadata["LANGUAGE"] = ", ".join(langs_found)
    else:
        l_match = _LANGUAGE_REGEX.search(combined_text)
        if l_match:
            metadata["LANGUAGE"] = l_match.group(1)

    # Languages from caption details if present
    if "Languages:" in caption or "🌐 Languages:" in caption:
        for line in caption.split("\n"):
            if "Languages:" in line:
                langs = line.split("Languages:", 1)[1].strip()
                if langs:
                    metadata["LANGUAGE"] = langs

    # 7. Extract Title
    preferred = ""
    if isinstance(file_details, dict):
        preferred = str(file_details.get("preferred_title") or "").strip()
    if preferred:
        metadata["TITLE"] = ospath.splitext(preferred)[0].strip() or preferred
    else:
        metadata["TITLE"] = _detect_title(filename, caption, metadata)

    # Final safety: never leave TITLE empty when a filename exists.
    if not metadata["TITLE"]:
        stem = ospath.splitext(filename)[0].strip()
        metadata["TITLE"] = stem or "Media"

    return metadata


def _detect_title(filename: str, caption: str, metadata: dict) -> str:
    sources = []
    if caption:
        first_line = caption.split("\n")[0].strip()
        if ospath.splitext(first_line)[1]:
            first_line = ospath.splitext(first_line)[0]
        sources.append(first_line)

    base_name = ospath.splitext(filename)[0]
    sources.append(base_name)

    for source in sources:
        # Normalize underscores and dots used as word separators before parsing
        normalized = re.sub(r"[_]+", " ", source)
        cleaned = re.sub(r"[^\w\s\-\.\'\"]", " ", normalized)
        segments = [s.strip() for s in re.split(r"[|]", cleaned) if s.strip()]

        best_candidate = None
        best_score = -1

        for seg in segments:
            # Split on spaces or dots (while preserving short acronyms/words)
            tokens = re.split(r"[\s.]+", seg)
            valid_words = []
            for w in tokens:
                w_clean = w.strip(".-_")
                if not w_clean:
                    continue
                if (_QUALITY_REGEX.fullmatch(w_clean) or
                    _SEASON_EPISODE_REGEX.fullmatch(w_clean) or
                    _SEASON_REGEX.fullmatch(w_clean) or
                    _EPISODE_REGEX.fullmatch(w_clean) or
                    _CODEC_REGEX.fullmatch(w_clean) or
                    _AUDIO_REGEX.fullmatch(w_clean) or
                    _YEAR_REGEX.fullmatch(w_clean) or
                    _LANGUAGE_REGEX.fullmatch(w_clean) or
                    _RELEASE_NOISE_REGEX.fullmatch(w_clean)):
                    # Stop collecting title words once we hit release/season/year tags after at least 1 title word
                    if valid_words:
                        break
                    continue
                valid_words.append(w_clean)

            candidate_title = " ".join(valid_words).strip(" -_")
            if len(candidate_title) > 1:
                score = len(candidate_title)
                if score > best_score:
                    best_score = score
                    best_candidate = candidate_title

        if best_candidate:
            best_candidate = re.sub(rf"{_B_START}(?:S\d+|EP?\d+){_B_END}", "", best_candidate, flags=re.I).strip(" -_")
            if best_candidate:
                return best_candidate

    return None


def format_auto_rename(format_template: str, metadata: dict) -> str:
    """Format placeholders case-insensitively and preserve the source extension."""
    metadata = metadata or {}
    template = str(format_template or "{TITLE}")
    original_ext = str(metadata.get("EXT") or "").strip().lstrip(".")
    sentinel = "__MISSING_PLACEHOLDER__"
    placeholders = {
        key.lower(): metadata.get(key)
        for key in ("TITLE", "SEASON", "EPISODE", "QUALITY", "YEAR",
                    "LANGUAGE", "CODEC", "AUDIO", "GROUP", "EXT")
    }

    def replace(match):
        value = placeholders.get(match.group(1).lower())
        if value is None or not str(value).strip():
            return sentinel
        return str(value).strip()

    formatted = re.sub(r"\{([A-Za-z_]+)\}", replace, template)
    formatted = re.sub(r"\[\s*" + sentinel + r"\s*\]|\(\s*" + sentinel + r"\s*\)", "", formatted)
    formatted = formatted.replace(sentinel, "")
    formatted = re.sub(r"\{\s*\}", "", formatted)
    formatted = re.sub(r"\s+", " ", formatted)
    formatted = re.sub(r"\s*([|\-_: /])\s*(?:\1\s*)+", r" \1 ", formatted)
    formatted = re.sub(r"^\s*[|\-_: /]+\s*|\s*[|\-_: /]+\s*$", "", formatted).strip()

    if original_ext:
        suffix = "." + original_ext
        if not formatted.lower().endswith(suffix.lower()):
            existing_ext = ospath.splitext(formatted)[1]
            formatted = (ospath.splitext(formatted)[0].rstrip() if existing_ext else formatted.rstrip()) + suffix
    return formatted.strip(" .")

_ANIME_DASH_EP_REGEX = re.compile(
    r"(?<![A-Za-z0-9])[-–—]\s*(\d{1,3})(?:v\d+)?(?=\s*(?:\[|\(|\b(?:4320p|2160p|1440p|1080p|720p|576p|540p|480p|360p|240p|4k|web|hevc|x264|x265|h264|h265|av1|aac|ddp|10bit|8bit|multi|dual)\b|\.[a-z0-9]{2,4}$|$))",
    re.IGNORECASE,
)
_BRACKET_EP_REGEX = re.compile(r"\[(\d{1,3})\](?!p|bit)", re.IGNORECASE)
_COMPACT_EP_REGEX = re.compile(r"(?<![A-Za-z0-9])(?:EP?|Episode)[ ._-]*(\d{1,3})(?=[A-Za-z_.-]|$)", re.IGNORECASE)


def extract_episode_number(filename: str) -> int | None:
    """Extract numeric episode index from a media filename using Auto-Rename patterns."""
    if not filename:
        return None
    base = ospath.splitext(ospath.basename(str(filename)))[0]
    se_match = _SEASON_EPISODE_REGEX.search(base)
    if se_match:
        e_num = se_match.group(2) or se_match.group(4) or se_match.group(6)
        if e_num is not None:
            return int(e_num)
    ep_match = _EPISODE_REGEX.search(base)
    if ep_match:
        e_num = ep_match.group(1) or ep_match.group(2)
        if e_num is not None:
            return int(e_num)
    dash_match = _ANIME_DASH_EP_REGEX.search(base)
    if dash_match:
        return int(dash_match.group(1))
    br_match = _BRACKET_EP_REGEX.search(base)
    if br_match:
        return int(br_match.group(1))
    comp_match = _COMPACT_EP_REGEX.search(base)
    if comp_match:
        return int(comp_match.group(1))
    return None


def format_episodes_list(filenames: list[str] | tuple[str, ...]) -> str:
    """Return 'E01 - E06' (or 'E01' for single episode) from merged source filenames."""
    if not filenames:
        return ""
    ep_nums = []
    for fn in filenames:
        num = extract_episode_number(fn)
        if num is not None:
            ep_nums.append(num)
    if not ep_nums:
        return ""
    first_ep = min(ep_nums)
    last_ep = max(ep_nums)
    if first_ep == last_ep:
        return f"E{first_ep:02d}"
    return f"E{first_ep:02d} - E{last_ep:02d}"


def strip_episodes_placeholder(template: str) -> str:
    """Hide {episodeslist} cleanly from a caption template for non-merged / non-episode files."""
    if not template or "{episodeslist}" not in template:
        return template
    out_lines = []
    for line in template.splitlines():
        if "{episodeslist}" not in line:
            out_lines.append(line)
            continue
        other_placeholders = [
            m for m in re.findall(r"\{([^}]+)\}", line)
            if m.lower() != "episodeslist"
        ]
        if not other_placeholders:
            # Dedicated line for {episodeslist} (e.g. "Episodes: {episodeslist}") -> hide entire line
            continue
        cleaned = re.sub(r"\[\s*\{episodeslist\}\s*\]|\(\s*\{episodeslist\}\s*\)", "", line)
        cleaned = cleaned.replace("{episodeslist}", "")
        cleaned = re.sub(r"\s*([|\-•·])\s*(?:\1\s*)+", r" \1 ", cleaned)
        cleaned = re.sub(r"\s{2,}", " ", cleaned).strip()
        cleaned = re.sub(r"^(?:[|\-•·]\s*)+|(?:\s*[|\-•·])+$", "", cleaned).strip()
        if cleaned:
            out_lines.append(cleaned)
    return "\n".join(out_lines)
