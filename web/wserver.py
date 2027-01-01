import json
import os
import time
# ruff: noqa: E402
try:
    from uvloop import install

    install()
except ImportError:
    pass


from asyncio import new_event_loop, set_event_loop

bot_loop = new_event_loop()
set_event_loop(bot_loop)

from asyncio import sleep
from importlib import import_module
from os import environ
from re import compile as re_compile
from html import escape
from urllib.parse import urlparse
from contextlib import asynccontextmanager
from logging import INFO, WARNING, FileHandler, StreamHandler, basicConfig, getLogger

from aioaria2 import Aria2HttpClient
from aiohttp import ClientTimeout, TCPConnector
from aiohttp.client_exceptions import ClientError
from aioqbt.client import create_client
from fastapi import FastAPI, Request, HTTPException, WebSocket, WebSocketDisconnect
from fastapi.responses import (
    HTMLResponse,
    JSONResponse,
    Response,
    StreamingResponse,
)
from fastapi.templating import Jinja2Templates
from sabnzbdapi import SabnzbdClient
from aioqbt.exc import AQError

from web.nodes import extract_file_ids, make_tree
from aiohttp import ClientSession

getLogger("niquests").setLevel(WARNING)
getLogger("aiohttp").setLevel(WARNING)
getLogger("uvicorn").setLevel(WARNING)
getLogger("uvicorn.access").setLevel(WARNING)

basicConfig(
    format="[%(asctime)s] [%(levelname)s] - %(message)s",
    datefmt="%d-%b-%y %I:%M:%S %p",
    handlers=[FileHandler("log.txt"), StreamHandler()],
    level=INFO,
)

LOGGER = getLogger(__name__)

_SAFE_PATH = re_compile(r"^[A-Za-z0-9_./-]+$")
_SAFE_GID = re_compile(r"^[A-Za-z0-9_-]{1,64}$")
_SAFE_PIN = re_compile(r"^\d{4}$")
_SERVICE_PWD_SALT = b"wzmlx_v3_service_pwd_salt"
_PIN_SALT = b"wzmlx_v3_pin_salt"
_PIN_LEN = 4
_PIN_RATE_LIMIT = 5
_PIN_RATE_WINDOW = 60
_pin_attempts: dict = {}

_cached_secret_bytes = None


def _load_config():
    try:
        cfg = import_module("config")
    except ModuleNotFoundError:
        cfg = None
    bot_token = environ.get("BOT_TOKEN", "") or (
        getattr(cfg, "BOT_TOKEN", "") if cfg else ""
    )
    access_pwd = environ.get("WEB_ACCESS_PASSWORD", "") or (
        getattr(cfg, "WEB_ACCESS_PASSWORD", "") if cfg else ""
    )
    return bot_token, access_pwd


def _resolve_bot_id(token):
    if not token or not isinstance(token, str):
        return "0"
    token = token.strip()
    if not token:
        return "0"
    return (token.split(":", 1)[0] or "0").strip()


_BOT_TOKEN, _ACCESS_PASSWORD = _load_config()
_BOT_ID = _resolve_bot_id(_BOT_TOKEN)


def _service_pwd(service):
    from hashlib import sha256
    from hmac import new as hmac_new
    from secrets import token_bytes

    global _cached_secret_bytes
    if not _ACCESS_PASSWORD:
        if _cached_secret_bytes is None:
            _cached_secret_bytes = token_bytes(32)
        secret = _cached_secret_bytes
    elif isinstance(_ACCESS_PASSWORD, str):
        secret = _ACCESS_PASSWORD.encode("utf-8")
    else:
        secret = _ACCESS_PASSWORD
    msg = f"{_BOT_ID}:{service}".encode("utf-8")
    digest = hmac_new(_SERVICE_PWD_SALT, msg, sha256)
    digest.update(secret)
    raw = digest.hexdigest()
    return raw[:20] + raw[-4:]


def _derive_pin(gid):
    from hashlib import sha256
    from hmac import new as hmac_new

    sig = hmac_new(
        _PIN_SALT,
        f"{gid}|{_BOT_ID}".encode("utf-8"),
        sha256,
    ).hexdigest()
    digits = "".join(c for c in sig if c.isdigit())[:_PIN_LEN]
    if len(digits) < _PIN_LEN:
        digits = (digits + sig).ljust(_PIN_LEN, "0")[:_PIN_LEN]
    return digits


def _pin_rate_limited(gid):
    from time import time

    now = time()
    cutoff = now - _PIN_RATE_WINDOW
    attempts = _pin_attempts.get(gid, [])
    attempts = [t for t in attempts if t > cutoff]
    if attempts:
        _pin_attempts[gid] = attempts
    else:
        _pin_attempts.pop(gid, None)
    if len(_pin_attempts) > 10000:
        stale = [
            g for g, ts in _pin_attempts.items() if not ts or (ts and ts[-1] < cutoff)
        ]
        for g in stale:
            _pin_attempts.pop(g, None)
    return len(attempts) >= _PIN_RATE_LIMIT


def _record_pin_attempt(gid):
    from time import time

    _pin_attempts.setdefault(gid, []).append(time())


def _verify_pin(gid, pin):
    from hashlib import sha256
    from hmac import new as hmac_new

    if not gid or not pin:
        return False
    if not _SAFE_PIN.match(pin):
        return False
    expected = _derive_pin(gid)
    if not expected:
        return False
    return (
        hmac_new(_PIN_SALT, expected.encode(), sha256).hexdigest()
        == hmac_new(_PIN_SALT, pin.encode(), sha256).hexdigest()
    )


aria2 = None
qbittorrent = None
sabnzbd_client = SabnzbdClient(
    host="http://localhost",
    api_key=_service_pwd("sabnzbd"),
    port="8070",
)
SERVICES = {
    "nzb": {"url": "http://localhost:8070/", "password": _service_pwd("sabnzbd")},
    "qbit": {"url": "http://localhost:8090", "password": _service_pwd("qbit")},
}


STREAM_PORT = environ.get("STREAM_PORT", "") or "8091"
STREAM_BASE = f"http://127.0.0.1:{STREAM_PORT}"
_SAFE_TOKEN = re_compile(r"^[A-Za-z0-9_-]{4,32}$")
_POSTER_CAP = 8 * 1024 * 1024
http_session = None


@asynccontextmanager
async def lifespan(app: FastAPI):
    global aria2, qbittorrent, http_session
    try:
        _varno_secret = (environ.get("VARNO_RPC_SECRET") or "").strip() or _service_pwd("varno")
        aria2 = Aria2HttpClient("http://127.0.0.1:6800/jsonrpc", token=_varno_secret)
    except Exception as e:
        LOGGER.warning(f"Varno connection failed in lifespan: {e}")
    try:
        qbittorrent = await create_client("http://localhost:8090/api/v2/")
    except Exception as e:
        LOGGER.warning(f"Qbittorrent connection failed in lifespan: {e}")
    http_session = ClientSession(connector=TCPConnector(limit=0), auto_decompress=True, timeout=ClientTimeout(total=None, sock_connect=15, sock_read=120))
    yield
    if aria2:
        try:
            await aria2.close()
        except Exception:
            pass
    if qbittorrent:
        try:
            await qbittorrent.close()
        except Exception:
            pass
    if http_session:
        try:
            await http_session.close()
        except Exception:
            pass


app = FastAPI(lifespan=lifespan)


templates = Jinja2Templates(directory="web/templates/")


def _client_ip(request: Request):
    fwd = request.headers.get("x-forwarded-for", "")
    if fwd:
        return fwd.split(",")[0].strip()[:64]
    return (request.client.host if request.client else "unknown")[:64]


async def re_verify(paused, resumed, hash_id):
    k = 0
    while True:
        res = await qbittorrent.torrents.files(hash_id)
        verify = True
        for i in res:
            if i.index in paused and i.priority != 0:
                verify = False
                break
            if i.index in resumed and i.priority == 0:
                verify = False
                break
        if verify:
            break
        LOGGER.info("Reverification Failed! Correcting stuff...")
        await sleep(0.5)
        if paused:
            try:
                await qbittorrent.torrents.file_prio(
                    hash=hash_id, id=paused, priority=0
                )
            except (ClientError, TimeoutError, Exception, AQError) as e:
                LOGGER.error(f"{e} Errored in reverification paused!")
        if resumed:
            try:
                await qbittorrent.torrents.file_prio(
                    hash=hash_id, id=resumed, priority=1
                )
            except (ClientError, TimeoutError, Exception, AQError) as e:
                LOGGER.error(f"{e} Errored in reverification resumed!")
        k += 1
        if k > 5:
            return False
    LOGGER.info(f"Verified! Hash: {hash_id}")
    return True


@app.get("/app/files", response_class=HTMLResponse)
async def files(request: Request):
    response = templates.TemplateResponse(request, "page.html")
    response.headers["Cache-Control"] = "no-cache, no-store, must-revalidate"
    response.headers["Pragma"] = "no-cache"
    response.headers["Expires"] = "0"
    return response


planner_store = {}


@app.api_route("/app/planner", methods=["GET", "HEAD"], response_class=HTMLResponse)
async def mini_planner(request: Request):
    response = templates.TemplateResponse(request, "planner.html")
    response.headers["Cache-Control"] = "no-cache, no-store, must-revalidate"
    response.headers["Pragma"] = "no-cache"
    response.headers["Expires"] = "0"
    return response


def _find_planner_data(mid: str, user_id: str):
    key = f"{mid}_{user_id}"
    from bot import planner_tasks
    data = planner_tasks.get(key) or planner_store.get(key)
    if data:
        return key, data

    all_sessions = list(planner_tasks.items()) + list(planner_store.items())

    if mid and user_id:
        for k, v in all_sessions:
            if str(v.get("mid")) == str(mid) and str(v.get("user_id")) == str(user_id):
                return k, v

    if user_id:
        for k, v in all_sessions:
            if str(v.get("user_id")) == str(user_id):
                return k, v

    if mid:
        for k, v in all_sessions:
            if str(v.get("mid")) == str(mid):
                return k, v

    if len(all_sessions) == 1:
        return all_sessions[0][0], all_sessions[0][1]

    return key, None


@app.get("/api/planner/data")
async def get_planner_data(mid: str, user_id: str):
    _, data = _find_planner_data(mid, user_id)
    if not data:
        return JSONResponse({"error": "Planner session not found or expired"}, status_code=404)
    resp_data = {
        "mid": data.get("mid"),
        "user_id": data.get("user_id"),
        "files": data.get("files", []),
        "output_filename": data.get("output_filename", ""),
        "saved": data.get("saved", False),
        "created_at": data.get("created_at", 0),
        "timeout_seconds": data.get("timeout_seconds", 600),
        "mode": data.get("mode", "merge"),
    }
    return JSONResponse(resp_data)


@app.post("/api/planner/save")
async def save_planner_data(request: Request):
    body = await request.json()
    mid = body.get("mid")
    user_id = body.get("user_id")
    files = body.get("files", [])
    output_filename = body.get("output_filename", "")

    key, data = _find_planner_data(mid, user_id)
    if not data:
        return JSONResponse({"error": "Planner session not found or expired"}, status_code=404)

    from bot import planner_tasks
    data["files"] = files
    data["output_filename"] = output_filename
    data["saved"] = True
    planner_store[key] = data
    planner_tasks[key] = data

    fut = data.get("future")
    if fut and not fut.done():
        fut.set_result(True)

    if "on_save_cb" in data and callable(data["on_save_cb"]):
        try:
            await data["on_save_cb"](data)
        except Exception as e:
            LOGGER.error(f"Error executing planner on_save_cb: {e}")

    return JSONResponse({"success": True})


@app.post("/api/planner/delete")
async def delete_planner_data(request: Request):
    body = await request.json()
    mid = body.get("mid")
    user_id = body.get("user_id")

    key, data = _find_planner_data(mid, user_id)
    from bot import planner_tasks
    planner_store.pop(key, None)
    data_task = planner_tasks.pop(key, None)
    data = data or data_task

    if data:
        fut = data.get("future")
        if fut and not fut.done():
            fut.set_result(False)

        if "on_delete_cb" in data and callable(data["on_delete_cb"]):
            try:
                await data["on_delete_cb"](data)
            except Exception as e:
                LOGGER.error(f"Error executing planner on_delete_cb: {e}")

    return JSONResponse({"success": True})


def _web_select_path(mid: str, user_id: str) -> str:
    import tempfile
    s_mid = "".join(ch for ch in str(mid or "") if ch.isalnum() or ch in ("_", "-"))
    s_uid = "".join(ch for ch in str(user_id or "") if ch.isalnum() or ch in ("_", "-"))
    d = os.path.join(tempfile.gettempdir(), "lmb_web_select")
    os.makedirs(d, exist_ok=True)
    return os.path.join(d, f"{s_mid}_{s_uid}.json")


@app.api_route("/app/select", methods=["GET", "HEAD"], response_class=HTMLResponse)
async def web_selector_page(request: Request):
    response = templates.TemplateResponse(request, "selector.html")
    response.headers["Cache-Control"] = "no-cache, no-store, must-revalidate"
    response.headers["Pragma"] = "no-cache"
    response.headers["Expires"] = "0"
    return response


@app.get("/api/select/data")
async def get_web_select_data(mid: str, user_id: str):
    p = _web_select_path(mid, user_id)
    if not os.path.isfile(p):
        return JSONResponse({"error": "Web selector session not found or expired"}, status_code=404)
    try:
        with open(p, "r", encoding="utf-8") as fh:
            data = json.load(fh)
        return JSONResponse(data)
    except Exception as e:
        return JSONResponse({"error": f"Failed reading session: {e}"}, status_code=500)


@app.post("/api/select/save")
async def save_web_select_data(request: Request):
    body = await request.json()
    mid = str(body.get("mid") or "")
    user_id = str(body.get("user_id") or "")
    p = _web_select_path(mid, user_id)
    if not os.path.isfile(p):
        return JSONResponse({"error": "Web selector session not found or expired"}, status_code=404)
    try:
        with open(p, "r", encoding="utf-8") as fh:
            data = json.load(fh)
        files = body.get("files", [])
        if not isinstance(files, list) or not files:
            return JSONResponse({"error": "At least 1 file must be selected"}, status_code=400)
        data["files"] = files
        data["status"] = "saved"
        data["updated_at"] = time.time()
        tmp = p + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(data, fh)
        os.replace(tmp, p)
        return JSONResponse({"success": True})
    except Exception as e:
        return JSONResponse({"error": f"Failed saving selection: {e}"}, status_code=500)


@app.post("/api/select/cancel")
async def cancel_web_select_data(request: Request):
    body = await request.json()
    mid = str(body.get("mid") or "")
    user_id = str(body.get("user_id") or "")
    p = _web_select_path(mid, user_id)
    if not os.path.isfile(p):
        return JSONResponse({"success": True})
    try:
        with open(p, "r", encoding="utf-8") as fh:
            data = json.load(fh)
        data["status"] = "cancelled"
        data["updated_at"] = time.time()
        tmp = p + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(data, fh)
        os.replace(tmp, p)
        return JSONResponse({"success": True})
    except Exception as e:
        return JSONResponse({"error": f"Failed cancelling: {e}"}, status_code=500)


def _hls_session_file(mid: str, token: str) -> str:
    s_mid = "".join(ch for ch in str(mid or "") if ch.isalnum() or ch in ("_", "-"))
    s_tok = "".join(ch for ch in str(token or "") if ch.isalnum() or ch in ("_", "-"))
    d = os.path.join("downloads", ".hls_sessions")
    os.makedirs(d, exist_ok=True)
    return os.path.join(d, f"{s_mid}_{s_tok}.json")


@app.api_route("/app/hls", methods=["GET", "HEAD"], response_class=HTMLResponse)
async def hls_browser_page(request: Request):
    response = templates.TemplateResponse(request, "hls.html")
    response.headers["Cache-Control"] = "no-cache, no-store, must-revalidate"
    response.headers["Pragma"] = "no-cache"
    response.headers["Expires"] = "0"
    return response


@app.api_route("/app/m3u8", methods=["GET", "HEAD"], response_class=HTMLResponse)
async def m3u8_player_page(request: Request):
    response = templates.TemplateResponse(request, "m3u8.html")
    response.headers["Cache-Control"] = "no-cache, no-store, must-revalidate"
    response.headers["Pragma"] = "no-cache"
    response.headers["Expires"] = "0"
    return response


@app.get("/api/hls/engine")
async def api_hls_engine():
    try:
        from bot.helper.ext_utils.hls_browser import chromium_hls_manager, PLAYWRIGHT_AVAILABLE
        ready = await chromium_hls_manager.is_ready() if PLAYWRIGHT_AVAILABLE else False
        return JSONResponse({"chromium": bool(ready), "playwright": bool(PLAYWRIGHT_AVAILABLE)})
    except Exception as exc:
        return JSONResponse({"chromium": False, "playwright": False, "error": str(exc)})


@app.websocket("/ws/hls/browser")
async def ws_hls_browser(websocket: WebSocket, mid: str = "", token: str = "", width: int = 1280, height: int = 720):
    await websocket.accept()
    p = _hls_session_file(mid, token)
    if not os.path.isfile(p):
        await websocket.send_json({"type": "error", "text": "HLS session not found or expired"})
        await websocket.close(code=4404)
        return

    from bot.helper.ext_utils.hls_browser import chromium_hls_manager
    key = f"{mid}_{token}"
    try:
        sess = await chromium_hls_manager.get_or_create(key, width=width, height=height)
    except Exception as exc:
        await websocket.send_json({"type": "unavailable", "text": str(exc)})
        await websocket.close(code=1011)
        return

    if sess is None:
        await websocket.send_json({"type": "unavailable", "text": "Chromium engine unavailable"})
        await websocket.close(code=1011)
        return

    async def _send(payload: dict):
        try:
            await websocket.send_json(payload)
        except Exception:
            pass

    sess.set_sender(_send)
    await _send({"type": "ready", "width": sess.width, "height": sess.height, "url": sess.current_url})
    # Replay any already-sniffed streams for this session
    for item in list(sess.sniffed):
        await _send({"type": "sniff", **item})
    await sess.start_screencast()
    await sess.send_snapshot()

    try:
        while True:
            msg = await websocket.receive_json()
            if isinstance(msg, dict):
                await sess.handle_action(msg)
    except WebSocketDisconnect:
        pass
    except Exception:
        pass
    finally:
        sess.set_sender(None)
        try:
            await sess.stop_screencast()
        except Exception:
            pass


@app.get("/api/hls/session")
async def get_hls_session(mid: str, token: str):
    p = _hls_session_file(mid, token)
    if not os.path.isfile(p):
        return JSONResponse({"error": "HLS session not found or expired"}, status_code=404)
    try:
        with open(p, "r", encoding="utf-8") as fh:
            data = json.load(fh)
        return JSONResponse(data)
    except Exception as e:
        return JSONResponse({"error": f"Failed reading HLS session: {e}"}, status_code=500)


@app.post("/api/hls/extract")
async def api_hls_extract(request: Request):
    body = await request.json()
    mid = str(body.get("mid") or "")
    token = str(body.get("token") or "")
    raw_url = str(body.get("url") or "").strip()
    headers = body.get("headers") if isinstance(body.get("headers"), dict) else None
    p = _hls_session_file(mid, token)
    if not os.path.isfile(p):
        return JSONResponse({"error": "HLS session not found or expired"}, status_code=404)
    if not raw_url:
        return JSONResponse({"error": "Please paste a webpage URL or .m3u8 link."}, status_code=400)
    try:
        from bot.helper.ext_utils.hls_extractor import extract_hls_batch
        res = await extract_hls_batch(raw_url, extra_headers=headers)
        with open(p, "r", encoding="utf-8") as fh:
            data = json.load(fh)
        data["initial_url"] = raw_url
        data["streams"] = res.get("streams") or []
        data["updated_at"] = time.time()
        tmp = p + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(data, fh)
        os.replace(tmp, p)
        return JSONResponse(res)
    except Exception as e:
        return JSONResponse({"error": f"HLS extraction failed: {e}", "streams": []}, status_code=500)


@app.post("/api/hls/start")
async def api_hls_start(request: Request):
    body = await request.json()
    mid = str(body.get("mid") or "")
    token = str(body.get("token") or "")
    items = body.get("items") or []
    p = _hls_session_file(mid, token)
    if not os.path.isfile(p):
        return JSONResponse({"error": "HLS session not found or expired"}, status_code=404)
    if not isinstance(items, list) or not items:
        return JSONResponse({"error": "Select at least 1 HLS stream to download."}, status_code=400)
    try:
        with open(p, "r", encoding="utf-8") as fh:
            data = json.load(fh)
        data["selected_items"] = items
        if body.get("workers"):
            try:
                data["workers"] = max(1, min(32, int(body.get("workers"))))
            except Exception:
                pass
        data["status"] = "start"
        data["updated_at"] = time.time()
        tmp = p + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(data, fh)
        os.replace(tmp, p)
        bin_path = p[:-5] + "_browser.bin"
        if os.path.isfile(bin_path):
            try:
                os.remove(bin_path)
            except Exception:
                pass
        try:
            from bot.helper.ext_utils.hls_browser import chromium_hls_manager
            await chromium_hls_manager.close_session(f"{mid}_{token}")
        except Exception:
            pass
        return JSONResponse({"success": True})
    except Exception as e:
        return JSONResponse({"error": f"Failed starting HLS download: {e}"}, status_code=500)


@app.get("/api/hls/proxy")
async def api_hls_browser_proxy(url: str, mid: str = "", token: str = "", referer: str = "", mode: str = ""):
    """1DM-style browser & M3U8 proxy: streams M3U8/segments cleanly or loads webpage in iframe."""
    import html as _html
    import re as _re
    from urllib.parse import urljoin, urlparse, quote

    target = str(url or "").strip()
    if not target.startswith(("http://", "https://")):
        return Response(content="Invalid URL", status_code=400)

    from bot.helper.ext_utils.hls_extractor import DEFAULT_HLS_UA
    parsed = urlparse(target)
    is_m3u8_mode = (mode or "").lower() == "m3u8" or ".m3u8" in target.lower()
    ref_clean = str(referer or "").strip()

    def _make_hdrs(ref_val: str):
        h = {
            "User-Agent": DEFAULT_HLS_UA,
            "Accept": "*/*" if is_m3u8_mode else "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
            "Accept-Language": "en-US,en;q=0.9",
        }
        if ref_val:
            h["Referer"] = ref_val
            rp = urlparse(ref_val)
            if rp.scheme and rp.netloc:
                h["Origin"] = f"{rp.scheme}://{rp.netloc}"
        elif not is_m3u8_mode and parsed.scheme and parsed.netloc:
            h["Referer"] = f"{parsed.scheme}://{parsed.netloc}/"
        return h

    try:
        sess = await _get_http_session()
        async with sess.get(
            target,
            headers=_make_hdrs(ref_clean),
            allow_redirects=True,
            ssl=False,
            timeout=ClientTimeout(total=25),
        ) as resp:
            status_code = resp.status
            final_url = str(resp.url)
            ctype = (resp.headers.get("Content-Type") or "application/octet-stream").lower()
            raw = await resp.content.read(32 * 1024 * 1024)
        # If clean M3U8 fetch got 401/403 and no custom referer was given, retry once with origin referer
        if is_m3u8_mode and status_code in (401, 403) and not ref_clean and parsed.scheme and parsed.netloc:
            async with sess.get(
                target,
                headers=_make_hdrs(f"{parsed.scheme}://{parsed.netloc}/"),
                allow_redirects=True,
                ssl=False,
                timeout=ClientTimeout(total=25),
            ) as resp2:
                status_code = resp2.status
                final_url = str(resp2.url)
                ctype = (resp2.headers.get("Content-Type") or "application/octet-stream").lower()
                raw = await resp2.content.read(32 * 1024 * 1024)
    except Exception as exc:
        if is_m3u8_mode:
            r_err = Response(content=f"Proxy fetch error: {exc}", status_code=502, media_type="text/plain")
            r_err.headers["Access-Control-Allow-Origin"] = "*"
            return r_err
        return HTMLResponse(
            f"<div style='font-family:sans-serif;background:#0b0f19;color:#f87171;padding:24px;'>"
            f"<h3>Could not load page in 1DM Browser</h3><p>{_html.escape(str(exc))}</p>"
            f"<p style='color:#94a3b8;font-size:13px;'>Tip: Click <b>Extract HLS</b> in the top bar to sniff directly.</p></div>",
            status_code=200,
        )

    # Always content-sniff #EXTM3U FIRST regardless of Content-Type or URL extension!
    stripped_head = raw.lstrip(b"\xef\xbb\xbf \t\r\n")
    is_m3u8_body = stripped_head.startswith(b"#EXTM3U")
    media_ct = ctype.split(";")[0].strip() or "application/octet-stream"

    if is_m3u8_body or "mpegurl" in media_ct:
        if status_code >= 400 and not is_m3u8_body:
            r_err = Response(content=raw, status_code=status_code, media_type=media_ct)
            r_err.headers["Access-Control-Allow-Origin"] = "*"
            return r_err
        m3u_text = raw.decode("utf-8", errors="ignore").lstrip("\ufeff")
        m3u_pfx = f"/api/hls/proxy?mode=m3u8&mid={quote(mid)}&token={quote(token)}&referer={quote(ref_clean)}&url="
        out_lines = []
        for ln in m3u_text.splitlines():
            s = ln.strip()
            if not s:
                out_lines.append(ln)
            elif s.startswith("#"):
                out_lines.append(
                    _re.sub(
                        r'URI="([^"]+)"',
                        lambda m: f'URI="{m3u_pfx}{quote(urljoin(final_url, m.group(1)), safe="")}"',
                        ln,
                    )
                )
            else:
                out_lines.append(f"{m3u_pfx}{quote(urljoin(final_url, s), safe='')}")
        resp_m3u = Response(content="\n".join(out_lines), media_type="application/vnd.apple.mpegurl")
        resp_m3u.headers["Access-Control-Allow-Origin"] = "*"
        resp_m3u.headers["Cache-Control"] = "no-cache"
        return resp_m3u

    if is_m3u8_mode or "html" not in ctype:
        resp_bin = Response(content=raw, status_code=status_code, media_type=media_ct)
        resp_bin.headers["Access-Control-Allow-Origin"] = "*"
        return resp_bin

    body = raw.decode("utf-8", errors="ignore")
    escaped_final = final_url.replace("\\", "\\\\").replace("'", "\\'")
    proxy_prefix = f"/api/hls/proxy?mid={quote(mid)}&token={quote(token)}&referer={quote(final_url)}&url="
    sniffer_js = (
        f'<base href="{_html.escape(final_url, quote=True)}">'
        "<script>(function(){"
        f"const PAGE_URL='{escaped_final}';"
        f"const PROXY_PFX='{proxy_prefix}';"
        "const SEEN=new Set();"
        "function isMedia(u){if(!u||typeof u!=='string')return false;const l=u.toLowerCase();return l.includes('.m3u8')||l.includes('.mpd')||l.includes('/hls/')||l.includes('playlist.m3u')||l.includes('master.m3u');}"
        "function report(u){try{const abs=new URL(u,PAGE_URL).href;if(SEEN.has(abs))return;SEEN.add(abs);window.parent.postMessage({type:'lmb_hls_sniff',url:abs,referer:PAGE_URL,title:document.title||''},'*');}catch(e){}}"
        "const _fetch=window.fetch;if(_fetch){window.fetch=function(input,init){try{const u=typeof input==='string'?input:(input&&input.url);if(isMedia(u))report(u);}catch(e){}return _fetch.apply(this,arguments);};}"
        "const _open=XMLHttpRequest.prototype.open;XMLHttpRequest.prototype.open=function(m,u){try{if(isMedia(u))report(u);}catch(e){}return _open.apply(this,arguments);};"
        "function scanDom(){try{document.querySelectorAll('video,source,iframe').forEach(el=>{const s=el.currentSrc||el.src||el.getAttribute('src');if(isMedia(s))report(s);});(performance.getEntriesByType('resource')||[]).forEach(r=>{if(isMedia(r.name))report(r.name);});}catch(e){}}"
        "setInterval(scanDom,1500);"
        "document.addEventListener('click',function(ev){const a=ev.target&&ev.target.closest&&ev.target.closest('a[href]');if(!a)return;const href=a.getAttribute('href')||'';if(!href||href.startsWith('#')||href.startsWith('javascript:'))return;try{const abs=new URL(href,PAGE_URL).href;if(isMedia(abs)){ev.preventDefault();report(abs);return;}ev.preventDefault();window.parent.postMessage({type:'lmb_hls_nav',url:abs},'*');location.href=PROXY_PFX+encodeURIComponent(abs);}catch(e){}},true);"
        "window.addEventListener('DOMContentLoaded',function(){window.parent.postMessage({type:'lmb_hls_loaded',url:PAGE_URL,title:document.title||''},'*');scanDom();});"
        "})();</script>"
    )
    # Remove any meta CSP / X-Frame-Options frame blockers
    body = _re.sub(r"""<meta[^>]+http-equiv=["']?(?:Content-Security-Policy|X-Frame-Options)["']?[^>]*>""", "", body, flags=_re.IGNORECASE)
    if _re.search(r"<head[^>]*>", body, flags=_re.IGNORECASE):
        body = _re.sub(r"(<head[^>]*>)", lambda m: m.group(1) + sniffer_js, body, count=1, flags=_re.IGNORECASE)
    else:
        body = sniffer_js + body

    resp_out = HTMLResponse(body)
    resp_out.headers["Cache-Control"] = "no-store"
    return resp_out


def _sweep_stale_hls_sessions_web(max_age_sec: int = 7200) -> None:
    d = os.path.join("downloads", ".hls_sessions")
    if not os.path.isdir(d):
        return
    now = time.time()
    for fn in os.listdir(d):
        fp = os.path.join(d, fn)
        try:
            if os.path.isfile(fp) and (now - os.path.getmtime(fp)) > max_age_sec:
                os.remove(fp)
        except Exception:
            pass


@app.post("/api/hls/probe_vps")
async def api_hls_probe_vps(request: Request):
    """Fast 4s check whether the VPS IP can fetch this M3U8 playlist directly (no browser relay needed)."""
    body = await request.json()
    url = str(body.get("url") or "").strip()
    referer = str(body.get("referer") or "").strip()
    if not url.startswith(("http://", "https://")):
        return JSONResponse({"ok": False, "reason": "invalid_url"})
    hdrs = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36",
        "Accept": "*/*",
    }
    if referer:
        hdrs["Referer"] = referer
        rp = urlparse(referer)
        if rp.scheme and rp.netloc:
            hdrs["Origin"] = f"{rp.scheme}://{rp.netloc}"
    try:
        async with aiohttp.ClientSession(connector=aiohttp.TCPConnector(ssl=False)) as sess:
            async with sess.get(url, headers=hdrs, allow_redirects=True, timeout=aiohttp.ClientTimeout(total=5)) as resp:
                if resp.status != 200:
                    return JSONResponse({"ok": False, "reason": f"http_{resp.status}"})
                head = await resp.content.read(16384)
                txt = head.decode("utf-8", errors="ignore").lstrip("\ufeff \t\r\n")
                if not txt.startswith("#EXTM3U"):
                    return JSONResponse({"ok": False, "reason": "not_m3u8"})
                return JSONResponse({"ok": True})
    except Exception as exc:
        return JSONResponse({"ok": False, "reason": str(exc)[:120]})


@app.post("/api/hls/browser_progress")
async def api_hls_browser_progress(request: Request):
    """Update live browser-relay download/upload progress so Telegram /status shows Downloaded / Total."""
    body = await request.json()
    mid = str(body.get("mid") or "")
    token = str(body.get("token") or "")
    p = _hls_session_file(mid, token)
    if not os.path.isfile(p):
        return JSONResponse({"error": "Session not found"}, status_code=404)
    try:
        with open(p, "r", encoding="utf-8") as fh:
            data = json.load(fh)
        if data.get("status") in ("cancelled", "browser_ready", "start"):
            return JSONResponse({"ok": True, "status": data.get("status")})
        data["status"] = "browser_downloading"
        data["relay_progress"] = {
            "stage": str(body.get("stage") or "Downloading"),
            "title": str(body.get("title") or data.get("uploaded_title") or "M3U8 Stream"),
            "downloaded_bytes": int(body.get("downloaded_bytes") or 0),
            "total_bytes": int(body.get("total_bytes") or 0),
            "done_segs": int(body.get("done_segs") or 0),
            "total_segs": int(body.get("total_segs") or 0),
            "speed_bps": float(body.get("speed_bps") or 0.0),
            "pct": float(body.get("pct") or 0.0),
        }
        data["updated_at"] = time.time()
        tmp = p + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(data, fh)
        os.replace(tmp, p)
        return JSONResponse({"ok": True})
    except Exception as exc:
        return JSONResponse({"error": str(exc)}, status_code=500)


@app.post("/api/hls/browser_upload_chunk")
async def api_hls_browser_upload_chunk(
    request: Request,
    mid: str = "",
    token: str = "",
    index: int = 0,
    total_bytes: int = 0,
    sent_bytes: int = 0,
    done_segs: int = 0,
    total_segs: int = 0,
    title: str = "",
):
    if int(index) == 0:
        _sweep_stale_hls_sessions_web()
    p = _hls_session_file(mid, token)
    if not os.path.isfile(p):
        return JSONResponse({"error": "Session not found or expired"}, status_code=404)
    bin_path = p[:-5] + "_browser.bin"
    mode = "wb" if int(index) == 0 else "ab"
    body = await request.body()
    with open(bin_path, mode) as fh:
        fh.write(body)
    cur_size = os.path.getsize(bin_path)
    try:
        with open(p, "r", encoding="utf-8") as fh:
            data = json.load(fh)
        if data.get("status") not in ("cancelled", "browser_ready"):
            prev = data.get("relay_progress") or {}
            data["status"] = "browser_downloading"
            est_tot = max(int(total_bytes or 0), cur_size, int(prev.get("total_bytes") or 0))
            data["relay_progress"] = {
                "stage": "Relaying to VPS",
                "title": title or prev.get("title") or "M3U8 Stream",
                "downloaded_bytes": max(int(sent_bytes or 0), cur_size),
                "total_bytes": est_tot,
                "done_segs": int(done_segs or prev.get("done_segs") or 0),
                "total_segs": int(total_segs or prev.get("total_segs") or 0),
                "speed_bps": float(prev.get("speed_bps") or 0.0),
                "pct": round(min(99.0, (cur_size / est_tot) * 100.0), 2) if est_tot > 0 else float(prev.get("pct") or 0.0),
            }
            data["updated_at"] = time.time()
            tmp = p + ".tmp"
            with open(tmp, "w", encoding="utf-8") as fh:
                json.dump(data, fh)
            os.replace(tmp, p)
    except Exception:
        pass
    return JSONResponse({"ok": True, "bytes": len(body), "vps_saved": cur_size})


@app.post("/api/hls/browser_upload_finish")
async def api_hls_browser_upload_finish(request: Request):
    body = await request.json()
    mid = str(body.get("mid") or "")
    token = str(body.get("token") or "")
    title = str(body.get("title") or "m3u8_video").strip()
    container = str(body.get("container") or "mp4").strip().lower()
    if container not in ("mp4", "mkv"):
        container = "mp4"
    p = _hls_session_file(mid, token)
    if not os.path.isfile(p):
        return JSONResponse({"error": "Session not found or expired"}, status_code=404)
    bin_path = p[:-5] + "_browser.bin"
    if not os.path.isfile(bin_path) or os.path.getsize(bin_path) == 0:
        return JSONResponse({"error": "No uploaded video data found"}, status_code=400)
    with open(p, "r", encoding="utf-8") as fh:
        data = json.load(fh)
    data["status"] = "browser_ready"
    data["uploaded_path"] = bin_path
    data["uploaded_title"] = title
    data["container"] = container
    data["updated_at"] = time.time()
    tmp = p + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(data, fh)
    os.replace(tmp, p)
    return JSONResponse({"ok": True, "size": os.path.getsize(bin_path)})


@app.post("/api/hls/cancel")
async def api_hls_cancel(request: Request):
    body = await request.json()
    mid = str(body.get("mid") or "")
    token = str(body.get("token") or "")
    p = _hls_session_file(mid, token)
    if not os.path.isfile(p):
        return JSONResponse({"success": True})
    try:
        with open(p, "r", encoding="utf-8") as fh:
            data = json.load(fh)
        data["status"] = "cancelled"
        data["updated_at"] = time.time()
        tmp = p + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(data, fh)
        os.replace(tmp, p)
        try:
            from bot.helper.ext_utils.hls_browser import chromium_hls_manager
            await chromium_hls_manager.close_session(f"{mid}_{token}")
        except Exception:
            pass
        return JSONResponse({"success": True})
    except Exception as e:
        return JSONResponse({"error": f"Failed cancelling HLS session: {e}"}, status_code=500)


@app.api_route(
    "/app/files/torrent", methods=["GET", "POST"], response_class=HTMLResponse
)
async def handle_torrent(request: Request):
    params = request.query_params

    if not (gid := params.get("gid")):
        return JSONResponse(
            {
                "files": [],
                "engine": "",
                "error": "GID is missing",
                "message": "GID not specified",
            }
        )

    if not _SAFE_GID.match(gid):
        return JSONResponse(
            {
                "files": [],
                "engine": "",
                "error": "Invalid GID",
                "message": "Invalid GID",
            }
        )

    if not (pin := params.get("pin")):
        return JSONResponse(
            {
                "files": [],
                "engine": "",
                "error": "Pin is missing",
                "message": "PIN not specified",
            }
        )

    if _pin_rate_limited(gid):
        return JSONResponse(
            {
                "files": [],
                "engine": "",
                "error": "Too many attempts",
                "message": f"Too many PIN attempts. Try again in {_PIN_RATE_WINDOW}s.",
            },
            status_code=429,
        )

    if not _verify_pin(gid, pin):
        _record_pin_attempt(gid)
        return JSONResponse(
            {
                "files": [],
                "engine": "",
                "error": "Invalid pin",
                "message": "The PIN you entered is incorrect. Try Again!",
            }
        )
    _pin_attempts.pop(gid, None)

    if request.method == "POST":
        if not (mode := params.get("mode")):
            return JSONResponse(
                {
                    "files": [],
                    "engine": "",
                    "error": "Mode is not specified",
                    "message": "Mode is not specified",
                }
            )
        data = await request.json()
        if mode == "rename":
            if len(gid) > 20:
                await handle_rename(gid, data)
                content = {
                    "files": [],
                    "engine": "",
                    "error": "",
                    "message": "Rename successfully.",
                }
            else:
                content = {
                    "files": [],
                    "engine": "",
                    "error": "Rename failed.",
                    "message": "Cannot rename Varno download file",
                }
        else:
            selected_files, unselected_files = extract_file_ids(data)
            if gid.startswith("SABnzbd_nzo"):
                await set_sabnzbd(gid, unselected_files)
            elif len(gid) > 20:
                await set_qbittorrent(gid, selected_files, unselected_files)
            else:
                selected_files = ",".join(selected_files)
                await set_aria2(gid, selected_files)
            content = {
                "files": [],
                "engine": "",
                "error": "",
                "message": "Your selection has been submitted successfully.",
            }
    else:
        try:
            if gid.startswith("SABnzbd_nzo"):
                res = await sabnzbd_client.get_files(gid)
                content = make_tree(res, "sabnzbd")
            elif len(gid) > 20:
                res = await qbittorrent.torrents.files(gid)
                content = make_tree(res, "qbittorrent")
            else:
                res = await aria2.getFiles(gid)
                op = await aria2.getOption(gid)
                fpath = f"{op['dir']}/"
                content = make_tree(res, "aria2", fpath)
        except (ClientError, TimeoutError, Exception, AQError) as e:
            LOGGER.error(str(e))
            content = {
                "files": [],
                "engine": "",
                "error": "Error getting files",
                "message": str(e),
            }
    return JSONResponse(content)


async def handle_rename(gid, data):
    try:
        _type = data["type"]
        del data["type"]
        if _type == "file":
            await qbittorrent.torrents.rename_file(hash=gid, **data)
        else:
            await qbittorrent.torrents.rename_folder(hash=gid, **data)
    except (ClientError, TimeoutError, Exception, AQError) as e:
        LOGGER.error(f"{e} Errored in renaming")


async def set_sabnzbd(gid, unselected_files):
    await sabnzbd_client.remove_file(gid, unselected_files)
    LOGGER.info(f"Verified! nzo_id: {gid}")


async def set_qbittorrent(gid, selected_files, unselected_files):
    if unselected_files:
        try:
            await qbittorrent.torrents.file_prio(
                hash=gid, id=unselected_files, priority=0
            )
        except (ClientError, TimeoutError, Exception, AQError) as e:
            LOGGER.error(f"{e} Errored in paused")
    if selected_files:
        try:
            await qbittorrent.torrents.file_prio(
                hash=gid, id=selected_files, priority=1
            )
        except (ClientError, TimeoutError, Exception, AQError) as e:
            LOGGER.error(f"{e} Errored in resumed")
    await sleep(0.5)
    if not await re_verify(unselected_files, selected_files, gid):
        LOGGER.error(f"Verification Failed! Hash: {gid}")


async def set_aria2(gid, selected_files):
    res = await aria2.changeOption(gid, {"select-file": selected_files})
    if res == "OK":
        LOGGER.info(f"Verified! Gid: {gid}")
    else:
        LOGGER.info(f"Verification Failed! Report! Gid: {gid}")


@app.get("/", response_class=HTMLResponse)
async def homepage(request: Request):
    response = templates.TemplateResponse(request, "landing.html")
    response.headers["Cache-Control"] = "no-cache, no-store, must-revalidate"
    response.headers["Pragma"] = "no-cache"
    response.headers["Expires"] = "0"
    return response


def rewrite_location(location: str, proxy_prefix: str) -> str:
    parsed = urlparse(location)
    if not parsed.netloc:
        return proxy_prefix + location
    if parsed.hostname in ["localhost", "127.0.0.1"]:
        return proxy_prefix + parsed.path
    return location


async def proxy_fetch(
    method: str, url: str, headers: dict, params: dict, body: bytes, proxy_prefix: str
):
    session = http_session or ClientSession(auto_decompress=True)
    async with session.request(
        method,
        url,
        headers=headers,
        params=params,
        data=body,
        allow_redirects=False,
    ) as upstream:
        raw = [
            (k.lower().encode("latin-1"), v.encode("latin-1"))
            for k, v in upstream.headers.items()
            if k.lower() not in ("content-length", "content-encoding")
        ]
        if upstream.status in (301, 302, 303, 307, 308):
            loc = upstream.headers.get("Location")
            if loc:
                new_loc = rewrite_location(loc, proxy_prefix)
                raw = [
                    (k, new_loc.encode("latin-1") if k == b"location" else v)
                    for k, v in raw
                ]
        body = (
            await upstream.read()
            if upstream.status not in (301, 302, 303, 307, 308)
            else b""
        )
        response = Response(content=body, status_code=upstream.status)
        response.raw_headers = raw
        return response


async def protected_proxy(
    service: str, path: str, request: Request, password: str = None
):
    from hmac import compare_digest

    service_info = SERVICES.get(service)
    if not service_info:
        raise HTTPException(status_code=404, detail="Service not found")
    if "password" in service_info:
        if password is None:
            password = request.query_params.get("pass") or request.cookies.get(
                f"{service}_pass"
            )
        if not password or not compare_digest(password, service_info["password"]):
            raise HTTPException(status_code=403, detail="Unauthorized access")
    if path:
        if not _SAFE_PATH.match(path):
            raise HTTPException(status_code=400, detail="Invalid path")
        if ".." in path.split("/"):
            raise HTTPException(status_code=400, detail="Invalid path")
    base = service_info["url"].rstrip("/")
    url = f"{base}/{path.lstrip('/')}" if path else f"{base}/"
    headers = {k: v for k, v in request.headers.items() if k.lower() != "host"}
    body = await request.body()
    params = {k: v for k, v in request.query_params.items() if k != "pass"}
    if "password" in service_info:
        params["apikey"] = service_info["password"]
    response = await proxy_fetch(
        request.method, url, headers, params, body, f"/{service}"
    )
    if "pass" in request.query_params:
        is_https = request.headers.get("x-forwarded-proto") == "https"
        response.set_cookie(
            f"{service}_pass",
            password,
            httponly=True,
            samesite="strict",
            secure=is_https,
        )
    return response


@app.api_route("/nzb/{path:path}", methods=["GET", "POST", "PUT", "DELETE", "PATCH"])
async def sabnzbd_proxy(path: str = "", request: Request = None):
    return await protected_proxy("nzb", path, request)


@app.api_route("/qbit/{path:path}", methods=["GET", "POST", "PUT", "DELETE", "PATCH"])
async def qbittorrent_proxy(path: str = "", request: Request = None):
    return await protected_proxy("qbit", path, request)


_HOP = (
    "connection",
    "keep-alive",
    "proxy-authenticate",
    "proxy-authorization",
    "te",
    "trailers",
    "transfer-encoding",
    "upgrade",
    "content-encoding",
)


def _stream_offline():
    return HTTPException(
        status_code=503,
        detail="Streaming is disabled or the stream service is not running.",
    )


def _stream_base():
    try:
        with open("/tmp/lmb_stream_port.txt") as _pf:
            p = _pf.read().strip()
            if p.isdigit():
                return f"http://127.0.0.1:{p}"
    except Exception:
        pass
    return STREAM_BASE


async def _get_http_session():
    global http_session
    if http_session is None or http_session.closed:
        http_session = ClientSession(
            connector=TCPConnector(limit=0),
            auto_decompress=True,
            timeout=ClientTimeout(total=None, sock_connect=15, sock_read=120),
        )
    return http_session


async def stream_proxy(
    token: str, request: Request, upstream_path: str, params: dict = None
):
    if not _SAFE_TOKEN.match(token or ""):
        raise HTTPException(status_code=404, detail="Unknown link")
    headers = {}
    rng = request.headers.get("range")
    if rng:
        headers["Range"] = rng
    if inm := request.headers.get("if-range"):
        headers["If-Range"] = inm
    headers["X-Viewer"] = _client_ip(request)

    session = await _get_http_session()
    try:
        upstream = await session.request(
            request.method,
            f"{_stream_base()}{upstream_path}/{token}",
            headers=headers,
            params=params or None,
            allow_redirects=False,
        )
    except ClientError as e:
        raise _stream_offline() from e

    out = {
        k: v for k, v in upstream.headers.items() if k.lower() not in _HOP
    }
    out.setdefault("Accept-Ranges", "bytes")
    out.setdefault("Cache-Control", "private, max-age=86400, immutable")
    out["Referrer-Policy"] = "no-referrer"
    out["X-Content-Type-Options"] = "nosniff"
    out["Access-Control-Allow-Origin"] = "*"
    out["Access-Control-Expose-Headers"] = "Content-Length, Content-Range, Content-Disposition, Accept-Ranges"

    if upstream.status >= 400 and upstream.status != 416:
        err_body = await upstream.text()
        upstream.release()
        return JSONResponse(
            {"error": err_body.strip() or f"Stream error {upstream.status}"},
            status_code=upstream.status,
            headers={"Cache-Control": "no-store", "Access-Control-Allow-Origin": "*"},
        )

    if request.method == "HEAD" or upstream.status in (204, 304, 416):
        body = await upstream.read()
        upstream.release()
        return Response(
            content=body if request.method != "HEAD" else b"",
            status_code=upstream.status,
            headers=out,
        )

    async def _pump():
        try:
            async for chunk in upstream.content.iter_any():
                yield chunk
        finally:
            upstream.release()

    return StreamingResponse(_pump(), status_code=upstream.status, headers=out)


def _cors_preflight():
    return Response(
        status_code=204,
        headers={
            "Access-Control-Allow-Origin": "*",
            "Access-Control-Allow-Methods": "GET, HEAD, OPTIONS",
            "Access-Control-Allow-Headers": "Range, If-Range, Content-Type, Accept",
            "Access-Control-Expose-Headers": "Content-Length, Content-Range, Content-Disposition, Accept-Ranges",
            "Access-Control-Max-Age": "86400",
        },
    )


@app.api_route("/stream/{token}", methods=["GET", "HEAD", "OPTIONS"])
async def stream_route(token: str, request: Request):
    if request.method == "OPTIONS":
        return _cors_preflight()
    return await stream_proxy(token, request, "/_stream")


@app.api_route("/dl/{token}", methods=["GET", "HEAD", "OPTIONS"])
async def download_route(token: str, request: Request):
    if request.method == "OPTIONS":
        return _cors_preflight()
    return await stream_proxy(token, request, "/_dl")


@app.get("/playlist/{token}", response_class=HTMLResponse)
async def playlist_page(token: str, request: Request):
    if not _SAFE_TOKEN.match(token or ""):
        raise HTTPException(status_code=404, detail="Unknown link")
    response = templates.TemplateResponse(request, "playlist.html")
    response.headers["Cache-Control"] = "no-cache, no-store, must-revalidate"
    response.headers["Referrer-Policy"] = "no-referrer"
    return response


@app.get("/api/playlist/{token}")
async def playlist_api(token: str, request: Request):
    if not _SAFE_TOKEN.match(token or ""):
        raise HTTPException(status_code=404, detail="Unknown link")
    try:
        async with (await _get_http_session()).get(f"{_stream_base()}/_playlist/{token}") as upstream:
            body = await upstream.read()
            cache = upstream.headers.get("Cache-Control", "no-store")
            tag = upstream.headers.get("ETag")
            status = upstream.status
    except ClientError as e:
        raise _stream_offline() from e
    headers = {"Cache-Control": cache, "Referrer-Policy": "no-referrer"}
    if tag:
        headers["ETag"] = tag
    return Response(
        content=body,
        status_code=status,
        media_type="application/json",
        headers=headers,
    )


@app.get("/poster/{token}")
async def poster_route(token: str, request: Request):
    if not _SAFE_TOKEN.match(token or ""):
        raise HTTPException(status_code=404, detail="Unknown link")
    forward = {}
    if tag := request.headers.get("if-none-match"):
        forward["If-None-Match"] = tag
    try:
        async with (await _get_http_session()).get(
            f"{_stream_base()}/_poster/{token}", headers=forward
        ) as upstream:
            status = upstream.status
            body = b""
            if status != 304:
                chunks = []
                seen = 0
                async for piece in upstream.content.iter_chunked(65536):
                    seen += len(piece)
                    if seen > _POSTER_CAP:
                        chunks = []
                        break
                    chunks.append(piece)
                body = b"".join(chunks)
            out = {
                "Cache-Control": upstream.headers.get(
                    "Cache-Control", "private, max-age=86400"
                ),
                "Referrer-Policy": "no-referrer",
            }
            if etag := upstream.headers.get("ETag"):
                out["ETag"] = etag
            ctype = upstream.headers.get("Content-Type", "image/jpeg")
    except ClientError as e:
        raise _stream_offline() from e
    if status not in (200, 304):
        raise HTTPException(status_code=404, detail="No artwork")
    if status == 304:
        return Response(status_code=304, headers=out)
    if not body:
        raise HTTPException(status_code=404, detail="No artwork")
    return Response(content=body, media_type=ctype, headers=out)


@app.get("/watch/{token}", response_class=HTMLResponse)
@app.get("/xstrm/{token}", response_class=HTMLResponse)
async def xstrm_page(token: str, request: Request):
    if not _SAFE_TOKEN.match(token or ""):
        raise HTTPException(status_code=404, detail="Unknown link")
    response = templates.TemplateResponse(request, "stream.html")
    response.headers["Cache-Control"] = "no-cache, no-store, must-revalidate"
    response.headers["Referrer-Policy"] = "no-referrer"
    return response


@app.get("/subs/{token}/{track}")
async def subs_route(token: str, track: str, request: Request):
    if not _SAFE_TOKEN.match(token or ""):
        raise HTTPException(status_code=404, detail="Unknown link")
    idx = track[:-4] if track.endswith(".vtt") else track
    if not idx.isdigit() or len(idx) > 2:
        raise HTTPException(status_code=404, detail="Unknown track")

    forward = {}
    if tag := request.headers.get("if-none-match"):
        forward["If-None-Match"] = tag

    try:
        upstream = await (await _get_http_session()).get(
            f"{_stream_base()}/_subs/{token}/{idx}", headers=forward
        )
    except ClientError as e:
        raise _stream_offline() from e
    if upstream.status not in (200, 304):
        upstream.release()
        raise HTTPException(status_code=upstream.status, detail="Track unavailable")

    passed = {"Referrer-Policy": "no-referrer"}
    for name in ("Cache-Control", "ETag"):
        if value := upstream.headers.get(name):
            passed[name] = value

    if upstream.status == 304:
        upstream.release()
        return Response(status_code=304, headers=passed)

    async def _pump():
        try:
            async for chunk in upstream.content.iter_chunked(16384):
                yield chunk
        finally:
            upstream.release()

    return StreamingResponse(
        _pump(),
        status_code=200,
        media_type="text/vtt; charset=utf-8",
        headers=passed,
    )


@app.get("/api/tracks/{token}")
async def tracks_route(token: str, request: Request):
    if not _SAFE_TOKEN.match(token or ""):
        raise HTTPException(status_code=404, detail="Unknown link")
    try:
        async with (await _get_http_session()).get(f"{_stream_base()}/_tracks/{token}") as upstream:
            body = await upstream.read()
            cache = upstream.headers.get("Cache-Control", "no-store")
            tag = upstream.headers.get("ETag")
    except ClientError as e:
        raise _stream_offline() from e
    headers = {"Cache-Control": cache}
    if tag:
        headers["ETag"] = tag
    return Response(
        content=body,
        status_code=upstream.status,
        media_type="application/json",
        headers=headers,
    )


@app.get("/api/stream/{token}")
async def stream_meta(token: str, request: Request):
    if not _SAFE_TOKEN.match(token or ""):
        raise HTTPException(status_code=404, detail="Unknown link")
    try:
        async with (await _get_http_session()).get(f"{_stream_base()}/_meta/{token}") as upstream:
            body = await upstream.read()
            status = upstream.status
    except ClientError as e:
        raise _stream_offline() from e
    return Response(
        content=body,
        status_code=status,
        media_type="application/json",
        headers={"Cache-Control": "no-store"},
    )



# --- Track Manager Web Sync Editor ---
_TM_SYNC_DIR = "downloads/.tm_sync"


def _tm_sync_path(mid: str) -> str:
    import os
    if not str(mid).isdigit():
        raise HTTPException(status_code=400, detail="Invalid mid")
    return os.path.join(_TM_SYNC_DIR, f"{mid}.json")


def _load_tm_sync(mid: str, token: str):
    import json, os
    path = _tm_sync_path(mid)
    if not os.path.isfile(path):
        raise HTTPException(status_code=404, detail="Track Manager session not found or expired")
    with open(path, "r", encoding="utf-8") as fh:
        data = json.load(fh)
    if not token or data.get("token") != token:
        raise HTTPException(status_code=403, detail="Invalid session token")
    return path, data


def _range_stream_response(file_path: str, request: Request, media_type: str):
    import os
    if not os.path.isfile(file_path):
        raise HTTPException(status_code=404, detail="Media file not found")
    file_size = os.path.getsize(file_path)
    range_header = request.headers.get("range")
    start, end = 0, max(0, file_size - 1)
    status_code = 200
    headers = {
        "Accept-Ranges": "bytes",
        "Cache-Control": "private, max-age=3600",
        "Access-Control-Allow-Origin": "*",
        "Access-Control-Expose-Headers": "Content-Length, Content-Range, Accept-Ranges",
        "X-Accel-Buffering": "no",
    }
    if file_size > 0 and range_header and range_header.startswith("bytes="):
        raw_r = range_header.replace("bytes=", "", 1).split(",", 1)[0].strip()
        parts = raw_r.split("-", 1)
        try:
            if parts[0] == "" and len(parts) > 1 and parts[1]:
                # Suffix byte range: bytes=-500
                suffix_len = max(1, int(parts[1]))
                start = max(0, file_size - suffix_len)
                end = file_size - 1
            else:
                if parts[0]:
                    start = max(0, int(parts[0]))
                if len(parts) > 1 and parts[1]:
                    end = min(file_size - 1, int(parts[1]))
        except ValueError:
            start, end = 0, max(0, file_size - 1)
        else:
            if start > end or start >= file_size:
                raise HTTPException(status_code=416, detail="Range Not Satisfiable")
            status_code = 206
            headers["Content-Range"] = f"bytes {start}-{end}/{file_size}"
    length = (end - start + 1) if file_size > 0 else 0
    headers["Content-Length"] = str(length)

    if request.method == "HEAD":
        return Response(status_code=status_code, media_type=media_type, headers=headers)

    async def _iter():
        chunk_size = 1024 * 1024
        with open(file_path, "rb") as fh:
            fh.seek(start)
            remaining = length
            while remaining > 0:
                chunk = fh.read(min(chunk_size, remaining))
                if not chunk:
                    break
                remaining -= len(chunk)
                yield chunk

    return StreamingResponse(_iter(), status_code=status_code, media_type=media_type, headers=headers)


@app.api_route("/app/tmsync", methods=["GET", "HEAD"], response_class=HTMLResponse)
async def tmsync_page(request: Request):
    response = templates.TemplateResponse(request, "tmsync.html")
    response.headers["Cache-Control"] = "no-cache, no-store, must-revalidate"
    return response


@app.get("/api/tmsync/data")
async def tmsync_data(mid: str, token: str):
    _, data = _load_tm_sync(mid, token)
    safe_files = []
    for f in data.get("files", []):
        safe_files.append({
            "idx": f["idx"],
            "name": f["name"],
            "audio_tracks": f.get("audio_tracks", []),
            "sub_tracks": f.get("sub_tracks", []),
            "selected_audio": f.get("selected_audio", []),
            "selected_sub": f.get("selected_sub", []),
            "video_cut_start_ms": max(0, int(f.get("video_cut_start_ms", 0) or 0)),
            "video_cut_end_ms": max(0, int(f.get("video_cut_end_ms", 0) or 0)),
            "audio_order": f.get("audio_order", list(range(len(f.get("audio_tracks", []))))),
            "sub_order": f.get("sub_order", list(range(len(f.get("sub_tracks", []))))),
        })
    return JSONResponse({"mid": data["mid"], "files": safe_files}, headers={"Cache-Control": "no-store"})


_TM_VIDEO_LOCKS = {}


@app.api_route("/api/tmsync/video", methods=["GET", "HEAD"])
async def tmsync_video(mid: str, token: str, file: int, request: Request):
    import mimetypes, os
    _, data = _load_tm_sync(mid, token)
    files = data.get("files", [])
    if not 0 <= file < len(files):
        raise HTTPException(status_code=404, detail="File index out of range")
    fp = files[file]["path"]
    ext = os.path.splitext(fp)[1].lower() or ".mp4"
    # Stream the source file immediately with HTTP 206 byte-ranges (zero blocking FFmpeg copy
    # so Movi Player starts instantly without buffering stalls). If a pre-built video-only cache
    # already exists on disk, prefer it; otherwise stream fp directly.
    cached_vid = os.path.join(_TM_SYNC_DIR, f"cache_{mid}_{file}_video{ext}")
    serve_path = cached_vid if os.path.isfile(cached_vid) and os.path.getsize(cached_vid) >= 1024 else fp
    if ext == ".mkv":
        mtype = "video/x-matroska"
    elif ext == ".webm":
        mtype = "video/webm"
    else:
        mtype, _ = mimetypes.guess_type(serve_path)
    return _range_stream_response(serve_path, request, mtype or "video/mp4")


_TM_AUDIO_LOCKS = {}


@app.api_route("/api/tmsync/audio", methods=["GET", "HEAD"])
async def tmsync_audio(mid: str, token: str, file: int, track: int, request: Request, delay: int = 0, cut_start: int = 0, cut_end: int = 0):
    import asyncio, os
    _, data = _load_tm_sync(mid, token)
    files = data.get("files", [])
    if not 0 <= file < len(files):
        raise HTTPException(status_code=404, detail="File index out of range")
    finfo = files[file]
    atracks = finfo.get("audio_tracks", [])
    if not 0 <= track < len(atracks):
        raise HTTPException(status_code=404, detail="Audio track out of range")
    tinfo = atracks[track]
    src_path = tinfo.get("ext_path") if tinfo.get("external") else finfo["path"]
    map_spec = "0:a:0" if tinfo.get("external") else f"0:{tinfo['index']}"
    delay_ms = max(-60000, min(60000, int(delay or 0)))
    cs_ms = max(0, int(cut_start or 0))
    ce_ms = max(0, int(cut_end or 0))
    if ce_ms > 0 and ce_ms <= cs_ms:
        ce_ms = 0
    os.makedirs(_TM_SYNC_DIR, exist_ok=True)
    parts = []
    if delay_ms != 0:
        parts.append(f"d{delay_ms}")
    if cs_ms > 0 or ce_ms > 0:
        parts.append(f"c{cs_ms}_{ce_ms}")
    suffix = ("_" + "_".join(parts)) if parts else ""
    out_m4a = os.path.join(_TM_SYNC_DIR, f"cache_{mid}_{file}_a{track}{suffix}.m4a")
    lock = _TM_AUDIO_LOCKS.setdefault(out_m4a, asyncio.Lock())
    async with lock:
        if not os.path.isfile(out_m4a) or os.path.getsize(out_m4a) < 100:
            tmp_m4a = out_m4a + ".tmp.m4a"
            cmd = ["ffmpeg", "-hide_banner", "-loglevel", "error", "-y"]
            eff_ss = cs_ms + (abs(delay_ms) if delay_ms < 0 else 0)
            if eff_ss > 0:
                cmd.extend(["-ss", f"{eff_ss / 1000.0:.3f}"])
            if ce_ms > cs_ms:
                cmd.extend(["-t", f"{(ce_ms - cs_ms) / 1000.0:.3f}"])
            cmd.extend(["-i", src_path, "-map", map_spec, "-vn", "-sn"])
            if delay_ms > 0:
                cmd.extend(["-af", f"adelay={delay_ms}:all=1"])
            elif delay_ms < 0 or cs_ms > 0:
                cmd.extend(["-af", "asetpts=PTS-STARTPTS"])
            cmd.extend([
                "-ac", "2", "-ar", "44100", "-c:a", "aac", "-b:a", "96k",
                "-movflags", "+faststart",
                tmp_m4a,
            ])
            proc = await asyncio.create_subprocess_exec(
                *cmd,
                stderr=asyncio.subprocess.PIPE,
            )
            _, stderr_b = await proc.communicate()
            if proc.returncode == 0 and os.path.isfile(tmp_m4a) and os.path.getsize(tmp_m4a) >= 100:
                os.replace(tmp_m4a, out_m4a)
            else:
                LOGGER.warning(f"tmsync_audio ffmpeg failed (code={proc.returncode}): {stderr_b.decode('utf-8', errors='replace')}")
    if not os.path.isfile(out_m4a):
        raise HTTPException(status_code=404, detail="Audio track preview unavailable")
    return _range_stream_response(out_m4a, request, "audio/mp4")


_TM_SUB_LOCKS = {}


@app.get("/api/tmsync/sub")
async def tmsync_sub(mid: str, token: str, file: int, track: int):
    import asyncio, os
    _, data = _load_tm_sync(mid, token)
    files = data.get("files", [])
    if not 0 <= file < len(files):
        raise HTTPException(status_code=404, detail="File index out of range")
    finfo = files[file]
    stracks = finfo.get("sub_tracks", [])
    if not 0 <= track < len(stracks):
        raise HTTPException(status_code=404, detail="Subtitle track out of range")
    tinfo = stracks[track]
    src_path = tinfo.get("ext_path") if tinfo.get("external") else finfo["path"]
    map_spec = "0:s:0" if tinfo.get("external") else f"0:{tinfo['index']}"
    os.makedirs(_TM_SYNC_DIR, exist_ok=True)
    out_vtt = os.path.join(_TM_SYNC_DIR, f"cache_{mid}_{file}_s{track}.vtt")
    lock = _TM_SUB_LOCKS.setdefault(out_vtt, asyncio.Lock())
    async with lock:
        if not os.path.isfile(out_vtt):
            tmp_vtt = out_vtt + ".tmp.vtt"
            proc = await asyncio.create_subprocess_exec(
                "ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
                "-i", src_path, "-map", map_spec,
                "-f", "webvtt", tmp_vtt,
                stderr=asyncio.subprocess.PIPE,
            )
            await proc.communicate()
            if proc.returncode == 0 and os.path.isfile(tmp_vtt) and os.path.getsize(tmp_vtt) > 0:
                os.replace(tmp_vtt, out_vtt)
            elif os.path.isfile(tmp_vtt):
                try:
                    os.remove(tmp_vtt)
                except OSError:
                    pass
    if not os.path.isfile(out_vtt):
        return Response(content="WEBVTT\n\n", media_type="text/vtt; charset=utf-8")
    with open(out_vtt, "r", encoding="utf-8", errors="replace") as fh:
        return Response(content=fh.read(), media_type="text/vtt; charset=utf-8", headers={"Cache-Control": "no-store"})


def _resolve_lang_codes(lang_input: str):
    raw = str(lang_input or "").strip()
    low = raw.lower()
    mapping = {
        "telugu": ("Tel", "tel"), "tel": ("Tel", "tel"), "te": ("Tel", "tel"),
        "tamil": ("Tam", "tam"), "tam": ("Tam", "tam"), "ta": ("Tam", "tam"),
        "hindi": ("Hin", "hin"), "hin": ("Hin", "hin"), "hi": ("Hin", "hin"),
        "english": ("Eng", "eng"), "eng": ("Eng", "eng"), "en": ("Eng", "eng"),
        "kannada": ("Kan", "kan"), "kan": ("Kan", "kan"), "kn": ("Kan", "kan"),
        "malayalam": ("Mal", "mal"), "mal": ("Mal", "mal"), "ml": ("Mal", "mal"),
        "marathi": ("Mar", "mar"), "mar": ("Mar", "mar"), "mr": ("Mar", "mar"),
        "bengali": ("Ben", "ben"), "ben": ("Ben", "ben"), "bn": ("Ben", "ben"),
        "punjabi": ("Pan", "pan"), "pan": ("Pan", "pan"), "pa": ("Pan", "pan"),
        "gujarati": ("Guj", "guj"), "guj": ("Guj", "guj"), "gu": ("Guj", "guj"),
        "odia": ("Ori", "ori"), "ori": ("Ori", "ori"), "or": ("Ori", "ori"),
        "japanese": ("Jpn", "jpn"), "jpn": ("Jpn", "jpn"), "ja": ("Jpn", "jpn"),
        "korean": ("Kor", "kor"), "kor": ("Kor", "kor"), "ko": ("Kor", "kor"),
        "chinese": ("Chi", "chi"), "chi": ("Chi", "chi"), "zh": ("Chi", "chi"),
        "spanish": ("Spa", "spa"), "spa": ("Spa", "spa"), "es": ("Spa", "spa"),
        "french": ("Fre", "fre"), "fre": ("Fre", "fre"), "fr": ("Fre", "fre"),
        "german": ("Ger", "ger"), "ger": ("Ger", "ger"), "de": ("Ger", "ger"),
        "russian": ("Rus", "rus"), "rus": ("Rus", "rus"), "ru": ("Rus", "rus"),
        "arabic": ("Ara", "ara"), "ara": ("Ara", "ara"), "ar": ("Ara", "ara"),
        "italian": ("Ita", "ita"), "ita": ("Ita", "ita"), "it": ("Ita", "ita"),
    }
    if low in mapping:
        return mapping[low]
    clean = "".join(ch for ch in low if ch.isalpha())[:3] or "und"
    return clean.capitalize(), clean


_TM_SYNC_LOCKS = {}
_TM_ADD_JOBS = {}
_TM_MAX_TRACK_BYTES = 512 * 1024 * 1024
_TM_KNOWN_EXTS = {
    ".mp3", ".aac", ".m4a", ".opus", ".ogg", ".oga", ".flac", ".wav",
    ".ac3", ".eac3", ".dts", ".mka", ".mp4", ".mkv", ".webm", ".ts",
    ".srt", ".vtt", ".ass", ".ssa", ".sub", ".sup", ".mks", ".lrc",
}
_TM_MIME_EXT_MAP = {
    "audio/mpeg": ".mp3",
    "audio/mp3": ".mp3",
    "audio/mp4": ".m4a",
    "audio/x-m4a": ".m4a",
    "audio/aac": ".aac",
    "audio/aacp": ".aac",
    "audio/ogg": ".ogg",
    "audio/opus": ".opus",
    "audio/flac": ".flac",
    "audio/x-flac": ".flac",
    "audio/wav": ".wav",
    "audio/x-wav": ".wav",
    "audio/ac3": ".ac3",
    "audio/eac3": ".eac3",
    "audio/x-matroska": ".mka",
    "audio/webm": ".webm",
    "video/mp4": ".mp4",
    "video/x-matroska": ".mkv",
    "video/webm": ".webm",
    "text/vtt": ".vtt",
    "application/x-subrip": ".srt",
    "text/srt": ".srt",
    "text/x-ssa": ".ass",
    "text/x-ass": ".ass",
}


def _tm_sync_lock(mid: str):
    import asyncio
    return _TM_SYNC_LOCKS.setdefault(str(mid), asyncio.Lock())


def _atomic_write_tm_sync(path: str, data: dict):
    import json, os, time
    from secrets import token_hex
    now = time.time()
    prev = float(data.get("updated_at", 0) or 0)
    data["updated_at"] = now if now > prev else prev + 0.001
    tmp = f"{path}.{token_hex(4)}.tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(data, fh)
    os.replace(tmp, path)


def _normalize_track_url(url: str) -> str:
    import re as _re
    u = str(url or "").strip()
    m_gd = _re.search(r"drive\.google\.com/file/d/([a-zA-Z0-9_-]+)", u)
    if not m_gd:
        m_gd = _re.search(r"drive\.google\.com/(?:open|uc)\?[^#]*\bid=([a-zA-Z0-9_-]+)", u)
    if m_gd:
        return f"https://drive.usercontent.google.com/download?id={m_gd.group(1)}&export=download&confirm=t"
    if "dropbox.com/" in u:
        if "dl=0" in u:
            u = u.replace("dl=0", "dl=1")
        elif "dl=1" not in u:
            u += ("&" if "?" in u else "?") + "dl=1"
    return u


def _pick_track_ext(filename: str, content_type: str, content_disposition: str, kind: str) -> str:
    import os, re as _re
    from urllib.parse import unquote
    candidates = []
    if content_disposition:
        m_fn = _re.search(r'filename\*?=(?:UTF-8'')?"?([^";\r\n]+)"?', content_disposition, _re.I)
        if m_fn:
            candidates.append(unquote(m_fn.group(1).strip()))
    if filename:
        candidates.append(unquote(str(filename).strip()))
    for cand in candidates:
        raw_ext = os.path.splitext(os.path.basename(cand))[1].lower()
        clean_ext = _re.sub(r"[^a-z0-9.]", "", raw_ext)[:10]
        if clean_ext in _TM_KNOWN_EXTS:
            return clean_ext
    mime = str(content_type or "").split(";", 1)[0].strip().lower()
    if mime in _TM_MIME_EXT_MAP:
        return _TM_MIME_EXT_MAP[mime]
    for cand in candidates:
        raw_ext = os.path.splitext(os.path.basename(cand))[1].lower()
        clean_ext = _re.sub(r"[^a-z0-9.]", "", raw_ext)[:10]
        if clean_ext.startswith(".") and len(clean_ext) >= 2 and clean_ext not in (".html", ".htm", ".php", ".aspx", ".jsp", ".bin"):
            return clean_ext
    return ".srt" if kind == "sub" else ".m4a"


def _prune_tm_add_jobs():
    import time
    cutoff = time.time() - 1800
    stale = [jid for jid, j in list(_TM_ADD_JOBS.items()) if float(j.get("updated_at", j.get("created_at", 0))) < cutoff]
    for jid in stale:
        _TM_ADD_JOBS.pop(jid, None)


async def _finalize_tmsync_added_track(
    mid: str,
    token: str,
    file_idx: int,
    kind: str,
    ext_path: str,
    lang: str,
    title: str,
    job: dict = None,
):
    import asyncio, json, os, time
    if job is not None:
        job["status"] = "probing"
        job["stage"] = "Probing track streams..."
        job["percent"] = 100.0
        job["indeterminate"] = True
        job["updated_at"] = time.time()

    sel_type = "a" if kind == "audio" else "s"
    probe = await asyncio.create_subprocess_exec(
        "ffprobe", "-v", "error", "-select_streams", sel_type,
        "-show_entries", "stream=index,codec_name", "-of", "json", ext_path,
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
    )
    out_b, _ = await probe.communicate()
    try:
        streams = json.loads(out_b.decode("utf-8", errors="replace")).get("streams", [])
    except Exception:
        streams = []
    if not streams:
        if os.path.isfile(ext_path):
            try:
                os.remove(ext_path)
            except OSError:
                pass
        raise HTTPException(status_code=400, detail=f"No valid {kind} stream found in the provided file")

    codec_name = str(streams[0].get("codec_name") or "")
    short_lang, full_lang = _resolve_lang_codes(lang)
    track_obj = {
        "index": 0,
        "codec": codec_name,
        "external": True,
        "ext_path": ext_path,
        "short_lang": short_lang,
        "full_lang": full_lang,
        "title": title or lang.strip(),
        "default": False,
        "forced": False,
        "delay_ms": 0,
        "cut_start_ms": 0,
        "cut_end_ms": 0,
        "volume_pct": 100,
        "fade_in_ms": 0,
        "fade_out_ms": 0,
        "metadata_changed": True,
    }

    if job is not None:
        job["status"] = "converting"
        job["stage"] = "Preparing browser preview..."
        job["percent"] = 100.0
        job["indeterminate"] = True
        job["updated_at"] = time.time()

    async with _tm_sync_lock(mid):
        path, data = _load_tm_sync(mid, token)
        files = data.get("files", [])
        if not 0 <= file_idx < len(files):
            if os.path.isfile(ext_path):
                try:
                    os.remove(ext_path)
                except OSError:
                    pass
            raise HTTPException(status_code=404, detail="File index out of range")
        finfo = files[file_idx]
        if kind == "audio":
            new_pos = len(finfo["audio_tracks"])
            finfo["audio_tracks"].append(track_obj)
            finfo.setdefault("audio_order", list(range(new_pos)))
            if new_pos not in finfo["audio_order"]:
                finfo["audio_order"].append(new_pos)
            if new_pos not in finfo["selected_audio"]:
                finfo["selected_audio"].append(new_pos)
        else:
            new_pos = len(finfo["sub_tracks"])
            finfo["sub_tracks"].append(track_obj)
            finfo.setdefault("sub_order", list(range(new_pos)))
            if new_pos not in finfo["sub_order"]:
                finfo["sub_order"].append(new_pos)
            if new_pos not in finfo["selected_sub"]:
                finfo["selected_sub"].append(new_pos)

        # Pre-build browser preview cache so added track plays immediately
        if kind == "audio":
            preview_m4a = os.path.join(_TM_SYNC_DIR, f"cache_{mid}_{file_idx}_a{new_pos}.m4a")
            tmp_m4a = preview_m4a + ".tmp.m4a"
            p_conv = await asyncio.create_subprocess_exec(
                "ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
                "-i", ext_path, "-map", "0:a:0",
                "-vn", "-sn", "-ac", "2", "-ar", "48000", "-c:a", "aac", "-b:a", "128k",
                "-movflags", "+faststart",
                tmp_m4a,
                stderr=asyncio.subprocess.PIPE,
            )
            await p_conv.communicate()
            if p_conv.returncode == 0 and os.path.isfile(tmp_m4a) and os.path.getsize(tmp_m4a) >= 100:
                os.replace(tmp_m4a, preview_m4a)
            elif os.path.isfile(tmp_m4a):
                try:
                    os.remove(tmp_m4a)
                except OSError:
                    pass
        else:
            preview_vtt = os.path.join(_TM_SYNC_DIR, f"cache_{mid}_{file_idx}_s{new_pos}.vtt")
            tmp_vtt = preview_vtt + ".tmp.vtt"
            p_conv = await asyncio.create_subprocess_exec(
                "ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
                "-i", ext_path, "-map", "0:s:0",
                "-f", "webvtt", tmp_vtt,
                stderr=asyncio.subprocess.PIPE,
            )
            await p_conv.communicate()
            if p_conv.returncode == 0 and os.path.isfile(tmp_vtt) and os.path.getsize(tmp_vtt) > 0:
                os.replace(tmp_vtt, preview_vtt)
            elif os.path.isfile(tmp_vtt):
                try:
                    os.remove(tmp_vtt)
                except OSError:
                    pass

        _atomic_write_tm_sync(path, data)
        result = {
            "ok": True,
            "kind": kind,
            "new_pos": new_pos,
            "track": track_obj,
            "file": {
                "idx": finfo["idx"],
                "name": finfo["name"],
                "audio_tracks": finfo["audio_tracks"],
                "sub_tracks": finfo["sub_tracks"],
                "selected_audio": finfo["selected_audio"],
                "selected_sub": finfo["selected_sub"],
                "audio_order": finfo.get("audio_order", list(range(len(finfo["audio_tracks"])))),
                "sub_order": finfo.get("sub_order", list(range(len(finfo["sub_tracks"])))),
                "video_cut_start_ms": max(0, int(finfo.get("video_cut_start_ms", 0) or 0)),
                "video_cut_end_ms": max(0, int(finfo.get("video_cut_end_ms", 0) or 0)),
            },
        }
    return result


async def _run_url_add_track_job(
    job_id: str,
    mid: str,
    token: str,
    file_idx: int,
    kind: str,
    url: str,
    lang: str,
    title: str,
):
    import os, time
    from secrets import token_hex
    from urllib.parse import unquote

    job = _TM_ADD_JOBS[job_id]
    ext_path = ""
    try:
        os.makedirs(_TM_SYNC_DIR, exist_ok=True)
        norm_url = _normalize_track_url(url)
        url_fname = os.path.basename(unquote(urlparse(norm_url).path))
        sess = await _get_http_session()
        req_headers = {
            "User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36",
            "Accept": "*/*",
        }
        job["status"] = "downloading"
        job["stage"] = "Connecting to download server..."
        job["updated_at"] = time.time()

        async with sess.get(norm_url, headers=req_headers, allow_redirects=True) as resp:
            if resp.status >= 400:
                raise HTTPException(status_code=400, detail=f"Download failed (HTTP {resp.status})")
            ctype_resp = str(resp.headers.get("content-type", "")).lower()
            if "text/html" in ctype_resp:
                raise HTTPException(status_code=400, detail="URL returned an HTML page instead of a direct audio/subtitle file")
            cdisp = str(resp.headers.get("content-disposition", ""))
            ext = _pick_track_ext(url_fname, ctype_resp, cdisp, kind)
            ext_path = os.path.join(_TM_SYNC_DIR, f"added_{mid}_{file_idx}_{kind}_{token_hex(4)}{ext}")

            total_size = 0
            raw_cl = resp.headers.get("content-length")
            if raw_cl and str(raw_cl).isdigit():
                total_size = int(raw_cl)
                if total_size > _TM_MAX_TRACK_BYTES:
                    raise HTTPException(status_code=413, detail="Track file exceeds 512MB limit")

            job["total"] = total_size
            job["indeterminate"] = total_size <= 0
            job["stage"] = "Downloading track..."
            start_ts = time.monotonic()
            downloaded = 0

            with open(ext_path, "wb") as fh:
                async for chunk in resp.content.iter_chunked(65536):
                    if not chunk:
                        continue
                    downloaded += len(chunk)
                    if downloaded > _TM_MAX_TRACK_BYTES:
                        raise HTTPException(status_code=413, detail="Track file exceeds 512MB limit")
                    fh.write(chunk)
                    elapsed = max(0.05, time.monotonic() - start_ts)
                    speed = downloaded / elapsed
                    job["downloaded"] = downloaded
                    job["speed"] = speed
                    if total_size > 0:
                        pct = min(100.0, (downloaded / total_size) * 100.0)
                        job["percent"] = round(pct, 1)
                        rem = max(0, total_size - downloaded)
                        job["eta"] = int(rem / speed) if speed > 1 else None
                    else:
                        # Smooth progress estimate when server omits Content-Length
                        est = min(95.0, 100.0 * (1.0 - 1.0 / (1.0 + downloaded / (5 * 1024 * 1024))))
                        job["percent"] = round(est, 1)
                        job["eta"] = None
                    job["updated_at"] = time.time()

            if downloaded == 0:
                raise HTTPException(status_code=400, detail="Downloaded file is empty")

        res = await _finalize_tmsync_added_track(
            mid=mid,
            token=token,
            file_idx=file_idx,
            kind=kind,
            ext_path=ext_path,
            lang=lang,
            title=title,
            job=job,
        )
        job["status"] = "done"
        job["stage"] = "Track added!"
        job["percent"] = 100.0
        job["indeterminate"] = False
        job["eta"] = 0
        job["result"] = res
        job["updated_at"] = time.time()
    except HTTPException as exc:
        if ext_path and os.path.isfile(ext_path):
            try:
                os.remove(ext_path)
            except OSError:
                pass
        job["status"] = "error"
        job["stage"] = "Failed"
        job["indeterminate"] = False
        job["error"] = str(exc.detail)
        job["updated_at"] = time.time()
    except ClientError as exc:
        if ext_path and os.path.isfile(ext_path):
            try:
                os.remove(ext_path)
            except OSError:
                pass
        job["status"] = "error"
        job["stage"] = "Download error"
        job["indeterminate"] = False
        job["error"] = f"Network download failed: {exc}"
        job["updated_at"] = time.time()
    except Exception as exc:
        if ext_path and os.path.isfile(ext_path):
            try:
                os.remove(ext_path)
            except OSError:
                pass
        LOGGER.warning(f"tmsync add_track job {job_id} failed: {exc}")
        job["status"] = "error"
        job["stage"] = "Error"
        job["indeterminate"] = False
        job["error"] = str(exc) or "Failed to add track"
        job["updated_at"] = time.time()


@app.get("/api/tmsync/add_track_progress")
async def tmsync_add_track_progress(mid: str, token: str, job_id: str):
    _load_tm_sync(mid, token)
    _prune_tm_add_jobs()
    job = _TM_ADD_JOBS.get(job_id)
    if not job or job.get("mid") != str(mid):
        raise HTTPException(status_code=404, detail="Add track job not found")
    return JSONResponse(
        {
            "job_id": job_id,
            "status": job.get("status", "downloading"),
            "stage": job.get("stage", ""),
            "percent": float(job.get("percent", 0.0)),
            "indeterminate": bool(job.get("indeterminate", False)),
            "downloaded": int(job.get("downloaded", 0)),
            "total": int(job.get("total", 0)),
            "speed": float(job.get("speed", 0.0)),
            "eta": job.get("eta"),
            "error": job.get("error", ""),
            "result": job.get("result"),
        },
        headers={"Cache-Control": "no-store"},
    )


@app.post("/api/tmsync/add_track")
async def tmsync_add_track(request: Request):
    import asyncio, os, time
    from secrets import token_hex

    _prune_tm_add_jobs()
    ctype = request.headers.get("content-type", "")
    if "application/json" in ctype:
        body = await request.json()
        mid = str(body.get("mid", ""))
        token = str(body.get("token", ""))
        file_idx = int(body.get("file", 0))
        kind = str(body.get("kind", "audio")).lower()
        source = "url"
        url = str(body.get("url", "")).strip()
        lang = str(body.get("lang", "")).strip()
        title = str(body.get("title", "")).strip()
        async_job = bool(body.get("async_job", False))
        filename = os.path.basename(urlparse(url).path) or ("track.srt" if kind == "sub" else "track.m4a")
    else:
        q = request.query_params
        mid = str(q.get("mid", ""))
        token = str(q.get("token", ""))
        file_idx = int(q.get("file", 0))
        kind = str(q.get("kind", "audio")).lower()
        source = "file"
        url = ""
        lang = str(q.get("lang", "")).strip()
        title = str(q.get("title", "")).strip()
        async_job = False
        filename = os.path.basename(str(q.get("filename", ""))) or ("track.srt" if kind == "sub" else "track.m4a")

    if not lang:
        raise HTTPException(status_code=400, detail="Language name is required before adding a track")
    if kind not in ("audio", "sub"):
        raise HTTPException(status_code=400, detail="Invalid track type")

    _, data = _load_tm_sync(mid, token)
    files = data.get("files", [])
    if not 0 <= file_idx < len(files):
        raise HTTPException(status_code=404, detail="File index out of range")

    if source == "url":
        if not url.startswith(("http://", "https://")):
            raise HTTPException(status_code=400, detail="Invalid download URL")
        job_id = token_hex(8)
        now = time.time()
        _TM_ADD_JOBS[job_id] = {
            "mid": str(mid),
            "status": "downloading",
            "stage": "Starting download...",
            "percent": 0.0,
            "indeterminate": False,
            "downloaded": 0,
            "total": 0,
            "speed": 0.0,
            "eta": None,
            "error": "",
            "result": None,
            "created_at": now,
            "updated_at": now,
        }
        if async_job:
            asyncio.create_task(
                _run_url_add_track_job(
                    job_id=job_id,
                    mid=mid,
                    token=token,
                    file_idx=file_idx,
                    kind=kind,
                    url=url,
                    lang=lang,
                    title=title,
                )
            )
            return JSONResponse({"ok": True, "job_id": job_id}, status_code=202, headers={"Cache-Control": "no-store"})
        await _run_url_add_track_job(
            job_id=job_id,
            mid=mid,
            token=token,
            file_idx=file_idx,
            kind=kind,
            url=url,
            lang=lang,
            title=title,
        )
        job = _TM_ADD_JOBS[job_id]
        if job.get("status") != "done" or not job.get("result"):
            raise HTTPException(status_code=400, detail=job.get("error") or "Failed to add track")
        return JSONResponse(job["result"])

    # File upload mode: stream request body directly to disk (avoids RAM spike)
    os.makedirs(_TM_SYNC_DIR, exist_ok=True)
    ext = _pick_track_ext(filename, ctype, "", kind)
    ext_path = os.path.join(_TM_SYNC_DIR, f"added_{mid}_{file_idx}_{kind}_{token_hex(4)}{ext}")
    total_written = 0
    try:
        with open(ext_path, "wb") as fh:
            async for chunk in request.stream():
                if not chunk:
                    continue
                total_written += len(chunk)
                if total_written > _TM_MAX_TRACK_BYTES:
                    raise HTTPException(status_code=413, detail="Track file exceeds 512MB limit")
                fh.write(chunk)
    except Exception:
        if os.path.isfile(ext_path):
            try:
                os.remove(ext_path)
            except OSError:
                pass
        raise
    if total_written == 0:
        if os.path.isfile(ext_path):
            try:
                os.remove(ext_path)
            except OSError:
                pass
        raise HTTPException(status_code=400, detail="Uploaded file is empty")

    res = await _finalize_tmsync_added_track(
        mid=mid,
        token=token,
        file_idx=file_idx,
        kind=kind,
        ext_path=ext_path,
        lang=lang,
        title=title,
    )
    return JSONResponse(res)


@app.post("/api/tmsync/save")
async def tmsync_save(request: Request):
    body = await request.json()
    mid = str(body.get("mid", ""))
    token = str(body.get("token", ""))
    async with _tm_sync_lock(mid):
        path, data = _load_tm_sync(mid, token)
        updates = body.get("files", [])
        for upd in updates:
            idx = int(upd.get("idx", -1))
            if 0 <= idx < len(data["files"]):
                f = data["files"][idx]
                for pos, ms in enumerate(upd.get("audio_delays", [])):
                    if pos < len(f["audio_tracks"]):
                        f["audio_tracks"][pos]["delay_ms"] = int(ms or 0)
                for pos, ms in enumerate(upd.get("sub_delays", [])):
                    if pos < len(f["sub_tracks"]):
                        f["sub_tracks"][pos]["delay_ms"] = int(ms or 0)
                for pos, cut in enumerate(upd.get("audio_cuts", [])):
                    if pos < len(f["audio_tracks"]) and isinstance(cut, dict):
                        cs = max(0, int(cut.get("start_ms", 0) or 0))
                        ce = max(0, int(cut.get("end_ms", 0) or 0))
                        if ce > 0 and ce <= cs:
                            ce = 0
                        f["audio_tracks"][pos]["cut_start_ms"] = cs
                        f["audio_tracks"][pos]["cut_end_ms"] = ce
                for pos, cut in enumerate(upd.get("sub_cuts", [])):
                    if pos < len(f["sub_tracks"]) and isinstance(cut, dict):
                        cs = max(0, int(cut.get("start_ms", 0) or 0))
                        ce = max(0, int(cut.get("end_ms", 0) or 0))
                        if ce > 0 and ce <= cs:
                            ce = 0
                        f["sub_tracks"][pos]["cut_start_ms"] = cs
                        f["sub_tracks"][pos]["cut_end_ms"] = ce
                if isinstance(upd.get("video_cut"), dict):
                    vcs = max(0, int(upd["video_cut"].get("start_ms", 0) or 0))
                    vce = max(0, int(upd["video_cut"].get("end_ms", 0) or 0))
                    if vce > 0 and vce <= vcs:
                        vce = 0
                    f["video_cut_start_ms"] = vcs
                    f["video_cut_end_ms"] = vce
                if "selected_audio" in upd:
                    f["selected_audio"] = [int(x) for x in upd["selected_audio"]]
                if "selected_sub" in upd:
                    f["selected_sub"] = [int(x) for x in upd["selected_sub"]]
                for pos, vol in enumerate(upd.get("audio_volumes", [])):
                    if pos < len(f["audio_tracks"]):
                        f["audio_tracks"][pos]["volume_pct"] = max(0, min(300, int(vol if vol is not None else 100)))
                for pos, fade in enumerate(upd.get("audio_fades", [])):
                    if pos < len(f["audio_tracks"]) and isinstance(fade, dict):
                        f["audio_tracks"][pos]["fade_in_ms"] = max(0, int(fade.get("in_ms", 0) or 0))
                        f["audio_tracks"][pos]["fade_out_ms"] = max(0, int(fade.get("out_ms", 0) or 0))
                if isinstance(upd.get("audio_order"), list):
                    f["audio_order"] = [int(x) for x in upd["audio_order"]]
                if isinstance(upd.get("sub_order"), list):
                    f["sub_order"] = [int(x) for x in upd["sub_order"]]
        data["saved"] = True
        data["apply_now"] = bool(body.get("apply_now", False))
        _atomic_write_tm_sync(path, data)
    return JSONResponse({"ok": True})


@app.exception_handler(HTTPException)
async def http_error(request: Request, exc: HTTPException):
    if request.url.path.startswith(("/app/files/", "/api/", "/stream/", "/dl/")):
        return JSONResponse(
            {"error": str(exc.detail)}, status_code=exc.status_code
        )
    return HTMLResponse(
        f"<h1>{exc.status_code}: {escape(str(exc.detail))}</h1>",
        status_code=exc.status_code,
    )


@app.exception_handler(Exception)
async def server_error(request: Request, exc: Exception):
    LOGGER.error(f"Unhandled error on {request.url.path}: {exc}")
    if request.url.path.startswith(("/app/files/", "/api/", "/stream/", "/dl/")):
        return JSONResponse({"error": "Internal server error"}, status_code=500)
    return HTMLResponse("<h1>500: Internal server error</h1>", status_code=500)
