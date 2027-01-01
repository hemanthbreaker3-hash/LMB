from aioshutil import rmtree as aiormtree, move
from asyncio import create_subprocess_exec, sleep, wait_for
from asyncio.subprocess import PIPE, DEVNULL
from psutil import disk_usage
from os import path as ospath, readlink, walk
from re import I, escape, search as re_search, split as re_split

from aiofiles.os import (
    listdir,
    remove,
    rmdir,
    symlink,
    makedirs as aiomakedirs,
    path as aiopath,
    readlink as aioreadlink,
)
from magic import Magic

from ... import DOWNLOAD_DIR, LOGGER
from ...core.torrent_manager import TorrentManager
from .bot_utils import cmd_exec, sync_to_async
from .exceptions import NotSupportedExtractionArchive

ARCH_EXT = [
    ".tar.bz2",
    ".tar.gz",
    ".tar.xz",
    ".tar.zst",
    ".tar.lzma",
    ".zip.001",
    ".7z.001",
    ".rar.001",
    ".tar.001",
    ".tbz2",
    ".tgz",
    ".txz",
    ".lzma2",
    ".lzma86",
    ".lzma",
    ".bz2",
    ".gz",
    ".gzip",
    ".tar",
    ".zip",
    ".7z",
    ".rar",
    ".zst",
    ".zstd",
    ".cbz",
    ".cbr",
    ".iso",
    ".wim",
    ".cab",
    ".apm",
    ".arj",
    ".chm",
    ".cpio",
    ".cramfs",
    ".deb",
    ".dmg",
    ".fat",
    ".hfs",
    ".lzh",
    ".mbr",
    ".msi",
    ".mslz",
    ".nsis",
    ".ntfs",
    ".rpm",
    ".squashfs",
    ".udf",
    ".vhd",
    ".vhdx",
    ".vdi",
    ".vmdk",
    ".xar",
    ".z",
    ".001",
]


FIRST_SPLIT_REGEX = (
    r"\.part0*1\.rar$|\.7z\.0*1$|\.zip\.0*1$|\.rar\.0*1$|\.tar\.0*1$|\.\w+\.0*1$|^[^.]+\.0*1$|^(?!.*\.part\d+\.rar$).*\.rar$"
)

SPLIT_REGEX = r"\.\w+\.\d{3}$|\.r\d+$|\.7z\.\d+$|\.z\d+$|\.zip\.\d+$|\.rar\.\d+$|\.tar\.\d+$|\.part\d+\.rar$"


def is_first_archive_split(file):
    return bool(re_search(FIRST_SPLIT_REGEX, file.lower(), I))


def is_archive(file):
    if not file:
        return False
    name = str(file).strip().lower()
    # Prefer basename so directory paths ending with archive-looking segments still match
    base = ospath.basename(name)
    return base.endswith(tuple(ARCH_EXT)) or name.endswith(tuple(ARCH_EXT))


def is_archive_split(file):
    return bool(re_search(SPLIT_REGEX, file.lower(), I))


async def clean_target(opath):
    if await aiopath.exists(opath):
        LOGGER.info(f"Cleaning Target: {opath}")
        try:
            if await aiopath.isdir(opath):
                await aiormtree(opath, ignore_errors=True)
            else:
                await remove(opath)
        except Exception as e:
            LOGGER.error(str(e))


async def clean_download(opath):
    if await aiopath.exists(opath):
        LOGGER.info(f"Cleaning Download: {opath}")
        try:
            await aiormtree(opath, ignore_errors=True)
        except Exception as e:
            LOGGER.error(str(e))


async def clean_all():
    await TorrentManager.remove_all()
    LOGGER.info("Cleaning Download Directory")
    await cmd_exec(["rm", "-rf", DOWNLOAD_DIR])
    await aiomakedirs(DOWNLOAD_DIR, exist_ok=True)


async def clean_unwanted(opath):
    LOGGER.info(f"Cleaning unwanted files/folders: {opath}")
    for dirpath, _, files in await sync_to_async(walk, opath, topdown=False):
        for filee in files:
            f_path = ospath.join(dirpath, filee)
            if filee.strip().endswith(".parts") and filee.startswith("."):
                await remove(f_path)
        if dirpath.strip().endswith(".unwanted"):
            await aiormtree(dirpath, ignore_errors=True)
    for dirpath, _, files in await sync_to_async(walk, opath, topdown=False):
        if not await listdir(dirpath):
            await rmdir(dirpath)


async def check_storage_threshold(size, threshold, io_task=False, alloc=False):
    free = (await sync_to_async(disk_usage, DOWNLOAD_DIR)).free
    return free >= (threshold + (size * (2 if io_task else 1) if not alloc else 0))


async def get_path_size(opath):
    total_size = 0
    if await aiopath.isfile(opath):
        if await aiopath.islink(opath):
            opath = await aioreadlink(opath)
        return await aiopath.getsize(opath)
    for root, _, files in await sync_to_async(walk, opath):
        for f in files:
            abs_path = ospath.join(root, f)
            if await aiopath.islink(abs_path):
                abs_path = await aioreadlink(abs_path)
            total_size += await aiopath.getsize(abs_path)
    return total_size


async def count_files_and_folders(opath):
    total_files = 0
    total_folders = 0
    for _, dirs, files in await sync_to_async(walk, opath):
        total_files += len(files)
        total_folders += len(dirs)
    return total_folders, total_files


def get_base_name(orig_path, raise_on_fail=False):
    """Return path with known archive extension stripped.

    When the path does not end with a recognised archive suffix (e.g. magic-
    detected archives, or names that lost their extension), fall back to
    os.path.splitext.  Only raise NotSupportedExtractionArchive when
    raise_on_fail=True (used by duplicate-check paths that need a hard fail).
    """
    if not orig_path:
        if raise_on_fail:
            raise NotSupportedExtractionArchive("File format not supported for extraction")
        return ""
    clean_p = str(orig_path).strip()
    # Multi-part RAR: name.part01.rar / name.part1.rar
    if re_search(r"\.part\d+\.rar$", clean_p, I):
        return re_split(r"\.part\d+\.rar$", clean_p, maxsplit=1, flags=I)[0]
    # Longest known archive extension first (tar.gz before .gz, etc.)
    sorted_exts = sorted(ARCH_EXT, key=len, reverse=True)
    lower = clean_p.lower()
    extension = next((ext for ext in sorted_exts if lower.endswith(ext)), "")
    if extension:
        # Case-insensitive strip of the exact extension suffix
        return re_split(f"{escape(extension)}$", clean_p, maxsplit=1, flags=I)[0]
    if is_first_archive_split(clean_p) or is_archive_split(clean_p):
        return ospath.splitext(clean_p)[0]
    # Fallback: strip last extension so magic-detected / odd-named archives
    # do not crash post-extract cleanup or caption logic.
    base, ext = ospath.splitext(clean_p)
    if ext:
        return base
    if raise_on_fail:
        raise NotSupportedExtractionArchive("File format not supported for extraction")
    return clean_p


async def create_recursive_symlink(source, destination):
    if ospath.isdir(source):
        await aiomakedirs(destination, exist_ok=True)
        for item in await listdir(source):
            item_source = ospath.join(source, item)
            item_dest = ospath.join(destination, item)
            await create_recursive_symlink(item_source, item_dest)
    elif ospath.isfile(source):
        try:
            await symlink(source, destination)
        except FileExistsError:
            LOGGER.error(f"Shortcut already exists: {destination}")
        except Exception as e:
            LOGGER.error(f"Error creating shortcut for {source}: {e}")


def get_mime_type(file_path):
    if ospath.islink(file_path):
        file_path = readlink(file_path)
    mime = Magic(mime=True)
    mime_type = mime.from_file(file_path)
    mime_type = mime_type or "text/plain"
    return mime_type


async def remove_excluded_files(fpath, ee):
    for root, _, files in await sync_to_async(walk, fpath):
        if root.strip().endswith("/yt-dlp-thumb"):
            continue
        for f in files:
            if f.strip().lower().endswith(tuple(ee)):
                await remove(ospath.join(root, f))


async def move_and_merge(source, destination, mid):
    if not await aiopath.exists(destination):
        await aiomakedirs(destination, exist_ok=True)
    for item in await listdir(source):
        item = item.strip()
        src_path = f"{source}/{item}"
        dest_path = f"{destination}/{item}"
        if await aiopath.isdir(src_path):
            if await aiopath.exists(dest_path):
                await move_and_merge(src_path, dest_path, mid)
            else:
                await move(src_path, dest_path)
        else:
            if item.endswith((".aria2", ".!qB")):
                continue
            if await aiopath.exists(dest_path):
                dest_path = f"{destination}/{mid}-{item}"
            await move(src_path, dest_path)


async def join_files(opath):
    files = await listdir(opath)
    results = []
    exists = False
    for file_ in files:
        if re_search(r"\.0+2$", file_) and await sync_to_async(
            get_mime_type, f"{opath}/{file_}"
        ) not in ["application/x-7z-compressed", "application/zip"]:
            exists = True
            final_name = file_.rsplit(".", 1)[0]
            fpath = f"{opath}/{final_name}"
            cmd = f'cat "{fpath}."* > "{fpath}"'
            _, stderr, code = await cmd_exec(cmd, True)
            if code != 0:
                LOGGER.error(f"Failed to join {final_name}, stderr: {stderr}")
                if await aiopath.isfile(fpath):
                    await remove(fpath)
            else:
                results.append(final_name)

    if not exists:
        LOGGER.warning("No files to join!")
    elif results:
        LOGGER.info("Join Completed!")
        for res in results:
            for file_ in files:
                if re_search(rf"{escape(res)}\.0[0-9]+$", file_):
                    await remove(f"{opath}/{file_}")


async def split_file(f_path, split_size, listener):
    if listener.is_cancelled:
        return False
    f_size = await get_path_size(f_path)
    parts = -(-f_size // split_size)
    digits = max(2, len(str(parts)))
    split_mode = getattr(listener, "split_mode", "part")
    dir_path, file_name = ospath.split(f_path)
    base_name, extension = ospath.splitext(file_name)
    prefix = f"{base_name}.part" if split_mode == "part" else f"{base_name}."
    out_prefix = ospath.join(dir_path, prefix)

    listener.subproc = await create_subprocess_exec(
        "split",
        "--numeric-suffixes=1",
        f"--suffix-length={digits}",
        f"--bytes={split_size}",
        f_path,
        out_prefix,
        stderr=PIPE,
    )
    _, stderr = await listener.subproc.communicate()
    code = listener.subproc.returncode
    if listener.is_cancelled:
        return False
    if code == -9:
        listener.is_cancelled = True
        return False
    elif code != 0:
        try:
            stderr = stderr.decode().strip()
        except Exception:
            stderr = "Unable to decode the error!"
        LOGGER.error(f"{stderr}. Split Document: {f_path}")
        return False

    if extension:
        for item in await listdir(dir_path):
            if item.startswith(prefix) and not item.endswith(extension):
                old_p = ospath.join(dir_path, item)
                new_p = f"{old_p}{extension}"
                await move(old_p, new_p)

    return True


class SevenZ:
    def __init__(self, listener):
        self._listener = listener
        self._processed_bytes = 0
        self._percentage = "0%"

    @property
    def processed_bytes(self):
        return self._processed_bytes

    @property
    def progress(self):
        return self._percentage

    async def _sevenz_progress(self):
        pattern = r"(\d+)\s+bytes|Total Physical Size\s*=\s*(\d+)"
        while not (
            self._listener.subproc.returncode is not None
            or self._listener.is_cancelled
            or self._listener.subproc.stdout.at_eof()
        ):
            try:
                line = await wait_for(self._listener.subproc.stdout.readline(), 2)
            except Exception:
                break
            line = line.decode().strip()
            if match := re_search(pattern, line):
                self._listener.subsize = int(match[1] or match[2])
            await sleep(0.05)
        s = b""
        while not (
            self._listener.is_cancelled
            or self._listener.subproc.returncode is not None
            or self._listener.subproc.stdout.at_eof()
        ):
            try:
                char = await wait_for(self._listener.subproc.stdout.read(1), 60)
            except Exception:
                break
            if not char:
                break
            s += char
            if char == b"%":
                try:
                    self._percentage = s.decode().rsplit(" ", 1)[-1].strip()
                    self._processed_bytes = (
                        int(self._percentage.strip("%")) / 100
                    ) * self._listener.subsize
                except Exception:
                    self._processed_bytes = 0
                    self._percentage = "0%"
                s = b""
            await sleep(0.05)

        self._processed_bytes = 0
        self._percentage = "0%"

    async def extract(self, f_path, t_path, pswd):
        await aiomakedirs(t_path, exist_ok=True)
        try:
            before_entries = set(await listdir(t_path))
        except Exception:
            before_entries = set()

        def _has_new_entries():
            try:
                import os as _os
                return len(set(_os.listdir(t_path)) - before_entries) > 0
            except Exception:
                return False

        cmd = [
            "7z",
            "x",
            f"-p{pswd or ''}",
            f_path,
            f"-o{t_path}",
            "-aot",
            "-y",
            "-xr!@PaxHeader",
            "-bsp1",
            "-bse1",
            "-bb3",
        ]
        if self._listener.is_cancelled:
            return False
        code = 1
        stderr = b""
        try:
            self._listener.subproc = await create_subprocess_exec(
                *cmd,
                stdin=DEVNULL,
                stdout=PIPE,
                stderr=PIPE,
            )
            try:
                await self._sevenz_progress()
            except Exception:
                pass
            _, stderr = await self._listener.subproc.communicate()
            code = self._listener.subproc.returncode
        except FileNotFoundError:
            code = 127
        if self._listener.is_cancelled:
            return False
        if code == -9:
            self._listener.is_cancelled = True
            return False
        # 7z exit code 1 is a non-fatal warning (files were extracted)
        if code in (0, 1) and await aiopath.isdir(t_path) and await sync_to_async(_has_new_entries):
            return 0

        # Fallback to Python zipfile / unzip / tarfile / unrar if 7z failed
        low_path = f_path.strip().lower()
        if low_path.endswith(".zip"):
            try:
                import zipfile
                def _uz():
                    with zipfile.ZipFile(f_path, "r") as zf:
                        pwd_bytes = pswd.encode("utf-8") if pswd else None
                        zf.extractall(t_path, pwd=pwd_bytes)
                await sync_to_async(_uz)
                if await aiopath.isdir(t_path) and await sync_to_async(_has_new_entries):
                    LOGGER.info(f"Extracted {f_path} via zipfile fallback")
                    return 0
            except Exception as z_err:
                LOGGER.warning(f"zipfile fallback failed for {f_path}: {z_err}")
            try:
                u_cmd = ["unzip", "-o", "-q"]
                if pswd:
                    u_cmd.extend(["-P", pswd])
                u_cmd.extend([f_path, "-d", t_path])
                _, _, u_rc = await cmd_exec(u_cmd)
                if u_rc in (0, 1) and await sync_to_async(_has_new_entries):
                    LOGGER.info(f"Extracted {f_path} via unzip fallback")
                    return 0
            except Exception:
                pass
        elif low_path.endswith((".tar", ".tar.gz", ".tgz", ".tar.bz2", ".tbz2", ".tar.xz", ".txz")):
            try:
                import tarfile
                def _utar():
                    with tarfile.open(f_path, "r:*") as tf:
                        tf.extractall(t_path)
                await sync_to_async(_utar)
                if await aiopath.isdir(t_path) and await sync_to_async(_has_new_entries):
                    LOGGER.info(f"Extracted {f_path} via tarfile fallback")
                    return 0
            except Exception as t_err:
                LOGGER.warning(f"tarfile fallback failed for {f_path}: {t_err}")
        elif ".rar" in low_path:
            for r_bin in ("unrar", "unar"):
                try:
                    if r_bin == "unrar":
                        r_cmd = ["unrar", "x", "-o+", f"-p{pswd or '-'}", f_path, t_path]
                    else:
                        r_cmd = ["unar", "-f", "-o", t_path, f_path]
                        if pswd:
                            r_cmd[1:1] = ["-p", pswd]
                    _, _, r_rc = await cmd_exec(r_cmd)
                    if r_rc == 0 and await sync_to_async(_has_new_entries):
                        LOGGER.info(f"Extracted {f_path} via {r_bin} fallback")
                        return 0
                except Exception:
                    continue

        if code != 0:
            try:
                stderr_txt = stderr.decode().strip() if isinstance(stderr, (bytes, bytearray)) else str(stderr)
            except Exception:
                stderr_txt = "Unable to decode the error!"
            LOGGER.error(f"{stderr_txt}. Unable to extract archive!. Path: {f_path}")
        return code if code != 0 else 1

    async def zip(self, dl_path, up_path, pswd):
        size = await get_path_size(dl_path)
        if self._listener.equal_splits:
            parts = -(-size // self._listener.split_size)
            split_size = (size // parts) + (size % parts)
        else:
            split_size = self._listener.split_size
        cmd = [
            "7z",
            f"-v{split_size}b",
            "a",
            "-mx=0",
            "-mmt=on",
            f"-p{pswd}",
            up_path,
            dl_path,
            "-bsp1",
            "-bse1",
            "-bb3",
        ]
        if self._listener.is_leech and int(size) > self._listener.split_size:
            if not pswd:
                del cmd[5]
            LOGGER.info(f"Zip: orig_path: {dl_path}, zip_path: {up_path}.0*")
        else:
            del cmd[1]
            if not pswd:
                del cmd[4]
            LOGGER.info(f"Zip: orig_path: {dl_path}, zip_path: {up_path}")
        if self._listener.is_cancelled:
            return False
        try:
            self._listener.subproc = await create_subprocess_exec(
                *cmd, stdout=PIPE, stderr=PIPE
            )
        except FileNotFoundError:
            if not pswd and not (self._listener.is_leech and int(size) > self._listener.split_size):
                import zipfile
                def _py_zip(src, dst):
                    with zipfile.ZipFile(dst, "w", compression=zipfile.ZIP_STORED) as zf:
                        if ospath.isfile(src):
                            zf.write(src, arcname=ospath.basename(src))
                        else:
                            base_parent = ospath.dirname(src.rstrip(ospath.sep))
                            for r, _, fs in walk(src):
                                for fn in fs:
                                    fp = ospath.join(r, fn)
                                    zf.write(fp, arcname=ospath.relpath(fp, base_parent))
                await sync_to_async(_py_zip, dl_path, up_path)
                await clean_target(dl_path)
                return up_path
            LOGGER.error(f"7z binary not found while zipping: {dl_path}")
            return dl_path
        await self._sevenz_progress()
        _, stderr = await self._listener.subproc.communicate()
        code = self._listener.subproc.returncode
        if self._listener.is_cancelled:
            return False
        if code == -9:
            self._listener.is_cancelled = True
            return False
        elif code == 0:
            await clean_target(dl_path)
            return up_path
        else:
            if await aiopath.exists(up_path):
                await remove(up_path)
            try:
                stderr = stderr.decode().strip()
            except Exception:
                stderr = "Unable to decode the error!"
            LOGGER.error(f"{stderr}. Unable to zip this path: {dl_path}")
            return dl_path


async def remove_non_included_files(fpath, ie):
    if not ie:
        return
    exts = tuple(f".{str(x).strip().lower().lstrip('.')}" for x in ie if str(x).strip())
    if not exts:
        return
    walk_data = await sync_to_async(lambda: list(walk(fpath)))
    for root, _, files in walk_data:
        if root.strip().endswith("/yt-dlp-thumb") or root.strip().endswith("_mltbss"):
            continue
        for f in files:
            if f.strip().lower().endswith(exts):
                continue
            await remove(ospath.join(root, f))


async def sweep_orphan_storage(min_age_seconds=120, thumb_max_age=1800, tmp_max_age=1800):
    """Safely erase orphaned download folders, stale auto thumbnails, and temp dirs.

    Never touches any directory belonging to an active task in task_dict,
    and never touches permanent user thumbnails (thumbnails/<uid>.jpg).
    """
    import time as _time
    from ... import task_dict, task_dict_lock

    now = _time.time()
    removed_dl = 0
    removed_thumbs = 0
    removed_tmp = 0

    # Snapshot active task IDs and directories safely under lock
    active_ids = set()
    active_paths = set()
    try:
        async with task_dict_lock:
            for mid, task in task_dict.items():
                active_ids.add(str(mid))
                listener = getattr(task, "listener", None) or getattr(task, "_listener", None)
                if listener is not None:
                    for attr in ("dir", "up_dir"):
                        p = getattr(listener, attr, None)
                        if p:
                            active_paths.add(ospath.abspath(str(p)))
    except Exception:
        return

    # 1. Sweep orphaned entries inside DOWNLOAD_DIR
    try:
        if await aiopath.isdir(DOWNLOAD_DIR):
            dl_root_abs = ospath.abspath(DOWNLOAD_DIR)
            for entry in await listdir(DOWNLOAD_DIR):
                if entry in active_ids:
                    continue
                full_p = ospath.abspath(ospath.join(dl_root_abs, entry))
                # Never touch any path that is or contains an active task dir
                if any(
                    ap == full_p or ap.startswith(full_p + ospath.sep) or full_p.startswith(ap + ospath.sep)
                    for ap in active_paths
                ):
                    continue
                try:
                    mtime = ospath.getmtime(full_p)
                except OSError:
                    continue
                if (now - mtime) < min_age_seconds:
                    continue
                try:
                    if await aiopath.isdir(full_p):
                        await aiormtree(full_p, ignore_errors=True)
                    else:
                        await remove(full_p)
                    removed_dl += 1
                except Exception:
                    pass
    except Exception as e:
        LOGGER.debug(f"VPS janitor DOWNLOAD_DIR sweep error: {e}")

    # 2. Sweep stale auto-generated thumbnail folders (thumbnails/auto_*) only
    try:
        if await aiopath.isdir("thumbnails"):
            for entry in await listdir("thumbnails"):
                if not entry.startswith("auto_"):
                    continue
                full_p = ospath.join("thumbnails", entry)
                try:
                    mtime = ospath.getmtime(full_p)
                except OSError:
                    continue
                if (now - mtime) < thumb_max_age:
                    continue
                try:
                    if await aiopath.isdir(full_p):
                        await aiormtree(full_p, ignore_errors=True)
                    else:
                        await remove(full_p)
                    removed_thumbs += 1
                except Exception:
                    pass
            if removed_thumbs:
                try:
                    from . import tmdb_utils
                    stale_keys = [
                        k for k, v in list(tmdb_utils._thumb_file_cache.items())
                        if not ospath.isfile(v)
                    ]
                    for k in stale_keys:
                        tmdb_utils._thumb_file_cache.pop(k, None)
                except Exception:
                    pass
    except Exception as e:
        LOGGER.debug(f"VPS janitor thumbnails sweep error: {e}")

    # 3. Sweep stale bot temp dirs in /tmp
    try:
        if await aiopath.isdir("/tmp"):
            tmp_prefixes = ("lmb_mi_", "lmb_hash_", "lmb_cloudflared_", "tmp_lmb_", "varno-install", "tmv_torrents_", ".mega_account_")
            for entry in await listdir("/tmp"):
                if not entry.startswith(tmp_prefixes):
                    continue
                full_p = ospath.join("/tmp", entry)
                try:
                    mtime = ospath.getmtime(full_p)
                except OSError:
                    continue
                if (now - mtime) < tmp_max_age:
                    continue
                try:
                    if await aiopath.isdir(full_p):
                        await aiormtree(full_p, ignore_errors=True)
                    else:
                        await remove(full_p)
                    removed_tmp += 1
                except Exception:
                    pass
    except Exception as e:
        LOGGER.debug(f"VPS janitor /tmp sweep error: {e}")

    if removed_dl or removed_thumbs or removed_tmp:
        LOGGER.info(
            "VPS Janitor cleaned %d orphan download(s), %d auto-thumb folder(s), %d temp dir(s).",
            removed_dl, removed_thumbs, removed_tmp,
        )

    # 3b. Cap auxiliary service logs (>10 MB -> keep last 256 KB) so logs never bloat VPS disk
    try:
        aux_logs = (
            "configs/sabnzbd/sabnzbd.log",
            "configs/sabnzbd/sabnzbd.log.1",
            "configs/qbittorrent/qBittorrent/data/logs/qbittorrent.log",
            "logs/user-bot.log",
        )
        max_log_bytes = 10 * 1024 * 1024
        keep_tail_bytes = 256 * 1024
        for lpath in aux_logs:
            try:
                if ospath.isfile(lpath) and ospath.getsize(lpath) > max_log_bytes:
                    with open(lpath, "rb") as rf:
                        rf.seek(-keep_tail_bytes, 2)
                        tail = rf.read()
                    with open(lpath, "wb") as wf:
                        wf.write(tail)
            except OSError:
                pass
    except Exception:
        pass

    # 4. When idle, purge Varno stopped history from RAM and return freed heap pages to Linux
    if not active_ids:
        try:
            from ...core.torrent_manager import TorrentManager
            if TorrentManager.aria2 is not None:
                await TorrentManager.aria2.purgeDownloadResult()
        except Exception:
            pass
        try:
            from .mem_guard import release_os_memory
            release_os_memory()
        except Exception:
            pass




def _is_safe_cleanup_path(target_path):
    """Ensure automated MongoDB cleanup only ever deletes inside DOWNLOAD_DIR, auto thumbs, or bot /tmp dirs."""
    if not target_path:
        return False
    abs_p = ospath.abspath(str(target_path))
    if abs_p in ("/", ospath.abspath(".")):
        return False
    dl_root = ospath.abspath(DOWNLOAD_DIR)
    if abs_p.startswith(dl_root + ospath.sep):
        return True
    thumb_root = ospath.abspath("thumbnails")
    if abs_p.startswith(thumb_root + ospath.sep) and ospath.basename(abs_p).startswith("auto_"):
        return True
    if abs_p.startswith("/tmp/"):
        base = ospath.basename(abs_p)
        if base.startswith(("lmb_mi_", "lmb_hash_", "lmb_cloudflared_", "tmp_lmb_", "varno-install", "tmv_torrents_", ".mega_account_")):
            return True
    return False


async def reconcile_mongodb_cleanup(startup=False):
    """Check MongoDB cleanup journal and erase any forgotten, pending, or post-restart paths."""
    from ...core.config_manager import Config
    if not getattr(Config, "DATABASE_URL", ""):
        return 0
    from .db_handler import database
    from ... import task_dict, task_dict_lock

    rows = await database.get_cleanup_paths()
    if not rows:
        return 0

    active_mids = set()
    if not startup:
        try:
            async with task_dict_lock:
                active_mids = {str(mid) for mid in task_dict.keys()}
        except Exception:
            return 0

    cleaned = 0
    for row in rows:
        raw_path = row.get("path") or row.get("_id")
        if not raw_path:
            continue
        mid = str(row.get("mid") or "")
        status = str(row.get("status") or "active")

        # On live periodic run, skip active tasks that are still running in task_dict
        if not startup and status != "pending" and mid and mid in active_mids:
            continue

        if not _is_safe_cleanup_path(raw_path):
            await database.unregister_cleanup_path(raw_path)
            continue

        try:
            if await aiopath.exists(raw_path):
                if await aiopath.isdir(raw_path):
                    await aiormtree(raw_path, ignore_errors=True)
                else:
                    await remove(raw_path)
                cleaned += 1
            if not await aiopath.exists(raw_path):
                await database.unregister_cleanup_path(raw_path)
        except Exception as e:
            LOGGER.debug(f"MongoDB cleanup retry deferred for {raw_path}: {e}")

    if cleaned:
        LOGGER.info(
            "MongoDB Cleanup Reconciler (%s) erased %d persisted leftover path(s).",
            "startup" if startup else "janitor",
            cleaned,
        )
    return cleaned


async def vps_janitor_loop(interval_seconds=600):
    """Lightweight periodic janitor to keep VPS disk and RAM clean without overhead."""
    while True:
        try:
            await sleep(interval_seconds)
            await reconcile_mongodb_cleanup(startup=False)
            await sweep_orphan_storage()
        except Exception as e:
            LOGGER.debug(f"VPS janitor loop error: {e}")
