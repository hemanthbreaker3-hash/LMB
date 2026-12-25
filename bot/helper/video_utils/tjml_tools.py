"""Lossless FFmpeg Video Tools ported cleanly from TJML-X-wzgram for LMB.

Provides fast stream-copy (-c copy) implementations for:
- Video + Audio, Video + Subtitle, Video + Audio + Sub
- Extract (audio / subs / video / all)
- Trim (hh:mm:ss-hh:mm:ss, seconds, start-only, or multi-range)
- Screenshots (3 / 5 / 10 evenly spaced JPEG frames)
- Convert (mkv / mp4 container remux with fallback, or mp3 / m4a audio extract)
- Remove Stream (subs / extra audio / attachments)
- Strip Metadata, Chapters, Default Audio, Audio/Subtitle Sync, Audio Split, Translate Subtitles
"""
from __future__ import annotations

from asyncio import create_subprocess_exec
from asyncio.subprocess import PIPE
from json import loads
from os import path as ospath, walk
import re
from contextlib import suppress
from re import split as re_split, sub as re_sub

from aiofiles.os import makedirs, path as aiopath, remove as aioremove, rename as aiorename
from aioshutil import move

from bot import LOGGER
from bot.core.config_manager import BinConfig
from bot.helper.ext_utils.bot_utils import sync_to_async
from bot.helper.ext_utils.media_utils import get_document_type, get_media_info

FFMPEG_BIN = BinConfig.FFMPEG_NAME or "ffmpeg"
SUB_EXTS = (".srt", ".ass", ".ssa", ".vtt", ".sub")
AUDIO_EXT = {
    "aac": "m4a",
    "mp3": "mp3",
    "ac3": "ac3",
    "eac3": "eac3",
    "opus": "opus",
    "flac": "flac",
    "dts": "dts",
    "vorbis": "ogg",
    "truehd": "thd",
}
SUB_EXT = {"subrip": "srt", "ass": "ass", "ssa": "ass", "webvtt": "vtt"}
AUDIO_CODECS = {
    "mp3": ["-c:a", "libmp3lame", "-q:a", "2"],
    "m4a": ["-c:a", "aac", "-b:a", "192k"],
    "aac": ["-c:a", "aac", "-b:a", "192k"],
    "opus": ["-c:a", "libopus", "-b:a", "128k"],
    "ogg": ["-c:a", "libvorbis", "-q:a", "5"],
    "flac": ["-c:a", "flac"],
    "wav": ["-c:a", "pcm_s16le"],
}


def _is_cancelled(listener) -> bool:
    return bool(
        getattr(listener, "is_cancelled", False)
        or getattr(listener, "subproc", None) == "cancelled"
        or getattr(listener, "suproc", None) == "cancelled"
    )


async def _run_ff(listener, cmd: list[str]) -> bool:
    proc = await create_subprocess_exec(
        FFMPEG_BIN,
        "-hide_banner",
        "-loglevel",
        "error",
        "-y",
        *cmd,
        stdout=PIPE,
        stderr=PIPE,
    )
    listener.subproc = proc
    _, stderr = await proc.communicate()
    code = proc.returncode
    if code != 0 and not _is_cancelled(listener):
        LOGGER.error("FFmpeg error: %s", stderr.decode(errors="ignore").strip())
    return code == 0


async def _media_kind(f_path: str) -> str | None:
    is_video, is_audio, _ = await get_document_type(f_path)
    if is_video:
        return "video"
    if is_audio:
        return "audio"
    return None


async def _files(path: str) -> list[str]:
    if await aiopath.isfile(path):
        return [path]
    files = []
    for dirpath, _, fnames in await sync_to_async(walk, path):
        files.extend(ospath.join(dirpath, f) for f in sorted(fnames))
    return files


async def _videos(path: str) -> list[str]:
    return [f for f in await _files(path) if await _media_kind(f) == "video"]


async def _probe(f_path: str) -> list[dict]:
    proc = await create_subprocess_exec(
        "ffprobe",
        "-v",
        "error",
        "-print_format",
        "json",
        "-show_streams",
        f_path,
        stdout=PIPE,
        stderr=PIPE,
    )
    out, _ = await proc.communicate()
    try:
        return loads(out.decode()).get("streams", [])
    except Exception:
        return []


async def _duration(f_path: str) -> float:
    proc = await create_subprocess_exec(
        "ffprobe",
        "-v",
        "error",
        "-show_entries",
        "format=duration",
        "-of",
        "default=nw=1:nk=1",
        f_path,
        stdout=PIPE,
        stderr=PIPE,
    )
    out, _ = await proc.communicate()
    try:
        return float(out.decode().strip())
    except Exception:
        return 0.0


async def _replace(listener, src: str, out: str, cmd: list[str]) -> str | bool:
    """Run ffmpeg into out, then replace src with out. Returns final path or False."""
    if not await _run_ff(listener, cmd):
        if await aiopath.exists(out):
            await aioremove(out)
        return False
    if await aiopath.exists(src) and ospath.abspath(src) != ospath.abspath(out):
        await aioremove(src)
    final = ospath.splitext(src)[0] + ospath.splitext(out)[1]
    if ospath.abspath(out) != ospath.abspath(final):
        await aiorename(out, final)
    return final


async def mux_extra(listener, path: str, kind: str, output_name: str = "") -> str:
    """Exact TJML-X Video + Audio / Video + Subtitle stream-copy muxer.

    Adds loose audio or subtitle files into the main video with -c copy,
    using mov_text for MP4 subtitles and falling back to MKV if MP4 cannot
    hold the stream codecs. Returns the muxed file path when single-output.
    """
    files = await _files(path)
    videos = [f for f in files if await _media_kind(f) == "video"]
    if not videos:
        return path
    if kind == "audio":
        extras = [f for f in files if f not in videos and await _media_kind(f) == "audio"]
    else:
        extras = [f for f in files if f.lower().endswith(SUB_EXTS)]
    if not extras:
        return path

    video = videos[0]
    base, ext = ospath.splitext(video)
    cmd = ["-i", video]
    for e in extras:
        cmd += ["-i", e]
    cmd += ["-map", "0"]
    for i in range(1, len(extras) + 1):
        cmd += ["-map", f"{i}:{'a' if kind == 'audio' else 's'}"]
    cmd += ["-c", "copy"]
    if kind == "subs" and ext.lower() in (".mp4", ".m4v", ".mov"):
        cmd += ["-c:s", "mov_text"]

    done = await _replace(listener, video, f"{base}.vt{ext}", cmd + [f"{base}.vt{ext}"])
    if not done and ext.lower() != ".mkv" and not _is_cancelled(listener):
        # mp4 can't hold every codec, mkv can
        retry_cmd = []
        skip_next = False
        for tok in cmd:
            if skip_next:
                skip_next = False
                continue
            if tok == "-c:s":
                skip_next = True
                continue
            retry_cmd.append(tok)
        done = await _replace(listener, video, f"{base}.vt.mkv", retry_cmd + [f"{base}.vt.mkv"])

    if done:
        for e in extras:
            if await aiopath.exists(e):
                await aioremove(e)
        if output_name:
            final_ext = ospath.splitext(done)[1]
            clean_name = ospath.basename(output_name.strip().replace("/", "_"))
            if clean_name and not ospath.splitext(clean_name)[1]:
                clean_name += final_ext
            if clean_name:
                renamed = ospath.join(ospath.dirname(done), clean_name)
                if ospath.abspath(renamed) != ospath.abspath(done):
                    await aiorename(done, renamed)
                    done = renamed
        if len(videos) == 1:
            return done
    return path


async def mux_all(listener, path: str, output_name: str = "") -> str:
    """Video + Audio + Subtitle: mux loose audio first, then loose subtitles."""
    aud_res = await mux_extra(listener, path, "audio")
    if _is_cancelled(listener):
        return ""
    sub_res = await mux_extra(listener, path, "subs", output_name=output_name)
    if _is_cancelled(listener):
        return ""
    if sub_res and await aiopath.isfile(sub_res):
        return sub_res
    if aud_res and await aiopath.isfile(aud_res):
        return aud_res
    return path


async def extract_streams(listener, path: str, kinds: list[str] | tuple[str, ...]) -> str:
    """Exact TJML-X lossless stream extraction (audio / subs / video / all)."""
    kinds_set = set(kinds or ["all"])
    single = await aiopath.isfile(path)
    work_path = path
    if single:
        base = ospath.splitext(path)[0]
        folder = base if not await aiopath.exists(base) else f"{base}_extracted"
        await makedirs(folder, exist_ok=True)
        moved = ospath.join(folder, ospath.basename(path))
        await move(path, moved)
        work_path = folder

    for video in await _videos(work_path):
        if _is_cancelled(listener):
            return ""
        base, ext = ospath.splitext(video)
        streams = await _probe(video)
        done = False
        for st in streams:
            ctype, codec, idx = st.get("codec_type"), st.get("codec_name", ""), st["index"]
            lang = (st.get("tags") or {}).get("language", "")
            tag = f".{lang}" if lang else ""
            if ctype == "audio" and ("audio" in kinds_set or "all" in kinds_set):
                out = f"{base}.{idx}{tag}.{AUDIO_EXT.get(codec, 'mka')}"
                done |= await _run_ff(listener, ["-i", video, "-map", f"0:{idx}", "-c", "copy", out])
            elif ctype == "subtitle" and ("subs" in kinds_set or "all" in kinds_set):
                sext = SUB_EXT.get(codec, "srt" if codec == "mov_text" else "mks")
                sc = "srt" if codec == "mov_text" else "copy"
                out = f"{base}.{idx}{tag}.{sext}"
                done |= await _run_ff(listener, ["-i", video, "-map", f"0:{idx}", "-c", sc, out])
        if "video" in kinds_set or "all" in kinds_set:
            out = f"{base}.video{ext}"
            done |= await _run_ff(listener, ["-i", video, "-map", "0:V?", "-an", "-sn", "-dn", "-c", "copy", out])
        if done and await aiopath.exists(video):
            await aioremove(video)
    return work_path


async def remove_streams(listener, path: str, kinds: list[str] | tuple[str, ...]) -> str:
    """Exact TJML-X lossless Remove Stream (subs / audio / attach)."""
    kinds_set = set(kinds or [])
    if not kinds_set:
        return path
    single = await aiopath.isfile(path)
    for video in await _videos(path):
        if _is_cancelled(listener):
            return ""
        base, ext = ospath.splitext(video)
        cmd = ["-i", video, "-map", "0"]
        if "subs" in kinds_set:
            cmd += ["-map", "-0:s"]
        if "audio" in kinds_set:
            cmd += ["-map", "-0:a", "-map", "0:a:0?"]
        if "attach" in kinds_set:
            cmd += ["-map", "-0:t"]
        out = f"{base}.vt{ext}"
        res = await _replace(listener, video, out, cmd + ["-c", "copy", out])
        if single and res:
            return res
    return path


_TRIM_TIME_TOK = r"(?:\d{1,2}:\d{2}:\d{2}(?:\.\d+)?|\d{1,2}:\d{2}(?:\.\d+)?|\d+(?:\.\d+)?)"


def parse_trim_ranges(raw: str) -> list[tuple[str, str]]:
    """Parse single or comma-separated trim ranges using the exact -vt Trim syntax.

    Accepted formats:
      - Range: 00:01:30-00:05:00, 01:30-05:00, 90-300
      - Start only (to end): 00:10:00, 60
      - Multiple comma-separated: 00:01:00-00:02:30,00:05:00-00:06:15
    """
    if not raw or not isinstance(raw, str):
        return []
    cleaned = raw.strip().replace("\u2013", "-").replace("\u2014", "-")
    ranges: list[tuple[str, str]] = []
    for chunk in cleaned.split(","):
        chunk = chunk.strip()
        if not chunk:
            continue
        m_pair = re.match(rf"^({_TRIM_TIME_TOK})\s*[- ]\s*({_TRIM_TIME_TOK})$", chunk)
        m_single = re.match(rf"^({_TRIM_TIME_TOK})$", chunk)
        if m_pair:
            ranges.append((m_pair.group(1), m_pair.group(2)))
        elif m_single:
            ranges.append((m_single.group(1), ""))
        else:
            return []
    return ranges


def _trim_map_args(ext: str) -> list[str]:
    low = (ext or "").lower()
    args = ["-map", "0:V?", "-map", "0:a?", "-map", "0:s?"]
    if low in (".mkv", ".mka"):
        args.extend(["-map", "0:t?"])
    args.append("-dn")
    return args


async def trim_videos(listener, path: str, start: str, end: str = "", trim_ranges: list | None = None) -> str:
    """Exact TJML-X lossless keyframe trim (single, start-only, seconds, or multi-range)."""
    single = await aiopath.isfile(path)
    ranges = list(trim_ranges or [])
    if not ranges and start:
        ranges = [(start, end or "")]
    if not ranges:
        return path

    if len(ranges) == 1:
        s_val, e_val = ranges[0]
        for video in await _videos(path):
            if _is_cancelled(listener):
                return ""
            base, ext = ospath.splitext(video)
            out = f"{base}.vt{ext}"
            cmd = ["-ss", str(s_val)] + (["-to", str(e_val)] if e_val else []) + ["-i", video]
            res = await _replace(
                listener,
                video,
                out,
                cmd + _trim_map_args(ext) + ["-c", "copy", "-avoid_negative_ts", "make_zero", out],
            )
            if single and res:
                return res
        return path

    # Multi-range trim: output separate clips in a clean folder and remove source
    work_path = path
    if single:
        base = ospath.splitext(path)[0]
        folder = base if not await aiopath.exists(base) else f"{base}_trimmed"
        await makedirs(folder, exist_ok=True)
        moved = ospath.join(folder, ospath.basename(path))
        await move(path, moved)
        work_path = folder

    for video in await _videos(work_path):
        base, ext = ospath.splitext(video)
        any_ok = False
        for idx, (s_val, e_val) in enumerate(ranges, 1):
            if _is_cancelled(listener):
                return ""
            out = f"{base}.part{idx:02d}{ext}"
            cmd = ["-ss", str(s_val)] + (["-to", str(e_val)] if e_val else []) + ["-i", video]
            ok = await _run_ff(
                listener,
                cmd + _trim_map_args(ext) + ["-c", "copy", "-avoid_negative_ts", "make_zero", out],
            )
            if ok and await aiopath.exists(out) and await aiopath.getsize(out) > 0:
                any_ok = True
            elif await aiopath.exists(out):
                with suppress(Exception):
                    await aioremove(out)
        if any_ok and await aiopath.exists(video):
            await aioremove(video)
    return work_path


async def make_screenshots(listener, path: str, ss_count: int = 5, sample_secs: int = 0) -> str:
    """Exact TJML-X Screenshots (and optional SAMPLE.<name>) next to every video."""
    single = await aiopath.isfile(path)
    if single:
        videos = [path] if await _media_kind(path) == "video" else []
    else:
        videos = []
        for dirpath, _, fnames in await sync_to_async(walk, path):
            for f in sorted(fnames):
                f_path = ospath.join(dirpath, f)
                if not f.startswith("SAMPLE.") and await _media_kind(f_path) == "video":
                    videos.append(f_path)
    if not videos:
        return path

    if single:
        base = ospath.splitext(path)[0]
        folder = base if not await aiopath.exists(base) else f"{base}_extras"
        await makedirs(folder, exist_ok=True)
        new_file = ospath.join(folder, ospath.basename(path))
        await move(path, new_file)
        videos, path = [new_file], folder

    for video in videos:
        if _is_cancelled(listener):
            return ""
        duration = (await get_media_info(video))[0] or await _duration(video) or 0
        if duration <= 0:
            continue
        vdir, vname = ospath.split(video)
        vbase = ospath.splitext(vname)[0]
        if sample_secs:
            secs = min(sample_secs, duration)
            start = max(0, duration / 2 - secs / 2)
            await _run_ff(
                listener,
                [
                    "-ss", f"{start:.2f}", "-i", video, "-t", f"{secs:.2f}",
                    "-map", "0:v:0", "-map", "0:a:0?", "-c", "copy",
                    "-avoid_negative_ts", "make_zero",
                    ospath.join(vdir, f"SAMPLE.{vname}"),
                ],
            )
        for no in range(1, (ss_count or 0) + 1):
            if _is_cancelled(listener):
                return ""
            stamp = duration * no / (ss_count + 1)
            await _run_ff(
                listener,
                [
                    "-ss", f"{stamp:.2f}", "-i", video, "-frames:v", "1",
                    "-q:v", "2", ospath.join(vdir, f"{vbase}.SS{no:02}.jpg"),
                ],
            )
    return path


async def extract_audio_file(listener, f_path: str, ext: str = "mp3") -> tuple[bool, str]:
    """Exact TJML-X fast audio extraction from a video file."""
    ext = (ext or "mp3").lower().lstrip(".")
    output = f"{ospath.splitext(f_path)[0]}.{ext}"
    base_cmd = ["-i", f_path, "-map", "0:a:0", "-vn", "-sn", "-dn", "-map_metadata", "0"]
    LOGGER.info("Extracting audio: %s -> %s", f_path, ext)
    done = False
    if ext not in ("mp3", "flac", "wav"):
        done = await _run_ff(listener, [*base_cmd, "-c:a", "copy", output])
    if not done and not _is_cancelled(listener):
        done = await _run_ff(listener, [*base_cmd, *AUDIO_CODECS.get(ext, []), output])
    return done, output


async def convert_media_vt(listener, path: str, target: str) -> str:
    """Exact TJML-X Convert To (mkv / mp4 / mp3 / m4a / aac / opus / flac / wav)."""
    target = (target or "").lower().lstrip(".")
    if not target:
        return path
    is_audio_target = target in ("mp3", "m4a", "aac", "opus", "ogg", "flac", "wav")
    single = await aiopath.isfile(path)
    files = [path] if single else await _files(path)

    for f_path in files:
        if _is_cancelled(listener):
            return ""
        kind = await _media_kind(f_path)
        base = ospath.splitext(f_path)[0]
        if kind == "video" and is_audio_target:
            done, output = await extract_audio_file(listener, f_path, target)
        elif kind == "video" and not f_path.lower().endswith(f".{target}"):
            output = f"{base}.{target}"
            LOGGER.info("Converting video: %s -> %s", f_path, target)
            done = await _run_ff(listener, ["-i", f_path, "-map", "0", "-c", "copy", output])
            if not done and not _is_cancelled(listener):
                sub_codec = {"mp4": "mov_text", "mkv": "srt"}.get(target, "copy")
                done = await _run_ff(
                    listener,
                    ["-i", f_path, "-map", "0", "-c:v", "libx264", "-preset", "veryfast", "-c:a", "aac", "-c:s", sub_codec, output],
                )
        elif kind == "audio" and is_audio_target and not f_path.lower().endswith(f".{target}"):
            output = f"{base}.{target}"
            LOGGER.info("Converting audio: %s -> %s", f_path, target)
            done = await _run_ff(listener, ["-i", f_path, *AUDIO_CODECS.get(target, []), output])
            if not done and not _is_cancelled(listener):
                done = await _run_ff(listener, ["-i", f_path, "-vn", *AUDIO_CODECS.get(target, []), output])
        else:
            continue

        if _is_cancelled(listener):
            return ""
        if done:
            if await aiopath.exists(f_path) and ospath.abspath(f_path) != ospath.abspath(output):
                await aioremove(f_path)
            if single:
                return output
        elif await aiopath.exists(output):
            await aioremove(output)
    return path


async def strip_metadata(listener, path: str) -> str:
    """Exact TJML-X Strip Metadata: removes global tags & stream titles, keeps languages."""
    single = await aiopath.isfile(path)
    for video in await _videos(path):
        if _is_cancelled(listener):
            return ""
        base, ext = ospath.splitext(video)
        out = f"{base}.vt{ext}"
        res = await _replace(
            listener,
            video,
            out,
            [
                "-i", video, "-map", "0", "-map_metadata:g", "-1",
                "-metadata:s", "title=", "-metadata:s", "handler_name=",
                "-c", "copy", out,
            ],
        )
        if single and res:
            return res
    return path


async def shift_streams(listener, path: str, kind: str, secs: str | float) -> str:
    """Exact TJML-X lossless Audio Sync ('a') / Subtitle Sync ('s') shift."""
    single = await aiopath.isfile(path)
    for video in await _videos(path):
        if _is_cancelled(listener):
            return ""
        base, ext = ospath.splitext(video)
        out = f"{base}.vt{ext}"
        cmd = ["-i", video, "-itsoffset", str(secs), "-i", video, "-map", "0:v?"]
        cmd += ["-map", "1:a", "-map", "0:s?"] if kind == "a" else ["-map", "0:a?", "-map", "1:s"]
        cmd += ["-map", "0:t?", "-map_metadata", "0", "-map_chapters", "0", "-c", "copy", out]
        res = await _replace(listener, video, out, cmd)
        if single and res:
            return res
    return path


async def set_chapters(listener, path: str, mode: str) -> str:
    """Exact TJML-X Chapters: remove all, or add one every N minutes."""
    single = await aiopath.isfile(path)
    for video in await _videos(path):
        if _is_cancelled(listener):
            return ""
        base, ext = ospath.splitext(video)
        out = f"{base}.vt{ext}"
        if mode == "remove":
            res = await _replace(
                listener, video, out,
                ["-i", video, "-map", "0", "-map_chapters", "-1", "-c", "copy", out],
            )
            if single and res:
                return res
            continue
        total = int(await _duration(video) * 1000)
        step = int(mode) * 60000
        if total <= 0 or step <= 0:
            continue
        lines, no, start = [";FFMETADATA1"], 1, 0
        while start < total:
            end = min(start + step, total)
            lines += ["[CHAPTER]", "TIMEBASE=1/1000", f"START={start}", f"END={end}", f"title=Chapter {no}"]
            no, start = no + 1, end
        meta = f"{base}.vt_chapters.txt"
        with open(meta, "w", encoding="utf-8") as f:
            f.write("\n".join(lines) + "\n")
        res = await _replace(
            listener, video, out,
            ["-i", video, "-i", meta, "-map", "0", "-map_metadata", "0", "-map_chapters", "1", "-c", "copy", out],
        )
        if await aiopath.exists(meta):
            await aioremove(meta)
        if single and res:
            return res
    return path


async def default_audio(listener, path: str, want: str) -> str:
    """Exact TJML-X Default Audio: set track number or language code as first & default."""
    want = str(want).lower().strip()
    single = await aiopath.isfile(path)
    for video in await _videos(path):
        if _is_cancelled(listener):
            return ""
        audio = [st for st in await _probe(video) if st.get("codec_type") == "audio"]
        pick = -1
        if want.isdigit():
            if 1 <= int(want) <= len(audio):
                pick = int(want) - 1
        else:
            for i, st in enumerate(audio):
                lang = ((st.get("tags") or {}).get("language") or "").lower()
                if lang and (lang == want or lang.startswith(want) or want.startswith(lang)):
                    pick = i
                    break
        if pick < 0:
            continue
        base, ext = ospath.splitext(video)
        out = f"{base}.vt{ext}"
        cmd = ["-i", video, "-map", "0:v?", "-map", f"0:a:{pick}"]
        cmd += sum((["-map", f"0:a:{i}"] for i in range(len(audio)) if i != pick), [])
        cmd += [
            "-map", "0:s?", "-map", "0:t?", "-map_metadata", "0", "-map_chapters", "0",
            "-c", "copy", "-disposition:a:0", "default",
        ]
        cmd += sum(([f"-disposition:a:{i}", "0"] for i in range(1, len(audio))), [])
        res = await _replace(listener, video, out, cmd + [out])
        if single and res:
            return res
    return path


async def _google_translate(session, text: str, lang: str) -> str | None:
    for host in ("translate.googleapis.com", "translate.google.com"):
        url = f"https://{host}/translate_a/single?client=gtx&sl=auto&dt=t&tl={lang}"
        try:
            async with session.post(url, data={"q": text}, timeout=40) as resp:
                if resp.status != 200:
                    continue
                data = loads(await resp.text())
                return "".join(seg[0] for seg in data[0] if seg and seg[0])
        except Exception:
            continue
    try:
        url = f"https://clients5.google.com/translate_a/t?client=dict-chrome-ex&sl=auto&tl={lang}"
        async with session.post(url, data={"q": text}, timeout=40) as resp:
            data = loads(await resp.text())
            first = data[0]
            return first if isinstance(first, str) else first[0]
    except Exception:
        return None


async def _translate_srt(src: str, dst: str, lang: str) -> bool:
    from aiohttp import ClientSession

    with open(src, encoding="utf-8", errors="ignore") as f:
        body = f.read().lstrip("\ufeff").replace("\r\n", "\n").strip()
    cues = []
    for block in re_split(r"\n{2,}", body):
        lines = block.split("\n")
        i = next((n for n, line in enumerate(lines) if "-->" in line), None)
        if i is not None:
            cues.append(("\n".join(lines[: i + 1]), "\n".join(lines[i + 1 :])))
    if not cues:
        return False
    sep = " ⏎ "
    out = [c[1] for c in cues]
    async with ClientSession() as session:
        start = 0
        while start < len(cues):
            end, size = start, 0
            while end < len(cues) and size < 3500:
                size += len(cues[end][1]) + 1
                end += 1
            lines = [c[1].strip().replace("\n", sep) for c in cues[start:end]]
            res = await _google_translate(session, "\n".join(lines), lang)
            got = res.rstrip("\n").split("\n") if res else []
            if len(got) == end - start:
                out[start:end] = got
            else:
                for i in range(start, end):
                    t = await _google_translate(session, lines[i - start], lang)
                    out[i] = (t or lines[i - start]).replace("\n", " ")
            start = end
    with open(dst, "w", encoding="utf-8") as f:
        for (head, _), text in zip(cues, out):
            text = re_sub(r"\s*⏎\s*", "\n", text.strip())
            f.write(f"{head}\n{text}\n\n")
    return True


async def translate_subs(listener, path: str, lang: str) -> str:
    """Exact TJML-X Translate Subtitles (.srt next to file, or new embedded track in video)."""
    srts = [f for f in await _files(path) if f.lower().endswith(".srt")]
    if srts:
        for f in srts:
            await _translate_srt(f, f"{ospath.splitext(f)[0]}.{lang}.srt", lang)
        return path
    single = await aiopath.isfile(path)
    for video in await _videos(path):
        if _is_cancelled(listener):
            return ""
        streams = await _probe(video)
        text_sub = next(
            (
                st["index"]
                for st in streams
                if st.get("codec_type") == "subtitle"
                and st.get("codec_name") in ("subrip", "ass", "ssa", "mov_text", "webvtt", "text")
            ),
            None,
        )
        if text_sub is None:
            continue
        base, ext = ospath.splitext(video)
        src, dst = f"{base}.vt_src.srt", f"{base}.vt_tr.srt"
        if not await _run_ff(listener, ["-i", video, "-map", f"0:{text_sub}", "-c:s", "srt", src]):
            continue
        res = False
        if await _translate_srt(src, dst, lang):
            n = sum(1 for st in streams if st.get("codec_type") == "subtitle")
            codec = "mov_text" if ext.lower() == ".mp4" else "srt"
            out = f"{base}.vt{ext}"
            cmd = [
                "-i", video, "-i", dst, "-map", "0", "-map", "1:0", "-c", "copy",
                f"-c:s:{n}", codec,
                f"-metadata:s:s:{n}", f"language={lang}",
                f"-metadata:s:s:{n}", f"title=Translated ({lang})",
            ]
            res = await _replace(listener, video, out, cmd + [out])
            if not res and ext.lower() != ".mkv":
                cmd[cmd.index(codec)] = "srt"
                res = await _replace(listener, video, f"{base}.vt.mkv", cmd + [f"{base}.vt.mkv"])
        for f in (src, dst):
            if await aiopath.exists(f):
                await aioremove(f)
        if single and res:
            return res
    return path
