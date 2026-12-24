# ruff: noqa: F403, F405
mirror = """<b>Send a link along with command options:</b>

<code>/cmd link</code>

<b>Or reply to a link/file:</b>

<code>/cmd -n "New Name" -e -up "Upload Destination"</code>

<blockquote><b>Note:</b> Commands starting with <b>qb</b> are ONLY for torrent tasks.</blockquote>"""

clone = """<b>Clone Google Drive or Rclone path:</b>

Send link or path along with command or reply to it.
Example: <code>/cmd rcl/rclone_path -up rcl/rclone_path/rc -sync</code>

<blockquote>Use <b>-sync</b> flag to perform rclone sync method.</blockquote>"""

new_name = """<b>Rename Task File:</b> -n

<code>/cmd link -n New Name</code>

<blockquote>Note: Does not work directly with multi-file torrents without selector.</blockquote>"""

multi_link = """<b>🔢 Process Multiple Links:</b> -i

Reply to the first link or file with:
<code>/cmd -i 10</code> (number of links to process)

Works together with <code>-m</code>, <code>-am</code>, <code>-mv</code>, <code>-tm</code>, and <code>-ht</code> so every sibling task shares the same folder / merge / track settings."""

same_dir = """<b>📁 Same-Folder / Merge Group:</b> -m / -sd

Combine multiple links or files into one output folder. Works with <code>-i</code>, <code>-b</code>, and <code>-ht</code>.

<code>/cmd link -m FolderName</code>
<code>/cmd -i 10 -m FolderName</code>
<code>/cmd -i 5 -m MyPack -ht</code>  (shared merge/trim settings)

<blockquote>Bulk example:
link1 -m Folder1
link2 -m Folder1
link3 -m Folder2
link4</blockquote>

When <code>-ht</code> is used with <code>-m</code>, the merge / trim / extract choices apply to every task in that folder group."""

thumb = """<b>Custom Thumbnail:</b> -t

<code>/cmd link -t image-url</code> or reply to Telegram photo/doc

<blockquote>Supports direct image URLs (JPG, PNG, WEBP) and Telegram photo links. Pass <b>none</b> to disable thumbnail.</blockquote>"""

split_size = """<b>Split Size Limit:</b> -sp

<code>/cmd link -sp 500mb</code> or <code>/cmd link -sp 2gb</code>

<blockquote>Supports MB, GB, or exact byte size without unit.</blockquote>"""

upload = """<b>Upload Destination:</b> -up

<code>/cmd link -up rcl/gdl</code>

<blockquote><b>Examples:</b>
• Remote path: <code>-up remote:dir/subdir</code>
• Drive ID: <code>-up Gdrive_id</code>
• Telegram Chat: <code>-up id/@username</code> or <code>-up id/@username|topic_id</code>

Use <b>mrcc:</b> for user rclone config, <b>mtp:</b> for user gdrive token, or <b>mt:</b> auto-prefix.</blockquote>"""

user_download = """<b>User Account Download:</b>

<code>/cmd tp:link</code> (Owner token)
<code>/cmd sa:link</code> (Service account)
<code>/cmd mtp:gdrive_id</code> (User token)
<code>/cmd mrcc:remote:path</code> (User rclone)"""

rcf = """<b>Custom Rclone Flags:</b> -rcf

<code>/cmd link -up path -rcf --buffer-size:8M|--drive-starred-only</code>

<blockquote>Overrides default flags except --exclude. Check <a href='https://rclone.org/flags/'>Rclone Flags Documentation</a>.</blockquote>"""

bulk = """<b>📦 Bulk Download:</b> -b

Reply to a message or text file with one link per line:
<code>/cmd -b</code>
<code>/cmd -b start:end</code>
<code>/cmd -b -m FolderName -ht</code>

<blockquote>Use <code>start:end</code> to process a slice of the list. Combine with <code>-m</code> and <code>-ht</code> so all bulk items share the same folder and pre-upload options.</blockquote>"""

rclone_dl = """<b>Rclone Download:</b>

<code>/cmd main:dump/ubuntu.iso</code> or <code>rcl</code> to open selection buttons.

<blockquote>Add <b>mrcc:</b> before path to use your personal rclone configuration.</blockquote>"""

extract_zip = """<b>Extract / Zip Archive:</b> -e -z

<code>/cmd link -e password</code> (Extract archive)
<code>/cmd link -z password</code> (Zip content)
<code>/cmd link -z password -e</code> (Extract first then zip)"""

join = """<b>Join Split Files:</b> -j

<code>/cmd -i 3 -j -m FolderName</code>
<code>/cmd link -j</code>

<blockquote>Merges split files (.001, .002, etc.) prior to archiving or upload.</blockquote>"""

tg_links = """<b>Telegram File Links:</b>

<code>https://t.me/channel_name/100</code> (Public)
<code>tg://openmessage?user_id=123&message_id=456</code> (Private)
<code>https://t.me/c/123456/100-110</code> (Message Range)

<blockquote>Requires USER_SESSION_STRING if accessing private channels or restricted chats.</blockquote>"""

sample_video = """<b>Sample Video Generation:</b> -sv

<code>/cmd link -sv</code> (Default 60s sample, 4s clips)
<code>/cmd link -sv 70:5</code> (70s sample, 5s clips)"""

screenshot = """<b>Video Screenshots:</b> -ss

<code>/cmd link -ss</code> (Default 10 frame captures)
<code>/cmd link -ss 6</code> (Generate 6 screenshots)"""

seed = """<b>BitTorrent Seeding:</b> -d

<code>/cmd link -d ratio:time</code>

<blockquote>Example: <code>-d 0.7:10</code> (Seed ratio 0.7 or 10 minutes seeding time).</blockquote>"""

zip_arg = """<b>Zip Compression:</b> -z

<code>/cmd link -z</code> (Create zip)
<code>/cmd link -z password</code> (Password protected zip)"""

qual = """<b>Quality Selector:</b> -s

<code>/cmd link -s</code>

<blockquote>Opens interactive resolution and format selection menu.</blockquote>"""

yt_opt = """<b>Custom yt-dlp Options:</b> -opt

<code>/cmd link -opt {"format": "bv*+ba/b", "writesubtitles": True}</code>

<blockquote>Pass key-value dictionary parameters accepted by yt-dlp Python API.</blockquote>"""

convert_media = """<b>Convert Audio/Video Format:</b> -ca -cv

<code>/cmd link -ca mp3 -cv mp4</code>
<code>/cmd link -ca mp3 + flac ogg</code> (Convert only FLAC/OGG)
<code>/cmd link -cv mkv - webm flv</code> (Convert all except WEBM/FLV)"""

force_start = """<b>Force Start Queued Task:</b> -f -fd -fu

<code>/cmd link -f</code> (Force start download & upload)
<code>/cmd link -fd</code> (Force download only)
<code>/cmd link -fu</code> (Force upload directly after download)"""

gdrive = """<b>Google Drive Tasks:</b>

<code>/cmd gdriveLink -up gdl</code>
<code>/cmd tp:gdriveLink</code> (Force token.pickle)
<code>/cmd sa:gdriveLink</code> (Force service account)
<code>/cmd mtp:gdriveLink</code> (User token.pickle)"""

rclone_cl = """<b>Rclone Tasks:</b>

<code>/cmd rcl/path -up rcl/dest_path -rcf key:val</code>
<code>/cmd mrcc:path -up rc</code> (User rclone config)"""

name_swap = r"""<b>Name Substitution:</b> -ns

<code>/cmd link -ns word1/word2/s | filter/replacement</code>

<blockquote>Replaces words or patterns in filenames prior to upload.
Format: <code>old/new/s</code> (Add <b>s</b> for case sensitive). Escape special characters using backslash.</blockquote>"""

transmission = """<b>Telegram Transmission Mode:</b> -hl -ut -bt

<code>/cmd link -hl</code> (Hybrid mode: User for >2GB, Bot for ≤2GB)
<code>/cmd link -bt</code> (Bot account only)
<code>/cmd link -ut</code> (User account string session only)"""

thumbnail_layout = """<b>Thumbnail Grid Layout:</b> -tl

<code>/cmd link -tl 3x3</code> (Generates 3x3 grid thumbnail image)"""

leech_as = """<b>Leech File Type:</b> -doc -med

<code>/cmd link -doc</code> (Upload as document)
<code>/cmd link -med</code> (Upload as streamable video/audio media)"""

ffmpeg_cmds = """<b>FFmpeg Post-Processing:</b> -ff

<code>/cmd link -ff ["-i mltb.mkv -c copy -c:s srt mltb.mkv", "-del"]</code>

<blockquote><b>Dynamic Placeholders:</b>
• <code>mltb.mkv</code> - Applies to MKV files
• <code>mltb.video</code> - Applies to video streams
• <code>mltb.audio</code> - Applies to audio streams
Add <code>-del</code> inside command array to delete original files upon completion.</blockquote>"""

alldebrid_arg = """<b>AllDebrid Downloader:</b> -ad

<code>/cmd link -ad</code>

<blockquote>Unlocks direct links and magnet files via AllDebrid API for high-speed server downloads.
Requires <b>ALLDEBRID_API_KEY</b> configured.</blockquote>"""

seedr_arg = """<b>Seedr Cloud Downloader:</b> -seedr

<code>/cmd magnet -seedr</code>

<blockquote>Sends torrents to Seedr.cc cloud storage and downloads completed files via fast HTTP stream.
Requires <b>SEEDR_EMAIL</b> and <b>SEEDR_PASSWORD</b>.</blockquote>"""

metadata = """<b>Media Metadata Tagging:</b> -meta

Apply custom title, artist, audio and subtitle language tags.

<code>/cmd link -meta key1=value1|key2=value2</code>

<blockquote><b>Dynamic Placeholders:</b>
• <code>{filename}</code> - Full file name
• <code>{basename}</code> - File name without extension
• <code>{extension}</code> - Extension type
• <code>{audiolang}</code> - Detected audio language
• <code>{sublang}</code> - Detected subtitle language
• <code>{year}</code> - Detected release year

<b>Example:</b>
<code>/mirror link -meta title=Movie|artist={audiolang} Edition</code></blockquote>"""

hls_help = """<b>HLS Stream to MP4:</b> -hls

<code>/mirror -hls</code> (reply to an M3U8 link)
<code>/leech -hls</code> (reply to an M3U8 link)
<code>/uphoster -hls</code> (reply to an M3U8 link)

<blockquote>Downloads the replied-to HLS/M3U8 stream, displays available video qualities for selection, converts/remuxes the selected stream to MP4, and continues through the command's normal upload workflow. If only one quality is available, yt-dlp's selector offers the available format choices. Requires FFmpeg.</blockquote>"""

track_manager_help = """<b>Audio & Subtitle Track Manager:</b> -tm

<code>/cmd link -tm</code>
<code>/cmd link -tr</code>
<code>/cmd link -track</code>

<blockquote>Interactive media-stream editor:
• Select or remove audio and subtitle tracks, then reorder each type independently.
• Use <b>Select All</b>/<b>Select None</b> for quick selection.
• Set a single <b>Default</b> audio/subtitle track and mark subtitle tracks as <b>Forced</b>.
• Edit language/title by sending <code>eng | English Dub</code> or <code>tel | Telugu AAC</code> after pressing Edit.
• Use <b>Apply to All</b> to match tracks by detected language and reuse selection/order, metadata edits, and default/forced choices across files.
• Changes are remuxed without re-encoding; press <b>Done</b> to apply or <b>Cancel</b> to keep the source unchanged.</blockquote>"""


buzzheavier_arg = """<b>BuzzHeavier Upload:</b> -bh

<code>/cmd link -bh</code>

<blockquote>Routes finished download directly to BuzzHeavier (using configured <code>BUZZHEAVIER_API</code> / <code>BUZZHEAVIER_ACCOUNT_ID</code> / <code>BUZZHEAVIER_FOLDER_ID</code>).</blockquote>"""

zip_images_arg = """<b>Zip Images Only:</b> -zim / -zipimages

<code>/cmd link -zim</code>

<blockquote>Packs all image files in the task folder into <code>Images.zip</code> while keeping videos and other files normal.</blockquote>"""

merge_videos_arg = """<b>Merge Videos / Force Auto Merge:</b> -mv / -am / -merge

<code>/cmd -i 3 -m Pack -mv</code> or <code>/cmd link -am</code>

<blockquote><code>-mv</code> merges multiple video files via FFmpeg concat, and when audio/subtitle files are detected alongside media, adds ALL audio and subtitle files into the video with the added audio set as <b>SoundHandler</b> default. <code>-am</code> / <code>-merge</code> forces Auto Merge (videos + audio/subtitle tracks) for that task even if Auto Merge is off in User Settings.</blockquote>"""

user_dumps_arg = """<b>Selective Dump Routing & No-Dump:</b> -ud / -nodump

<code>/cmd link -ud name1,name2</code> or <code>-ud all</code>
<code>/cmd link -nodump</code>

<blockquote><code>-ud</code> selects which configured user dump destinations receive leeched files. <code>-nodump</code> excludes ONLY user-configured dumps &amp; dump chats for that task while still uploading to auth/bot dumps.</blockquote>"""

trim_arg_help = """<b>✂️ Trim Video (-trim):</b>

<code>/cmd link -trim 00:01:30-00:05:00</code>
<code>/cmd link -trim 00:01:00-00:02:30,00:05:00-00:06:15</code>
<code>/cmd link -trim 90-300</code> or <code>/cmd link -trim 00:10:00</code>

<blockquote>Losslessly trims the processed video using single or comma-separated multiple time ranges (exact -vt Trim engine).</blockquote>"""


track_extract_help = """<b>🧩 Track Extract (-te):</b>

<code>/cmd link -te</code> (downloads first, then opens the interactive Extract stream &amp; format menu before upload)
<code>/cmd link -te audio</code> (or <code>subs</code>, <code>video</code>, <code>all</code>)

<blockquote>Opens the original Extract stream/format menu before upload (no pre-download menu) to extract individual or all video, audio, and subtitle streams.</blockquote>"""

extract_audio_help = """<b>🎵 Extract Audio (-ea):</b>

<code>/cmd link -ea</code> (defaults to MP3)
<code>/cmd link -ea m4a</code> (or <code>mp3</code>, <code>aac</code>, <code>opus</code>, <code>ogg</code>, <code>flac</code>, <code>wav</code>)

<blockquote>Extracts the audio track from the downloaded video before uploading.</blockquote>"""

gofile_help = """<b>☁️ GoFile Direct Upload (-gf):</b>

<code>/cmd link -gf</code>

<blockquote>Routes the finished download directly to GoFile hoster.</blockquote>"""

audio_split_help = """<b>🔊 Audio Split (-as / -audiosplit / -audiosplit):</b>

<code>/cmd link -as</code>
<code>/cmd link -audiosplit</code>

<blockquote>Forces Audio Split for the task even if Audio Split is turned OFF in User Settings.</blockquote>"""

encode_help = """<b>🎞️ Video Encode / Compress (-en):</b>

<code>/cmd link -en</code> (opens interactive encoder preset menu)
<code>/cmd link -en 700mb</code> (target output file size)

<blockquote>Re-encodes video with custom quality presets or target size.</blockquote>"""

category_help = """<b>📂 Category Destination (-gc / -c / -category):</b>

<code>/cmd link -gc Anime</code>
<code>/cmd link -c Movies</code>

<blockquote>Routes Mirror/Clone uploads directly to a configured Drive/Rclone category.</blockquote>"""

MIRROR_HELP_DICT = {
    "main": mirror,
    "New-Name": new_name,
    "DL-Auth": "<b>Direct Link Authorization:</b> -au -ap\n\n<code>/cmd link -au username -ap password</code>",
    "Headers": "<b>Custom HTTP Headers:</b> -h\n\n<code>/cmd link -h key1: value1 key2: value2</code>",
    "Extract/Zip": extract_zip,
    "Select-Files": "<b>Universal File Selection:</b> -s\n\n<code>/cmd link -s</code> — Opens the Web File Selector (<code>/app/select</code>) or inline picker for all tasks (Torrents, Drive, Archives/Unzip, Direct, Mega, Rclone, NZB, JD) to pick, reorder, or remove files.",
    "Torrent-Seed": seed,
    "Multi-Link": multi_link,
    "Same-Directory": same_dir,
    "Thumb": thumb,
    "Split-Size": split_size,
    "Upload-Destination": upload,
    "Rclone-Flags": rcf,
    "Bulk": bulk,
    "Join": join,
    "Rclone-DL": rclone_dl,
    "Tg-Links": tg_links,
    "Sample-Video": sample_video,
    "Screenshot": screenshot,
    "Convert-Media": convert_media,
    "Force-Start": force_start,
    "User-Download": user_download,
    "Name-Swap": name_swap,
    "TG-Transmission": transmission,
    "Thumb-Layout": thumbnail_layout,
    "Leech-Type": leech_as,
    "FFmpeg-Cmds": ffmpeg_cmds,
    "Track-Manager": track_manager_help,
    "Track-Extract": track_extract_help,
    "Trim": trim_arg_help,
    "Metadata": metadata,
    "HLS-to-MP4": hls_help,
    "AllDebrid": alldebrid_arg,
    "BuzzHeavier": buzzheavier_arg,
    "Seedr": seedr_arg,
    "Zip-Images": zip_images_arg,
    "Merge-Videos": merge_videos_arg,
    "User-Dumps": user_dumps_arg,
    "Extract-Audio": extract_audio_help,
    "GoFile": gofile_help,
    "Audio-Split": audio_split_help,
    "Encode": encode_help,
    "Category": category_help,
}

CLONE_HELP_DICT = {
    "main": clone,
    "Multi-Link": multi_link,
    "Bulk": bulk,
    "Gdrive": gdrive,
    "Rclone": rclone_cl,
}

RSS_HELP_MESSAGE = """
<b>Add RSS Feed Subscriptions:</b>

Title1 link (required)
Title2 link -c cmd -inf xx -exf xx
Title3 link -c cmd -d ratio:time -z password

<blockquote><b>Filter Options:</b>
• <b>-inf</b> Included words filter
• <b>-exf</b> Excluded words filter
• <b>-stv true/false</b> Case sensitive matching

<b>Example:</b>
<code>Title https://example.com/rss -inf 1080 or 720|mkv or mp4 -exf sample</code>
Parses items containing (1080 or 720) AND (mkv or mp4) without "sample".</blockquote>
"""

PASSWORD_ERROR_MESSAGE = """
<blockquote><b>This link requires a password!</b>
Insert <b>::</b> after the link followed by the password.

<b>Example:</b> <code>https://link.com::mypassword</code></blockquote>
"""


def get_bot_commands():
    from ...core.plugin_manager import get_plugin_manager

    static_commands = {
        "Mirror": "[link/file] Mirror task to cloud destination",
        "QbMirror": "[magnet/torrent] Mirror using qBittorrent",
        "Ytdl": "[link] Mirror YouTube and supported websites",
        "Socialdl": "[link] Download social-media and other yt-dlp supported media",
        "CookieSettings": "Manage per-platform social-media cookies",
        "UpHoster": "[link/file] Upload to DDL hosters",
        "Leech": "[link/file] Leech task to Telegram",
        "QbLeech": "[magnet/torrent] Leech using qBittorrent",
        "Gallerydl": "[link] Mirror supported sites via gallery-dl",
    "GallerydlLeech": "[link] Leech supported sites via gallery-dl",
    "Hls": "1DM+ HLS Browser & Sniffer (extract, preview & upload to Telegram)",
        "YtdlLeech": "[link] Leech YouTube and supported websites",
        "Clone": "[link] Copy files/folders to Google Drive or Rclone",
        "UserSet": "Manage personal user settings",
        "ForceStart": "[gid/reply] Force start queued task",
        "Count": "[link] Count items in Google Drive link",
        "List": "[query] Search files in Google Drive",
        "Search": "[query] Search torrents via qBittorrent plugins",
        "Select": "[gid/reply] Select files from Torrent or NZB",
        "Ping": "Check bot response latency",
        "Status": "[id/me] View active tasks status",
        "Stats": "Display system and bot performance statistics",
        "Rss": "Manage RSS subscriptions",
        "CancelAll": "Cancel active tasks",
        "Help": "Show detailed usage help",
        "BotSet": "[SUDO] Manage global bot settings",
        "Log": "[SUDO] Get bot execution log",
        "Memory": "[SUDO] Check memory allocation and usage",
        "Restart": "[SUDO] Reboot bot process",
        "RestartSessions": "[SUDO] Reboot user sessions",
        "Verify": "Request a verification link; admins can toggle verification and set validity",
        "Shorteners": "[SUDO] Add, replace, and delete verification shorteners",
        "Mention": "[Authorized group admin] Pin a replied message and mention all members",
        "Join": "[invite/channel link] Join channel/group using Bot Settings user session",
        "Fsub": "[SUDO] Manage Force-Subscribe channels",
        "Api": "Configure personal download API endpoints",
        "GenSession": "[SUDO] Generate a cbgram/Pyrogram session string in DM",
        "Tmv": "Open TamilMV monitor & search menu",
        "Tstatus": "View TamilMV task status",
        "SetWvd": "[SUDO] Upload Widevine .wvd device file",
        "Crunchyroll": "[link/query] Search or mirror Crunchyroll anime",
        "CrunchyrollLeech": "[link/query] Search or leech Crunchyroll anime",
        "Fetch": "[title] Browse OTT availability and fetch posters & backdrops",
        "OttSearch": "[title] Search JioHotstar, Prime Video, MX Player, Voot Kids & Netflix",
        "Ott": "[link/query] Search or mirror JioHotstar, Prime Video, MX Player, Voot Kids",
        "OttLeech": "[link/query] Search or leech OTT streams to Telegram",
        "MediaInfo": "[link/reply] Inspect full MediaInfo & stream details",
        "Speed": "[SUDO] Run server internet speed test",
        "Hash": "[reply] Compute MD5/SHA1/SHA256/SHA512 file hashes",
        "Info": "[user/reply] Inspect Telegram user or chat info",
        "Purge": "[SUDO] Delete messages from replied message to now",
        "WayBack": "[url] Save or fetch Wayback Machine archive snapshot",
        "AniList": "[query] Search anime details on AniList",
        "IMDB": "[query] Search movies & TV shows on IMDb",
        "Stream": "[reply/link] Generate direct web stream link",
        "CategorySelect": "[gid/reply] Change upload category for an active task",
        "GDClean": "[SUDO] Clean Google Drive folder or trash",
        "TaskM": "[SUDO] Open Task Manager dashboard",
        "TaskUser": "View your personal active tasks",
        "CancelTask": "[gid/reply] Cancel a running task",
        "CancelRangeLink": "Cancel an active range-link batch",
        "SocialdlTelegram": "[link] Social-media yt-dlp leech to Telegram",
        "AddBot": "Manage personal helper bot tokens",
        "RequestFF": "Request custom FFmpeg processing",
        "Plugins": "Manage installed bot plugins",
        "AddImage": "[reply/url] Add image to wallpaper gallery",
        "Images": "View and manage wallpaper gallery",
        "Delete": "[SUDO] Delete file from Google Drive",
        "LeechDel": "[SUDO] Delete leech replies for a message",
        "Broadcast": "[SUDO] Broadcast a message to bot users",
        "Authorize": "[SUDO] Authorize a user or chat",
        "UnAuthorize": "[SUDO] Unauthorize a user or chat",
        "Users": "[SUDO] View authorized users",
        "AddSudo": "[OWNER] Add a sudo user",
        "RmSudo": "[OWNER] Remove a sudo user",
        "BlackList": "[SUDO] Blacklist a user or chat",
        "RmBlackList": "[SUDO] Remove user or chat from blacklist",
        "AddPremium": "[SUDO] Grant premium verification bypass",
        "PremiumUsers": "[SUDO] List premium users",
        "RemovePremium": "[SUDO] Revoke premium status",
    }

    commands = static_commands.copy()

    plugin_manager = get_plugin_manager()
    if plugin_manager:
        for plugin_info in plugin_manager.list_plugins():
            if plugin_info.enabled and plugin_info.commands:
                for cmd in plugin_info.commands:
                    key = cmd.capitalize()
                    if key not in commands:
                        commands[key] = (
                            plugin_info.description or f"Plugin command: {cmd}"
                        )

    return commands


BOT_COMMANDS = get_bot_commands()


def get_help_string():
    from ..telegram_helper.bot_commands import BotCommands

    help_lines = [
        "<blockquote><b>Tip:</b> Run any command without arguments to view specific parameters and options.</blockquote>\n"
    ]

    commands = BotCommands.get_commands()

    for key, cmds in commands.items():
        cmd_attr = getattr(BotCommands, f"{key}Command", None)
        if not cmd_attr:
            continue

        if isinstance(cmd_attr, list):
            cmd_str = f"/{' or /'.join(cmd_attr)}"
        else:
            cmd_str = f"/{cmd_attr}"

        if key == "Mirror":
            help_lines.append(f"<b>{cmd_str}</b>: Mirror task to cloud storage.")
        elif key == "QbMirror":
            help_lines.append(f"<b>{cmd_str}</b>: Mirror torrent via qBittorrent.")
        elif key == "JdMirror":
            help_lines.append(f"<b>{cmd_str}</b>: Mirror link via JDownloader.")
        elif key == "NzbMirror":
            help_lines.append(f"<b>{cmd_str}</b>: Mirror NZB via SABnzbd.")
        elif key == "Ytdl":
            help_lines.append(f"<b>{cmd_str}</b>: Mirror link via yt-dlp.")
        elif key == "Socialdl":
            help_lines.append(f"<b>{cmd_str}</b>: Download social-media media via yt-dlp; supports the full downloader argument/flag set.")
        elif key == "SocialdlTelegram":
            help_lines.append(f"<b>{cmd_str}</b>: Social-media yt-dlp download and upload directly to Telegram; supports the full downloader argument/flag set.")
        elif key == "CookieSettings":
            help_lines.append(f"<b>{cmd_str}</b>: Manage Facebook/Instagram/X/TikTok/Reddit cookie files.")
        elif key == "UpHoster":
            help_lines.append(f"<b>{cmd_str}</b>: Upload to DDL Hoster services.")
        elif key == "Leech":
            help_lines.append(f"<b>{cmd_str}</b>: Leech files to Telegram.")
        elif key == "QbLeech":
            help_lines.append(f"<b>{cmd_str}</b>: Leech torrent via qBittorrent.")
        elif key == "JdLeech":
            help_lines.append(f"<b>{cmd_str}</b>: Leech link via JDownloader.")
        elif key == "NzbLeech":
            help_lines.append(f"<b>{cmd_str}</b>: Leech NZB via SABnzbd.")
        elif key == "SeedrLink":
            help_lines.append(f"<b>{cmd_str}</b>: Get direct Seedr HTTP links.")
        elif key == "YtdlLeech":
            help_lines.append(f"<b>{cmd_str}</b>: Leech link via yt-dlp.")
        elif key == "Crunchyroll":
            help_lines.append(f"<b>{cmd_str}</b>: Search or mirror Crunchyroll anime.")
        elif key == "CrunchyrollLeech":
            help_lines.append(f"<b>{cmd_str}</b>: Search or leech Crunchyroll anime to Telegram.")
        elif key == "Fetch":
            help_lines.append(f"<b>{cmd_str}</b> [title]: Browse OTT availability and fetch posters & backdrops.")
        elif key == "OttSearch":
            help_lines.append(f"<b>{cmd_str}</b> [title]: Search JioHotstar, Prime Video, MX Player, Voot Kids & Netflix catalogues.")
        elif key == "Ott":
            help_lines.append(f"<b>{cmd_str}</b> [url/query]: Search OTT catalogues or mirror JioHotstar, Prime Video, MX Player, Voot Kids.")
        elif key == "OttLeech":
            help_lines.append(f"<b>{cmd_str}</b> [url/query]: Search OTT catalogues or leech supported OTT sources to Telegram.")
        elif key == "SetWvd":
            help_lines.append(f"<b>{cmd_str}</b>: Upload a Widevine .wvd device file (jiohotstar/vootkids/crunchyroll/generic).")
        elif key == "Clone":
            help_lines.append(
                f"<b>{cmd_str}</b> [drive_url]: Copy files/folders in Google Drive."
            )
        elif key == "Count":
            help_lines.append(
                f"<b>{cmd_str}</b> [drive_url]: Count items in Google Drive folder."
            )
        elif key == "LeechDel":
            help_lines.append(
                f"<b>{cmd_str}</b> [t.me_link]: Delete all leech replies for a message (SUDO)."
            )
        elif key == "Delete":
            help_lines.append(
                f"<b>{cmd_str}</b> [drive_url]: Delete item from Google Drive (SUDO)."
            )
        elif key == "UserSet":
            help_lines.append(f"<b>{cmd_str}</b>: Open personal user settings menu.")
        elif key == "BotSet":
            help_lines.append(f"<b>{cmd_str}</b>: Open bot settings menu (SUDO).")
        elif key == "Select":
            help_lines.append(
                f"<b>{cmd_str}</b>: Select specific files from torrent or NZB task."
            )
        elif key == "CancelTask":
            help_lines.append(f"<b>{cmd_str}</b> [gid]: Cancel running task by GID.")
        elif key == "ForceStart":
            help_lines.append(f"<b>{cmd_str}</b> [gid]: Force start queued task.")
        elif key == "CancelAll":
            help_lines.append(f"<b>{cmd_str}</b>: Cancel active or queued tasks.")
        elif key == "List":
            help_lines.append(f"<b>{cmd_str}</b> [query]: Search Google Drive files.")
        elif key == "Search":
            help_lines.append(
                f"<b>{cmd_str}</b> [query]: Search torrents via qBittorrent."
            )
        elif key == "Status":
            help_lines.append(f"<b>{cmd_str}</b>: View current tasks status.")
        elif key == "Stats":
            help_lines.append(f"<b>{cmd_str}</b>: View system hardware & bot stats.")
        elif key == "Ping":
            help_lines.append(f"<b>{cmd_str}</b>: Check bot latency and ping response.")
        elif key == "Authorize":
            help_lines.append(
                f"<b>{cmd_str}</b>: Authorize user or chat (SUDO)."
            )
        elif key == "UnAuthorize":
            help_lines.append(
                f"<b>{cmd_str}</b>: Unauthorize user or chat (SUDO)."
            )
        elif key == "Users":
            help_lines.append(f"<b>{cmd_str}</b>: View authorized users (SUDO).")
        elif key == "AddSudo":
            help_lines.append(f"<b>{cmd_str}</b>: Add new sudo user (OWNER).")
        elif key == "RmSudo":
            help_lines.append(f"<b>{cmd_str}</b>: Remove sudo user (OWNER).")
        elif key == "BlackList":
            help_lines.append(f"<b>{cmd_str}</b>: Blacklist user or chat (SUDO).")
        elif key == "RmBlackList":
            help_lines.append(f"<b>{cmd_str}</b>: Unblacklist user or chat (SUDO).")
        elif key == "AddImage":
            help_lines.append(f"<b>{cmd_str}</b>: Add image to wallpaper gallery.")
        elif key == "Images":
            help_lines.append(f"<b>{cmd_str}</b>: View and manage wallpaper gallery.")
        elif key == "Restart":
            help_lines.append(f"<b>{cmd_str}</b>: Restart bot process (SUDO).")
        elif key == "Log":
            help_lines.append(f"<b>{cmd_str}</b>: Download recent bot log (SUDO).")
        elif key == "Shell":
            help_lines.append(f"<b>{cmd_str}</b>: Execute shell command (OWNER).")
        elif key == "AExec":
            help_lines.append(f"<b>{cmd_str}</b>: Execute async Python snippet (OWNER).")
        elif key == "Exec":
            help_lines.append(f"<b>{cmd_str}</b>: Execute Python snippet (OWNER).")
        elif key == "ClearLocals":
            help_lines.append(f"<b>{cmd_str}</b>: Clear execution local variables (OWNER).")
        elif key == "Rss":
            help_lines.append(f"<b>{cmd_str}</b>: Open RSS feed manager.")
        elif key == "MediaInfo":
            help_lines.append(f"<b>{cmd_str}</b> [link/reply]: Inspect MediaInfo & ffprobe stream details.")
        elif key == "Speed":
            help_lines.append(f"<b>{cmd_str}</b>: Run server internet speed test (SUDO).")
        elif key == "Hash":
            help_lines.append(f"<b>{cmd_str}</b> [reply]: Compute MD5, SHA1, SHA256 & SHA512 hashes.")
        elif key == "Info":
            help_lines.append(f"<b>{cmd_str}</b> [user/reply]: View Telegram user/chat metadata.")
        elif key == "Purge":
            help_lines.append(f"<b>{cmd_str}</b> [reply]: Bulk-delete messages up to now (SUDO).")
        elif key == "WayBack":
            help_lines.append(f"<b>{cmd_str}</b> [url]: Save URL snapshot on Wayback Machine.")
        elif key == "AniList":
            help_lines.append(f"<b>{cmd_str}</b> [query]: Search anime info on AniList.")
        elif key == "IMDB":
            help_lines.append(f"<b>{cmd_str}</b> [query]: Search movies & TV shows on IMDb.")
        elif key in BOT_COMMANDS:
            help_lines.append(f"<b>{cmd_str}</b>: {BOT_COMMANDS[key]}")

    return "\n".join(help_lines)


yt = """<b>yt-dlp Supported Link Mirroring & Leeching</b>

<code>/yt link</code>
<code>/yl link</code>

<b>Arguments:</b>
• <code>-n new_name</code>: Custom output filename.\n• <code>-as</code> / <code>-audiosplit</code>: Force Audio Split for this task, even when your saved Audio Split setting is OFF.
• <code>-s</code>: Quality & format selection buttons.
• <code>-opt options</code>: Custom yt-dlp option dict or pipe-separated string.
• <code>-sp split_size</code>: Leech split size.
• <code>-z</code>: Zip output after download.
• <code>-b</code>: Bulk download from links in text file / reply.
• <code>-i count</code>: Multi-part download.
• <code>-up upload_path</code>: Custom upload destination.
• <code>-m folder_name</code>: Folder name for same-directory downloads."""

socialdl_help = """<b>Social Media Downloader</b>\n\n<code>/sdl link</code> or <code>/socialdl link</code>\n• Uses the existing yt-dlp engine and quality/format selector.\n• Platform cookies can be configured with <code>/cookiesettings</code>.\n• Supports the existing command suffix and downloader arguments."""

yt_opt = """<b>yt-dlp Options Format:</b>

<b>String Format:</b>
<code>-opt format:bv*+ba/b|check_certificate:False</code>

<b>Dict Format:</b>
<code>-opt {'format': 'bv*+ba/b', 'check_certificate': False}</code>"""

YT_HELP_DICT = {
    "main": yt,
    "New-Name": f"{new_name}\nNote: Don't add file extension",
    "Zip": zip_arg,
    "Quality": qual,
    "Options": yt_opt,
    "Multi-Link": multi_link,
    "Same-Directory": same_dir,
    "Thumb": thumb,
    "Split-Size": split_size,
    "Upload-Destination": upload,
    "Track-Manager": track_manager_help,
    "Track-Extract": track_extract_help,
    "Trim": trim_arg_help,
    "Extract-Audio": extract_audio_help,
    "GoFile": gofile_help,
    "Audio-Split": audio_split_help,
    "Encode": encode_help,
    "Category": category_help,
}


help_string = get_help_string()


gdl_main = """<b>Send link along with command line</b>:

/cmd link
<b>By replying to link</b>:
/cmd -n new name -z password -opt {"key": "value"}

Check here all supported <a href='https://github.com/mikf/gallery-dl/blob/master/docs/supportedsites.md'>SITES</a>
Check gallery-dl configuration options from this <a href='https://github.com/mikf/gallery-dl/blob/master/docs/configuration.rst'>FILE</a>."""

gdl_opt = """<b>Options</b>: -opt

/cmd link -opt {"cookies": "cookies.txt", "image-range": "1-50"}"""

cr_main = """<b>Crunchyroll Anime Downloader</b>

<code>/cr link_or_search_query</code> (Mirror)
<code>/crl link_or_search_query</code> (Leech to Telegram)

<b>Options:</b>
• <code>-s</code>: Interactive Dub / Quality / Subtitles selector
• <code>-sn 1</code>: Season number
• <code>-ep 1-5</code> / <code>all</code>: Episode range
• <code>-q 1080</code>: Video quality (1080, 720, 480, best)
• <code>-dub ja-JP</code>: Dub language
• <code>-sub en-US</code> / <code>all</code> / <code>none</code>: Subtitles
• <code>-etp cookie</code>: Save Crunchyroll <code>etp_rt</code> cookie
• <code>-wvd</code>: Reply to a <code>.wvd</code> file to install CDM (Sudo)"""

CRUNCHY_HELP_DICT = {"main": cr_main}

GDL_HELP_DICT = {
    "main": gdl_main,
    "Options": gdl_opt,
}

