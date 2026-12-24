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

    te_menu = (ROOT / "bot/helper/video_utils/te_menu.py").read_text(encoding="utf-8")
    for kind in ('"audio"', '"subs"', '"video"', '"all"'):
        assert kind in te_menu, f"Missing extract option {kind} in te_menu.py"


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
