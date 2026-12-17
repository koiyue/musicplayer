# -*- coding: utf-8 -*-
"""本地磁盘分块媒体缓存: 零常驻内存占用, 吸收 WebView2 内存回收与 Range 重拉。

设计要点:
1. 按 1MB 固定分块落盘 (<data_dir>/cache/media/<hash>/<idx>.chk), 原子写入防半截块;
2. 同一分块单飞去重 (single-flight), 并发 Range 请求不会重复向上游拉流;
3. 每次向上游仅请求 1MB 固定 Range, 几百毫秒内释放上游/中继连接, 彻底避免
   Chromium 媒体背压触发 20~35s 代理超时断流;
4. 命中分块时异步预取后续 1~2 块, 开放式 Range 按 4MB 窗口返回 206 Partial Content,
   兼容 HTTP/1.1 Keep-Alive 与浏览器 MultiBufferDataSource;
5. 受总磁盘上限 (256MB) 与最大条目数 (12) 约束, LRU 自动淘汰旧视频缓存。
"""
import concurrent.futures
import hashlib
import os
import re
import shutil
import threading
import time


CHUNK_SIZE = 512 * 1024           # 512 KB / 分块 (降低首字节等待时间)
OPEN_RANGE_WINDOW = 8 * 1024 * 1024  # 开放式 Range 单次 206 返回上限 8 MB
MAX_CACHE_BYTES = 256 * 1024 * 1024  # 磁盘缓存总上限 256 MB
MAX_ENTRIES = 12
ENTRY_TTL = 1800                  # 元数据有效期 30 分钟
PREFETCH_AHEAD = 8                # 顺序预取后续 8 块 (= 4 MB)
PREFETCH_WORKERS = 6              # 并发预取线程, 对抗单连接 CDN 限速
SMALL_FULL_LIMIT = 8 * 1024 * 1024

_CONTENT_RANGE_RE = re.compile(r"^bytes\s+(\d+)-(\d+)/(\d+)$", re.I)
_RANGE_RE = re.compile(r"^bytes=(\d*)-(\d*)$")


def sniff_media_type(ctype, data=b""):
    """纠偏缺失或伪装为表单/二进制流的媒体 Content-Type (避免 Chromium 拒播)."""
    raw = (ctype or "").strip()
    mime = raw.split(";", 1)[0].strip().lower()
    if mime.startswith(("audio/", "video/")):
        return raw
    if data:
        head = bytes(data[:16])
        if head.startswith(b"fLaC"):
            return "audio/flac"
        if head.startswith(b"ID3") or (len(head) >= 2 and head[0] == 0xFF and (head[1] & 0xE0) == 0xE0):
            return "audio/mpeg"
        if len(head) >= 12 and head[4:8] == b"ftyp":
            return "audio/mp4"
        if head.startswith(b"OggS"):
            return "audio/ogg"
        if head.startswith(b"RIFF") and len(head) >= 12 and head[8:12] == b"WAVE":
            return "audio/wav"
    return raw


def parse_content_range(value):
    """解析 Content-Range: bytes start-end/total -> (start, end, total) 或 None."""
    if not value:
        return None
    m = _CONTENT_RANGE_RE.match(value.strip())
    if not m:
        return None
    start, end, total = int(m.group(1)), int(m.group(2)), int(m.group(3))
    if start > end or total <= 0 or end >= total:
        return None
    return start, end, total


def parse_range_header(rng, total_size):
    """解析客户端 Range 请求头 -> (mode, start, end, open_ended).

    mode: "none" (无 Range 或非法回退 200), "ok" (206), "416" (不可满足).
    """
    if not rng:
        return "none", 0, total_size - 1, False
    m = _RANGE_RE.match(rng.strip())
    if not m or not (m.group(1) or m.group(2)):
        return "none", 0, total_size - 1, False
    if m.group(1):
        start = int(m.group(1))
        if start >= total_size:
            return "416", 0, 0, False
        if m.group(2):
            end = min(int(m.group(2)), total_size - 1)
            if start > end:
                return "416", 0, 0, False
            return "ok", start, end, False
        return "ok", start, total_size - 1, True
    suffix = int(m.group(2))
    if suffix <= 0:
        return "416", 0, 0, False
    start = max(0, total_size - suffix)
    return "ok", start, total_size - 1, False


class _CacheEntry:
    __slots__ = (
        "cache_key", "key_hash", "dir_path", "lock", "total_size",
        "content_type", "chunks", "inflight", "errors", "last_used",
        "created_at", "non_rangeable", "evicted", "cursor_idx",
    )

    def __init__(self, cache_key, key_hash, dir_path):
        self.cache_key = cache_key
        self.key_hash = key_hash
        self.dir_path = dir_path
        self.lock = threading.Lock()
        self.total_size = None
        self.content_type = "application/octet-stream"
        self.chunks = {}       # idx -> size_bytes
        self.inflight = {}     # idx -> threading.Event
        self.errors = {}       # idx -> (status, headers, body)
        now = time.monotonic()
        self.last_used = now
        self.created_at = now
        self.non_rangeable = False
        self.evicted = False
        self.cursor_idx = 0

    def chunk_path(self, idx):
        return os.path.join(self.dir_path, "%d.chk" % idx)

    def size_bytes(self):
        return sum(self.chunks.values())


class MediaDiskCache:
    """线程安全的分块磁盘缓存."""

    def __init__(self, root_dir, max_bytes=MAX_CACHE_BYTES, max_entries=MAX_ENTRIES,
                 prefetch_workers=PREFETCH_WORKERS):
        self.root_dir = root_dir
        self.max_bytes = max_bytes
        self.max_entries = max_entries
        self._lock = threading.Lock()
        self._entries = {}  # key_hash -> _CacheEntry
        self._prefetch_pool = concurrent.futures.ThreadPoolExecutor(
            max_workers=max(1, int(prefetch_workers or PREFETCH_WORKERS)),
            thread_name_prefix="mh-prefetch")
        self._prefetch_pending = set()
        self._prefetch_lock = threading.Lock()
        os.makedirs(self.root_dir, exist_ok=True)
        # 后台清理上次运行残留的临时目录, 不阻塞启动
        threading.Thread(target=self._sweep_stale_dirs, daemon=True).start()

    def _sweep_stale_dirs(self):
        try:
            for name in os.listdir(self.root_dir):
                full = os.path.join(self.root_dir, name)
                with self._lock:
                    active = name in self._entries
                if not active and os.path.isdir(full):
                    shutil.rmtree(full, ignore_errors=True)
        except OSError:
            pass

    @staticmethod
    def _hash_key(cache_key):
        raw = repr(cache_key).encode("utf-8", "replace")
        return hashlib.sha256(raw).hexdigest()[:24]

    def _get_or_create(self, cache_key):
        kh = self._hash_key(cache_key)
        now = time.monotonic()
        with self._lock:
            entry = self._entries.get(kh)
            # 按最近活跃时间续期, 避免 >30 分钟的长视频/一起看中途被 TTL 误驱逐导致 seek 索引丢失
            if entry is not None and not entry.evicted and now - entry.last_used < ENTRY_TTL:
                entry.last_used = now
                return entry
            if entry is not None:
                entry.evicted = True
                old_dir = entry.dir_path
                self._entries.pop(kh, None)
                threading.Thread(target=shutil.rmtree, args=(old_dir, True), daemon=True).start()
            # 用唯一后缀避免删除旧目录期间撞名
            uniq_dir = os.path.join(self.root_dir, "%s_%d" % (kh, int(time.time() * 1000) % 1000000))
            os.makedirs(uniq_dir, exist_ok=True)
            entry = _CacheEntry(cache_key, kh, uniq_dir)
            self._entries[kh] = entry
            return entry

    def _prune_locked(self, keep_hash):
        """在持有 self._lock 时按 LRU 淘汰超出磁盘预算/条目上限的旧流, 保护近期活跃音视频对."""
        total = sum(e.size_bytes() for e in self._entries.values())
        if total <= self.max_bytes and len(self._entries) <= self.max_entries:
            return []
        now = time.monotonic()
        # 优先淘汰 120s 内未访问的旧流, 避免大视频把同房伴随音频流误删
        victims = [
            e for h, e in self._entries.items()
            if h != keep_hash and (now - e.last_used > 120 or len(self._entries) > self.max_entries)
        ]
        victims.sort(key=lambda e: e.last_used)
        removed_dirs = []
        for v in victims:
            if total <= self.max_bytes and len(self._entries) <= self.max_entries:
                break
            total -= v.size_bytes()
            v.evicted = True
            self._entries.pop(v.key_hash, None)
            removed_dirs.append(v.dir_path)
        # 若单个活跃大视频本身超预算, 仅删游标之外的旧分块;
        # 严格保留头部(0,1)与尾部最后2块(覆盖 MP4 首/尾 moov/sidx 索引)及游标附近窗口,
        # 保证 WebView2 回收媒体内存后任意 seek 都能直接命中本地磁盘而不卡死。
        if total > self.max_bytes:
            cur_entry = self._entries.get(keep_hash)
            if cur_entry is not None:
                with cur_entry.lock:
                    max_idx = ((cur_entry.total_size - 1) // CHUNK_SIZE) if cur_entry.total_size else -1
                    protected_tail = {max_idx, max_idx - 1} if max_idx >= 2 else set()
                    old_idxs = sorted(
                        i for i in cur_entry.chunks
                        if i > 1 and i not in protected_tail and i < cur_entry.cursor_idx - 2
                    )
                    for i in old_idxs:
                        if total <= self.max_bytes:
                            break
                        sz = cur_entry.chunks.pop(i, 0)
                        total -= sz
                        try:
                            os.remove(cur_entry.chunk_path(i))
                        except OSError:
                            pass
        return removed_dirs

    def prune_expired(self, ttl=ENTRY_TTL):
        """清理长时间未访问的过期缓存条目并清理残留错误字典, 供定期内存回收调用."""
        now = time.monotonic()
        removed_dirs = []
        with self._lock:
            for kh, entry in list(self._entries.items()):
                with entry.lock:
                    if len(entry.errors) > 16:
                        entry.errors.clear()
                if now - entry.last_used >= ttl:
                    entry.evicted = True
                    self._entries.pop(kh, None)
                    removed_dirs.append(entry.dir_path)
        for d in removed_dirs:
            shutil.rmtree(d, ignore_errors=True)
        return len(removed_dirs)

    def _maybe_prune(self, keep_hash):
        with self._lock:
            dirs = self._prune_locked(keep_hash)
        for d in dirs:
            shutil.rmtree(d, ignore_errors=True)

    def _write_chunk_file(self, entry, idx, data):
        os.makedirs(entry.dir_path, exist_ok=True)
        path = entry.chunk_path(idx)
        tmp = "%s.%d.tmp" % (path, threading.get_ident())
        with open(tmp, "wb") as f:
            f.write(data)
        os.replace(tmp, path)
        return len(data)

    def _ensure_chunk(self, entry, idx, fetcher):
        """确保第 idx 块已落盘; 单飞去重. 返回 (ok, err_tuple_or_None)."""
        while True:
            with entry.lock:
                if entry.evicted:
                    return False, (502, {}, b"cache evicted")
                if idx in entry.chunks and os.path.isfile(entry.chunk_path(idx)):
                    entry.last_used = time.monotonic()
                    return True, None
                if entry.non_rangeable:
                    return False, None
                ev = entry.inflight.get(idx)
                if ev is None:
                    ev = threading.Event()
                    entry.inflight[idx] = ev
                    entry.errors.pop(idx, None)
                    owner = True
                else:
                    owner = False
            if not owner:
                res = self._await_chunk(entry, idx, ev)
                if res is not None:
                    return res
                # 极罕见: 前驱已退出但未落盘也无错误, 重新尝试一次
                continue

            # 本线程负责向上游拉取 [start, end]
            try:
                return self._fetch_chunk(entry, idx, fetcher)
            finally:
                with entry.lock:
                    entry.inflight.pop(idx, None)
                    ev.set()

    def _await_chunk(self, entry, idx, ev):
        """等待他线程拉取第 idx 块; 返回 (ok, err) 或 None(需重试)."""
        ev.wait(timeout=35)
        with entry.lock:
            if idx in entry.chunks and os.path.isfile(entry.chunk_path(idx)):
                entry.last_used = time.monotonic()
                return True, None
            err = entry.errors.get(idx)
            if err is not None:
                return False, err
            if entry.non_rangeable:
                return False, None
        return None

    def _fetch_chunk(self, entry, idx, fetcher):
        """向上游拉取第 idx 块并落盘, 返回 (ok, err_tuple_or_None)."""
        try:
            start = idx * CHUNK_SIZE
            end = start + CHUNK_SIZE - 1
            with entry.lock:
                if entry.total_size is not None:
                    if start >= entry.total_size:
                        return False, (416, {"Content-Range": "bytes */%d" % entry.total_size}, b"")
                    end = min(end, entry.total_size - 1)
            status, headers, data = fetcher(start, end)
            ctype = (headers.get("Content-Type") or "").strip()
            if idx == 0 and data:
                ctype = sniff_media_type(ctype, data)
            if status == 206:
                return self._store_partial(entry, idx, start, headers, data, ctype)
            if status == 200 and idx == 0 and data and len(data) <= SMALL_FULL_LIMIT:
                return self._store_full_small(entry, data, ctype)
            if status == 200:
                # 大文件不支持 206 Range: 标记回退直通流
                with entry.lock:
                    entry.non_rangeable = True
                return False, None
            err_result = (status, headers, data or b"")
            with entry.lock:
                entry.errors[idx] = err_result
            return False, err_result
        except Exception as exc:
            err_result = (502, {"Content-Type": "application/json; charset=utf-8"},
                          ('{"error":"上游分块拉取失败: %s"}' % str(exc).replace('"', "'")).encode("utf-8"))
            with entry.lock:
                entry.errors[idx] = err_result
            return False, err_result

    def _store_partial(self, entry, idx, start, headers, data, ctype):
        """处理 206 响应: 校验 Content-Range 后落盘."""
        cr = parse_content_range(headers.get("Content-Range"))
        if not cr or cr[0] != start or not data:
            with entry.lock:
                entry.non_rangeable = True
            return False, None
        _, _, total = cr
        n = self._write_chunk_file(entry, idx, data)
        with entry.lock:
            if entry.total_size is None:
                entry.total_size = total
            if ctype and (not entry.content_type or ctype.lower().startswith(("audio/", "video/"))):
                entry.content_type = ctype
            entry.chunks[idx] = n
            entry.errors.pop(idx, None)
            entry.last_used = time.monotonic()
        self._maybe_prune(entry.key_hash)
        return True, None

    def _store_full_small(self, entry, data, ctype):
        """某些小音频上游忽略 Range 直接返回 200 全文: 直接切块落盘."""
        total = len(data)
        written = {}
        for off in range(0, total, CHUNK_SIZE):
            c_idx = off // CHUNK_SIZE
            written[c_idx] = self._write_chunk_file(entry, c_idx, data[off:off + CHUNK_SIZE])
        with entry.lock:
            entry.total_size = total
            if ctype:
                entry.content_type = ctype
            entry.chunks.update(written)
            entry.last_used = time.monotonic()
        self._maybe_prune(entry.key_hash)
        return True, None

    def _schedule_prefetch(self, entry, start_idx, fetcher):
        if entry.evicted or entry.non_rangeable or entry.total_size is None:
            return
        max_idx = (entry.total_size - 1) // CHUNK_SIZE
        for offset in range(1, PREFETCH_AHEAD + 1):
            idx = start_idx + offset
            if idx > max_idx:
                break
            with entry.lock:
                if idx in entry.chunks or idx in entry.inflight:
                    continue
            token = (entry.key_hash, idx)
            with self._prefetch_lock:
                if token in self._prefetch_pending or len(self._prefetch_pending) >= 24:
                    continue
                self._prefetch_pending.add(token)

            def _run(e=entry, i=idx, fn=fetcher, tok=token):
                try:
                    # 拖动进度后立即丢弃过期的旧位置预取任务, 不浪费并发槽位与带宽
                    if e.evicted:
                        return
                    cur = e.cursor_idx
                    if i < cur or i > cur + PREFETCH_AHEAD + 4:
                        return
                    self._ensure_chunk(e, i, fn)
                except Exception:
                    pass
                finally:
                    with self._prefetch_lock:
                        self._prefetch_pending.discard(tok)

            try:
                self._prefetch_pool.submit(_run)
            except RuntimeError:
                with self._prefetch_lock:
                    self._prefetch_pending.discard(token)

    def serve(self, handler, cache_key, range_header, fetcher,
              cache_control="private, max-age=3600", prefetch=True):
        """尝试从分块磁盘缓存服务媒体 Range 请求.

        返回 True 表示已向客户端发送完整响应(成功或明确错误);
        返回 False 表示上游不支持分块缓存, 调用方应回退到直通流转发。
        """
        entry = self._get_or_create(cache_key)
        if entry.non_rangeable:
            return False

        # 1) 首次访问时先探测目标分块获取 total_size 与 content_type
        if entry.total_size is None:
            done = self._probe_total(handler, entry, range_header, fetcher)
            if done is not None:
                return done

        total = entry.total_size
        if not total or total <= 0:
            return False

        mode, start, end, open_ended = parse_range_header(range_header, total)
        if mode == "416":
            handler.send_response(416)
            handler.send_header("Content-Range", "bytes */%d" % total)
            handler.send_header("Content-Length", "0")
            handler.end_headers()
            return True

        code = 200 if mode == "none" else 206
        if code == 206 and open_ended and (end - start + 1) > OPEN_RANGE_WINDOW:
            end = start + OPEN_RANGE_WINDOW - 1

        first_idx = start // CHUNK_SIZE
        last_idx = end // CHUNK_SIZE
        entry.cursor_idx = first_idx

        # 2) 提前并发拉起后续分块预取, 与首块同时下载, 避免串行等待
        if prefetch:
            self._schedule_prefetch(entry, first_idx, fetcher)

        # 发送响应头前确保首块就绪, 失败仍能优雅返回错误状态码
        ok, err = self._ensure_chunk(entry, first_idx, fetcher)
        if not ok:
            if entry.non_rangeable or err is None:
                return False
            self._send_error(handler, err)
            return True

        ctype = self._sniff_ctype(entry)
        length = end - start + 1
        handler.send_response(code)
        handler.send_header("Content-Type", ctype or "application/octet-stream")
        handler.send_header("Accept-Ranges", "bytes")
        handler.send_header("Content-Length", str(length))
        handler.send_header("Cache-Control", cache_control)
        handler.send_header("ETag", '"%s"' % entry.key_hash)
        if code == 206:
            handler.send_header("Content-Range", "bytes %d-%d/%d" % (start, end, total))
        handler.end_headers()

        # 3) 按分块顺序从本地磁盘输出, 并持续推进预取窗口
        self._stream_chunks(handler, entry, (start, end, first_idx, last_idx, length), fetcher, prefetch)
        return True

    def _probe_total(self, handler, entry, range_header, fetcher):
        """探测目标分块以获取 total_size; 返回 None 表示可继续, 否则为 serve 应直接返回的值."""
        probe_idx = 0
        if range_header:
            m = _RANGE_RE.match(range_header.strip())
            if m and m.group(1):
                probe_idx = int(m.group(1)) // CHUNK_SIZE
        ok, err = self._ensure_chunk(entry, probe_idx, fetcher)
        if ok:
            return None
        if entry.non_rangeable or err is None:
            return False
        self._send_error(handler, err)
        return True

    @staticmethod
    def _sniff_ctype(entry):
        """上游 Content-Type 不是音视频时, 用首块魔数纠正."""
        ctype = entry.content_type or ""
        if ctype.lower().startswith(("audio/", "video/")):
            return ctype
        with entry.lock:
            has_c0 = 0 in entry.chunks
        if has_c0:
            try:
                with open(entry.chunk_path(0), "rb") as f0:
                    sniffed = sniff_media_type(ctype, f0.read(16))
                if sniffed:
                    ctype = sniffed
                    with entry.lock:
                        entry.content_type = sniffed
            except OSError:
                pass
        return ctype

    @staticmethod
    def _copy_slice(handler, path, slice_start, want):
        """把分块文件的一段写给客户端, 返回已写字节数."""
        written = 0
        with open(path, "rb") as f:
            if slice_start:
                f.seek(slice_start)
            remain = want
            while remain > 0:
                buf = f.read(min(64 * 1024, remain))
                if not buf:
                    break
                handler.wfile.write(buf)
                remain -= len(buf)
                written += len(buf)
        return written

    def _stream_chunks(self, handler, entry, span, fetcher, prefetch):
        """按序输出 [start, end] 覆盖的分块; 中途失败则标记连接关闭."""
        start, end, first_idx, last_idx, length = span
        written = 0
        try:
            for idx in range(first_idx, last_idx + 1):
                entry.cursor_idx = idx
                if prefetch:
                    self._schedule_prefetch(entry, idx, fetcher)
                if idx != first_idx:
                    ok, _ = self._ensure_chunk(entry, idx, fetcher)
                    if not ok:
                        handler.close_connection = True
                        return
                chunk_start = idx * CHUNK_SIZE
                slice_start = max(0, start - chunk_start)
                slice_end = min(CHUNK_SIZE - 1, end - chunk_start)
                try:
                    written += self._copy_slice(handler, entry.chunk_path(idx), slice_start,
                                                slice_end - slice_start + 1)
                except FileNotFoundError:
                    handler.close_connection = True
                    return
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, OSError):
            handler.close_connection = True
        else:
            if written < length:
                handler.close_connection = True

    @staticmethod
    def _send_error(handler, err):
        status, headers, body = err
        if not isinstance(body, (bytes, bytearray)):
            body = str(body or "").encode("utf-8", "replace")
        handler.send_response(status)
        ctype = headers.get("Content-Type") or "application/json; charset=utf-8"
        handler.send_header("Content-Type", ctype)
        handler.send_header("Content-Length", str(len(body)))
        if "Content-Range" in headers:
            handler.send_header("Content-Range", headers["Content-Range"])
        handler.send_header("Cache-Control", "no-store")
        handler.end_headers()
        if body:
            try:
                handler.wfile.write(body)
            except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, OSError):
                pass
