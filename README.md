# LMB — High-Speed Telegram Leech & Mirror Bot

A production-ready, high-throughput Telegram Leech & Mirror Bot powered by **cbgram** + **cbcrypto** (Rust MTProto core + `uvloop`), featuring multi-lane parallel Telegram downloads (`HypertgDownload`), strict sequential no-skip Telegram uploads, multi-destination dump routing, interactive video & track tools, and full cloud/debrid/hoster integration.

---

## Core Capabilities

- **Ultra-Fast Telegram Downloads (`HypertgDownload`)**: Opens independent parallel MTProto media lanes across `TgClient.bot`, `TgClient.user`, and helper sessions with `1 MiB` `GetFile` pipelining.
- **Sequential No-Skip Telegram Uploads**: Tasks and multi-part files upload strictly in `natsort` order, prioritizing `LEECH_LOG_CHAT` (with `USER_SESSION_STRING` for `>2 GiB` files) before bot-copying to User PM and configured dump destinations.
- **Download Engines**: Aria2 (`v1.37+`), qBittorrent (`v5+`), SABnzbd+ (`/nzbmirror`, `/nzbleech`, `/nzbsearch`), JDownloader (`/jdmirror`, `/jdleech`), `yt-dlp`, `gallery-dl`, Mega.nz (`MegaSDK`), Google Drive, Rclone, and `tldv.io`.
- **Debrid & Uphosters**: AllDebrid (`-ad`), TorBox (`-tb`), Seedr (`/slink`, `-seedr`), BuzzHeavier (`-bh`), GoFile, PixelDrain, DevUploads, and VikingFile.
- **Media & Archive Processing**: `7z` extract/zip with password & `.001` split support (`-e`, `-z`), image-only zipping (`-zim`), FFmpeg video merging (`-mv`, `-vt`), Track Manager (`-tm`), audio/video conversion (`-ca`, `-cv`), metadata tagging (`-meta`), screenshots (`-ss`), sample videos (`-sv`), thumbnail grid (`-tl`), and auto TMDb thumbnails/covers.

---

## Bot Commands

| Category | Commands |
| :--- | :--- |
| **Mirror** | `/mirror` (`/m`), `/qbmirror` (`/qm`), `/jdmirror` (`/jm`), `/nzbmirror` (`/nm`), `/ytdl` (`/y`), `/gallerydl` (`/gdl`) |
| **Leech** | `/leech` (`/l`), `/qbleech` (`/ql`), `/jdleech` (`/jl`), `/nzbleech` (`/nl`), `/ytdlleech` (`/yl`), `/gallerydlleech` (`/gdlleech`) |
| **Cloud & Tools** | `/clone`, `/count`, `/del`, `/mediainfo`, `/tmv`, `/join`, `/stream` (`/sl`, `/dl`), `/slink` |
| **Settings & Admin** | `/usetting` (`/us`), `/bsetting` (`/bs`), `/status`, `/cancel`, `/cancelall`, `/shell`, `/exec`, `/restart`, `/update` |

> All commands respect `CMD_SUFFIX` when configured.

---

## Complete Task Arguments & Flags

### Core Archive, Selection & Batch Flags

| Flag | Syntax | Description |
| :--- | :--- | :--- |
| **`-e`** | `-e` or `-e <password>` | Extract archives (`zip`, `rar`, `7z`, `tar`, `iso`, `.001` splits, etc.) with optional password and automatic `zipfile`/`unzip`/`tarfile`/`unrar` fallback. |
| **`-s`** | `-s` | Select files/formats before download (Torrents, SABnzbd, JDownloader, Mega, Rclone, or `yt-dlp` quality). |
| **`-z`** | `-z` or `-z <password>` | Compress output into `.zip` with optional password before upload (supports split archives for leech). |
| **`-zim`** / **`-zipimages`** | `-zim` | Pack only image files in the task directory into `Images.zip`, leaving videos and other files untouched. |
| **`-m`** / **`-sd`** | `-m <FolderName>` | Group multiple links/tasks into the same directory (`sameDir`) for combined merging, zipping, or extraction. |
| **`-i`** | `-i <count>` | Process `N` consecutive Telegram messages or inline URLs while preserving all command flags. |
| **`-b`** | `-b` or `-b <start:end>` | Bulk download from a replied text message or `.txt` file (one link per line), optionally sliced by `start:end`. |
| **`-j`** | `-j` | Join split files (`.001`, `.002`, etc.) prior to archiving or upload. |
| **`-mv`** | `-mv` | Merge multiple video files in the folder into a single `.mkv` via FFmpeg concat before upload. |

### Destination, Auth & Routing Flags

| Flag | Syntax | Description |
| :--- | :--- | :--- |
| **`-up`** | `-up <dest>` | Override upload destination: `gd`, `rc`, `rcl`, `remote:path`, `gdrive_id`, `chat_id`, `buzzheavier`, `gofile`, `pixeldrain`, `mtp:`, `mrcc:`, `mt:` (auto-detects `mrcc:` vs `mtp:`), `b:`, or `u:`. |
| **`-ud`** | `-ud <name1,name2\|all>` | Selectively route leech uploads to specific configured user dump destinations. |
| **`-bh`** | `-bh` | Route finished download directly to BuzzHeavier (`BUZZHEAVIER_API` / `BUZZHEAVIER_ACCOUNT_ID`). |
| **`-ad`** | `-ad` | Unlock filehost links or magnets/`.torrent` via AllDebrid (`ALLDEBRID_API_KEY`). |
| **`-tb`** | `-tb` | Download via TorBox (`TORBOX_API_KEY`). |
| **`-seedr`** | `-seedr` | Download magnets via Seedr.cc cloud storage. |
| **`-id`** | `-id <user_id\|@username>` | Run a task on behalf of another user (Owner/Sudo/Auth chats), applying that target user's settings, limits, and DM delivery. |
| **`-rcf`** | `-rcf <flags>` | Per-task Rclone flags (`--key:value\|--key`). |
| **`-au` / `-ap`** | `-au <user> -ap <pass>` | HTTP Basic Auth credentials for direct-link downloads. |
| **`-h`** | `-h <Header: Value>` | Custom HTTP headers for direct-link or `tldv.io` downloads. |

### Media, Naming & Transmission Flags

| Flag | Syntax | Description |
| :--- | :--- | :--- |
| **`-n`** | `-n <New Name>` | Custom rename before upload. |
| **`-ns`** | `-ns <old/new/s \| ...>` | Regex/word substitution rules applied to filenames and captions. |
| **`-t`** | `-t <url\|tg_link\|none>` | Custom thumbnail override (`-t none` disables thumbnail attachment). |
| **`-tl`** | `-tl <WxH>` | Generate a grid thumbnail layout (e.g., `-tl 3x3`). |
| **`-ss`** | `-ss` or `-ss <count>` | Generate video screenshots (default `10`, or custom count like `-ss 6`). |
| **`-sv`** | `-sv` or `-sv <total:clip>` | Generate sample video (default `60s`/`4s`, or custom like `-sv 70:5`). |
| **`-ca` / `-cv`** | `-ca <ext>` / `-cv <ext>` | Convert audio/video streams (supports `+ ext1 ext2` include or `- ext1 ext2` exclude filters). |
| **`-ff`** | `-ff <preset>` | Run configured `FFMPEG_CMDS` presets (supports `mltb.*` placeholders and `-del`). |
| **`-meta`** | `-meta <k=v\|k2=v2>` | Apply custom media metadata tags (`{filename}`, `{basename}`, `{audiolang}`, `{sublang}`, `{year}`). |
| **`-opt`** | `-opt <dict \| k:v\|k2:^9>` | Custom `yt-dlp` / `gallery-dl` options (supports JSON/dict literal or pipe-separated `key:value` with `^` for numbers). |
| **`-tm` / `-vt`** | `-tm` / `-vt` / `-hls` | Interactive Track Manager (`-tm`), Video Tools (`-vt`), or HLS-to-MP4 selector (`-hls`). |
| **`-doc` / `-med`** | `-doc` / `-med` | Force upload as Telegram document (`-doc`) or streamable media (`-med`). |
| **`-hl` / `-bt` / `-ut`** | `-hl` / `-bt` / `-ut` | Telegram transmission mode: Hybrid (`-hl`), Bot-only (`-bt`), or User-session (`-ut`). |
| **`-sp` / `-ses`** | `-sp <size>` / `-ses` | Custom leech split size (`500mb`, `2gb`) and split-extension suffix (`-ses`). |
| **`-d` / `-f` / `-fd` / `-fu`** | `-d [ratio:min]` / `-f` | Torrent seeding (`-d`) and queue force-start (`-f`, `-fd`, `-fu`). |

### Direct User Settings (`/us -s`)

Set user preferences directly from chat without navigating menus:

```text
/us -s AS_DOC=true
/us -s DEFAULT_UPLOAD=gd
/us -s LEECH_PREFIX=[LMB] EQUAL_SPLITS=false
```

---

## Deployment

LMB supports Docker, VPS, Heroku, Koyeb, Render, Railway, and CapRover out of the box:

| Platform | Configuration / Entry Point | Command |
| :--- | :--- | :--- |
| **Docker Compose** | `docker-compose.yml` + `Dockerfile` | `docker compose up -d --build` |
| **VPS (Ubuntu/Debian, sudo)** | `deploy.vps` (`export ACCESS=sudo`) | `export ACCESS=sudo && ./deploy.vps` |
| **VPS (Non-root / no sudo)** | `deploy.vps` / `deploy-user.vps` (`export ACCESS=nonroot`) | `export ACCESS=nonroot && ./deploy.vps` |
| **Heroku (Container)** | `heroku.yml` + `Procfile` + `app.json` | `bash deploy-heroku.sh YOUR_APP_NAME` |
| **Koyeb** | `koyeb.yaml` + `Dockerfile` | Deploy via Koyeb CLI or GitHub (`koyeb.yaml`) |
| **Render** | `render.yaml` + `Dockerfile` | Connect repo as Render Blueprint (`render.yaml`) |
| **Railway** | `railway.toml` + `Dockerfile` | `railway up` or connect GitHub repo |
| **CapRover** | `captain-definition` + `Dockerfile` | Deploy tarball or Git repo via CapRover |

### Required Environment / Config Variables
- `BOT_TOKEN` — Telegram bot token from `@BotFather`
- `OWNER_ID` — Your numeric Telegram user ID
- `TELEGRAM_API` & `TELEGRAM_HASH` — From `my.telegram.org`
- `DATABASE_URL` — MongoDB URI (recommended for persistent settings & task limits)

### Performance Environment Defaults (`start.sh`)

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
