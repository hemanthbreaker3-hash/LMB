import base64
import json
import os
import re
import shutil
import subprocess
import time
import uuid
import xml.etree.ElementTree as ET
from contextlib import suppress
from secrets import token_urlsafe

from .... import LOGGER, task_dict, task_dict_lock, user_data
from ....core.config_manager import Config
from ...ext_utils.bot_utils import async_to_sync, sync_to_async
from ...ext_utils.cookie_utils import ensure_cookie_file, restore_social_cookie_from_data, social_cookie_path
from ...ext_utils.task_manager import check_running_tasks, stop_duplicate_check
from ...mirror_leech_utils.status_utils.crunchyroll_status import CrunchyrollStatus
from ...mirror_leech_utils.status_utils.queue_status import QueueStatus
from ...telegram_helper.message_utils import send_status_message

try:
    from curl_cffi import requests as cf_requests
except ImportError:
    cf_requests = None

try:
    from pywidevine.cdm import Cdm
    from pywidevine.device import Device
    from pywidevine.pssh import PSSH
except ImportError:
    Cdm = None
    Device = None
    PSSH = None


CR = "https://www.crunchyroll.com"
TOKEN_URL = CR + "/auth/v1/token"
SEARCH_URL = CR + "/content/v2/discover/search"
CMS = CR + "/content/v2/cms"
PLAY = "https://cr-play-service.prd.crunchyrollsvc.com/v1"
LICENSE_URL = "https://cr-license-proxy.prd.crunchyrollsvc.com/v1/license/widevine"
IMAGE_HOST = "https://imgsrv.crunchyroll.com/cdn-cgi/image"
BASIC_AUTH = "Basic bm9haWhkZXZtXzZpeWcwYThsMHE6"
UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
)

LANG = {
    "ja-JP": "Japanese",
    "en-US": "English",
    "es-LA": "Spanish (LatAm)",
    "es-419": "Spanish (LatAm)",
    "es-ES": "Spanish (Spain)",
    "pt-BR": "Portuguese (BR)",
    "pt-PT": "Portuguese (PT)",
    "fr-FR": "French",
    "de-DE": "German",
    "ru-RU": "Russian",
    "ar-SA": "Arabic",
    "it-IT": "Italian",
    "zh-CN": "Chinese (Simp.)",
    "zh-TW": "Chinese (Trad.)",
    "zh-HK": "Chinese (HK)",
    "hi-IN": "Hindi",
    "ko-KR": "Korean",
    "tr-TR": "Turkish",
    "pl-PL": "Polish",
    "nl-NL": "Dutch",
    "vi-VN": "Vietnamese",
    "id-ID": "Indonesian",
    "th-TH": "Thai",
    "ms-MY": "Malay",
    "ta-IN": "Tamil",
    "te-IN": "Telugu",
}

PROGRESS_RE = re.compile(
    r"\[download\]\s+(\d+\.?\d*)%\s+of\s+~?([\d.]+)\s*([KMGT]?i?B)", re.I
)
UNIT_MULT = {
    "B": 1,
    "KB": 1000,
    "KIB": 1024,
    "MB": 1000**2,
    "MIB": 1024**2,
    "GB": 1000**3,
    "GIB": 1024**3,
    "TB": 1000**4,
    "TIB": 1024**4,
}


def lang_name(code):
    return LANG.get(code, code)


def clean_name(text):
    return re.sub(r"\s+", " ", re.sub(r'[<>:"/\\|?*]', "", str(text or ""))).strip()


def find_tool(name):
    path = shutil.which(name)
    if path:
        return path
    root = os.getcwd()
    local_bin = os.path.expanduser("~/.local/bin")
    for base in (root, os.path.join(root, "bin"), os.path.join(root, "LastPerson07"), local_bin, "/usr/local/bin", "/usr/bin"):
        for candidate in (os.path.join(base, name), os.path.join(base, f"{name}.exe")):
            if os.path.isfile(candidate):
                return candidate
    return None


def ensure_mp4decrypt():
    existing = find_tool("mp4decrypt")
    if existing:
        return existing
    import platform
    import urllib.request
    import zipfile
    import io

    arch = platform.machine().lower()
    if arch in ("x86_64", "amd64"):
        url = "https://www.bok.net/Bento4/binaries/Bento4-SDK-1-6-0-641.x86_64-unknown-linux.zip"
    elif arch in ("aarch64", "arm64"):
        url = "https://www.bok.net/Bento4/binaries/Bento4-SDK-1-6-0-641.arm64-unknown-linux.zip"
    else:
        return None
    try:
        bin_dir = os.path.join(os.getcwd(), "bin")
        os.makedirs(bin_dir, exist_ok=True)
        dest = os.path.join(bin_dir, "mp4decrypt")
        with urllib.request.urlopen(url, timeout=30) as resp:
            data = resp.read()
        with zipfile.ZipFile(io.BytesIO(data)) as zf:
            for member in zf.namelist():
                if member.endswith("/bin/mp4decrypt"):
                    with open(dest, "wb") as fh:
                        fh.write(zf.read(member))
                    os.chmod(dest, 0o755)
                    return dest
    except Exception as e:
        LOGGER.warning(f"Auto-install mp4decrypt failed: {e}")
    return None


def find_wvd_file():
    cfg_wvd = str(getattr(Config, "CRUNCHYROLL_WVD", "") or "").strip()
    if cfg_wvd and os.path.isfile(cfg_wvd):
        return cfg_wvd
    root = os.getcwd()
    candidates = [
        os.path.join(root, "LastPerson07", "LastPerson07.wvd"),
        os.path.join(root, "crunchyroll", "LastPerson07.wvd"),
        os.path.join(root, "wvd", "LastPerson07.wvd"),
        os.path.join(root, "LastPerson07.wvd"),
    ]
    for path in candidates:
        if os.path.isfile(path):
            return path
    for folder in (
        os.path.join(root, "LastPerson07"),
        os.path.join(root, "crunchyroll"),
        os.path.join(root, "wvd"),
    ):
        if os.path.isdir(folder):
            for fname in sorted(os.listdir(folder)):
                if fname.lower().endswith(".wvd"):
                    fpath = os.path.join(folder, fname)
                    if os.path.isfile(fpath):
                        return fpath
    return None


def read_cookies(path):
    jar = {}
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as fh:
            raw = fh.read()
    except OSError:
        return jar
    for line in raw.splitlines():
        if not line.strip():
            continue
        if line.startswith("#HttpOnly_"):
            line = line[len("#HttpOnly_") :]
        elif line.lstrip().startswith("#"):
            continue
        bits = line.rstrip("\r").split("\t")
        if len(bits) < 7:
            bits = re.split(r"\s{2,}|\t", line)
        if len(bits) < 7:
            continue
        domain, _flag, cpath, _sec, _exp, name, value = bits[:7]
        jar[name] = {
            "value": value,
            "domain": domain.strip(),
            "path": cpath.strip() or "/",
        }
    return jar


def resolve_crunchyroll_cookie_file(user_id=None):
    root = os.getcwd()
    udict = user_data.get(user_id, {}) if user_id else {}
    if user_id:
        restore_social_cookie_from_data(user_id, "crunchyroll", udict)
        restore_social_cookie_from_data(user_id, "generic", udict)
    cookie_candidates = [
        social_cookie_path(user_id, "crunchyroll") if user_id else "",
        social_cookie_path(user_id, "generic") if user_id else "",
        udict.get("USER_COOKIE_FILE", ""),
        os.path.join(root, "LastPerson07", "cookies.txt"),
        os.path.join(root, "cr_cookies.txt"),
        os.path.join(root, "cookies.txt"),
    ]
    for cand in cookie_candidates:
        if cand and os.path.isfile(cand):
            report = ensure_cookie_file(cand)
            resolved = report.get("path", cand) if report else cand
            if resolved and os.path.isfile(resolved):
                return resolved
    etp_rt = str(udict.get("CRUNCHYROLL_ETP_RT") or getattr(Config, "CRUNCHYROLL_ETP_RT", "") or "").strip()
    if etp_rt and user_id:
        etp_path = social_cookie_path(user_id, "crunchyroll")
        os.makedirs(os.path.dirname(etp_path), exist_ok=True)
        with open(etp_path, "w", encoding="utf-8", newline="\n") as fh:
            fh.write("# Netscape HTTP Cookie File\n")
            fh.write(f".crunchyroll.com\tTRUE\t/\tTRUE\t0\tetp_rt\t{etp_rt}\n")
        return etp_path
    return None


def resolve_crunchyroll_credentials(user_id=None):
    if not user_id:
        return None
    udict = user_data.get(user_id, {})
    creds = udict.get("SOCIAL_LOGIN", {})
    if isinstance(creds, dict):
        cr_creds = creds.get("crunchyroll")
        if isinstance(cr_creds, dict) and cr_creds.get("username") and cr_creds.get("password"):
            return cr_creds
    return None


def _resolve_cookie_and_token_paths(user_id):
    root = os.getcwd()
    udict = user_data.get(user_id, {}) if user_id else {}
    cookie_path = resolve_crunchyroll_cookie_file(user_id)
    if user_id:
        os.makedirs(os.path.join(root, "cookies", str(user_id)), exist_ok=True)
        token_cache = os.path.join(root, "cookies", str(user_id), ".cr_token.json")
    else:
        token_cache = os.path.join(root, ".lp07_token.json")
    etp_rt = str(
        udict.get("CRUNCHYROLL_ETP_RT")
        or getattr(Config, "CRUNCHYROLL_ETP_RT", "")
        or ""
    ).strip()
    return cookie_path, token_cache, etp_rt


def check_crunchyroll_env():
    missing = []
    if not find_tool("yt-dlp"):
        missing.append("yt-dlp")
    if not find_tool("ffmpeg"):
        missing.append("ffmpeg")
    wvd = find_wvd_file()
    return missing, wvd


def has_widevine_pipeline():
    return (
        cf_requests is not None
        and Cdm is not None
        and Device is not None
        and PSSH is not None
        and bool(ensure_mp4decrypt())
        and bool(find_wvd_file())
    )


def cr_login(user_id=None, force=False):
    if cf_requests is None:
        raise RuntimeError("curl_cffi is not installed. Run: pip install curl_cffi")
    session = cf_requests.Session(impersonate="chrome124")
    session.headers.update(
        {
            "accept": "application/json, text/plain, */*",
            "accept-language": "en-US,en;q=0.9",
            "origin": CR,
            "referer": CR + "/",
            "user-agent": UA,
        }
    )
    cookie_path, token_cache, etp_rt_fallback = _resolve_cookie_and_token_paths(user_id)
    cached = {}
    if not force:
        with suppress(Exception):
            with open(token_cache, "r", encoding="utf-8") as fh:
                cached = json.load(fh)
        if time.time() < cached.get("expiry", 0) - 60 and cached.get("access_token"):
            return session, cached["access_token"]

    jar = {}
    if cookie_path:
        jar = read_cookies(cookie_path)
        for name, c in jar.items():
            with suppress(Exception):
                session.cookies.set(
                    name, c["value"], domain=c["domain"], path=c["path"]
                )
    etp_rt = jar.get("etp_rt", {}).get("value") or etp_rt_fallback
    if not etp_rt:
        raise PermissionError(
            "No Crunchyroll etp_rt cookie found. Upload your Crunchyroll cookies.txt via "
            "/cookiesettings (select Crunchyroll) or set your etp_rt token with /cr -etp <etp_rt>."
        )

    session.cookies.set("etp_rt", etp_rt, domain=".crunchyroll.com")
    r = session.post(
        TOKEN_URL,
        timeout=30,
        data={
            "device_id": str(uuid.uuid4()),
            "device_type": "Chrome on Windows",
            "grant_type": "etp_rt_cookie",
        },
        headers={
            "authorization": BASIC_AUTH,
            "content-type": "application/x-www-form-urlencoded",
            "etp-anonymous-id": str(uuid.uuid4()),
        },
    )
    if r.status_code != 200:
        raise RuntimeError(
            f"Crunchyroll token request failed ({r.status_code}): {r.text[:200]}"
        )
    data = r.json()
    if "access_token" not in data:
        raise RuntimeError(f"No access_token in Crunchyroll response: {data}")
    if "expires_in" in data and "expiry" not in data:
        data["expiry"] = time.time() + int(data.get("expires_in", 300))
    with suppress(OSError):
        with open(token_cache, "w", encoding="utf-8") as fh:
            json.dump(data, fh)
    return session, data["access_token"]


def auth_h(token, extra=None):
    h = {"authorization": "Bearer " + token}
    h.update(extra or {})
    return h


def mpd_h(token):
    return auth_h(
        token,
        {
            "origin": "https://static.crunchyroll.com",
            "referer": "https://static.crunchyroll.com/",
            "user-agent": UA,
        },
    )


def cr_search(session, token, query):
    r = session.get(
        SEARCH_URL,
        headers=auth_h(token),
        timeout=30,
        params={"q": query, "n": 10, "type": "series", "locale": "en-US"},
    )
    r.raise_for_status()
    results = []
    for g in r.json().get("data", []):
        for e in g.get("items", []):
            p = e.get("panel", e)
            results.append(
                {
                    "id": p.get("id", ""),
                    "title": p.get("title", ""),
                    "images": p.get("images", {}),
                }
            )
    return results


def cr_get_object(session, token, cid):
    r = session.get(
        f"{CMS}/objects/{cid}",
        params={"locale": "en-US"},
        headers=auth_h(token),
        timeout=30,
    )
    r.raise_for_status()
    return (r.json().get("data") or [{}])[0]


def cr_seasons_of(session, token, series_id):
    for params in (
        {"preferred_audio_language": "ja-JP", "locale": "en-US"},
        {"locale": "en-US"},
        {"preferred_audio_language": "en-US", "locale": "en-US"},
        {},
    ):
        r = session.get(
            f"{CMS}/series/{series_id}/seasons",
            params=params,
            headers=auth_h(token),
            timeout=30,
        )
        r.raise_for_status()
        data = r.json().get("data", [])
        if data:
            return [
                {
                    "id": s["id"],
                    "title": s["title"],
                    "number": s["season_number"],
                    "count": s["number_of_episodes"],
                }
                for s in data
            ]
    return []


def cr_episodes_of(session, token, season_id):
    r = session.get(
        f"{CMS}/seasons/{season_id}/episodes",
        timeout=30,
        params={"preferred_audio_language": "ja-JP", "locale": "en-US"},
        headers=auth_h(token),
    )
    r.raise_for_status()
    return [
        {
            "id": e["id"],
            "title": e.get("title") or f"Episode {e.get('episode_number')}",
            "series": e.get("series_title", ""),
            "series_id": e.get("series_id", ""),
            "season": e.get("season_number"),
            "episode": e.get("episode_number"),
        }
        for e in r.json().get("data", [])
    ]


def cr_parse_link(session, token, url):
    m = re.match(
        r"https?://(?:www\.)?crunchyroll\.com/(?:[a-z-]{2,5}/)?(series|watch)/([A-Z0-9]+)",
        url,
    )
    if not m:
        raise ValueError("Invalid Crunchyroll URL")
    kind, cid = m.groups()
    if kind == "series":
        return cid, None, None, None
    meta = cr_get_object(session, token, cid).get("episode_metadata", {})
    return (
        meta.get("series_id"),
        meta.get("season_number"),
        meta.get("episode_number"),
        cid,
    )


def cr_request_stream(session, token, cid):
    r = session.get(
        f"{PLAY}/{cid}/web/chrome/play",
        timeout=30,
        headers=auth_h(
            token,
            {
                "x-cr-tab-id": str(uuid.uuid4()),
                "x-cr-device-id": str(uuid.uuid4()),
                "x-cr-device-type": "com.crunchyroll.windows.desktop",
                "origin": "https://static.crunchyroll.com",
                "referer": "https://static.crunchyroll.com/",
            },
        ),
    )
    if r.status_code in (401, 403):
        raise PermissionError(
            f"Stream refused ({r.status_code}), Crunchyroll cookie may be stale."
        )
    r.raise_for_status()
    data = r.json()
    if "error" in data:
        raise RuntimeError(str(data["error"]))
    return {
        "mpd": data["url"],
        "token": data["token"],
        "dubs": data.get("versions", []),
        "subs": data.get("subtitles", {}),
        "license": {
            "authorization": "Bearer " + token,
            "content-type": "application/octet-stream",
            "x-cr-content-id": cid,
            "x-cr-video-token": data["token"],
            "origin": "https://static.crunchyroll.com",
            "referer": "https://static.crunchyroll.com/",
        },
    }


def cr_release_stream(session, token, cid, play_token):
    if not (session and token and cid and play_token):
        return
    with suppress(Exception):
        session.delete(
            f"{PLAY}/token/{cid}/{play_token}",
            headers=auth_h(token),
            timeout=10,
        )


def cr_read_mpd(session, mpd_url, headers):
    r = session.get(mpd_url, headers=headers, timeout=30)
    r.raise_for_status()
    root = ET.fromstring(r.text)

    videos, audios = {}, {}
    for aset in root.findall(".//{*}AdaptationSet"):
        for rep in aset.findall("{*}Representation"):
            kind = rep.get("mimeType", aset.get("mimeType", ""))
            bw = int(rep.get("bandwidth", 0) or 0)
            if "video" in kind:
                height = int(rep.get("height", 0) or 0)
                if height not in videos or bw > videos[height]["bandwidth"]:
                    videos[height] = {
                        "height": height,
                        "bandwidth": bw,
                        "codec": rep.get("codecs", ""),
                    }
            elif "audio" in kind:
                lang = aset.get("lang", "und")
                if lang not in audios or bw > audios[lang]["bandwidth"]:
                    audios[lang] = {"lang": lang, "bandwidth": bw}
    if not videos:
        raise RuntimeError("No video tracks in the MPD manifest")
    boxes = [
        b.text.strip()
        for b in root.findall(".//{*}pssh")
        if b.text and b.text.strip()
    ]
    return (
        sorted(videos.values(), key=lambda v: v["height"], reverse=True),
        list(audios.values()),
        min(boxes, key=len) if boxes else None,
    )


def cr_get_keys(pssh, headers, session, wvd_path):
    if Cdm is None or Device is None or PSSH is None:
        raise RuntimeError("pywidevine is not installed. Run: pip install pywidevine")
    if not wvd_path or not os.path.isfile(wvd_path):
        raise RuntimeError(
            "No Widevine CDM (.wvd) file found. Place it at LastPerson07/LastPerson07.wvd"
        )
    cdm = Cdm.from_device(Device.load(wvd_path))
    sid = cdm.open()
    try:
        r = session.post(
            LICENSE_URL,
            timeout=30,
            headers=headers,
            data=cdm.get_license_challenge(sid, PSSH(pssh)),
        )
        if r.status_code != 200:
            raise RuntimeError(
                f"License HTTP {r.status_code}: {r.text[:150].replace(chr(10), ' ')}"
            )
        blob = r.content
        if "json" in r.headers.get("content-type", "") or blob[:1] in (b"{", b"["):
            with suppress(Exception):
                blob = (
                    base64.b64decode(r.json()["license"])
                    if r.json().get("license")
                    else blob
                )
        if len(blob) < 50:
            raise RuntimeError(f"License came back empty ({len(blob)} bytes)")
        cdm.parse_license(sid, blob)
        keys = [
            f"{k.kid.hex}:{k.key.hex()}"
            for k in cdm.get_keys(sid)
            if k.type != "SIGNING"
        ]
        if not keys:
            raise RuntimeError("No content keys in the license response")
        return keys
    finally:
        with suppress(Exception):
            cdm.close(sid)


class CrunchyrollHelper:
    def __init__(self, listener):
        self._listener = listener
        self._gid = token_urlsafe(8)
        self.downloaded_bytes = 0
        self.total_bytes = 0
        self.download_speed = 0
        self.progress = 0.0
        self.stage = "Initializing"
        self._last_check_time = time.time()
        self._last_check_bytes = 0
        self._active_proc = None
        self._live_session = None
        self._live_token = None
        self._live_ep = None
        self._scratch = []

    def _wipe(self):
        for p in self._scratch:
            with suppress(OSError):
                os.remove(p)
        self._scratch.clear()

    def _on_download_error(self, error):
        self._listener.is_cancelled = True
        async_to_sync(self._listener.on_download_error, str(error))

    async def cancel_task(self):
        self._listener.is_cancelled = True
        LOGGER.info(f"Cancelling Crunchyroll task: {self._listener.name}")
        if self._active_proc is not None:
            with suppress(Exception):
                self._active_proc.terminate()
        if self._live_session and self._live_token and self._live_ep:
            await sync_to_async(
                cr_release_stream,
                self._live_session,
                self._live_token,
                self._live_ep,
                self._live_token,
            )
            self._live_token = None
            self._live_ep = None
        self._wipe()
        await self._listener.on_download_error("Cancelled by user!")

    def _fetch_media(self, ytdlp_bin, url, dest, fmt, headers, label):
        if self._listener.is_cancelled:
            raise RuntimeError("Cancelled by user")
        self.stage = label
        cmd = [
            ytdlp_bin,
            "--allow-unplayable-formats",
            "-f",
            fmt,
            "--no-check-certificate",
            "--hls-use-mpegts",
            "--no-part",
            "--newline",
            "--progress",
            "-o",
            dest,
        ]
        cookie_file = resolve_crunchyroll_cookie_file(getattr(self._listener, "user_id", None))
        if cookie_file:
            cmd += ["--cookies", cookie_file]
        for k, v in headers.items():
            cmd += ["--add-header", f"{k}:{v}"]
        cmd.append(url)

        self._last_check_time = time.time()
        self._last_check_bytes = 0
        self.downloaded_bytes = 0
        self.total_bytes = 0
        self.progress = 0.0
        self.download_speed = 0

        proc = subprocess.Popen(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            bufsize=1,
            errors="replace",
        )
        self._active_proc = proc
        try:
            for line in iter(proc.stdout.readline, ""):
                if self._listener.is_cancelled:
                    with suppress(Exception):
                        proc.terminate()
                    break
                hit = PROGRESS_RE.search(line)
                if hit:
                    pct = float(hit.group(1))
                    size_val = float(hit.group(2))
                    unit = hit.group(3).upper()
                    total_b = int(size_val * UNIT_MULT.get(unit, 1))
                    dl_b = int(total_b * (pct / 100.0))
                    now = time.time()
                    elapsed = now - self._last_check_time
                    if elapsed >= 0.5:
                        self.download_speed = max(
                            0, (dl_b - self._last_check_bytes) / elapsed
                        )
                        self._last_check_time = now
                        self._last_check_bytes = dl_b
                    self.total_bytes = total_b
                    self.downloaded_bytes = dl_b
                    self.progress = pct
            proc.wait()
        finally:
            self._active_proc = None

        if self._listener.is_cancelled:
            raise RuntimeError("Cancelled by user")
        if proc.returncode or not os.path.exists(dest) or os.path.getsize(dest) < 1024:
            raise RuntimeError(f"Download failed: {label}")

    def _decrypt_file(self, mp4decrypt_bin, src, dest, keys):
        self.stage = "Decrypting"
        cmd = [mp4decrypt_bin]
        for k in keys:
            cmd += ["--key", k]
        cmd += [src, dest]
        proc = subprocess.Popen(
            cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL
        )
        self._active_proc = proc
        try:
            rc = proc.wait()
        finally:
            self._active_proc = None
        if rc or not os.path.isfile(dest) or os.path.getsize(dest) < 1000:
            raise RuntimeError(f"mp4decrypt failed on {os.path.basename(src)}")
        with suppress(OSError):
            os.remove(src)

    def _remux(
        self, ffmpeg_bin, video, audios, subs, a_langs, s_langs, dest, cover=None, tags=None
    ):
        self.stage = "Muxing MKV"
        cmd = [ffmpeg_bin, "-y", "-ignore_editlist", "1", "-i", video]
        for a in audios:
            cmd += ["-ignore_editlist", "1", "-i", a]
        for s in subs:
            cmd += ["-i", s]
        cmd += ["-map", "0:v:0"]
        for i in range(len(audios)):
            cmd += ["-map", f"{i + 1}:a:0"]
        for i in range(len(subs)):
            cmd += ["-map", f"{len(audios) + 1 + i}:s:0"]
        for i, lang in enumerate(a_langs):
            cmd += [f"-metadata:s:a:{i}", f"language={lang}"]
        for i, lang in enumerate(s_langs):
            cmd += [f"-metadata:s:s:{i}", f"language={lang}"]
        for k, v in (tags or {}).items():
            if v:
                cmd += ["-metadata", f"{k}={v}"]
        if cover and os.path.exists(cover):
            cmd += [
                "-attach",
                cover,
                "-metadata:s:t:0",
                "mimetype=image/jpeg",
                "-metadata:s:t:0",
                "filename=cover.jpg",
            ]
        cmd += ["-c", "copy", dest]
        proc = subprocess.Popen(
            cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL
        )
        self._active_proc = proc
        try:
            rc = proc.wait()
        finally:
            self._active_proc = None
        if rc:
            raise RuntimeError("ffmpeg failed while muxing MKV")

    def _grab_art(self, session, series_id, images, folder):
        os.makedirs(folder, exist_ok=True)
        urls = {
            "poster": f"{IMAGE_HOST}/fit=contain,format=auto,quality=94,width=900,height=1350/keyart/{series_id}-poster_tall",
        }
        for key in ("poster_tall", "poster_wide", "thumbnail"):
            value = (images or {}).get(key, [])
            for item in (value if isinstance(value, list) else [value]):
                if isinstance(item, dict) and item.get("source"):
                    urls["poster"] = item["source"]
                    break
        target = os.path.join(folder, "cover_poster.jpg")
        if os.path.exists(target):
            return target
        with suppress(Exception):
            r = session.get(urls["poster"], timeout=30)
            if r.status_code == 200:
                with open(target, "wb") as fh:
                    fh.write(r.content)
                self._scratch.append(target)
                return target
        return None

    def _resolve_quality(self, videos, wanted_q):
        q_str = str(wanted_q or getattr(Config, "CRUNCHYROLL_QUALITY", "1080") or "1080").lower().strip()
        if q_str in ("best", "max", "highest", ""):
            return videos[0]["height"]
        m = re.match(r"(\d+)p?$", q_str)
        if m:
            target = int(m.group(1))
            for v in videos:
                if v["height"] == target:
                    return v["height"]
            lower = [v["height"] for v in videos if v["height"] <= target]
            if lower:
                return max(lower)
        return videos[0]["height"]

    def _resolve_subs(self, subs, wanted_subs):
        if not subs:
            return {}
        s_str = str(wanted_subs or getattr(Config, "CRUNCHYROLL_SUBS", "en-US") or "en-US").strip()
        low = s_str.lower()
        if low in ("none", "no", "off", "false"):
            return {}
        if low in ("all", "a"):
            return dict(subs)
        requested = [x.strip().lower() for x in s_str.split(",") if x.strip()]
        chosen = {}
        for key, info in subs.items():
            lang = str(info.get("language", key)).lower()
            short = lang.split("-")[0]
            if lang in requested or short in requested or key.lower() in requested:
                chosen[key] = info
        if chosen:
            return chosen
        # fallback to en-US if available, else first
        for key, info in subs.items():
            if str(info.get("language", key)).lower().startswith("en"):
                return {key: info}
        first_k = next(iter(subs))
        return {first_k: subs[first_k]}

    def _download_episode(
        self, session, token, episode, out_dir, tools, opts, images=None
    ):
        ytdlp_bin, ffmpeg_bin, mp4decrypt_bin, wvd_path = tools
        season_no = episode.get("season") or 0
        ep_no = episode.get("episode") or 0
        stem = re.sub(
            r"\s+",
            ".",
            clean_name(
                f"{episode['series']}.S{int(season_no):02d}E{int(ep_no):02d}.{episode['title']}"
            ),
        )
        os.makedirs(out_dir, exist_ok=True)
        final = os.path.join(out_dir, f"{stem}.mkv")
        if os.path.exists(final) and os.path.getsize(final) > 10 * 1024 * 1024:
            return final

        ep_label = f"S{int(season_no):02d}E{int(ep_no):02d}"
        self.stage = f"{ep_label} · Stream"
        cover = (
            self._grab_art(session, episode["series_id"], images or {}, out_dir)
            if episode.get("series_id")
            else None
        )

        cid = episode["id"]
        stream = cr_request_stream(session, token, cid)
        active = cid
        wanted_dub = str(
            opts.get("dub") or getattr(Config, "CRUNCHYROLL_AUDIO", "ja-JP") or "ja-JP"
        ).strip()
        if stream["dubs"] and wanted_dub:
            for v in stream["dubs"]:
                loc = str(v.get("audio_locale", "")).lower()
                if loc == wanted_dub.lower() or loc.split("-")[0] == wanted_dub.lower():
                    guid = v.get("guid", cid)
                    if guid != cid:
                        cr_release_stream(session, token, cid, stream["token"])
                        active = guid
                        stream = cr_request_stream(session, token, active)
                    break

        self._live_session = session
        self._live_token = stream["token"]
        self._live_ep = active

        if not wvd_path or not mp4decrypt_bin or Cdm is None or Device is None or PSSH is None:
            cr_release_stream(session, token, active, stream["token"])
            self._live_token = None
            self._live_ep = None
            ep_url = f"{CR}/watch/{active}"
            return self._download_via_ytdlp(ytdlp_bin, ffmpeg_bin, ep_url, out_dir, opts, stem=stem)

        try:
            videos, audios, pssh = cr_read_mpd(session, stream["mpd"], mpd_h(token))
            if not pssh:
                raise RuntimeError("No PSSH box in MPD manifest")
            height = self._resolve_quality(videos, opts.get("quality"))
            chosen_subs = self._resolve_subs(stream["subs"], opts.get("subs"))

            self.stage = f"{ep_label} · Widevine"
            keys = cr_get_keys(pssh, stream["license"], session, wvd_path)

            stamp = str(int(time.time() * 1000))
            enc_v = os.path.join(out_dir, f"enc_v_{stamp}.mp4")
            dec_v = os.path.join(out_dir, f"dec_v_{stamp}.mp4")
            self._scratch.extend([enc_v, dec_v])
            enc_a, dec_a, a_langs = [], [], []
            for track in audios:
                ea = os.path.join(out_dir, f"enc_a_{track['lang']}_{stamp}.m4a")
                da = os.path.join(out_dir, f"dec_a_{track['lang']}_{stamp}.m4a")
                enc_a.append(ea)
                dec_a.append(da)
                a_langs.append(track["lang"])
                self._scratch.extend([ea, da])

            self._fetch_media(
                ytdlp_bin,
                stream["mpd"],
                enc_v,
                f"bestvideo[height={height}]/bestvideo[height<={height}]/bestvideo",
                mpd_h(token),
                f"{ep_label} · Video {height}p",
            )
            for track, dest in zip(audios, enc_a):
                lang = track["lang"]
                self._fetch_media(
                    ytdlp_bin,
                    stream["mpd"],
                    dest,
                    f"bestaudio[language={lang}]/bestaudio[language={lang.split('-')[0]}]/bestaudio",
                    mpd_h(token),
                    f"{ep_label} · Audio {lang_name(lang)}",
                )
        finally:
            cr_release_stream(session, token, active, stream["token"])
            self._live_token = None
            self._live_ep = None

        sub_files, sub_langs = [], []
        for key, info in chosen_subs.items():
            lang = str(info.get("language", key)).split("-")[0]
            spath = os.path.join(out_dir, f"sub_{lang}_{stamp}.vtt")
            with suppress(Exception):
                r = session.get(info.get("url", ""), timeout=30)
                r.raise_for_status()
                with open(spath, "wb") as fh:
                    fh.write(r.content)
                sub_files.append(spath)
                sub_langs.append(lang)
                self._scratch.append(spath)

        self.stage = f"{ep_label} · Decrypting"
        self._decrypt_file(mp4decrypt_bin, enc_v, dec_v, keys)
        for enc, dec in zip(enc_a, dec_a):
            self._decrypt_file(mp4decrypt_bin, enc, dec, keys)

        self.stage = f"{ep_label} · Muxing"
        self._remux(
            ffmpeg_bin,
            dec_v,
            dec_a,
            sub_files,
            a_langs,
            sub_langs,
            final,
            cover,
            {
                "title": episode["title"],
                "show": episode["series"],
                "season_number": str(season_no),
                "episode_id": str(ep_no),
                "encoded_by": "LAMBU-Crunchyroll",
            },
        )
        self._wipe()
        return final

    def _download_via_ytdlp(self, ytdlp_bin, ffmpeg_bin, url, out_dir, opts, stem=None):
        if self._listener.is_cancelled:
            raise RuntimeError("Cancelled by user")
        os.makedirs(out_dir, exist_ok=True)
        self.stage = "yt-dlp · Downloading"

        cookie_file = resolve_crunchyroll_cookie_file(getattr(self._listener, "user_id", None))
        creds = resolve_crunchyroll_credentials(getattr(self._listener, "user_id", None))

        q_str = str(opts.get("quality") or getattr(Config, "CRUNCHYROLL_QUALITY", "best") or "best").lower().strip()
        m_q = re.match(r"(\d+)p?$", q_str)
        fmt = f"bestvideo[height<={m_q.group(1)}]+bestaudio/best[height<={m_q.group(1)}]/best" if m_q else "bestvideo+bestaudio/best"

        subs_opt = str(opts.get("subs") or getattr(Config, "CRUNCHYROLL_SUBS", "en,en-US,en-GB") or "en,en-US,en-GB").strip()
        include_subs = subs_opt.lower() not in ("none", "no", "off", "false")
        sub_lang = "all" if subs_opt.lower() in ("all", "a") else subs_opt

        out_tmpl = (
            os.path.join(out_dir, f"{stem}.%(ext)s")
            if stem
            else os.path.join(out_dir, "%(series,title)s.S%(season_number|0)02dE%(episode_number|0)02d.%(title)s.%(ext)s")
        )

        cmd = [
            ytdlp_bin,
            "--ffmpeg-location", ffmpeg_bin,
            "--merge-output-format", "mkv",
            "-f", fmt,
            "--no-check-certificates",
            "--newline",
            "--progress",
            "--extractor-args", "crunchyroll:lang=en",
            "-o", out_tmpl,
        ]
        if cookie_file:
            cmd += ["--cookies", cookie_file]
        elif creds:
            cmd += ["--username", creds["username"], "--password", creds["password"]]

        if include_subs:
            cmd += ["--write-sub", "--embed-subs", "--sub-lang", sub_lang]
        else:
            cmd.append("--skip-download-subs")

        ep_range = str(opts.get("episodes") or "").strip()
        if ep_range and ep_range.lower() not in ("all", "a"):
            cmd += ["--playlist-items", ep_range]

        cmd.append(url)

        self._last_check_time = time.time()
        self._last_check_bytes = 0
        self.downloaded_bytes = 0
        self.total_bytes = 0
        self.progress = 0.0
        self.download_speed = 0

        proc = subprocess.Popen(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            bufsize=1,
            errors="replace",
        )
        self._active_proc = proc
        err_tail = []
        try:
            for line in iter(proc.stdout.readline, ""):
                if self._listener.is_cancelled:
                    with suppress(Exception):
                        proc.terminate()
                    break
                sline = line.strip()
                if sline:
                    err_tail = (err_tail + [sline])[-8:]
                hit = PROGRESS_RE.search(line)
                if hit:
                    pct = float(hit.group(1))
                    size_val = float(hit.group(2))
                    unit = hit.group(3).upper()
                    total_b = int(size_val * UNIT_MULT.get(unit, 1))
                    dl_b = int(total_b * (pct / 100.0))
                    now = time.time()
                    elapsed = now - self._last_check_time
                    if elapsed >= 0.5:
                        self.download_speed = max(0, (dl_b - self._last_check_bytes) / elapsed)
                        self._last_check_time = now
                        self._last_check_bytes = dl_b
                    self.total_bytes = total_b
                    self.downloaded_bytes = dl_b
                    self.progress = pct
            proc.wait()
        finally:
            self._active_proc = None

        if self._listener.is_cancelled:
            raise RuntimeError("Cancelled by user")
        if proc.returncode:
            detail = " | ".join(err_tail[-3:])
            raise RuntimeError(f"yt-dlp Crunchyroll download failed: {detail}")

        if stem:
            for ext in ("mkv", "mp4", "webm"):
                cand = os.path.join(out_dir, f"{stem}.{ext}")
                if os.path.isfile(cand):
                    return cand
        files = [
            os.path.join(out_dir, fn)
            for fn in sorted(os.listdir(out_dir))
            if os.path.isfile(os.path.join(out_dir, fn)) and not fn.endswith(".part")
        ]
        return files[-1] if files else None

    def _run_url_sync(self, path, url, opts):
        try:
            ytdlp_bin = find_tool("yt-dlp")
            ffmpeg_bin = find_tool("ffmpeg")
            if not ytdlp_bin or not ffmpeg_bin:
                raise RuntimeError("yt-dlp and ffmpeg are required for Crunchyroll downloads.")
            self._download_via_ytdlp(ytdlp_bin, ffmpeg_bin, url, path, opts)
            files = [
                os.path.join(dp, fn)
                for dp, _, fns in os.walk(path)
                for fn in fns
                if not fn.endswith(".part")
            ]
            if self._listener.is_cancelled:
                return
            if not files:
                self._on_download_error("No Crunchyroll media downloaded. Check your cookies in /cookiesettings.")
                return
            self._listener.size = sum(os.path.getsize(f) for f in files)
            if len(files) == 1 and not self._listener.name:
                self._listener.name = os.path.basename(files[0])
            elif not self._listener.name:
                self._listener.name = "Crunchyroll"
            async_to_sync(self._listener.on_download_complete)
        except Exception as e:
            self._wipe()
            if not self._listener.is_cancelled:
                self._on_download_error(e)

    async def add_download_url(self, path, url, opts=None):
        opts = opts or {}
        if not self._listener.name:
            self._listener.name = "Crunchyroll"
        add_to_queue, event = await check_running_tasks(self._listener)
        if add_to_queue:
            async with task_dict_lock:
                task_dict[self._listener.mid] = QueueStatus(self._listener, self._gid, "dl")
            await self._listener.on_download_start()
            if self._listener.multi <= 1:
                await send_status_message(self._listener.message)
            await event.wait()
            if self._listener.is_cancelled:
                return
        async with task_dict_lock:
            task_dict[self._listener.mid] = CrunchyrollStatus(self._listener, self, self._gid)
        await self._listener.on_download_start()
        if self._listener.multi <= 1:
            await send_status_message(self._listener.message)
        await sync_to_async(self._run_url_sync, path, url, opts)

    def _run_sync(self, path, episodes, opts, images=None):
        try:
            ytdlp_bin = find_tool("yt-dlp")
            ffmpeg_bin = find_tool("ffmpeg")
            mp4decrypt_bin = find_tool("mp4decrypt")
            wvd_path = find_wvd_file()
            tools = (ytdlp_bin, ffmpeg_bin, mp4decrypt_bin, wvd_path)

            session, token = cr_login(self._listener.user_id)
            out_dir = path
            if len(episodes) > 1:
                series_folder = clean_name(episodes[0].get("series") or "Crunchyroll")
                out_dir = os.path.join(path, series_folder)

            downloaded_files = []
            for idx, ep in enumerate(episodes, 1):
                if self._listener.is_cancelled:
                    return
                try:
                    final = self._download_episode(
                        session, token, ep, out_dir, tools, opts, images
                    )
                except PermissionError:
                    self._wipe()
                    session, token = cr_login(self._listener.user_id, force=True)
                    final = self._download_episode(
                        session, token, ep, out_dir, tools, opts, images
                    )
                if final and os.path.exists(final):
                    downloaded_files.append(final)
                self._listener.size = sum(
                    os.path.getsize(f) for f in downloaded_files if os.path.exists(f)
                )

            if self._listener.is_cancelled:
                return
            if not downloaded_files:
                self._on_download_error("No Crunchyroll episodes were downloaded.")
                return

            if len(downloaded_files) == 1 and not self._listener.name:
                self._listener.name = os.path.basename(downloaded_files[0])
            elif len(downloaded_files) > 1 and not self._listener.name:
                self._listener.name = clean_name(
                    episodes[0].get("series") or "Crunchyroll"
                )

            async_to_sync(self._listener.on_download_complete)
        except Exception as e:
            self._wipe()
            if not self._listener.is_cancelled:
                self._on_download_error(e)

    async def add_download(self, path, episodes, opts=None, images=None):
        opts = opts or {}
        if not episodes:
            await self._listener.on_download_error("No episodes selected to download.")
            return

        if not self._listener.name:
            if len(episodes) == 1:
                ep = episodes[0]
                s_no = ep.get("season") or 0
                e_no = ep.get("episode") or 0
                self._listener.name = re.sub(
                    r"\s+",
                    ".",
                    clean_name(
                        f"{ep['series']}.S{int(s_no):02d}E{int(e_no):02d}.{ep['title']}"
                    ),
                ) + ".mkv"
            else:
                self._listener.name = clean_name(
                    episodes[0].get("series") or "Crunchyroll"
                )

        msg, button = await stop_duplicate_check(self._listener)
        if msg:
            await self._listener.on_download_error(msg, button)
            return

        add_to_queue, event = await check_running_tasks(self._listener)
        if add_to_queue:
            LOGGER.info(f"Added Crunchyroll task to Queue: {self._listener.name}")
            async with task_dict_lock:
                task_dict[self._listener.mid] = QueueStatus(
                    self._listener, self._gid, "dl"
                )
            await self._listener.on_download_start()
            if self._listener.multi <= 1:
                await send_status_message(self._listener.message)
            await event.wait()
            if self._listener.is_cancelled:
                return

        async with task_dict_lock:
            task_dict[self._listener.mid] = CrunchyrollStatus(
                self._listener, self, self._gid
            )
        await self._listener.on_download_start()
        if self._listener.multi <= 1:
            await send_status_message(self._listener.message)

        await sync_to_async(self._run_sync, path, episodes, opts, images)
