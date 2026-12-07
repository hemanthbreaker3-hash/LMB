from asyncio import (
    FIRST_COMPLETED,
    CancelledError,
    Lock,
    Semaphore,
    ensure_future,
    gather,
    get_running_loop,
    shield,
    sleep,
    wait,
    wait_for,
)
from collections import OrderedDict
from dataclasses import dataclass, replace
from time import monotonic

from pyrogram import raw
from pyrogram.errors import (
    FileMigrate,
    FileReferenceExpired,
    FileReferenceInvalid,
    FloodPremiumWait,
    FloodWait,
)
from pyrogram.file_id import FileId

from ... import LOGGER
from ...core.config_manager import Config
from ...core.tg_client import TgClient
from .tg_transfer import (
    MB,
    HypertgTransfer,
    MtprotoPool,
    get_global_work_loads,
    media_of,
)

KB = 1024
MIN_ALIGN = 4 * KB
MAX_CHUNK = MB

_FID_TTL = 1800
_FID_MAX = 512
_STICKY_TTL = 300
_SESSION_IDLE = 900

_GATE = None
_inflight_chunks = {}


def _swallow(fut):
    if not fut.cancelled():
        fut.exception()


def gate():
    global _GATE
    if _GATE is None:
        _GATE = Semaphore(max(8, int(getattr(Config, "STREAM_GATE", 0) or 96)))
    return _GATE


class StreamGone(Exception):
    pass


class StreamAbort(Exception):
    pass


class NoClientAvailable(Exception):
    pass


@dataclass(frozen=True)
class StreamProfile:
    name: str
    first_chunk: int
    max_chunk: int
    window: int
    clients: int
    invoke_timeout: float
    sleep_threshold: int
    cdn: bool
    max_per_client: int
    retries: int


_PROFILE_CACHE = {}


def profile(name):
    if not _PROFILE_CACHE:
        pool_count = max(1, min(8, len(TgClient.stream_bots) or len(TgClient.helper_bots) or 1))
        play_window = max(24, min(48, int(Config.STREAM_PIPELINE or 24)))
        bulk_window = max(32, min(64, int(Config.STREAM_PIPELINE or 24) * 2))
        bulk_chunk = max(MIN_ALIGN, min(MAX_CHUNK, int(Config.STREAM_CHUNK or MB)))
        for p in (
            StreamProfile(
                name="playback",
                first_chunk=128 * KB,
                max_chunk=MAX_CHUNK,
                window=play_window,
                clients=pool_count,
                invoke_timeout=15.0,
                sleep_threshold=0,
                cdn=True,
                max_per_client=max(24, int(Config.STREAM_PER_CLIENT or 24)),
                retries=4,
            ),
            StreamProfile(
                name="bulk",
                first_chunk=64 * KB,
                max_chunk=bulk_chunk,
                window=bulk_window,
                clients=pool_count,
                invoke_timeout=20.0,
                sleep_threshold=10,
                cdn=True,
                max_per_client=max(32, int(Config.STREAM_PER_CLIENT or 32)),
                retries=4,
            ),
        ):
            _PROFILE_CACHE[p.name] = p
    return _PROFILE_CACHE[name]


FULL = object()


def parse_range(header, size):
    if not header:
        return FULL
    header = header.strip()
    if not header.lower().startswith("bytes="):
        return FULL
    if size <= 0:
        return None
    spec = header[6:].split(",", 1)[0].strip()
    if spec.startswith("-"):
        try:
            n = int(spec[1:])
        except ValueError:
            return None
        if n <= 0:
            return None
        return max(0, size - n), size - 1
    first, _, last = spec.partition("-")
    try:
        start = int(first)
    except ValueError:
        return None
    if start < 0 or start >= size:
        return None
    if not last:
        return start, size - 1
    try:
        end = int(last)
    except ValueError:
        return None
    if end < start:
        return None
    return start, min(end, size - 1)


def _next_pow2(n):
    return 1 << (n - 1).bit_length() if n > 1 else 1


def plan_chunks(start, end_ex, prof):
    mx = prof.max_chunk
    pos = start - (start % MIN_ALIGN)
    out = []
    while pos < end_ex:
        c = (pos & -pos) or mx
        c = min(c, mx, max(MIN_ALIGN, _next_pow2(end_ex - pos)))
        if not out:
            c = min(c, prof.first_chunk)
        c = max(MIN_ALIGN, c)
        out.append((pos, c))
        pos += c
    return out


_fid_cache = OrderedDict()
_fid_locks = {}


async def get_fid(ci, client, chat_id, msg_id, force=False):
    key = (ci, chat_id, msg_id)
    if not force:
        hit = _fid_cache.get(key)
        if hit and monotonic() - hit[1] < _FID_TTL:
            _fid_cache.move_to_end(key)
            return hit[0]
    lk = _fid_locks.setdefault(key, Lock())
    async with lk:
        hit = _fid_cache.get(key)
        if hit and not force and monotonic() - hit[1] < _FID_TTL:
            return hit[0]
        msg = None
        last_err = None
        resolved_ci = None
        candidates = [(ci, client)]
        if TgClient.bot is not None and TgClient.bot is not client:
            candidates.append((0, TgClient.bot))
        if TgClient.user is not None and TgClient.user is not client:
            candidates.append((-1, TgClient.user))
        for cand_ci, probe_client in candidates:
            if probe_client is None:
                continue
            try:
                msg = await probe_client.get_messages(chat_id, msg_id)
                if msg is not None and not getattr(msg, "empty", False):
                    resolved_ci = cand_ci
                    break
            except Exception as e:
                last_err = e
                continue
        if msg is None or getattr(msg, "empty", False):
            _fid_cache.pop(key, None)
            if last_err is not None:
                LOGGER.warning(f"get_fid failed for {chat_id}/{msg_id}: {last_err}")
            raise StreamGone(f"msg {msg_id} missing or inaccessible in {chat_id}")
        try:
            media = media_of(msg)
        except ValueError as e:
            _fid_cache.pop(key, None)
            raise StreamGone(str(e)) from None
        fid = FileId.decode(media.file_id)
        fid.file_size = getattr(media, "file_size", 0)
        fid.mime_type = getattr(media, "mime_type", "") or ""
        fid.file_name = getattr(media, "file_name", "") or ""
        fid.unique_id = getattr(media, "file_unique_id", "") or ""
        fid._resolved_ci = resolved_ci
        _fid_cache[key] = (fid, monotonic())
        if len(_fid_cache) > _FID_MAX:
            old, _ = _fid_cache.popitem(last=False)
            _fid_locks.pop(old, None)
        return fid


def purge_fid(chat_id, msg_id):
    for k in [k for k in _fid_cache if k[1] == chat_id and k[2] == msg_id]:
        _fid_cache.pop(k, None)
        _fid_locks.pop(k, None)


_BG = set()


def _drain_in_background(inflight, timeout):
    if not inflight:
        return
    futs = list(inflight)
    inflight.clear()

    async def _drain():
        try:
            await wait_for(gather(*futs, return_exceptions=True), timeout=timeout + 5)
        except Exception:
            pass

    t = ensure_future(_drain())
    _BG.add(t)
    t.add_done_callback(_BG.discard)


class StreamPool:
    def __init__(self):
        self._pool = None
        self._clients = {}
        self._cooldown = {}
        self._sticky = {}
        self._lock = Lock()
        self._touched = {}

    def resolve(self):
        if TgClient.stream_bots:
            return dict(TgClient.stream_bots), TgClient.stream_loads, True
        if TgClient.helper_bots:
            return dict(TgClient.helper_bots), get_global_work_loads(), False
        if TgClient.bot:
            return {0: TgClient.bot}, {0: 0}, False
        return {}, {}, False

    def ensure_pool(self, clients):
        if self._pool is None:
            self._pool = MtprotoPool(clients)
            self._clients = dict(clients)
        else:
            for k, v in clients.items():
                if k not in self._clients or self._clients[k] is not v:
                    self._clients[k] = v
                    self._pool._client_map[k] = v
                    if k not in self._pool._client_order:
                        self._pool._client_order.append(k)
        return self._pool

    def register_extra(self, ci, client):
        if self._pool is None:
            self._pool = MtprotoPool({ci: client})
            self._clients = {ci: client}
        elif ci not in self._pool._client_map or self._pool._client_map[ci] is not client:
            self._clients[ci] = client
            self._pool._client_map[ci] = client
            if ci not in self._pool._client_order:
                self._pool._client_order.append(ci)

    async def acquire(self, prof, n=1, sticky_key=None):
        clients, loads, _ = self.resolve()
        if not clients:
            raise NoClientAvailable("no stream or helper bots are running")
        self.ensure_pool(clients)
        now = monotonic()
        async with self._lock:
            if sticky_key is not None:
                got = self._sticky.get(sticky_key)
                if (
                    got
                    and got[1] > now
                    and got[0] in clients
                    and self._cooldown.get(got[0], 0) < now
                    and loads.get(got[0], 0) < prof.max_per_client
                ):
                    loads[got[0]] = loads.get(got[0], 0) + 1
                    self._sticky[sticky_key] = (got[0], now + _STICKY_TTL)
                    return [got[0]]
            cand = [
                i
                for i in clients
                if i >= 0
                and self._cooldown.get(i, 0) < now
                and loads.get(i, 0) < prof.max_per_client
            ]
            if not cand:
                raise NoClientAvailable("all clients busy or cooling down")
            cand.sort(key=lambda i: loads.get(i, 0))
            picked = cand[: max(1, min(n, len(cand)))]
            for i in picked:
                loads[i] = loads.get(i, 0) + 1
            if sticky_key is not None:
                self._sticky[sticky_key] = (picked[0], now + _STICKY_TTL)
            return picked

    async def release(self, idxs):
        _, loads, _ = self.resolve()
        async with self._lock:
            for i in idxs:
                loads[i] = max(0, loads.get(i, 0) - 1)

    def cool(self, ci, seconds):
        self._cooldown[ci] = monotonic() + seconds

    def client(self, ci):
        return self._clients.get(ci)

    async def session(self, ci, dc_id, force=False, lane=0):
        if force:
            await self._pool.drop_session(ci, dc_id, lane=lane)
        self._touched[(ci, dc_id, lane)] = monotonic()
        return await self._pool.get_session(ci, dc_id, is_media=True, lane=lane)

    async def drop(self, ci, dc_id, lane=0):
        self._touched.pop((ci, dc_id, lane), None)
        if self._pool:
            await self._pool.drop_session(ci, dc_id, lane=lane)

    async def reap_idle(self):
        if not self._pool:
            return
        now = monotonic()
        for key, seen in list(self._touched.items()):
            if now - seen > _SESSION_IDLE:
                self._touched.pop(key, None)
                ci, dc = key[0], key[1]
                lane = key[2] if len(key) > 2 else 0
                await self._pool.drop_session(ci, dc, lane=lane)

    async def stop(self):
        if self._pool:
            await self._pool.stop()
        self._touched.clear()
        self._sticky.clear()


POOL = StreamPool()


class HypertgStream:
    def __init__(self, chat_id, msg_id, prof, viewer=None):
        self.chat_id = chat_id
        self.msg_id = msg_id
        self.prof = prof
        self.viewer = viewer
        self.fid = None
        self.size = 0
        self.name = ""
        self.mime = ""
        self.unique_id = ""
        self._idxs = []
        self._loc = {}
        self._dc = {}
        self._exec_ci = {}
        self._dead = False
        self._released = False

    async def open(self):
        key = (self.chat_id, self.msg_id, self.viewer) if self.viewer else None
        self._idxs = await POOL.acquire(self.prof, self.prof.clients, sticky_key=key)
        try:
            for ci in self._idxs:
                fid = await get_fid(ci, POOL.client(ci), self.chat_id, self.msg_id)
                self._loc[ci] = (0, HypertgTransfer._location(fid))
                self._dc[ci] = fid.dc_id
                rc = getattr(fid, "_resolved_ci", None)
                if rc is not None and rc != ci:
                    extra_cl = TgClient.bot if rc == 0 else (TgClient.user if rc == -1 else None)
                    if extra_cl is not None:
                        POOL.register_extra(rc, extra_cl)
                        self._exec_ci[ci] = rc
                if self.fid is None:
                    self.fid = fid
                    self.size = int(getattr(fid, "file_size", 0) or 0)
                    self.mime = getattr(fid, "mime_type", "") or ""
                    self.name = getattr(fid, "file_name", "") or ""
                    self.unique_id = getattr(fid, "unique_id", "") or ""
        except BaseException:
            await self._release()
            raise
        if not self.size:
            await self._release()
            raise StreamGone("media has no size")
        return self

    async def _release(self):
        if self._released:
            return
        self._released = True
        if self._idxs:
            await POOL.release(self._idxs)

    async def _refresh_loc(self, ci, seen_gen, force_bot=False, force_user=False):
        cur_gen, _ = self._loc[ci]
        if cur_gen != seen_gen:
            return
        purge_fid(self.chat_id, self.msg_id)
        if force_user and TgClient.user is not None:
            use_ci, client_obj = -1, TgClient.user
        elif force_bot and TgClient.bot is not None:
            use_ci, client_obj = 0, TgClient.bot
        else:
            use_ci = self._exec_ci.get(ci, ci)
            if use_ci == -1 and TgClient.user is not None:
                client_obj = TgClient.user
            elif use_ci == 0 and TgClient.bot is not None:
                client_obj = TgClient.bot
            else:
                client_obj = POOL.client(use_ci)
        fid = await get_fid(use_ci, client_obj, self.chat_id, self.msg_id, force=True)
        rc = getattr(fid, "_resolved_ci", use_ci)
        if rc != ci:
            extra_cl = TgClient.bot if rc == 0 else (TgClient.user if rc == -1 else None)
            if extra_cl is not None:
                POOL.register_extra(rc, extra_cl)
                self._exec_ci[ci] = rc
        self._dc[ci] = fid.dc_id
        self._loc[ci] = (cur_gen + 1, HypertgTransfer._location(fid))

    async def _fetch(self, ci, off, lim, lane=0):
        key = (self.chat_id, self.msg_id, off, lim)
        shared = _inflight_chunks.get(key)
        if shared is not None:
            try:
                return await shield(shared)
            except Exception:
                pass
        fut = get_running_loop().create_future()
        fut.add_done_callback(_swallow)
        _inflight_chunks[key] = fut
        try:
            data = await self._pull(ci, off, lim, lane=lane)
            if not fut.done():
                fut.set_result(data)
            return data
        except BaseException as e:
            if not fut.done():
                fut.set_exception(e)
            raise
        finally:
            if _inflight_chunks.get(key) is fut:
                del _inflight_chunks[key]
            if not fut.done():
                fut.cancel()

    async def _swap_client(self, ci):
        try:
            picked = await POOL.acquire(self.prof, 1)
        except NoClientAvailable:
            return None
        new = picked[0]
        if new == ci:
            await POOL.release([new])
            return None
        try:
            fid = await get_fid(new, POOL.client(new), self.chat_id, self.msg_id)
        except Exception:
            await POOL.release([new])
            return None
        self._loc[new] = (0, HypertgTransfer._location(fid))
        self._dc[new] = fid.dc_id
        self._idxs = [new if x == ci else x for x in self._idxs]
        await POOL.release([ci])
        LOGGER.info(f"HypertgStream failed over from client {ci} to {new}")
        return new

    async def _pull(self, ci, off, lim, lane=0):
        refreshes = 0
        attempt = 0
        while True:
            if self._dead:
                return b""
            gen, loc = self._loc[ci]
            try:
                async with gate():
                    sess_ci = self._exec_ci.get(ci, ci)
                    sess = await POOL.session(sess_ci, self._dc[ci], lane=lane)
                    r = await sess.invoke(
                        raw.functions.upload.GetFile(
                            precise=True,
                            cdn_supported=self.prof.cdn,
                            location=loc,
                            offset=off,
                            limit=lim,
                        ),
                        timeout=self.prof.invoke_timeout,
                        sleep_threshold=self.prof.sleep_threshold,
                    )
                if isinstance(r, raw.types.upload.File):
                    return r.bytes
                if isinstance(r, raw.types.upload.FileCdnRedirect):
                    self.prof = replace(self.prof, cdn=False)
                    continue
                raise StreamAbort(f"unexpected GetFile response {type(r)}")
            except (FileReferenceExpired, FileReferenceInvalid):
                if refreshes >= 3:
                    raise StreamAbort("file reference kept expiring") from None
                refreshes += 1
                await self._refresh_loc(
                    ci,
                    gen,
                    force_bot=(refreshes == 2 and TgClient.bot is not None),
                    force_user=(refreshes >= 3 and TgClient.user is not None),
                )
            except FileMigrate as e:
                await POOL.drop(ci, self._dc[ci], lane=lane)
                self._dc[ci] = e.value
            except (FloodWait, FloodPremiumWait) as e:
                if self._dead:
                    raise StreamAbort("stream closed") from None
                POOL.cool(ci, e.value)
                if e.value > 5:
                    nxt = await self._swap_client(ci)
                    if nxt is not None:
                        ci = nxt
                        continue
                if e.value > 30:
                    raise StreamAbort(f"flood wait {e.value}s on client {ci}") from None
                await sleep(e.value + 1)
            except (ConnectionError, OSError, TimeoutError):
                attempt += 1
                await POOL.drop(ci, self._dc[ci], lane=lane)
                if attempt > self.prof.retries:
                    POOL.cool(ci, 30)
                    nxt = await self._swap_client(ci)
                    if nxt is None:
                        raise StreamAbort(f"client {ci} unreachable") from None
                    ci = nxt
                    attempt = 0

    async def iter_range(self, start, end_incl):
        end_ex = end_incl + 1
        plan = plan_chunks(start, end_ex, self.prof)
        window = self.prof.window
        wmax = window * 3
        streak = 0
        inflight = {}
        ready = {}
        nxt = launch = sent = 0
        try:
            while nxt < len(plan):
                lane_count = 4 if self.prof.name == "playback" else 6
                while (len(inflight) + len(ready)) < window and launch < len(plan):
                    off, lim = plan[launch]
                    ci = self._idxs[launch % len(self._idxs)]
                    lane = (launch % lane_count) if len(self._idxs) == 1 else (launch % 2)
                    inflight[ensure_future(self._fetch(ci, off, lim, lane=lane))] = launch
                    launch += 1
                while nxt not in ready:
                    if not inflight:
                        raise StreamAbort("pipeline stalled with no work in flight")
                    done, _ = await wait(set(inflight), return_when=FIRST_COMPLETED)
                    for f in done:
                        ready[inflight.pop(f)] = f.result()
                data = ready.pop(nxt)
                off, lim = plan[nxt]
                nxt += 1
                streak += 1
                if streak >= window and window < wmax:
                    window += 1
                    streak = 0
                lo = max(start, off) - off
                hi = min(end_ex, off + lim) - off
                if len(data) < hi:
                    LOGGER.error(
                        f"HypertgStream short read at {off}: got {len(data)} want {hi}"
                    )
                    hi = len(data)
                    if hi <= lo:
                        break
                piece = data if (lo == 0 and hi == len(data)) else data[lo:hi]
                del data
                if piece:
                    sent += len(piece)
                    yield piece
                if hi < min(lim, end_ex - off):
                    break
            if sent != end_ex - start:
                LOGGER.error(
                    f"HypertgStream length mismatch sent={sent} want={end_ex - start}"
                )
        finally:
            self._dead = True
            _drain_in_background(inflight, self.prof.invoke_timeout)
            ready.clear()
            await self._release()


async def open_stream(chat_id, msg_id, kind, viewer=None):
    return await HypertgStream(chat_id, msg_id, profile(kind), viewer=viewer).open()


async def probe(chat_id, msg_id):
    clients, _, _ = POOL.resolve()
    if not clients:
        raise NoClientAvailable("no stream or helper bots are running")
    POOL.ensure_pool(clients)
    ci = next(iter(clients))
    fid = await get_fid(ci, clients[ci], chat_id, msg_id)
    return {
        "name": getattr(fid, "file_name", "") or "",
        "size": int(getattr(fid, "file_size", 0) or 0),
        "mime": getattr(fid, "mime_type", "") or "",
        "unique_id": getattr(fid, "unique_id", "") or "",
    }


_POSTER_MAX = 8 * 1024 * 1024


async def poster_bytes(chat_id, msg_id):
    clients, _, _ = POOL.resolve()
    if not clients:
        raise NoClientAvailable("no stream or helper bots are running")
    ci = next(iter(clients))
    client = clients[ci]
    msg = await client.get_messages(chat_id, msg_id)
    if msg is None or getattr(msg, "empty", False):
        raise StreamGone(f"msg {msg_id} missing from {chat_id}")
    media = media_of(msg)
    mime = getattr(media, "mime_type", None)
    if mime is None or mime.startswith("image/"):
        target = media
    else:
        thumbs = getattr(media, "thumbs", None)
        if not thumbs:
            raise StreamGone(f"msg {msg_id} carries no artwork")
        target = max(thumbs, key=lambda t: getattr(t, "file_size", 0) or 0)
    if (getattr(target, "file_size", 0) or 0) > _POSTER_MAX:
        raise StreamGone(f"msg {msg_id} artwork is too large")
    buf = await client.download_media(target, in_memory=True)
    if buf is None:
        raise StreamGone(f"msg {msg_id} artwork could not be read")
    data = buf.getvalue() if hasattr(buf, "getvalue") else bytes(buf)
    if not data:
        raise StreamGone(f"msg {msg_id} artwork is empty")
    return data


async def shutdown():
    pending = [t for t in _BG if not t.done()]
    for t in pending:
        t.cancel()
    if pending:
        await gather(*pending, return_exceptions=True)
    try:
        await POOL.stop()
    except CancelledError:
        raise
    except Exception as e:
        LOGGER.warning(f"HypertgStream shutdown: {e}")
