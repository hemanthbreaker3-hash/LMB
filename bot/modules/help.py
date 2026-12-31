import re

from ..helper.ext_utils.bot_utils import COMMAND_USAGE, new_task
from ..helper.ext_utils.help_messages import (
    CLONE_HELP_DICT,
    CRUNCHY_HELP_DICT,
    GDL_HELP_DICT,
    MIRROR_HELP_DICT,
    YT_HELP_DICT,
    get_help_string,
)
from ..helper.telegram_helper.bot_commands import BotCommands
from ..helper.telegram_helper.button_build import ButtonMaker
from ..helper.telegram_helper.message_utils import (
    delete_message,
    edit_message,
    send_message,
)


def _fmt_cmd(attr_name: str, fallback: str, max_aliases: int = 0) -> str:
    val = getattr(BotCommands, attr_name, None)
    if isinstance(val, list) and val:
        shown = val[:max_aliases] if max_aliases > 0 else val
        return " / ".join(f"/{c}" for c in shown)
    if isinstance(val, str) and val:
        return f"/{val}"
    return fallback


def _build_help_home():
    text = (
        f"<b>🚀 LAMBU Command &amp; Feature Center</b> <code>{__import__('bot.version', fromlist=['get_version']).get_version()}</code>\n\n"
        "<i>Select a category below to explore commands, flags, video tools, and settings.</i>\n\n"
        f"<blockquote>💡 Tip: Run any command (like <code>{_fmt_cmd('MirrorCommand', '/m', 1)}</code>, <code>{_fmt_cmd('LeechCommand', '/l', 1)}</code>, <code>{_fmt_cmd('YtdlCommand', '/y', 1)}</code>, <code>{_fmt_cmd('CrunchyrollCommand', '/cr', 1)}</code>, <code>{_fmt_cmd('OttCommand', '/ott', 1)}</code>, <code>{_fmt_cmd('FetchCommand', '/fetch', 1)}</code>) "
        "without arguments to open its interactive guide.</blockquote>"
    )
    buttons = ButtonMaker()
    buttons.data_button("📥 Mirror & Leech", "help cat mirror")
    buttons.data_button("🎬 Track Manager & Merge", "help cat video")
    buttons.data_button("📺 OTT & Anime", "help cat ott")
    buttons.data_button("🛠 Utilities & Media", "help cat utils")
    buttons.data_button("⚙️ Settings & Admin", "help cat admin")
    buttons.data_button("📋 All Commands", "help cat all 0")
    buttons.data_button("❌ Close", "help close", "footer")
    return text, buttons.build_menu(2)


def _build_help_category(cat: str, page: int = 0):
    buttons = ButtonMaker()
    if cat == "mirror":
        text = (
            "<b>📥 Mirror, Leech &amp; Download Commands</b>\n\n"
            f"• <b>{_fmt_cmd('MirrorCommand', '/m')}</b> — Mirror link/file to Drive/Rclone\n"
            f"• <b>{_fmt_cmd('LeechCommand', '/l')}</b> — Leech link/file to Telegram\n"
            f"• <b>{_fmt_cmd('QbMirrorCommand', '/qm')}</b> / <b>{_fmt_cmd('QbLeechCommand', '/ql')}</b> — qBittorrent Mirror/Leech\n"
            f"• <b>{_fmt_cmd('YtdlCommand', '/y')}</b> / <b>{_fmt_cmd('YtdlLeechCommand', '/yl')}</b> — yt-dlp Mirror/Leech\n"
            f"• <b>{_fmt_cmd('HlsCommand', '/hls')}</b> — 1DM+ HLS Browser &amp; Sniffer (paste webpage/range link, preview quality &amp; languages, download &amp; upload)\n"
            f"• <b>{_fmt_cmd('SocialdlCommand', '/sdl')}</b> / <b>{_fmt_cmd('SocialdlTelegramCommand', '/sdt')}</b> — Social Media DL\n"
            f"• <b>{_fmt_cmd('GallerydlCommand', '/gdl')}</b> / <b>{_fmt_cmd('GallerydlLeechCommand', '/gdlleech')}</b> — gallery-dl\n"
            f"• <b>{_fmt_cmd('CloneCommand', '/clone')}</b> — Clone Drive/Rclone link\n"
            f"• <b>{_fmt_cmd('UpHosterCommand', '/up')}</b> — Upload to DDL hosters (GoFile, BuzzHeavier, etc.)\n\n"
            "<b>⚡ Key Flags:</b>\n"
            "<code>-n</code>/<code>-name</code> Rename · <code>-z</code>/<code>-zip</code> Zip · <code>-e</code>/<code>-extract</code> Unzip · "
            "<code>-i N</code> Multi · <code>-b</code> Bulk · <code>-m</code>/<code>-sd</code> Same Folder · "
            "<code>-s</code> Select · <code>-up</code> Dest · <code>-gc</code>/<code>-c</code> Category · "
            "<code>-gf</code> GoFile · <code>-bh</code> BuzzHeavier · <code>-sp</code> Split · <code>-t</code> Thumb"
        )
    elif cat == "video":
        text = (
            "<b>🎬 Track Manager, Merge &amp; Media Tools</b>\n\n"
            "• <code>-tm</code> / <code>-tr</code> / <code>-trackmanager</code> — Opens <b>Track Manager &amp; Live Web Sync Editor</b> (select/remove audio &amp; subtitle tracks, timeline sync, trim, volume/fade, reorder, and <b>Add Track</b> with live progress bar)\n"
            "• <code>-am</code> / <code>-merge</code> — Force <b>Auto Merge</b> (videos + audio/subtitle tracks, works with <code>-i N</code>)\n"
            "• <code>-mv</code> — <b>Merge Videos &amp; Mux Tracks</b> (concat videos + add all detected audio &amp; subtitle files with added audio as <b>SoundHandler</b> default, works with <code>-i N</code>)\n"
            "• <code>-te [audio|subs|video|all]</code> — <b>Track Extract</b> (opens interactive Extract stream/format menu before upload)\n"
            "• <code>-trim [start-end,start2-end2]</code> — <b>Trim Video</b> (lossless single or comma-separated multi-range trim after processing)\n"
            "• <code>-nodump</code> — <b>Skip User Dumps</b> (excludes user-configured dumps/chats for that task while keeping auth/bot dumps)\n"
            "• <code>-ea [mp3|m4a|aac|opus|flac]</code> — Extract audio track\n"
                "• <code>-as</code> / <code>-audiosplit</code> — Force Audio Split\n"
            "• <code>-ss [n]</code> Screenshots · <code>-sv [len:clip]</code> Sample Video · <code>-ca</code>/<code>-cv</code> Convert · <code>-meta</code> Metadata · <code>-hls</code> HLS→MP4"
        )
    elif cat == "ott":
        from ..core.config_manager import Config
        _sfx = str(getattr(Config, "CMD_SUFFIX", "") or "").strip()
        text = (
            "<b>📺 Crunchyroll, OTT, Search &amp; Artwork Commands</b>\n\n"
            f"• <b>{_fmt_cmd('FetchCommand', '/fetch')}</b> [title] — Browse OTT availability &amp; fetch posters/backdrops\n"
            f"• <b>{_fmt_cmd('OttSearchCommand', '/otts')}</b> [title] — Search JioHotstar, Prime Video, MX Player, Voot Kids &amp; Netflix\n"
            f"• <b>{_fmt_cmd('OttCommand', '/ott', 1)}</b> / <b>{_fmt_cmd('OttLeechCommand', '/ottl', 2)}</b> [url/query] — Search or download OTT streams\n"
            f"  └ Provider aliases: <code>/jiohotstar{_sfx}</code>, <code>/prime{_sfx}</code>, <code>/mxplayer{_sfx}</code>, <code>/vootkids{_sfx}</code>, <code>/netflix{_sfx}</code> (plus <code>*leech{_sfx}</code>)\n"
            f"• <b>{_fmt_cmd('CrunchyrollCommand', '/cr')}</b> / <b>{_fmt_cmd('CrunchyrollLeechCommand', '/crl')}</b> — Search or download Crunchyroll anime\n"
            f"• <b>{_fmt_cmd('TmvCommand', '/tmv')}</b> / <b>{_fmt_cmd('TstatusCommand', '/tstatus')}</b> — TamilMV search &amp; monitor\n"
            f"• <b>{_fmt_cmd('AniListCommand', '/anilist')}</b> / <b>{_fmt_cmd('IMDBCommand', '/imdb')}</b> — Anime, Movie &amp; TV info\n"
            f"• <b>{_fmt_cmd('SetWvdCommand', '/setwvd')}</b> — Upload Widevine <code>.wvd</code> CDM (SUDO)"
        )
    elif cat == "utils":
        text = (
            "<b>🛠 Utilities, Search &amp; Task Control</b>\n\n"
            f"• <b>{_fmt_cmd('MediaInfoCommand', '/mediainfo')}</b> — Full MediaInfo &amp; ffprobe stream report\n"
            f"• <b>{_fmt_cmd('HashCommand', '/hash')}</b> — MD5, SHA1, SHA256 &amp; SHA512 file checksums\n"
            f"• <b>{_fmt_cmd('InfoCommand', '/info')}</b> — Inspect Telegram user/chat details\n"
            f"• <b>{_fmt_cmd('WayBackCommand', '/wayback')}</b> — Save/fetch Wayback Machine snapshot\n"
            f"• <b>{_fmt_cmd('SpeedCommand', '/speedtest')}</b> — Server internet speed test (SUDO)\n"
            f"• <b>{_fmt_cmd('StatusCommand', '/status')}</b> / <b>{_fmt_cmd('StatsCommand', '/stats')}</b> / <b>{_fmt_cmd('PingCommand', '/ping')}</b>\n"
            f"• <b>{_fmt_cmd('CancelTaskCommand', '/cancel')}</b> / <b>{_fmt_cmd('CancelAllCommand', '/cancelall')}</b> / <b>{_fmt_cmd('ForceStartCommand', '/fs')}</b>\n"
            f"• <b>{_fmt_cmd('ListCommand', '/list')}</b> / <b>{_fmt_cmd('SearchCommand', '/search')}</b> / <b>{_fmt_cmd('CountCommand', '/count')}</b> / <b>{_fmt_cmd('SelectCommand', '/sel')}</b> / <b>{_fmt_cmd('StreamCommand', '/stream')}</b>"
        )
    elif cat == "admin":
        text = (
            "<b>⚙️ Settings, Sessions &amp; Admin Commands</b>\n\n"
            f"• <b>{_fmt_cmd('UserSetCommand', '/usetting')}</b> — Personal settings (dump, thumb, merge, split, cookies)\n"
            f"• <b>{_fmt_cmd('CookieSettingsCommand', '/cookiesettings')}</b> — Social &amp; OTT cookie manager\n"
            f"• <b>{_fmt_cmd('BotSetCommand', '/bsetting')}</b> — Global bot settings (SUDO)\n"
            f"• <b>{_fmt_cmd('GenSessionCommand', '/gensession')}</b> — Generate cbgram/Pyrogram session string (SUDO)\n"
            f"• <b>{_fmt_cmd('JoinCommand', '/join')}</b> — Join channel/group with user session\n"
            f"• <b>{_fmt_cmd('PurgeCommand', '/purge')}</b> — Bulk-delete messages up to replied message (SUDO)\n"
            f"• <b>{_fmt_cmd('AuthorizeCommand', '/auth')}</b> / <b>{_fmt_cmd('UnAuthorizeCommand', '/unauth')}</b> / <b>{_fmt_cmd('AddSudoCommand', '/addsudo')}</b> / <b>{_fmt_cmd('BroadcastCommand', '/broadcast')}</b>\n"
            f"• <b>{_fmt_cmd('RestartCommand', '/restart')}</b> / <b>{_fmt_cmd('LogCommand', '/log')}</b> / <b>{_fmt_cmd('MemoryCommand', '/memory')}</b> / <b>{_fmt_cmd('RssCommand', '/rss')}</b>"
        )
    else:
        lines = []
        for raw_line in get_help_string().splitlines():
            line = raw_line.strip()
            if not line or line.startswith("<blockquote>"):
                continue
            clean = re.sub(r"</?b>", "", line)
            clean = re.sub(r"<[^>]+>", "", clean)
            if ":" in clean and clean.startswith("/"):
                command, description = clean.split(":", 1)
                lines.append(f"• <b>{command.strip()}</b>:{description}")
        per_page = 30
        total_pages = max(1, (len(lines) + per_page - 1) // per_page)
        page = max(0, min(page, total_pages - 1))
        chunk = lines[page * per_page : (page + 1) * per_page]
        text = (
            f"<b>📋 All LAMBU Commands ({page + 1}/{total_pages})</b>\n\n"
            + "\n".join(chunk)
        )
        if page > 0:
            buttons.data_button("‹ Prev", f"help cat all {page - 1}")
        if page + 1 < total_pages:
            buttons.data_button("Next ›", f"help cat all {page + 1}")

    buttons.data_button("⬅️ Back", "help cat home", "footer")
    buttons.data_button("❌ Close", "help close", "footer")
    return text, buttons.build_menu(2)


@new_task
async def arg_usage(_, query):
    data = (query.data or "").split()
    message = query.message
    await query.answer()
    if len(data) < 2:
        return
    if data[1] == "close":
        return await delete_message(message, message.reply_to_message)
    if data[1] == "cat" and len(data) >= 3:
        if data[2] == "home":
            text, markup = _build_help_home()
        else:
            page = 0
            if len(data) >= 4:
                try:
                    page = max(0, int(data[3]))
                except ValueError:
                    page = 0
            text, markup = _build_help_category(data[2], page=page)
        return await edit_message(message, text, markup)
    if len(data) < 4:
        return
    try:
        pg_no = int(data[3])
    except ValueError:
        return
    key = {"m": "mirror", "y": "yt", "c": "clone", "cr": "cr", "gdl": "gdl"}.get(
        data[2], data[2]
    )

    if data[1] in ("nex", "pre", "back"):
        pages = COMMAND_USAGE.get(key)
        if not pages:
            return
        btn_idx = pg_no + 1
        if 1 <= btn_idx < len(pages):
            await edit_message(message, pages[0], pages[btn_idx])
    elif data[1] in COMMAND_USAGE:
        info = {
            "mirror": ("m", MIRROR_HELP_DICT),
            "clone": ("c", CLONE_HELP_DICT),
            "yt": ("y", YT_HELP_DICT),
            "cr": ("cr", CRUNCHY_HELP_DICT),
            "gdl": ("gdl", GDL_HELP_DICT),
        }
        entry = info.get(data[1])
        if not entry:
            return
        back_key, help_dict = entry
        help_text = help_dict.get(data[2])
        if not help_text:
            return
        button = ButtonMaker()
        button.data_button("Back", f"help back {back_key} {pg_no}")
        await edit_message(message, help_text, button.build_menu())


@new_task
async def bot_help(_, message):
    text, markup = _build_help_home()
    await send_message(message, text, markup)
