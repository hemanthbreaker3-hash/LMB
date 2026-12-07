# LMB — High-Speed Telegram Leech & Mirror Bot

LMB is a high-throughput Telegram Leech and Mirror Bot powered by **cbgram** and **cbcrypto** (Rust MTProto core + `uvloop`). It delivers multi-lane parallel Telegram downloads (`HypertgDownload`), sequential no-skip Telegram uploads, instant `<movi-player>` web streaming with direct `/dl` downloads, interactive video and track tools, and full cloud, debrid, and filehost integration.

---

## Key Features

- **Multi-Lane Telegram Transfers (`HypertgDownload`)**: Opens parallel MTProto media lanes across `TgClient.bot`, `TgClient.user`, and helper sessions with `1 MiB` `GetFile` pipelining—delivering fast speeds even in bot-only mode without `USER_SESSION_STRING`.
- **Sequential No-Skip Uploads**: Uploads multi-part and batch files strictly in `natsort` order, routing `>2 GiB` files through `USER_SESSION_STRING` to `LEECH_LOG_CHAT` and copying to User PM and configured dump destinations.
- **Web Streaming & Instant Downloads (`/stream`, `/sl`, `/dl`)**: Streams Telegram media in the browser exclusively via **`<movi-player>`** with multi-lane range-seeking, subtitle tracks, external player intents, and immediate-start `/dl/<token>` downloads.
- **Download Engines**: Aria2 (`v1.37+`), qBittorrent (`v5+`), SABnzbd+ (`/nzbmirror`, `/nzbleech`, `/nzbsearch`), JDownloader (`/jdmirror`, `/jdleech`), `yt-dlp`, `gallery-dl`, Mega.nz (`MegaSDK`), Google Drive, Rclone, and `tldv.io`.
- **Debrid & Uphosters**: AllDebrid (`-ad`), TorBox (`-tb`), Seedr (`/slink`, `-seedr`), BuzzHeavier (`-bh`), GoFile, PixelDrain, DevUploads, and VikingFile.
- **Media & Archive Processing**: `7z` extraction and compression with password and `.001` split support (`-e`, `-z`), image-only archiving (`-zim`), FFmpeg video merging (`-mv`, `-vt`), Track Manager (`-tm`), audio/video conversion (`-ca`, `-cv`), metadata tagging (`-meta`), screenshots (`-ss`), sample clips (`-sv`), thumbnail grids (`-tl`), and automatic TMDb artwork.
- **Telegram Premium Emoji Support**: Automatically maps configured `PREMIUM_EMOJI_PACK` / `PREMIUM_EMOJIS` across status updates, menus, and bot messages.

---

## Bot Commands

| Category | Commands |
| :--- | :--- |
| **Mirror** | `/mirror` (`/m`), `/qbmirror` (`/qm`), `/jdmirror` (`/jm`), `/nzbmirror` (`/nm`), `/ytdl` (`/y`), `/gallerydl` (`/gdl`) |
| **Leech** | `/leech` (`/l`), `/qbleech` (`/ql`), `/jdleech` (`/jl`), `/nzbleech` (`/nl`), `/ytdlleech` (`/yl`), `/gallerydlleech` (`/gdlleech`) |
| **Stream & Cloud** | `/stream` (`/sl`, `/dl`), `/clone`, `/count`, `/del`, `/mediainfo`, `/tmv`, `/join`, `/slink` |
| **Settings & Admin** | `/usetting` (`/us`), `/bsetting` (`/bs`), `/status`, `/cancel`, `/cancelall`, `/shell`, `/exec`, `/restart`, `/update` |

> All commands respect `CMD_SUFFIX` when configured.

---

## Task Arguments & Flags

### Archive, Selection & Batch Flags

| Flag | Syntax | Description |
| :--- | :--- | :--- |
| **`-e`** | `-e` or `-e <password>` | Extract archives (`zip`, `rar`, `7z`, `tar`, `iso`, `.001` splits) with an optional password. |
| **`-s`** | `-s` | Select files or formats before downloading (Torrents, SABnzbd, JDownloader, Mega, Rclone, or `yt-dlp`). |
| **`-z`** | `-z` or `-z <password>` | Compress output into a `.zip` archive with an optional password before upload. |
| **`-zim`** / **`-zipimages`** | `-zim` | Pack only image files in the task directory into `Images.zip`. |
| **`-m`** / **`-sd`** | `-m <FolderName>` | Group multiple links or tasks into the same directory (`sameDir`) for merging, zipping, or extraction. |
| **`-i`** | `-i <count>` | Process `N` consecutive Telegram messages or inline URLs while preserving all flags. |
| **`-b`** | `-b` or `-b <start:end>` | Bulk download from a replied text message or `.txt` file, optionally sliced by `start:end`. |
| **`-j`** | `-j` | Join split files (`.001`, `.002`, etc.) prior to archiving or upload. |
| **`-mv`** | `-mv` | Merge multiple video files in the folder into a single `.mkv` via FFmpeg concat (with automatic mixed-codec fallback). |

### Destination, Auth & Routing Flags

| Flag | Syntax | Description |
| :--- | :--- | :--- |
| **`-up`** | `-up <dest>` | Override upload destination (`gd`, `rc`, `rcl`, `remote:path`, `gdrive_id`, `chat_id`, `buzzheavier`, `gofile`, `pixeldrain`, `mtp:`, `mrcc:`, `mt:`, `b:`, `u:`). |
| **`-ud`** | `-ud <name1,name2\|all>` | Route leech uploads to specific configured user dump destinations. |
| **`-bh`** / **`-ad`** / **`-tb`** / **`-seedr`** | `-bh` / `-ad` / `-tb` / `-seedr` | Upload to BuzzHeavier (`-bh`), or resolve links via AllDebrid (`-ad`), TorBox (`-tb`), or Seedr (`-seedr`). |
| **`-id`** | `-id <user_id\|@username>` | Run a task on behalf of another user (Owner/Sudo/Auth chats), applying their settings and DM delivery. |
| **`-rcf`** | `-rcf <flags>` | Pass per-task Rclone flags (`--key:value\|--key`). |
| **`-au` / `-ap` / `-h`** | `-au <u> -ap <p> -h <K: V>` | Supply HTTP Basic Auth credentials and custom HTTP headers for direct-link downloads. |

### Media, Naming & Transmission Flags

| Flag | Syntax | Description |
| :--- | :--- | :--- |
| **`-n`** / **`-ns`** | `-n <Name>` / `-ns <old/new/s>` | Custom rename (`-n`) and regex/word substitution (`-ns`). |
| **`-t`** / **`-tl`** | `-t <url\|tg_link\|none>` / `-tl <WxH>` | Custom thumbnail override (`-t`) or grid thumbnail layout (`-tl 3x3`). |
| **`-ss`** / **`-sv`** | `-ss [count]` / `-sv [total:clip]` | Generate video screenshots (`-ss`) or a sample clip (`-sv`). |
| **`-ca` / `-cv`** | `-ca <ext>` / `-cv <ext>` | Convert audio or video streams (supports `+ ext` include and `- ext` exclude filters). |
| **`-ff`** / **`-meta`** / **`-opt`** | `-ff <preset>` / `-meta <k=v>` / `-opt <k:v>` | Run `FFMPEG_CMDS` presets, apply media metadata tags, or pass custom `yt-dlp`/`gallery-dl` options. |
| **`-tm` / `-vt` / `-hls`** | `-tm` / `-vt` / `-hls` | Open Track Manager (`-tm`), Video Tools (`-vt`), or HLS-to-MP4 conversion (`-hls`). |
| **`-doc` / `-med`** | `-doc` / `-med` | Force upload as a Telegram document (`-doc`) or streamable media (`-med`). |
| **`-hl` / `-bt` / `-ut`** | `-hl` / `-bt` / `-ut` | Choose Telegram transmission mode: Hybrid (`-hl`), Bot-only (`-bt`), or User-session (`-ut`). |
| **`-sp` / `-ses`** | `-sp <size>` / `-ses` | Set a custom leech split size (`500mb`, `2gb`) and split-extension suffix (`-ses`). |
| **`-d` / `-f` / `-fd` / `-fu`** | `-d [ratio:min]` / `-f` | Configure torrent seeding (`-d`) or queue force-start (`-f`, `-fd`, `-fu`). |

### Direct User Settings & Premium Emoji Packs

Configure user settings directly in chat:

```text
/us -s AS_DOC=true
/us -s DEFAULT_UPLOAD=gd
/us -s LEECH_PREFIX=[LMB] EQUAL_SPLITS=false
```

Bot owners can set custom Telegram Premium Emoji packs under **`/bs` → Bot UI / Status Emoji Pack**.

---

## Deployment

LMB supports Docker, VPS (`sudo` and non-root servers), Heroku, Koyeb, Render, Railway, and CapRover:

| Platform / Mode | Entry Point | Command |
| :--- | :--- | :--- |
| **VPS (`sudo` / Docker)** | `deploy.vps` | `export ACCESS=sudo && ./deploy.vps` |
| **VPS (Non-root / no `sudo`)** | `deploy.vps` → `deploy-user.vps` | `export ACCESS=nonroot && ./deploy.vps` |
| **Docker Compose** | `docker-compose.yml` + `Dockerfile` | `docker compose up -d --build` |
| **Heroku (Container)** | `heroku.yml` + `Procfile` + `app.json` | `bash deploy-heroku.sh YOUR_APP_NAME` |
| **Koyeb / Render / Railway / CapRover** | `koyeb.yaml` / `render.yaml` / `railway.toml` / `captain-definition` | Connect repository or deploy via platform CLI |

> When `ACCESS` is unset, `deploy.vps` defaults to `auto` and automatically switches to `nonroot` mode if the user is not in `sudoers`.

### Required Environment Variables

- `BOT_TOKEN` — Telegram bot token from `@BotFather`
- `OWNER_ID` — Numeric Telegram user ID of the bot owner
- `TELEGRAM_API` & `TELEGRAM_HASH` — API credentials from `my.telegram.org`
- `DATABASE_URL` — MongoDB URI for persistent settings, stream tokens, and task resume

### Performance Defaults (`start.sh`)

```env
CBGRAM_RUST_CORE=1
CBGRAM_UVLOOP=1
CBGRAM_MAX_CONCURRENT=1024
CBGRAM_WORKERS=256
BOT_THREAD_POOL_SIZE=256
```

---

## License

Licensed under the [GNU General Public License v3.0](LICENSE).
