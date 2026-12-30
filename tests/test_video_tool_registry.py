"""Static and functional verification for -vt removal, -am/-mv/-tm/-te flags, and tiny small-caps button font."""
import importlib.util
import py_compile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_all_python_sources_compile():
    for path in sorted(ROOT.rglob("*.py")):
        if "__pycache__" in path.parts or ".git" in path.parts:
            continue
        py_compile.compile(str(path), doraise=True)


def test_vt_menu_and_arg_removed():
    assert not (ROOT / "bot/helper/video_utils/vt_menu.py").exists()
    assert not (ROOT / "bot/helper/video_utils/selector.py").exists()

    for rel in (
        "bot/helper/ext_utils/bot_utils.py",
        "bot/modules/mirror_leech.py",
        "bot/modules/ytdlp.py",
        "bot/helper/common.py",
        "bot/helper/ext_utils/help_messages.py",
        "bot/modules/help.py",
    ):
        source = (ROOT / rel).read_text(encoding="utf-8")
        assert '"-vt"' not in source, f"Found -vt arg in {rel}"
        assert "vt_requested" not in source, f"Found vt_requested in {rel}"
        assert "SelectMode" not in source, f"Found SelectMode in {rel}"


def test_am_mv_tm_and_te_flags_preserved():
    bot_utils = (ROOT / "bot/helper/ext_utils/bot_utils.py").read_text(encoding="utf-8")
    for flag in ('"-am"', '"-mv"', '"-merge"', '"-tm"', '"-te"'):
        assert flag in bot_utils, f"Missing {flag} in bot_utils.py"

    for rel in (
        "bot/modules/mirror_leech.py",
        "bot/modules/ytdlp.py",
        "bot/modules/crunchyroll.py",
        "bot/modules/ott_dl.py",
    ):
        source = (ROOT / rel).read_text(encoding="utf-8")
        for flag in ('"-am"', '"-mv"', '"-tm"', '"-te"'):
            assert flag in source, f"Missing {flag} in {rel}"

    assert not (ROOT / "bot/helper/video_utils/te_menu.py").exists(), "Pre-download te_menu.py must not exist"
    for rel in (
        "bot/modules/mirror_leech.py",
        "bot/modules/ytdlp.py",
        "bot/modules/crunchyroll.py",
        "bot/modules/ott_dl.py",
    ):
        source = (ROOT / rel).read_text(encoding="utf-8")
        assert "choose_te_extract_kinds" not in source, f"Pre-download -te menu still present in {rel}"
    tl_src = (ROOT / "bot/helper/listeners/task_listener.py").read_text(encoding="utf-8")
    assert tl_src.index("Track Extract (-te) before upload") > tl_src.index("Merge after process"), "-te must run before upload"
    ex_src = (ROOT / "bot/helper/video_utils/executor.py").read_text(encoding="utf-8")
    assert "all(isinstance(x, str) and not x.isdigit() for x in selected)" in ex_src


def test_button_font_is_tiny_small_caps():
    source = (ROOT / "bot/helper/telegram_helper/button_build.py").read_text(encoding="utf-8")
    assert "_SMALL_CAPS_LOWER" in source
    assert "ᴀʙᴄᴅᴇꜰɢʜɪᴊᴋʟᴍɴᴏᴘǫʀꜱᴛᴜᴠᴡxʏᴢ" in source
    # Execute style_button_text in isolation without importing pyrogram
    ns = {}
    exec(
        "\n".join(source.splitlines()[5:31]),
        ns,
    )
    style_button_text = ns["style_button_text"]
    assert style_button_text("✅ Done") == "✅ ᴅᴏɴᴇ"
    assert style_button_text("❌ Cancel") == "❌ ᴄᴀɴᴄᴇʟ"
    assert style_button_text("🎵 Audio 1080p") == "🎵 ᴀᴜᴅɪᴏ 1080ᴘ"
    assert style_button_text("𝗔𝗕𝗖") == "ᴀʙᴄ"


def test_mv_muxes_all_audio_and_subs_with_soundhandler_default(tmp_path):
    import json
    import shutil
    import subprocess

    common_src = (ROOT / "bot/helper/common.py").read_text(encoding="utf-8")
    media_src = (ROOT / "bot/helper/ext_utils/media_utils.py").read_text(encoding="utf-8")
    assert "default_added_audio=True" in common_src
    assert "soundhandler_default=True" in common_src
    assert "handler_name=SoundHandler" in media_src

    ffmpeg = shutil.which("ffmpeg")
    ffprobe = shutil.which("ffprobe")
    if not ffmpeg or not ffprobe:
        return

    vid = tmp_path / "movie.mp4"
    aud1 = tmp_path / "01_telugu.m4a"
    aud2 = tmp_path / "02_hindi.m4a"
    sub1 = tmp_path / "01_en.srt"
    sub2 = tmp_path / "02_te.srt"
    out = tmp_path / "movie_merged.mkv"

    subprocess.run(
        [
            ffmpeg, "-y",
            "-f", "lavfi", "-i", "color=c=black:s=160x90:d=1",
            "-f", "lavfi", "-i", "sine=frequency=440:duration=1",
            "-c:v", "libx264", "-t", "1", "-c:a", "aac",
            str(vid),
        ],
        check=True,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    for aud, freq in ((aud1, 550), (aud2, 660)):
        subprocess.run(
            [
                ffmpeg, "-y",
                "-f", "lavfi", "-i", f"sine=frequency={freq}:duration=1",
                "-c:a", "aac", str(aud),
            ],
            check=True,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
    sub1.write_text("1\n00:00:00,000 --> 00:00:00,800\nHello\n", encoding="utf-8")
    sub2.write_text("1\n00:00:00,000 --> 00:00:00,800\nNamaste\n", encoding="utf-8")

    # Build the exact same FFmpeg muxing command that FFMpeg.merge_tracks uses
    cmd = [
        ffmpeg, "-hide_banner", "-loglevel", "error",
        "-i", str(vid),
        "-i", str(aud1),
        "-i", str(aud2),
        "-i", str(sub1),
        "-i", str(sub2),
        "-map", "0:V?",
        "-map", "0:a?",
        "-map", "1:a?",
        "-map", "2:a?",
        "-map", "0:s?",
        "-map", "3:s?",
        "-map", "4:s?",
        "-dn",
        "-c", "copy",
        "-disposition:a:0", "0",
        "-disposition:a:1", "default",
        "-metadata:s:a:1", "handler_name=SoundHandler",
        "-disposition:a:2", "0",
        "-metadata:s:a:2", "handler_name=SoundHandler",
        "-disposition:s:0", "default",
        "-disposition:s:1", "0",
        "-y", str(out),
    ]
    subprocess.run(cmd, check=True)

    probe = json.loads(
        subprocess.check_output(
            [ffprobe, "-v", "error", "-show_streams", "-of", "json", str(out)],
            text=True,
        )
    )
    streams = probe["streams"]
    audio_streams = [s for s in streams if s.get("codec_type") == "audio"]
    sub_streams = [s for s in streams if s.get("codec_type") == "subtitle"]

    assert len(audio_streams) == 3, f"Expected 3 audio tracks, got {len(audio_streams)}"
    assert len(sub_streams) == 2, f"Expected 2 subtitle tracks, got {len(sub_streams)}"
    assert audio_streams[0]["disposition"]["default"] == 0
    assert audio_streams[1]["disposition"]["default"] == 1
    assert audio_streams[1]["tags"].get("HANDLER_NAME") == "SoundHandler"
    assert audio_streams[2]["disposition"]["default"] == 0
    assert audio_streams[2]["tags"].get("HANDLER_NAME") == "SoundHandler"
    assert sub_streams[0]["disposition"]["default"] == 1


def test_trim_and_nodump_flags_wired():
    bot_utils = (ROOT / "bot/helper/ext_utils/bot_utils.py").read_text(encoding="utf-8")
    assert '"-nodump"' in bot_utils

    for rel in (
        "bot/modules/mirror_leech.py",
        "bot/modules/ytdlp.py",
        "bot/modules/crunchyroll.py",
        "bot/modules/ott_dl.py",
        "bot/modules/gallery_dl.py",
    ):
        source = (ROOT / rel).read_text(encoding="utf-8")
        assert '"-trim"' in source, f"Missing -trim in {rel}"
        assert '"-nodump"' in source, f"Missing -nodump in {rel}"

    tl_src = (ROOT / "bot/helper/listeners/task_listener.py").read_text(encoding="utf-8")
    assert '"trim"' in tl_src and "trim_ranges" in tl_src
    tu_src = (ROOT / "bot/helper/mirror_leech_utils/upload_utils/telegram_uploader.py").read_text(encoding="utf-8")
    assert "is_excluded_user_dump" in tu_src


def test_parse_trim_ranges_and_real_ffmpeg_trim(tmp_path):
    import json
    import re
    import shutil
    import subprocess

    tjml_src = (ROOT / "bot/helper/video_utils/tjml_tools.py").read_text(encoding="utf-8")
    m = re.search(r"(_TRIM_TIME_TOK = .*?def _trim_map_args.*?return args)", tjml_src, re.S)
    assert m, "Could not locate parse_trim_ranges in tjml_tools.py"
    ns = {"re": re}
    exec(m.group(1), ns)
    parse_trim_ranges = ns["parse_trim_ranges"]
    _trim_map_args = ns["_trim_map_args"]

    assert parse_trim_ranges("00:01:30-00:05:00") == [("00:01:30", "00:05:00")]
    assert parse_trim_ranges("90-300") == [("90", "300")]
    assert parse_trim_ranges("00:10:00") == [("00:10:00", "")]
    assert parse_trim_ranges("00:00:01-00:00:03, 00:00:04-00:00:06") == [
        ("00:00:01", "00:00:03"),
        ("00:00:04", "00:00:06"),
    ]
    assert parse_trim_ranges("1-2,3-4,5") == [("1", "2"), ("3", "4"), ("5", "")]
    assert parse_trim_ranges("not-a-time") == []

    ffmpeg = shutil.which("ffmpeg")
    ffprobe = shutil.which("ffprobe")
    if not ffmpeg or not ffprobe:
        return

    src = tmp_path / "sample.mp4"
    subprocess.run(
        [
            ffmpeg, "-y",
            "-f", "lavfi", "-i", "color=c=blue:s=160x90:d=6",
            "-f", "lavfi", "-i", "sine=frequency=440:duration=6",
            "-c:v", "libx264", "-g", "15", "-c:a", "aac",
            str(src),
        ],
        check=True,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )

    ranges = parse_trim_ranges("00:00:01-00:00:03,00:00:04-00:00:06")
    for idx, (s_val, e_val) in enumerate(ranges, 1):
        out = tmp_path / f"sample.part{idx:02d}.mp4"
        cmd = [
            ffmpeg, "-y", "-hide_banner", "-loglevel", "error",
            "-ss", s_val, "-to", e_val, "-i", str(src),
            *_trim_map_args(".mp4"),
            "-c", "copy", "-avoid_negative_ts", "make_zero", str(out),
        ]
        subprocess.run(cmd, check=True)
        assert out.exists() and out.stat().st_size > 0
        probe = json.loads(
            subprocess.check_output(
                [ffprobe, "-v", "error", "-show_format", "-of", "json", str(out)],
                text=True,
            )
        )
        dur = float(probe["format"]["duration"])
        assert 1.0 <= dur <= 3.5, f"Unexpected trimmed duration: {dur}"


def test_nodump_excludes_only_user_dumps_keeps_auth_dumps():
    import re

    common_src = (ROOT / "bot/helper/common.py").read_text(encoding="utf-8")
    start = common_src.index("    def _collect_seats_from_raw(self, raw_src):")
    end = common_src.index("    async def resolve_dump_dest(self, wanted):")
    methods_code = common_src[start:end]

    class FakeConfig:
        LEECH_LOG_CHAT = -100111
        LEECH_DUMP_CHATS = {"AuthDump": -100222}
        FFMPEG_DUMP = {}
        AUTO_MERGE_DUMP = ""

    class DummyTask:
        def __init__(self, no_dump):
            self.user_id = 999
            self.no_dump = no_dump
            self.key_dump_dests = []
            self.user_dict = {
                "LEECH_DUMP_CHATS": {"UserDump": -100333, "OverlapAuth": -100222},
                "LEECH_DUMP_CHAT": "-100444",
                "FFMPEG_DUMP": {"p1": "-100555"},
                "AUTO_MERGE_DUMP": "-100666",
            }

        def _add_dest_seat(self, seats, raw_val):
            if not raw_val:
                return
            cid = int(str(raw_val).strip())
            if cid != self.user_id and (cid, None) not in seats:
                seats.append((cid, None))

    ns = {"Config": FakeConfig, "re": re}
    exec("class _Mix:\n" + methods_code, ns)
    for name in (
        "_collect_seats_from_raw",
        "_auth_dump_seats",
        "_user_only_dump_seats",
        "is_excluded_user_dump",
        "own_leech_dests",
    ):
        setattr(DummyTask, name, getattr(ns["_Mix"], name))

    normal = DummyTask(no_dump=False)
    normal_cids = {c for c, _ in normal.own_leech_dests()}
    assert normal_cids == {-100111, -100222, -100333, -100444}

    nodump = DummyTask(no_dump=True)
    nodump_cids = {c for c, _ in nodump.own_leech_dests()}
    assert nodump_cids == {-100111, -100222}
    assert nodump.is_excluded_user_dump(-100333) is True
    assert nodump.is_excluded_user_dump(-100444) is True
    assert nodump.is_excluded_user_dump(-100555) is True
    assert nodump.is_excluded_user_dump(-100666) is True
    assert nodump.is_excluded_user_dump(-100111) is False
    assert nodump.is_excluded_user_dump(-100222) is False


def test_cbcrypto_and_cbgram_git_pins():
    for rel in ("requirements.txt", "Dockerfile", "deploy-user.vps"):
        txt = (ROOT / rel).read_text(encoding="utf-8")
        assert "cbcrypto>=0.8.4" in txt, f"Missing cbcrypto>=0.8.4 in {rel}"
        assert "cbgram>=3.1.11" in txt, f"Missing cbgram>=3.1.11 in {rel}"
        assert "cbcrypto==" not in txt and "cbgram==" not in txt, f"Unexpected version lock in {rel}"
    upd = (ROOT / "update.py").read_text(encoding="utf-8")
    assert 'MIN_CBGRAM_VERSION = "3.1.11"' in upd
    assert 'MIN_CBCRYPTO_VERSION = "0.8.4"' in upd
    assert 'cbcrypto>={MIN_CBCRYPTO_VERSION}' in upd
    assert 'cbgram>={MIN_CBGRAM_VERSION}' in upd


def test_mtproto_cbgram_rust_speed_tuning():
    """Verify DC-optimal cbgram/cbcrypto Rust defaults, work-stealing HyperDL, and non-decaying speed meters."""
    init_src = Path("bot/__init__.py").read_text(encoding="utf-8")
    assert '"CBGRAM_RUST_CORE", "1"' in init_src
    assert '"CBGRAM_UVLOOP", "1"' in init_src
    assert '"CBGRAM_PIPELINE", "1"' in init_src
    assert '"CBGRAM_MAX_CONCURRENT", "64"' in init_src
    assert '"CBGRAM_UPLOAD_WORKERS_BOT", "16"' in init_src
    assert '"CBGRAM_UPLOAD_WORKERS_USER", "24"' in init_src
    assert '"CBGRAM_DL_WORKERS_BOT", "16"' in init_src

    cfg_src = Path("bot/core/config_manager.py").read_text(encoding="utf-8")
    assert "HYPER_PIPELINE = 8" in cfg_src

    tg_src = Path("bot/core/tg_client.py").read_text(encoding="utf-8")
    assert "media_sessions[dc_id] = sess" in tg_src
    assert 'os.environ.get("CBGRAM_MAX_CONCURRENT", "64")' in tg_src
    assert 'os.environ.get("CBGRAM_UPLOAD_WORKERS", "16")' in tg_src

    fg_src = Path("bot/helper/ext_utils/flood_guard.py").read_text(encoding="utf-8")
    assert "lock-free fast path" in fg_src
    assert '_backoff_until["global"] = g_until' not in fg_src

    hdl_src = Path("bot/helper/ext_utils/hyperdl_utils.py").read_text(encoding="utf-8")
    assert "class _OffsetDispatcher:" in hdl_src
    assert "_DEFAULT_PIPELINE = 8" in hdl_src
    assert "_MAX_PIPELINE = 12" in hdl_src
    assert "_LANES_PER_CLIENT = 4" in hdl_src
    assert "dispatcher = _OffsetDispatcher(self.file_size, self.chunk_size)" in hdl_src

    hul_src = Path("bot/helper/ext_utils/hyperul_utils.py").read_text(encoding="utf-8")
    assert "self._speed_samples = deque(" in hul_src
    assert "speed_map.pop(file_path, None)" in hul_src
    assert 'acct_key = f"ul_{id(owner)}"' in hul_src

    dl_src = Path("bot/helper/mirror_leech_utils/download_utils/telegram_download.py").read_text(encoding="utf-8")
    assert "deque(maxlen=256)" in dl_src
    assert "now = monotonic()" in dl_src


def test_offset_dispatcher_work_stealing():
    """Verify _OffsetDispatcher hands out every chunk once, requeues failures, and caps retries."""
    import ast as _ast
    from collections import deque as _deque

    src = Path("bot/helper/ext_utils/hyperdl_utils.py").read_text(encoding="utf-8")
    tree = _ast.parse(src)
    cls_node = next(n for n in tree.body if isinstance(n, _ast.ClassDef) and n.name == "_OffsetDispatcher")
    ns = {"deque": _deque}
    exec(compile(_ast.Module(body=[cls_node], type_ignores=[]), "<hyperdl>", "exec"), ns)
    Dispatcher = ns["_OffsetDispatcher"]

    d = Dispatcher(file_size=5 * 1024 * 1024, chunk_size=1024 * 1024)
    got = []
    while (off := d.next_offset()) is not None:
        got.append(off)
    assert got == [0, 1048576, 2097152, 3145728, 4194304]
    assert not d.has_work()

    # Requeue simulates a transient lane failure stolen by another healthy lane
    assert d.requeue(2097152, max_total_attempts=2) is True
    assert d.next_offset() == 2097152
    assert d.requeue(2097152, max_total_attempts=2) is True
    assert d.next_offset() == 2097152
    assert d.requeue(2097152, max_total_attempts=2) is False
    assert 2097152 in d.permanent_failed


def test_hls_command_suffix_and_routes_wired():
    """Verify /hls command supports CMD_SUFFIX, authorized filter, web address bar, and API routes."""
    bc_src = Path("bot/helper/telegram_helper/bot_commands.py").read_text(encoding="utf-8")
    assert '"Hls": "hls"' in bc_src

    h_src = Path("bot/core/handlers.py").read_text(encoding="utf-8")
    assert 'BotCommands.all_names("Hls")' in h_src
    assert "CustomFilters.authorized" in h_src
    assert 'CallbackQueryHandler(hls_callback, filters=regex("^hls "))' in h_src

    ws_src = Path("web/wserver.py").read_text(encoding="utf-8")
    assert '@app.api_route("/app/hls"' in ws_src
    assert '@app.get("/api/hls/session")' in ws_src
    assert '@app.post("/api/hls/extract")' in ws_src
    assert '@app.post("/api/hls/start")' in ws_src
    assert '@app.post("/api/hls/cancel")' in ws_src

    html_src = Path("web/templates/hls.html").read_text(encoding="utf-8")
    assert 'id="urlInput"' in html_src
    assert "/api/hls/extract" in html_src
    assert "/api/hls/start" in html_src


def test_hls_range_expansion_and_master_m3u8_details():
    """Verify range URL expansion (ep[01-03], ep{1..3}) and 1DM-style master M3U8 parsing."""
    import importlib.util, types, sys as _sys

    # Load hls_extractor standalone without full bot runtime
    pkg_stub = types.ModuleType("bot")
    pkg_stub.LOGGER = type("L", (), {"debug": lambda *a, **k: None, "info": lambda *a, **k: None, "warning": lambda *a, **k: None, "error": lambda *a, **k: None})()
    _sys.modules.setdefault("bot", pkg_stub)

    src = Path("bot/helper/ext_utils/hls_extractor.py").read_text(encoding="utf-8")
    ns = {}
    exec(compile(src.replace("from ... import LOGGER", "LOGGER = type('L', (), {'debug': lambda *a, **k: None})()"), "<hls_extractor>", "exec"), ns)

    expanded = ns["expand_url_ranges"]("https://cdn.example.com/ep[01-03]/master.m3u8")
    assert expanded == [
        "https://cdn.example.com/ep01/master.m3u8",
        "https://cdn.example.com/ep02/master.m3u8",
        "https://cdn.example.com/ep03/master.m3u8",
    ]
    expanded_brace = ns["expand_url_ranges"]("https://cdn.example.com/s{1..2}.m3u8")
    assert expanded_brace == [
        "https://cdn.example.com/s1.m3u8",
        "https://cdn.example.com/s2.m3u8",
    ]

    sample_m3u8 = """#EXTM3U
#EXT-X-MEDIA:TYPE=AUDIO,GROUP-ID="aud",NAME="Telugu",LANGUAGE="te",DEFAULT=YES,CHANNELS="2",URI="audio_te.m3u8"
#EXT-X-MEDIA:TYPE=AUDIO,GROUP-ID="aud",NAME="Hindi",LANGUAGE="hi",DEFAULT=NO,CHANNELS="2",URI="audio_hi.m3u8"
#EXT-X-MEDIA:TYPE=SUBTITLES,GROUP-ID="subs",NAME="English",LANGUAGE="en",URI="sub_en.m3u8"
#EXT-X-STREAM-INF:BANDWIDTH=4500000,RESOLUTION=1920x1080,FRAME-RATE=23.976,CODECS="avc1.640028",AUDIO="aud",SUBTITLES="subs"
video_1080.m3u8
#EXT-X-STREAM-INF:BANDWIDTH=1800000,RESOLUTION=1280x720,CODECS="avc1.4d401f",AUDIO="aud",SUBTITLES="subs"
video_720.m3u8
"""
    parsed = ns["parse_m3u8_master"](sample_m3u8, "https://cdn.example.com/show/master.m3u8")
    assert parsed["is_master"] is True
    assert [v["quality"] for v in parsed["variants"]] == ["1080p", "720p"]
    assert parsed["variants"][0]["url"] == "https://cdn.example.com/show/video_1080.m3u8"
    assert [a["language"] for a in parsed["audio_tracks"]] == ["te", "hi"]
    assert parsed["audio_tracks"][0]["uri"] == "https://cdn.example.com/show/audio_te.m3u8"
    assert parsed["subtitles"][0]["language"] == "en"
    assert parsed["subtitles"][0]["uri"] == "https://cdn.example.com/show/sub_en.m3u8"


def test_docker_deps_and_1dm_browser_proxy():
    dockerfile = Path("Dockerfile").read_text(encoding="utf-8")
    assert "set -e" in dockerfile
    assert "import apscheduler, cbgram, cbcrypto, fastapi, uvicorn, websockets, playwright, aiohttp, uvloop, pymongo, yt_dlp; from cbgram import Client; print('LMB_DEPS_OK'" in dockerfile
    assert "playwright install --with-deps chromium" in dockerfile
    assert "DownloaderZone/Varno/releases/latest/download/varno-linux-" in dockerfile
    assert "/tmp/req-base.txt" in dockerfile
    assert "/wzvenv/bin/pip" not in dockerfile

    reqs = Path("requirements.txt").read_text(encoding="utf-8")
    assert "APScheduler>=3.10.4,<4" in reqs
    assert "cbcrypto>=0.8.4" in reqs
    assert "cbgram>=3.1.11" in reqs

    start_sh = Path("start.sh").read_text(encoding="utf-8")
    assert 'CBGRAM_MAX_CONCURRENT="${CBGRAM_MAX_CONCURRENT:-64}"' in start_sh
    assert 'CBGRAM_UPLOAD_WORKERS_BOT="${CBGRAM_UPLOAD_WORKERS_BOT:-16}"' in start_sh
    assert 'CBGRAM_DL_WORKERS_BOT="${CBGRAM_DL_WORKERS_BOT:-16}"' in start_sh
    assert 'VARNO_RPC_SECRET="${VARNO_RPC_SECRET:-' in start_sh

    compose = Path("docker-compose.yml").read_text(encoding="utf-8")
    assert "CBGRAM_MAX_CONCURRENT: ${CBGRAM_MAX_CONCURRENT:-64}" in compose
    assert "CBGRAM_UPLOAD_WORKERS_BOT: ${CBGRAM_UPLOAD_WORKERS_BOT:-16}" in compose
    assert "CBGRAM_DL_WORKERS_BOT: ${CBGRAM_DL_WORKERS_BOT:-16}" in compose
    assert "VARNO_RPC_SECRET:" in compose

    wserver = Path("web/wserver.py").read_text(encoding="utf-8")
    assert '@app.get("/api/hls/proxy")' in wserver
    assert "lmb_hls_sniff" in wserver
    assert "aiohttp.ClientTimeout" not in wserver
    assert '@app.websocket("/ws/hls/browser")' in wserver

    hls_html = Path("web/templates/hls.html").read_text(encoding="utf-8")
    assert 'id="browserFrame"' in hls_html
    assert 'id="chromiumCanvas"' in hls_html
    assert Path("bot/helper/ext_utils/hls_browser.py").is_file()
    assert "combineUrlWithReferer" in hls_html
    assert "pasteToReferer" in hls_html
    hb_src = Path("bot/helper/ext_utils/hls_browser.py").read_text(encoding="utf-8")
    assert "set_extra_http_headers" in hb_src
    assert 'goto_kwargs["referer"] = norm_ref' in hb_src
    assert "lmb_hls_sniff" in hls_html
    hls_dl_src = Path("bot/modules/hls_dl.py").read_text(encoding="utf-8")
    assert "check_msg, check_button = await pre_task_check(message)" in hls_dl_src
    assert "TUNNEL_URL_FILE" in hls_dl_src
    deploy_src = Path("deploy.vps").read_text(encoding="utf-8")
    assert 'print("[VERIFY]' in deploy_src
    assert 'print("[VERIFY] BotCommands.all_names:", hasattr(BotCommands, "all_names")' in deploy_src
    assert "/api/hls/proxy?" in hls_html


def test_encode_watermark_compress_removed():
    assert not Path("bot/helper/video_utils/en_menu.py").exists()
    assert not Path("web/templates/watermark.html").exists()
    for rel in [
        "bot/core/config_manager.py",
        "bot/modules/bot_settings.py",
        "bot/modules/users_settings.py",
        "bot/helper/listeners/task_listener.py",
        "bot/helper/common.py",
        "bot/modules/mirror_leech.py",
        "bot/modules/ytdlp.py",
        "bot/helper/ext_utils/status_utils.py",
        "bot/modules/status.py",
        "web/wserver.py",
    ]:
        src = Path(rel).read_text(encoding="utf-8")
        for forbidden in (
            "ENABLE_ENCODE",
            "ENABLE_COMPRESS",
            "ENABLE_WATERMARK",
            "enc_com_wm",
            "watermark_menu",
            "encode_menu",
            "compress_menu",
            "choose_en_qualities",
            "/app/watermark",
        ):
            assert forbidden not in src, f"{forbidden} still present in {rel}"
    assert "thumb_wm_menu" in Path("bot/modules/users_settings.py").read_text(encoding="utf-8")
    assert "THUMB_WM_TEXT" in Path("bot/helper/ext_utils/media_utils.py").read_text(encoding="utf-8")
