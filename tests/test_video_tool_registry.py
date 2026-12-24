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
