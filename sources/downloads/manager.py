# -*- coding: utf-8 -*-
"""下载任务管理: 队列、断点续传、落盘与恢复.

DownloadManager 独占下载相关状态(锁/任务表/队列/工作线程), 对外只暴露任务级操作.
与 server 的耦合(音源表、取流函数、音质设置)经 S 惰性代理在调用时读取.
"""
import hashlib
import json
import os
import re
import threading
import time
import urllib.error
import urllib.request

from sources.core.common import UA
from sources.routes._core import S

_UNSAFE_NAME = re.compile(r'[\\/:*?"<>|]')


class DownloadCancelled(Exception):
    """任务被用户取消."""


def safe_name(text):
    return _UNSAFE_NAME.sub("_", text).strip() or "song"


def sniff_ext(head):
    """按文件头识别真实音频格式; 无法识别返回 None(多半是错误页或损坏数据)."""
    if head[:3] == b"ID3":
        return ".mp3"
    if head[4:8] == b"ftyp":
        return ".m4a"
    if head[:4] == b"fLaC":
        return ".flac"
    if head[:4] == b"OggS":
        return ".ogg"
    if head[:4] == b"RIFF" and head[8:12] == b"WAVE":
        return ".wav"
    if len(head) >= 2 and head[0] == 0xFF and (head[1] & 0xE0) == 0xE0:
        # 帧同步字: layer 位为 00 是 AAC(ADTS), 否则是 MPEG 音频
        return ".aac" if (head[1] & 0x06) == 0 else ".mp3"
    return None


class DownloadManager:
    KEEP_STATUS = ("pending", "downloading", "error", "cancelled")  # 需要写盘的任务状态
    FINISHED_STATUS = ("done", "error", "cancelled")

    def __init__(self, dl_dir):
        self.dir = dl_dir
        self.index_file = os.path.join(dl_dir, "index.json")
        self.tasks_file = os.path.join(dl_dir, "tasks.json")
        self.lock = threading.Lock()
        self._state = {}      # task_id -> task dict
        self._queue = []      # 待执行 task_id
        self._worker = None

    # ---------- 索引与任务持久化 ----------
    def load_index(self):
        try:
            with open(self.index_file, "r", encoding="utf-8") as f:
                d = json.load(f)
            if isinstance(d, list):
                return d
        except Exception:
            pass
        return []

    def save_index(self, items):
        """写下载索引; 读、修改与写入全过程由调用方持有 lock."""
        self._write_json(self.index_file, items)

    def _persist(self):
        """把未完成的任务写盘, 重启后可续传/重试. 调用方需持有 lock."""
        keep = [dict(t) for t in self._state.values() if t.get("status") in self.KEEP_STATUS]
        self._write_json(self.tasks_file, keep)

    def _write_json(self, path, data):
        os.makedirs(self.dir, exist_ok=True)
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False)
        os.replace(tmp, path)

    def _set(self, t, **kw):
        with self.lock:
            t.update(kw)
            self._persist()

    def _persist_noting(self, t, prefix=""):
        """落盘; 失败时把原因记入任务 error(不抛出). 调用方需持有 lock."""
        try:
            self._persist()
        except OSError as e:
            t["error"] = (prefix + "; " if prefix else "") + "任务状态保存失败: %s" % e

    def _drop_part(self, t):
        """清理分片与进度. 调用方需持有 lock."""
        if t.get("part"):
            try:
                os.remove(os.path.join(self.dir, t["part"]))
            except FileNotFoundError:
                pass
        t.update(part="", received=0)

    def _unique_name(self, title, artist, ext):
        base = "%s - %s" % (safe_name(title), safe_name(artist)) if artist else safe_name(title)
        name = base + ext
        seq = 1
        while os.path.exists(os.path.join(self.dir, name)):
            name = "%s (%d)%s" % (base, seq, ext)
            seq += 1
        return name

    # ---------- 工作线程 ----------
    def _kick(self):
        """确保工作线程在运行. 调用方需持有 lock."""
        if self._worker is None or not self._worker.is_alive():
            self._worker = threading.Thread(target=self._run, daemon=True)
            try:
                self._worker.start()
            except Exception:
                self._worker = None
                raise

    def _next_pending(self):
        with self.lock:
            while self._queue:
                t = self._state.get(self._queue.pop(0))
                if not t or t.get("status") != "pending":
                    continue
                t.update(status="downloading", error="")
                t.pop("cancel", None)
                return t
        return None

    def _run(self):
        """后台工作线程: 串行下载队列中的任务."""
        worker = threading.current_thread()
        try:
            while True:
                t = self._next_pending()
                if t is None:
                    return
                self._execute(t)
        finally:
            with self.lock:
                if self._worker is worker:
                    self._worker = None
                    if self._queue:
                        self._kick()

    def _execute(self, t):
        try:
            with self.lock:
                self._persist()
            self.fetch(t)
        except Exception as e:
            with self.lock:
                self._on_failure(t, e)

    def _on_failure(self, t, e):
        """任务失败/取消的收尾. 调用方需持有 lock."""
        if isinstance(e, DownloadCancelled) or t.get("cancel"):
            error = ""
            try:
                self._drop_part(t)
            except OSError as cleanup_error:
                error = "残片清理失败: %s" % cleanup_error
            t.update(status="cancelled", size=0, error=error)
        else:
            # 保留 .part, 重试时按已收字节续传
            t.update(status="error", error=str(e))
        self._persist_noting(t, t.get("error") or "")

    # ---------- 单任务下载 ----------
    @staticmethod
    def _validator(t):
        """续传用的实体校验器: 优先强 ETag, 其次 Last-Modified; 都没有则不可安全续传."""
        etag = (t.get("etag") or "").strip()
        if etag and not etag.lower().startswith("w/"):
            return etag
        return (t.get("last_modified") or "").strip() or None

    @staticmethod
    def _check_cancel(t):
        if t.get("cancel"):
            raise DownloadCancelled()

    def fetch(self, t):
        """下载单个任务: 写 .part(Range 续传+实体校验) -> 校验 -> 原子改名为最终文件."""
        self._check_cancel(t)
        info = self._resolve_stream(t)
        headers = dict(info.get("headers") or {})
        headers.setdefault("User-Agent", UA)
        os.makedirs(self.dir, exist_ok=True)
        part = t.get("part") or (hashlib.md5(t["task_id"].encode("utf-8")).hexdigest()[:16] + ".part")
        pp = os.path.join(self.dir, part)
        have = os.path.getsize(pp) if os.path.isfile(pp) else 0
        validator = self._validator(t)
        if have and not validator:
            # 旧任务没有实体标识, 无法确认 .part 属于同一资源, 从头下载
            have = 0
            with self.lock:
                self._drop_part(t)
        resp, have = self._open_resumable(t, info["url"], headers, have, validator)
        total = self._receive(t, resp, part, pp, have)
        self._commit(t, info, pp, total)

    def _resolve_stream(self, t):
        src = S.SRC.get(t["source"])
        if not src:
            raise RuntimeError("未知音源")
        info = S._call_get_stream(src, {"id": t["id"], "extra": t.get("extra") or {}},
                                  quality=t.get("quality") or None)
        self._check_cancel(t)
        if "error" in info or not info.get("url"):
            raise RuntimeError((info or {}).get("error") or "无法获取播放地址")
        return info

    @staticmethod
    def _range_mismatch(t, resp, have):
        """续传响应是否与本地分片不一致(上游忽略 Range / 实体已变 / 范围或总长不符)."""
        if not have:
            return False
        m = re.match(r"bytes (\d+)-(\d+)/(\d+)$", (resp.headers.get("Content-Range") or "").strip())
        if resp.getcode() != 206 or not m:
            return True
        r_start, r_end, r_total = (int(x) for x in m.groups())
        if r_start != have or r_end < r_start or r_end + 1 > r_total:
            return True
        return bool(t.get("size")) and r_total != t["size"]

    def _open_resumable(self, t, url, headers, have, validator):
        """打开上游响应; 续传校验失败则丢弃分片从头再来. 返回 (resp, have)."""
        resp = None
        for _attempt in range(2):
            hdrs = dict(headers)
            if have:
                hdrs["Range"] = "bytes=%d-" % have
                hdrs["If-Range"] = validator
            try:
                resp = urllib.request.urlopen(urllib.request.Request(url, headers=hdrs), timeout=30)
            except urllib.error.HTTPError as e:
                if e.code != 416 or not have:
                    raise
                resp = None  # 416: .part 已不匹配上游, 丢弃后从头下载
            if resp is not None:
                if not self._range_mismatch(t, resp, have):
                    return resp, have
                resp.close()
                resp = None
            have = 0
            with self.lock:
                self._drop_part(t)
        raise RuntimeError("续传校验失败")

    def _receive(self, t, resp, part, pp, have):
        """把响应体写入 .part, 返回上游声明的总长度(未知为 0)."""
        with resp:
            self._check_cancel(t)
            if resp.getcode() != 206:
                have = 0  # 上游不支持续传, 从头写
            total = 0
            m = re.match(r"bytes \d+-\d+/(\d+)", resp.headers.get("Content-Range") or "")
            if m:
                total = int(m.group(1))
            elif resp.headers.get("Content-Length"):
                total = have + int(resp.headers["Content-Length"])
            ctype = (resp.headers.get("Content-Type") or "").lower()
            if ctype.startswith(("text/", "application/json")):
                raise RuntimeError("上游返回的不是音频(%s)" % ctype)
            self._set(t, part=part, received=have, size=total,
                      etag=(resp.headers.get("ETag") or "").strip(),
                      last_modified=(resp.headers.get("Last-Modified") or "").strip())
            last = time.time()
            with open(pp, "ab" if have else "wb") as f:
                while True:
                    self._check_cancel(t)
                    chunk = resp.read(64 * 1024)
                    self._check_cancel(t)
                    if not chunk:
                        break
                    f.write(chunk)
                    t["received"] += len(chunk)
                    if time.time() - last > 2:
                        last = time.time()
                        with self.lock:
                            self._persist()
        return total

    def _commit(self, t, info, pp, total):
        """校验完整性与格式, 登记索引并原子改名为最终文件."""
        got = os.path.getsize(pp)
        if not got:
            raise RuntimeError("下载内容为空")
        if total and got != total:
            raise RuntimeError("下载不完整(%d/%d 字节), 可点重试续传" % (got, total))
        with open(pp, "rb") as f:
            ext = sniff_ext(f.read(16))
        if not ext:
            with self.lock:
                self._drop_part(t)
            raise RuntimeError("下载内容不是可识别的音频格式")
        with self.lock:
            self._check_cancel(t)
            fname = self._unique_name(t["title"], t["artist"], ext)
            fp = os.path.join(self.dir, fname)
            done_at = time.time()
            items = self.load_index()
            items.append({
                "id": fname, "file": fname, "title": t["title"], "artist": t["artist"],
                "source": t["source"], "size": got, "time": done_at,
                "quality": info.get("quality") or t.get("quality") or "",
            })
            os.replace(pp, fp)
            try:
                self.save_index(items)
            except OSError:
                os.replace(fp, pp)  # 索引未登记成功, 恢复分片供重试
                raise
            t.update(status="done", file=fname, part="", size=got, received=got, done_at=done_at)
            # 文件和索引已经提交, 状态保存失败不能把成功下载伪标为失败
            self._persist_noting(t)

    # ---------- 任务级操作 ----------
    def enqueue(self, song, quality=None):
        tid = S._song_identity(song.get("source"), song.get("id"), song.get("extra"))
        q = (S._normalize_audio_quality(quality or S._audio_quality)
             if song.get("source") in ("netease", "qq", "migu") else "")
        with self.lock:
            exist = self._state.get(tid)
            if exist and exist.get("status") in ("pending", "downloading"):
                self._kick()
                return tid
            if exist and exist.get("status") == "error" and (not q or exist.get("quality") == q):
                # 失败任务再次添加 = 重试(保留 .part 续传)
                task = exist
                task.update(status="pending", error="")
            else:
                if exist and exist.get("part"):
                    try:
                        self._drop_part(exist)
                    except OSError:
                        pass
                task = {
                    "task_id": tid, "source": song.get("source"), "id": song.get("id"),
                    "extra": song.get("extra") or {}, "title": song.get("title") or "",
                    "artist": song.get("artist") or "", "quality": q, "status": "pending",
                    "received": 0, "size": 0, "part": "", "queued_at": time.time(),
                }
                self._state[tid] = task
            self._queue.append(tid)
            self._persist_noting(task)
            self._kick()
        return tid

    def retry(self, tid):
        with self.lock:
            t = self._state.get(tid)
            if not t or t.get("status") not in ("error", "cancelled"):
                return False
            t.update(status="pending", error="")
            self._queue.append(tid)
            self._persist_noting(t)
            self._kick()
        return True

    def cancel(self, tid):
        """取消排队/下载中的任务, 删除 .part; 对失败任务则直接丢弃."""
        with self.lock:
            t = self._state.get(tid)
            if not t:
                return False
            st = t.get("status")
            if st == "downloading":
                t["cancel"] = True  # 工作线程在下一个分块检查后退出并清理
                self._persist_noting(t)  # 立即落盘取消意图, 防止进程退出后重启"复活"
                return True
            if st not in ("pending", "error"):
                return False
            if tid in self._queue:
                self._queue.remove(tid)
            error = ""
            try:
                self._drop_part(t)
            except OSError as e:
                error = "残片清理失败: %s" % e
            t.update(status="cancelled", size=0, error=error)
            self._persist_noting(t, error)
        return True

    def restore(self):
        """启动时恢复上次未完成的任务: 排队/下载中的重新排队续传, 失败的保留以便重试."""
        try:
            with open(self.tasks_file, "r", encoding="utf-8") as f:
                saved = json.load(f)
        except Exception:
            return
        if not isinstance(saved, list):
            return
        with self.lock:
            for t in saved:
                if isinstance(t, dict) and t.get("task_id") and t.get("status") != "cancelled":
                    self._restore_one(t)
            try:
                self._persist()
            except OSError as e:
                for t in self._state.values():
                    t["error"] = "任务状态保存失败: %s" % e
            if self._queue:
                self._kick()

    def _restore_one(self, t):
        if t.get("cancel"):
            # 上次进程退出前已持久化的取消意图: 不重新排队, 落为终态并清理分片
            t.update(status="cancelled", size=0, error="")
            t.pop("cancel", None)
            if t.get("part"):
                try:
                    os.remove(os.path.join(self.dir, t["part"]))
                except FileNotFoundError:
                    pass
                t.update(part="", received=0)
        else:
            t.pop("cancel", None)
            if t.get("status") in ("pending", "downloading"):
                t["status"] = "pending"
                self._queue.append(t["task_id"])
        self._state[t["task_id"]] = t

    def tasks(self):
        with self.lock:
            return sorted((dict(t) for t in self._state.values()),
                          key=lambda t: t.get("queued_at", 0), reverse=True)

    def clear_finished(self):
        with self.lock:
            for tid in [k for k, v in self._state.items() if v.get("status") in self.FINISHED_STATUS]:
                t = self._state.pop(tid)
                if t.get("part"):
                    try:
                        os.remove(os.path.join(self.dir, t["part"]))
                    except OSError:
                        pass
            self._persist()
