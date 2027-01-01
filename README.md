# LMB — High-Speed Telegram Leech & Mirror Bot

**LMB** is a high-throughput Telegram Leech and Mirror Bot powered by **cbgram** and **cbcrypto** (Rust MTProto core + `uvloop`). It delivers multi-lane parallel Telegram downloads (`HypertgDownload`), sequential no-skip Telegram uploads, a universal Web File Selector (`-s`), instant `<movi-player>` web streaming with `/dl` downloads, smart video/track automation, and full cloud, debrid, and OTT/Crunchyroll integration.

---

## Key Features

- **Multi-Lane Telegram Transfers (`HypertgDownload` & `HypertgUpload`)**: Parallel MTProto media lanes across `TgClient.bot`, `TgClient.user`, and helper sessions with `1 MiB` `GetFile` pipelining, sequential `natsort` uploads, and `>2 GiB` routing via `USER_SESSION_STRING` to `LEECH_LOG_CHAT` with automatic PM/dump fan-out.
- **Universal Web File Selector (`-s`)**: Works across **all** task types (Torrents, Google Drive, Unzip/Archives, Direct/HTTP, Mega, Rclone, SABnzbd, JDownloader) via the dedicated `/app/select` web interface—allowing you to check/uncheck, delete, reorder/shuffle, and save your exact upload order before upload begins.
- **Auto Merge (Default & File No Half)**:
  - **Default Mode**: Merges all videos (plus optional audio/subtitle tracks) into a single file, then splits at `LEECH_SPLIT_SIZE` if larger than the limit.
  - **File No Half Mode**: Packs whole episodes/files under `LEECH_SPLIT_SIZE` without cutting any episode in half, only splitting individual files that exceed `split_size` on their own, with optional dedicated Auto Merge Dump routing.
- **Intro Subtitle Injector**: Prepends styled intro cues (with Unicode font styles, animations, transitions, and positioning) into **all** embedded subtitle tracks and sidecar `.ass`/`.ssa`/`.srt`/`.vtt` files—or creates a new subtitle track when none exists—with **1–60s Duration** or **Full Video** mode.
- **Auto Thumbnail (TMDb + AniList)**: Automatically fetches high-resolution posters/backdrops from TMDb (with AniList GraphQL fallback) using per-show caching and atomic writes, falling back to video frame thumbnails when needed.
- **Full Caption & Real Filename Preservation**: Keeps `{filename}` untruncated in captions while preserving real filenames up to Telegram's 240-byte/char limit.
- **Web Streaming & Instant Downloads (`/stream`, `/sl`, `/dl`)**: Streams Telegram media in the browser via **`<movi-player>`** with multi-lane range-seeking, subtitle tracks, external player intents, and direct `/dl/<token>` downloads.
- **Download Engines & OTT**: Varno (`v3.2+`, Rust aria2 replacement), qBittorrent (`v5+`), SABnzbd+ (`/nzbmirror`, `/nzbleech`, `/nzbsearch`), JDownloader (`/jdmirror`, `/jdleech`), `yt-dlp`, `gallery-dl`, Mega.nz (`MegaSDK`), Google Drive (with per-user `TOKEN_PICKLE`), Rclone, Crunchyroll (`/cr`, `/crl`), OTT (`/ott`, `/ottl`), and `/setwvd` for Widevine `.wvd` device management.
- **Debrid & Uphosters**: AllDebrid (`-ad`), TorBox (`-tb`), Seedr (`/slink`, `-seedr`), BuzzHeavier (`-bh`), GoFile, PixelDrain, DevUploads, and VikingFile.
- **Media & Track Tools**: `7z` extract/compress (`-e`, `-z`), image-only zip (`-zim`), FFmpeg presets (`-ff`), Track Manager (`-tm`, `/tmv`), Video Tools (`-vt`), audio split (`-as`), encode (`-en`), metadata (`-meta`), screenshots (`-ss`), sample clips (`-sv`), and thumbnail grids (`-tl`).

---

## Bot Commands

| Category | Commands |
| :--- | :--- |
| **Mirror** | `/mirror` (`/m`), `/qbmirror` (`/qm`), `/jdmirror` (`/jm`), `/nzbmirror` (`/nm`), `/ytdl` (`/y`), `/gallerydl` (`/gdl`) |
| **Leech** | `/leech` (`/l`, `/lh`), `/qbleech` (`/ql`), `/jdleech` (`/jl`), `/nzbleech` (`/nl`), `/ytdlleech` (`/yl`), `/gallerydlleech` (`/gdlleech`) |
| **Crunchyroll & OTT** | `/crunchy` (`/cr`), `/crunchyleech` (`/crl`), `/ott` (`/jiohotstar`, `/hotstar`, `/prime`, `/mx`, `/vootkids`), `/ottleech` (`/ottl`), `/setwvd` |
| **Stream & Cloud** | `/stream` (`/sl`, `/dl`), `/clone` (`/cl`), `/count`, `/del`, `/leechdel` (`/ldel`), `/list`, `/search`, `/slink`, `/tmv`, `/join` |
| **Settings & Admin** | `/usetting` (`/us`), `/bsetting` (`/bs`), `/status` (`/s`), `/cancel` (`/c`), `/cancelall`, `/shell`, `/exec`, `/restart`, `/log`, `/stats` |

> All commands respect `CMD_SUFFIX` when configured.

---

## Task Arguments & Flags

### Selection, Archive & Batch Flags

| Flag | Syntax | Description |
| :--- | :--- | :--- |
| **`-s`** | `-s` | Open the Universal Web File Selector (`/app/select`) to select, delete, or reorder files before processing/upload. |
| **`-e`** | `-e` or `-e <password>` | Extract archives (`zip`, `rar`, `7z`, `tar`, `iso`, `.001` splits) with an optional password. |
| **`-z`** | `-z` or `-z <password>` | Compress output into a `.zip` archive with an optional password before upload. |
| **`-zim`** / **`-zipimages`** | `-zim` | Pack only image files in the task directory into `Images.zip`. |
| **`-m`** / **`-sd`** | `-m <FolderName>` | Group multiple links or tasks into the same directory (`sameDir`) for merging, zipping, or extraction. |
| **`-i`** | `-i <count>` | Process `N` consecutive Telegram messages or inline URLs while preserving all flags. |
| **`-b`** | `-b` or `-b <start:end>` | Bulk download from a replied text message or `.txt` file, optionally sliced by `start:end`. |
| **`-j`** | `-j` | Join split files (`.001`, `.002`, etc.) prior to archiving or upload. |

### Merge, Media & Upload Flags

| Flag | Syntax | Description |
| :--- | :--- | :--- |
| **`-am`** / **`-merge`** | `-am` or `-merge` | Force Auto Merge (videos + audio/subtitle tracks) for the task, respecting Default or File No Half mode. |
| **`-mv`** | `-mv` | Merge multiple video files via FFmpeg concat (also supports File No Half batching). |
| **`-tm`** / **`-vt`** | `-tm` / `-vt` | Open Track Manager or Video Tools (`-en`, `-as`, `-meta`, `-ss`, `-sv`, `-tl`). |
| **`-n`** | `-n <NewName>` | Rename the downloaded file or folder. |
| **`-sp`** | `-sp <size>` | Override split size (e.g. `-sp 2gb`, `-sp 1900mb`). |
| **`-ud`** | `-ud <name1,name2\|all>` | Route leeched files to specific configured User Dump destinations. |
| **`-up`** | `-up <dest>` | Override upload destination (Drive ID, Rclone remote, or chat ID). |
| **`-doc`** / **`-med`** | `-doc` / `-med` | Force upload as Telegram Document or Media. |
| **`-rcf`** / **`-h`** | `-rcf <flags>` / `-h <hdr>` | Pass extra Rclone flags or custom HTTP headers. |
| **`-ad`** / **`-tb`** / **`-bh`** / **`-seedr`** | `-ad` / `-tb` / `-bh` / `-seedr` | Route link through AllDebrid, TorBox, BuzzHeavier, or Seedr. |

---

## Deployment

### VPS (Recommended)

1. Configure your credentials in `config.py` (or export environment variables in your shell).
2. Run the deployment script:
   ```bash
   bash deploy.vps
   ```
   `deploy.vps` builds the Docker image, starts `lmb-1`, verifies container startup, and prints logs if any credential or service check fails.

### Docker Compose

```bash
docker compose up -d --build
```

---

## License

This project is licensed under the **GNU General Public License v3.0** — see [LICENSE](LICENSE) for details.
