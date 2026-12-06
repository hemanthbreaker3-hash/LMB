# LMB — High-Speed Telegram Leech & Mirror Bot

A high-throughput Telegram Leech & Mirror Bot powered by **cbgram** + **cbcrypto** (Rust MTProto core + `uvloop`), featuring multi-lane parallel Telegram downloads (`HypertgDownload`), sequential no-skip Telegram uploads, `<movi-player>` web streaming + direct `/dl` downloads, interactive video & track tools, and full cloud/debrid/hoster integration.

---

## Core Capabilities

- **Multi-Lane Telegram Transfers (`HypertgDownload`)**: Opens parallel MTProto media lanes across `TgClient.bot`, `TgClient.user`, and helper sessions with `1 MiB` `GetFile` pipelining.
- **Sequential No-Skip Uploads**: Multi-part and batch files upload strictly in `natsort` order, routing `>2 GiB` files via `USER_SESSION_STRING` to `LEECH_LOG_CHAT` and bot-copying to User PM and configured dump destinations.
- **Web Streaming & Direct Downloads (`/stream`, `/sl`, `/dl`)**: Streams Telegram media directly in the browser via **`<movi-player>`** with instant range-seeking, subtitle tracks, and direct `/dl/<token>` downloads (no `LEECH_LOG_CHAT` copy required, persistent across restarts).
- **Download Engines**: Aria2 (`v1.37+`), qBittorrent (`v5+`), SABnzbd+ (`/nzbmirror`, `/nzbleech`, `/nzbsearch`), JDownloader (`/jdmirror`, `/jdleech`), `yt-dlp`, `gallery-dl`, Mega.nz (`MegaSDK`), Google Drive, Rclone, and `tldv.io`.
- **Debrid & Uphosters**: AllDebrid (`-ad`), TorBox (`-tb`), Seedr (`/slink`, `-seedr`), BuzzHeavier (`-bh`), GoFile, PixelDrain, DevUploads, and VikingFile.
- **Media & Archive Processing**: `7z` extract/zip with password & `.001` split support (`-e`, `-z`), image-only zipping (`-zim`), FFmpeg video merging (`-mv`, `-vt`), Track Manager (`-tm`), audio/video conversion (`-ca`, `-cv`), metadata tagging (`-meta`), screenshots (`-ss`), sample videos (`-sv`), thumbnail grid (`-tl`), and auto TMDb covers.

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
| **`-e`** | `-e` or `-e <password>` | Extract archives (`zip`, `rar`, `7z`, `tar`, `iso`, `.001` splits) with optional password. |
| **`-s`** | `-s` | Select files/formats before download (Torrents, SABnzbd, JDownloader, Mega, Rclone, or `yt-dlp`). |
| **`-z`** | `-z` or `-z <password>` | Compress output into `.zip` with optional password before upload (supports split archives). |
| **`-zim`** / **`-zipimages`** | `-zim` | Pack only images in the task directory into `Images.zip`. |
| **`-m`** / **`-sd`** | `-m <FolderName>` | Group multiple links/tasks into the same directory (`sameDir`) for merging, zipping, or extraction. |
| **`-i`** | `-i <count>` | Process `N` consecutive Telegram messages or inline URLs while preserving all flags. |
| **`-b`** | `-b` or `-b <start:end>` | Bulk download from a replied text message or `.txt` file, optionally sliced by `start:end`. |
| **`-j`** | `-j` | Join split files (`.001`, `.002`, etc.) prior to archiving or upload. |
| **`-mv`** | `-mv` | Merge multiple video files in the folder into a single `.mkv` via FFmpeg concat (with automatic mixed-codec fallback). |

### Destination, Auth & Routing Flags

| Flag | Syntax | Description |
| :--- | :--- | :--- |
| **`-up`** | `-up <dest>` | Override upload destination (`gd`, `rc`, `rcl`, `remote:path`, `gdrive_id`, `chat_id`, `buzzheavier`, `gofile`, `pixeldrain`, `mtp:`, `mrcc:`, `mt:`, `b:`, `u:`). |
| **`-ud`** | `-ud <name1,name2\|all>` | Route leech uploads to specific configured user dump destinations. |
| **`-bh`** / **`-ad`** / **`-tb`** / **`-seedr`** | `-bh` / `-ad` / `-tb` / `-seedr` | Upload to BuzzHeavier (`-bh`), or resolve via AllDebrid (`-ad`), TorBox (`-tb`), or Seedr (`-seedr`). |
| **`-id`** | `-id <user_id\|@username>` | Run a task on behalf of another user (Owner/Sudo/Auth chats), applying their settings and DM delivery. |
| **`-rcf`** | `-rcf <flags>` | Per-task Rclone flags (`--key:value\|--key`). |
| **`-au` / `-ap` / `-h`** | `-au <u> -ap <p> -h <K: V>` | HTTP Basic Auth credentials and custom HTTP headers for direct-link downloads. |

### Media, Naming & Transmission Flags

| Flag | Syntax | Description |
| :--- | :--- | :--- |
| **`-n`** / **`-ns`** | `-n <Name>` / `-ns <old/new/s>` | Custom rename (`-n`) and regex/word substitution (`-ns`). |
| **`-t`** / **`-tl`** | `-t <url\|tg_link\|none>` / `-tl <WxH>` | Custom thumbnail override (`-t`) or grid thumbnail layout (`-tl 3x3`). |
| **`-ss`** / **`-sv`** | `-ss [count]` / `-sv [total:clip]` | Generate screenshots (`-ss`) or sample video (`-sv`). |
| **`-ca` / `-cv`** | `-ca <ext>` / `-cv <ext>` | Convert audio/video streams (supports `+ ext` include / `- ext` exclude filters). |
| **`-ff`** / **`-meta`** / **`-opt`** | `-ff <preset>` / `-meta <k=v>` / `-opt <k:v>` | Run `FFMPEG_CMDS` presets, apply media metadata tags, or pass custom `yt-dlp`/`gallery-dl` options. |
| **`-tm` / `-vt` / `-hls`** | `-tm` / `-vt` / `-hls` | Interactive Track Manager (`-tm`), Video Tools (`-vt`: Video+Audio, Video+Sub, Trim, etc.), or HLS-to-MP4 (`-hls`). |
| **`-doc` / `-med`** | `-doc` / `-med` | Force upload as Telegram document (`-doc`) or streamable media (`-med`). |
| **`-hl` / `-bt` / `-ut`** | `-hl` / `-bt` / `-ut` | Telegram transmission mode: Hybrid (`-hl`), Bot-only (`-bt`), or User-session (`-ut`). |
| **`-sp` / `-ses`** | `-sp <size>` / `-ses` | Custom leech split size (`500mb`, `2gb`) and split-extension suffix (`-ses`). |
| **`-d` / `-f` / `-fd` / `-fu`** | `-d [ratio:min]` / `-f` | Torrent seeding (`-d`) and queue force-start (`-f`, `-fd`, `-fu`). |

### Direct User Settings & Premium Emoji Packs

Set user preferences directly in chat:

```text
/us -s AS_DOC=true
/us -s DEFAULT_UPLOAD=gd
/us -s LEECH_PREFIX=[LMB] EQUAL_SPLITS=false
```

Owners can configure custom Telegram Premium Emoji status packs directly from **`/bs` → Bot UI / Status Emoji Pack**.

---

## Deployment

LMB supports Docker, VPS (both `sudo` and non-root servers), Heroku, Koyeb, Render, Railway, and CapRover:

| Platform / Mode | Entry Point | Command |
| :--- | :--- | :--- |
| **VPS (with `sudo` / Docker)** | `deploy.vps` | `export ACCESS=sudo && ./deploy.vps` |
| **VPS (Non-root / no `sudo`)** | `deploy.vps` → `deploy-user.vps` | `export ACCESS=nonroot && ./deploy.vps` |
| **Docker Compose** | `docker-compose.yml` + `Dockerfile` | `docker compose up -d --build` |
| **Heroku (Container)** | `heroku.yml` + `Procfile` + `app.json` | `bash deploy-heroku.sh YOUR_APP_NAME` |
| **Koyeb / Render / Railway / CapRover** | `koyeb.yaml` / `render.yaml` / `railway.toml` / `captain-definition` | Connect repository or deploy with platform CLI |

> When `ACCESS` is unset, `deploy.vps` defaults to `auto` and automatically switches to `nonroot` mode if the current user is not in `sudoers`.

### Required Environment Variables

- `BOT_TOKEN` — Telegram bot token from `@BotFather`
- `OWNER_ID` — Numeric Telegram user ID of the bot owner
- `TELEGRAM_API` & `TELEGRAM_HASH` — API credentials from `my.telegram.org`
- `DATABASE_URL` — MongoDB URI for persistent user/bot settings, stream tokens, and task resume

### Performance Defaults (`start.sh`)

```env
CBGRAM_RUST_CORE=1
CBGRAM_UVLOOP=1
CBGRAM_MAX_CONCURRENT=512
CBGRAM_WORKERS=128
BOT_THREAD_POOL_SIZE=256
```

---

## License

Licensed under the [GNU General Public License v3.0](LICENSE).
