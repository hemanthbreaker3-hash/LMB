"""Additional utility commands ported from TJML-X-wzgram and RED-main for LMB:
- /mediainfo (/mi): MediaInfo / ffprobe report for replied media or direct URL
- /speedtest (/spt): Server internet speedtest
- /hash: Compute MD5, SHA1, SHA224, SHA256, SHA384, SHA512 for replied Telegram file
- /info: Inspect Telegram user/chat metadata
- /purge: Bulk-delete messages from replied message to current (owner/sudo)
- /wayback (/wb): Save URL snapshot on Wayback Machine
- /anilist (/ani): Search anime on AniList GraphQL API
- /imdb: Search movies & TV shows on IMDb
"""
from __future__ import annotations

from hashlib import md5, sha1, sha224, sha256, sha384, sha512
from html import escape
from json import loads
from os import path as ospath
from re import sub as re_sub
from shutil import which
from tempfile import mkdtemp
from time import time
from urllib.parse import quote

from aiofiles.os import path as aiopath, remove as aioremove
from aiohttp import ClientSession, ClientTimeout

from .. import LOGGER
from ..helper.ext_utils.bot_utils import cmd_exec, new_task, sync_to_async
from ..helper.ext_utils.files_utils import clean_target
from ..helper.ext_utils.links_utils import is_url
from ..helper.ext_utils.status_utils import get_readable_file_size, get_readable_time
from ..helper.telegram_helper.message_utils import (
    delete_message,
    edit_message,
    send_file,
    send_message,
)


def _get_media_obj(msg):
    if not msg:
        return None
    for attr in ("video", "document", "audio", "voice", "animation", "video_note", "photo"):
        val = getattr(msg, attr, None)
        if val:
            return val
    return None


async def _format_ffprobe(target: str) -> str:
    stdout, stderr, code = await cmd_exec(
        [
            "ffprobe",
            "-hide_banner",
            "-loglevel",
            "error",
            "-print_format",
            "json",
            "-show_format",
            "-show_streams",
            target,
        ]
    )
    if code != 0 or not stdout:
        return f"Failed to inspect media: {stderr.strip() or 'unknown error'}"
    data = loads(stdout)
    fmt = data.get("format") or {}
    streams = data.get("streams") or []
    lines = ["=== GENERAL ==="]
    if fmt.get("format_long_name"):
        lines.append(f"Format       : {fmt['format_long_name']}")
    if fmt.get("size"):
        lines.append(f"File size    : {get_readable_file_size(int(fmt['size']))}")
    if fmt.get("duration"):
        lines.append(f"Duration     : {get_readable_time(float(fmt['duration']))}")
    if fmt.get("bit_rate"):
        lines.append(f"Bit rate     : {int(fmt['bit_rate']) // 1000} kb/s")

    for st in streams:
        ctype = st.get("codec_type", "unknown").upper()
        codec = st.get("codec_name", "?")
        tags = st.get("tags") or {}
        lang = tags.get("language", "")
        title = tags.get("title", "")
        idx = st.get("index", 0)
        lines.append(f"\n=== {ctype} #{idx} ===")
        lines.append(f"Codec        : {codec}")
        if ctype == "VIDEO":
            w, h = st.get("width"), st.get("height")
            if w and h:
                lines.append(f"Resolution   : {w}x{h}")
            if st.get("r_frame_rate"):
                lines.append(f"Frame rate   : {st['r_frame_rate']}")
            if st.get("pix_fmt"):
                lines.append(f"Pixel format : {st['pix_fmt']}")
        elif ctype == "AUDIO":
            if st.get("channels"):
                lines.append(f"Channels     : {st['channels']} ({st.get('channel_layout', '')})")
            if st.get("sample_rate"):
                lines.append(f"Sample rate  : {st['sample_rate']} Hz")
            if st.get("bit_rate"):
                lines.append(f"Bit rate     : {int(st['bit_rate']) // 1000} kb/s")
        if lang:
            lines.append(f"Language     : {lang}")
        if title:
            lines.append(f"Title        : {title}")
    return "\n".join(lines)


@new_task
async def mediainfo_cmd(client, message):
    reply = message.reply_to_message
    parts = (message.text or "").split(maxsplit=1)
    url = parts[1].strip() if len(parts) > 1 else ""
    if not url and reply and (reply.text or reply.caption):
        cand = (reply.text or reply.caption).strip().split()[0]
        if is_url(cand):
            url = cand
    media = _get_media_obj(reply)
    if not url and not media:
        await send_message(
            message,
            "<b>ℹ️ MediaInfo Usage</b>\n<blockquote>Reply to a media file or pass a direct media URL:\n<code>/mediainfo https://example.com/video.mkv</code></blockquote>",
        )
        return

    status_msg = await send_message(message, "🔍 <i>Analyzing media info...</i>")
    tmp_dir = mkdtemp(prefix="lmb_mi_")
    target = url
    try:
        if media and not url:
            fname = getattr(media, "file_name", None) or f"media_{reply.id}"
            target = ospath.join(tmp_dir, fname)
            # Download up to 10 MB slice for fast header inspection when possible
            fsize = getattr(media, "file_size", 0) or 0
            if fsize > 12 * 1024 * 1024 and hasattr(client, "stream_media"):
                written = 0
                with open(target, "wb") as fp:
                    async for chunk in client.stream_media(reply, limit=10):
                        fp.write(chunk)
                        written += len(chunk)
                        if written >= 10 * 1024 * 1024:
                            break
            else:
                target = await reply.download(file_name=target)

        report = ""
        if which("mediainfo"):
            stdout, _, code = await cmd_exec(["mediainfo", target])
            if code == 0 and stdout.strip():
                report = stdout.strip()
        if not report:
            report = await _format_ffprobe(target)

        if len(report) > 3600:
            txt_path = ospath.join(tmp_dir, "mediainfo.txt")
            with open(txt_path, "w", encoding="utf-8") as fp:
                fp.write(report)
            await send_file(message, txt_path, caption="📄 <b>MediaInfo Report</b>")
            await delete_message(status_msg)
        else:
            await edit_message(
                status_msg,
                f"<b>📊 MediaInfo Report</b>\n<pre>{escape(report)}</pre>",
            )
    except Exception as exc:
        LOGGER.error("MediaInfo failed: %s", exc, exc_info=True)
        await edit_message(status_msg, f"❌ <b>MediaInfo failed:</b> <code>{escape(str(exc))}</code>")
    finally:
        await clean_target(tmp_dir)


@new_task
async def speedtest_cmd(_, message):
    status_msg = await send_message(message, "🚀 <i>Running speedtest...</i>")

    def _run_py_speedtest():
        from speedtest import Speedtest

        st = Speedtest()
        st.get_best_server()
        st.download()
        st.upload()
        return st.results.dict()

    try:
        try:
            res = await sync_to_async(_run_py_speedtest)
            dl = get_readable_file_size(res["download"] / 8)
            ul = get_readable_file_size(res["upload"] / 8)
            srv = res.get("server") or {}
            cli = res.get("client") or {}
            text = (
                "<b>🚀 Speedtest Results</b>\n"
                f"<blockquote><b>Download:</b> <code>{dl}/s</code>\n"
                f"<b>Upload:</b> <code>{ul}/s</code>\n"
                f"<b>Ping:</b> <code>{res.get('ping', 0):.2f} ms</code>\n"
                f"<b>Server:</b> <code>{escape(str(srv.get('sponsor', '')))} ({escape(str(srv.get('name', '')))}, {escape(str(srv.get('country', '')))})</code>\n"
                f"<b>ISP:</b> <code>{escape(str(cli.get('isp', '')))}</code></blockquote>"
            )
            await edit_message(status_msg, text)
            return
        except ImportError:
            pass

        # Fallback: lightweight Cloudflare HTTP benchmark via aiohttp
        t0 = time()
        async with ClientSession(timeout=ClientTimeout(total=30)) as session:
            async with session.get("https://speed.cloudflare.com/__down?bytes=10000000") as resp:
                data = await resp.read()
        elapsed = max(time() - t0, 0.01)
        speed = get_readable_file_size(len(data) / elapsed)
        await edit_message(
            status_msg,
            "<b>🚀 Speedtest (HTTP Benchmark)</b>\n"
            f"<blockquote><b>Download:</b> <code>{speed}/s</code>\n"
            f"<b>Sample:</b> <code>{get_readable_file_size(len(data))}</code> in <code>{elapsed:.2f}s</code></blockquote>",
        )
    except Exception as exc:
        LOGGER.error("Speedtest failed: %s", exc, exc_info=True)
        await edit_message(status_msg, f"❌ <b>Speedtest failed:</b> <code>{escape(str(exc))}</code>")


@new_task
async def hash_cmd(_, message):
    reply = message.reply_to_message
    media = _get_media_obj(reply)
    if not media:
        await send_message(message, "<b>🔐 Hash Usage</b>\n<blockquote>Reply to any media/document file with <code>/hash</code>.</blockquote>")
        return
    status_msg = await send_message(message, "🔐 <i>Downloading file to compute hashes...</i>")
    tmp_dir = mkdtemp(prefix="lmb_hash_")
    try:
        fname = getattr(media, "file_name", None) or f"file_{reply.id}"
        fpath = await reply.download(file_name=ospath.join(tmp_dir, fname))
        t0 = time()

        def _compute_hashes(path):
            algos = {
                "MD5": md5(),
                "SHA1": sha1(),
                "SHA224": sha224(),
                "SHA256": sha256(),
                "SHA384": sha384(),
                "SHA512": sha512(),
            }
            with open(path, "rb") as fp:
                while chunk := fp.read(1024 * 1024):
                    for h in algos.values():
                        h.update(chunk)
            return {k: v.hexdigest() for k, v in algos.items()}

        digests = await sync_to_async(_compute_hashes, fpath)
        size = ospath.getsize(fpath)
        text = (
            f"<b>🔐 File Hashes</b> — <code>{escape(ospath.basename(fpath))}</code>\n"
            f"<b>Size:</b> <code>{get_readable_file_size(size)}</code> | <b>Time:</b> <code>{time() - t0:.2f}s</code>\n\n"
            f"<blockquote><b>MD5:</b> <code>{digests['MD5']}</code>\n"
            f"<b>SHA1:</b> <code>{digests['SHA1']}</code>\n"
            f"<b>SHA256:</b> <code>{digests['SHA256']}</code>\n"
            f"<b>SHA512:</b> <code>{digests['SHA512']}</code></blockquote>"
        )
        await edit_message(status_msg, text)
    except Exception as exc:
        LOGGER.error("Hash command failed: %s", exc, exc_info=True)
        await edit_message(status_msg, f"❌ <b>Hash failed:</b> <code>{escape(str(exc))}</code>")
    finally:
        await clean_target(tmp_dir)


@new_task
async def info_cmd(_, message):
    target_msg = message.reply_to_message or message
    u = target_msg.from_user
    chat = message.chat
    lines = ["<b>🪪 Telegram Info</b>"]
    if u:
        full_name = " ".join(x for x in (u.first_name, u.last_name) if x) or "N/A"
        lines.append(f"<b>Name:</b> {escape(full_name)}")
        lines.append(f"<b>User ID:</b> <code>{u.id}</code>")
        if u.username:
            lines.append(f"<b>Username:</b> @{escape(u.username)}")
        if getattr(u, "dc_id", None):
            lines.append(f"<b>DC ID:</b> <code>{u.dc_id}</code>")
        lines.append(f"<b>Bot:</b> <code>{'Yes' if u.is_bot else 'No'}</code> | <b>Premium:</b> <code>{'Yes' if getattr(u, 'is_premium', False) else 'No'}</code>")
    lines.append(f"<b>Chat ID:</b> <code>{chat.id}</code> ({escape(str(getattr(chat, 'type', '')))})")
    lines.append(f"<b>Message ID:</b> <code>{target_msg.id}</code>")
    await send_message(message, "\n".join(lines))


@new_task
async def purge_cmd(client, message):
    reply = message.reply_to_message
    if not reply:
        await send_message(message, "<b>🧹 Purge Usage</b>\n<blockquote>Reply to the starting message to purge up to this command.</blockquote>")
        return
    t0 = time()
    start_id = reply.id
    end_id = message.id
    if end_id < start_id:
        start_id, end_id = end_id, start_id
    ids = list(range(start_id, end_id + 1))
    deleted = 0
    for i in range(0, len(ids), 100):
        batch = ids[i : i + 100]
        try:
            await client.delete_messages(message.chat.id, batch)
            deleted += len(batch)
        except Exception as exc:
            LOGGER.warning("Purge batch failed: %s", exc)
    await send_message(
        message,
        f"🧹 <b>Purged {deleted} message(s)</b> in <code>{time() - t0:.2f}s</code>.",
    )


@new_task
async def wayback_cmd(_, message):
    parts = (message.text or "").split(maxsplit=1)
    url = parts[1].strip() if len(parts) > 1 else ""
    if not url and message.reply_to_message:
        url = (message.reply_to_message.text or message.reply_to_message.caption or "").strip().split()[0]
    if not is_url(url):
        await send_message(message, "<b>🌐 Wayback Usage</b>\n<blockquote>Send <code>/wayback https://example.com</code> or reply to a link.</blockquote>")
        return
    status_msg = await send_message(message, f"🌐 <i>Archiving on Wayback Machine...</i>\n<code>{escape(url)}</code>")
    try:
        save_url = f"https://web.archive.org/save/{url}"
        async with ClientSession(timeout=ClientTimeout(total=45)) as session:
            async with session.get(save_url, allow_redirects=True) as resp:
                final_url = str(resp.url)
                content_loc = resp.headers.get("Content-Location", "")
                if content_loc.startswith("/web/"):
                    final_url = f"https://web.archive.org{content_loc}"
                if resp.status >= 400 and "/web/" not in final_url:
                    await edit_message(status_msg, f"❌ <b>Wayback returned HTTP {resp.status}.</b>")
                    return
        await edit_message(
            status_msg,
            f"<b>✅ Archived on Wayback Machine</b>\n<blockquote><b>Original:</b> {escape(url)}\n<b>Snapshot:</b> <a href='{escape(final_url)}'>{escape(final_url)}</a></blockquote>",
        )
    except Exception as exc:
        LOGGER.error("Wayback failed: %s", exc, exc_info=True)
        await edit_message(status_msg, f"❌ <b>Wayback failed:</b> <code>{escape(str(exc))}</code>")


@new_task
async def anilist_cmd(_, message):
    parts = (message.text or "").split(maxsplit=1)
    query_str = parts[1].strip() if len(parts) > 1 else ""
    if not query_str:
        await send_message(message, "<b>🎌 AniList Usage</b>\n<blockquote>Send <code>/anilist Solo Leveling</code></blockquote>")
        return
    status_msg = await send_message(message, f"🎌 <i>Searching AniList for</i> <code>{escape(query_str)}</code>...")
    gql = """
    query ($search: String) {
      Media(search: $search, type: ANIME) {
        id
        title { romaji english native }
        format
        status
        episodes
        duration
        averageScore
        season
        seasonYear
        genres
        siteUrl
        coverImage { extraLarge }
        description(asHtml: false)
      }
    }
    """
    try:
        async with ClientSession(timeout=ClientTimeout(total=20)) as session:
            async with session.post(
                "https://graphql.anilist.co",
                json={"query": gql, "variables": {"search": query_str}},
            ) as resp:
                data = await resp.json()
        media = ((data or {}).get("data") or {}).get("Media")
        if not media:
            await edit_message(status_msg, f"❌ No anime found on AniList for <code>{escape(query_str)}</code>.")
            return
        t = media.get("title") or {}
        title = t.get("english") or t.get("romaji") or t.get("native") or query_str
        desc = re_sub(r"<[^>]+>", "", media.get("description") or "").strip()
        if len(desc) > 500:
            desc = desc[:497] + "..."
        genres = ", ".join(media.get("genres") or []) or "N/A"
        caption = (
            f"<b>🎌 {escape(title)}</b>\n"
            f"<blockquote><b>Format:</b> <code>{escape(str(media.get('format') or 'N/A'))}</code> | "
            f"<b>Status:</b> <code>{escape(str(media.get('status') or 'N/A'))}</code>\n"
            f"<b>Episodes:</b> <code>{media.get('episodes') or '?'}</code> | "
            f"<b>Score:</b> <code>{media.get('averageScore') or '?'}/100</code>\n"
            f"<b>Season:</b> <code>{media.get('season') or ''} {media.get('seasonYear') or ''}</code>\n"
            f"<b>Genres:</b> <code>{escape(genres)}</code></blockquote>\n\n"
            f"{escape(desc)}\n\n"
            f"🔗 <a href='{escape(media.get('siteUrl') or '')}'>View on AniList</a>"
        )
        await edit_message(status_msg, caption)
    except Exception as exc:
        LOGGER.error("AniList search failed: %s", exc, exc_info=True)
        await edit_message(status_msg, f"❌ <b>AniList search failed:</b> <code>{escape(str(exc))}</code>")


@new_task
async def imdb_cmd(_, message):
    parts = (message.text or "").split(maxsplit=1)
    query_str = parts[1].strip() if len(parts) > 1 else ""
    if not query_str:
        await send_message(message, "<b>🎬 IMDb Usage</b>\n<blockquote>Send <code>/imdb Interstellar</code></blockquote>")
        return
    status_msg = await send_message(message, f"🎬 <i>Searching IMDb for</i> <code>{escape(query_str)}</code>...")
    try:
        first_ch = query_str[0].lower()
        if not first_ch.isalnum():
            first_ch = "a"
        url = f"https://v3.sg.media-imdb.com/suggestion/{first_ch}/{quote(query_str)}.json"
        async with ClientSession(timeout=ClientTimeout(total=20)) as session:
            async with session.get(url, headers={"User-Agent": "Mozilla/5.0"}) as resp:
                data = await resp.json(content_type=None)
        items = [it for it in (data.get("d") or []) if str(it.get("id", "")).startswith("tt")][:5]
        if not items:
            await edit_message(status_msg, f"❌ No IMDb results found for <code>{escape(query_str)}</code>.")
            return
        lines = [f"<b>🎬 IMDb Results for:</b> <code>{escape(query_str)}</code>\n"]
        for i, it in enumerate(items, 1):
            iid = it.get("id", "")
            title = it.get("l", "Unknown")
            year = it.get("y", "")
            kind = it.get("qid", "")
            cast = it.get("s", "")
            link = f"https://www.imdb.com/title/{iid}/"
            lines.append(
                f"{i}. <b><a href='{link}'>{escape(title)}</a></b>"
                + (f" ({year})" if year else "")
                + (f" [{escape(kind)}]" if kind else "")
                + (f"\n   <i>{escape(cast)}</i>" if cast else "")
            )
        await edit_message(status_msg, "\n".join(lines))
    except Exception as exc:
        LOGGER.error("IMDb search failed: %s", exc, exc_info=True)
        await edit_message(status_msg, f"❌ <b>IMDb search failed:</b> <code>{escape(str(exc))}</code>")
