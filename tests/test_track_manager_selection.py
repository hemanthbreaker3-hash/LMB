"""Regression tests for Track Manager explicit stream selection and FFmpeg remuxing."""
import importlib.util
import json
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
MODULE_PATH = ROOT / "bot/helper/ext_utils/track_manager_utils.py"
SPEC = importlib.util.spec_from_file_location("track_manager_utils", MODULE_PATH)
MODULE = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(MODULE)
build_stream_map_args = MODULE.build_stream_map_args
is_primary_video_stream = MODULE.is_primary_video_stream
selected_track_counts = MODULE.selected_track_counts


def _tracks(indices):
    return [{"index": index} for index in indices]


def _probe_streams(path):
    raw = subprocess.check_output([
        "ffprobe", "-v", "error", "-print_format", "json", "-show_streams", str(path),
    ])
    return json.loads(raw).get("streams", [])


def test_unselected_audio_and_subtitle_streams_are_not_mapped():
    audio = _tracks([1, 2, 3])
    subs = _tracks([4, 5])
    args, audio_count, sub_count = build_stream_map_args(
        [0, 1, 2], {0, 2}, {}, audio,
        [0, 1], {1}, {}, subs,
    )
    maps = [args[i + 1] for i, value in enumerate(args[:-1]) if value == "-map"]
    assert maps == ["0:V?", "0:1", "0:3", "0:5"]
    assert audio_count == 2
    assert sub_count == 1
    assert "-dn" in args
    assert "-an" not in args
    assert "-sn" not in args


def test_empty_audio_and_subtitle_selection_disables_both_types():
    args, audio_count, sub_count = build_stream_map_args(
        [0], set(), {}, _tracks([1]),
        [0], set(), {}, _tracks([2]),
    )
    assert args == ["-map", "0:V?", "-dn", "-an", "-sn"]
    assert (audio_count, sub_count) == (0, 0)


def test_external_track_input_mapping_is_preserved():
    args, audio_count, sub_count = build_stream_map_args(
        [0, 1], {1}, {1: (2, "a:0")}, _tracks([1, 2]),
        [], set(), {}, [],
    )
    assert args == ["-map", "0:V?", "-map", "2:a:0", "-dn", "-sn"]
    assert (audio_count, sub_count) == (1, 0)


def test_expected_counts_ignore_invalid_or_unselected_positions():
    assert selected_track_counts(
        [0, 1, 2], {1, 99}, _tracks([1, 2, 3]),
        [0, 1], {0}, _tracks([4, 5]),
    ) == (1, 1)


def test_primary_video_stream_excludes_attached_pic():
    assert is_primary_video_stream({"codec_type": "video", "disposition": {"attached_pic": 0}}) is True
    assert is_primary_video_stream({"codec_type": "video", "disposition": {"attached_pic": 1}}) is False
    assert is_primary_video_stream({"codec_type": "audio"}) is False


def test_ffmpeg_real_mux_keeps_only_selected_audio(tmp_path):
    """Exercise the exact explicit-map semantics against a real MKV fixture."""
    if subprocess.run(["ffmpeg", "-version"], capture_output=True).returncode:
        return

    source = tmp_path / "source.mkv"
    output = tmp_path / "selected.mkv"
    subprocess.run([
        "ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
        "-f", "lavfi", "-i", "color=c=black:s=160x120:d=1",
        "-f", "lavfi", "-i", "sine=frequency=440:duration=1",
        "-f", "lavfi", "-i", "sine=frequency=880:duration=1",
        "-map", "0:v", "-map", "1:a", "-map", "2:a",
        "-c:v", "libx264", "-c:a", "aac", "-shortest", str(source),
    ], check=True)

    args, audio_count, sub_count = build_stream_map_args(
        [0, 1], {1}, {}, _tracks([1, 2]),
        [], set(), {}, [],
    )
    subprocess.run([
        "ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
        "-i", str(source), *args, "-c:v", "copy", "-c:a", "copy", str(output),
    ], check=True)
    streams = _probe_streams(output)
    assert sum(1 for s in streams if is_primary_video_stream(s)) == 1
    assert sum(1 for s in streams if s.get("codec_type") == "audio") == audio_count == 1
    assert sum(1 for s in streams if s.get("codec_type") == "subtitle") == sub_count == 0


def test_ffmpeg_real_mux_keeps_only_selected_audio_and_subtitle(tmp_path):
    """Verify that explicit maps remove deselected tracks of both types."""
    if subprocess.run(["ffmpeg", "-version"], capture_output=True).returncode:
        return

    source = tmp_path / "multi.mkv"
    output = tmp_path / "filtered.mkv"
    sub_a = tmp_path / "one.srt"
    sub_b = tmp_path / "two.srt"
    sub_a.write_text("1\n00:00:00,000 --> 00:00:00,800\nFirst\n", encoding="utf-8")
    sub_b.write_text("1\n00:00:00,000 --> 00:00:00,800\nSecond\n", encoding="utf-8")
    subprocess.run([
        "ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
        "-f", "lavfi", "-i", "color=c=black:s=160x120:d=1",
        "-f", "lavfi", "-i", "sine=frequency=440:duration=1",
        "-f", "lavfi", "-i", "sine=frequency=880:duration=1",
        "-i", str(sub_a), "-i", str(sub_b),
        "-map", "0:v", "-map", "1:a", "-map", "2:a",
        "-map", "3:s", "-map", "4:s", "-c:v", "libx264",
        "-c:a", "aac", "-c:s", "srt", "-shortest", str(source),
    ], check=True)

    args, audio_count, sub_count = build_stream_map_args(
        [0, 1], {0}, {}, _tracks([1, 2]),
        [0, 1], {1}, {}, _tracks([3, 4]),
    )
    subprocess.run([
        "ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
        "-i", str(source), *args, "-c:v", "copy", "-c:a", "copy",
        "-c:s", "copy", str(output),
    ], check=True)
    streams = _probe_streams(output)
    assert sum(1 for s in streams if is_primary_video_stream(s)) == 1
    assert sum(1 for s in streams if s.get("codec_type") == "audio") == audio_count == 1
    assert sum(1 for s in streams if s.get("codec_type") == "subtitle") == sub_count == 1


def test_ffmpeg_mp4_mov_text_and_attached_pic_removal(tmp_path):
    """MP4 with mov_text subtitle and attached_pic cover art must drop unselected audio cleanly."""
    if subprocess.run(["ffmpeg", "-version"], capture_output=True).returncode:
        return

    sub = tmp_path / "s.srt"
    sub.write_text("1\n00:00:00,000 --> 00:00:00,800\nHello\n", encoding="utf-8")
    cover = tmp_path / "cover.jpg"
    subprocess.run([
        "ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
        "-f", "lavfi", "-i", "color=c=red:s=64x64:d=1", "-frames:v", "1", str(cover),
    ], check=True)
    mp4 = tmp_path / "source.mp4"
    subprocess.run([
        "ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
        "-f", "lavfi", "-i", "color=c=black:s=160x120:d=1",
        "-f", "lavfi", "-i", "sine=frequency=440:duration=1",
        "-f", "lavfi", "-i", "sine=frequency=880:duration=1",
        "-i", str(sub), "-i", str(cover),
        "-map", "0:v", "-map", "1:a", "-map", "2:a", "-map", "3:s", "-map", "4:v",
        "-c:v:0", "libx264", "-c:v:1", "copy", "-c:a", "aac", "-c:s", "mov_text",
        "-disposition:v:1", "attached_pic", "-shortest", str(mp4),
    ], check=True)

    # Native MP4 output keeping only audio #0 and mov_text sub #0
    args, audio_count, sub_count = build_stream_map_args(
        [0, 1], {0}, {}, _tracks([1, 2]),
        [0], {0}, {}, _tracks([3]),
    )
    out_mp4 = tmp_path / "out.mp4"
    subprocess.run([
        "ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
        "-i", str(mp4), *args, "-c:v", "copy", "-c:s:0", "copy", "-c:a:0", "copy",
        "-movflags", "+faststart", str(out_mp4),
    ], check=True)
    streams_mp4 = _probe_streams(out_mp4)
    assert sum(1 for s in streams_mp4 if is_primary_video_stream(s)) == 1
    assert sum(1 for s in streams_mp4 if s.get("codec_type") == "audio") == audio_count == 1
    assert sum(1 for s in streams_mp4 if s.get("codec_type") == "subtitle") == sub_count == 1

    # MKV fallback transcoding mov_text -> srt while keeping only audio #1
    args2, audio_count2, sub_count2 = build_stream_map_args(
        [0, 1], {1}, {}, _tracks([1, 2]),
        [0], {0}, {}, _tracks([3]),
    )
    out_mkv = tmp_path / "out.mkv"
    subprocess.run([
        "ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
        "-i", str(mp4), *args2, "-c:v", "copy", "-c:s:0", "srt", "-c:a:0", "copy",
        str(out_mkv),
    ], check=True)
    streams_mkv = _probe_streams(out_mkv)
    assert sum(1 for s in streams_mkv if is_primary_video_stream(s)) == 1
    assert sum(1 for s in streams_mkv if s.get("codec_type") == "audio") == audio_count2 == 1
    assert sum(1 for s in streams_mkv if s.get("codec_type") == "subtitle") == sub_count2 == 1
