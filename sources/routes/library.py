# -*- coding: utf-8 -*-
"""搜索 / 设置 / 外观 / 队列 / 下载 / 本地与云歌单路由"""
from concurrent.futures import ThreadPoolExecutor
from sources.providers.bilibili.discover import hot_search, search_discover
from sources.core import common
from sources.update import updater
from sources.providers.registry import registry
import os
import re
import time
import secrets
import urllib.parse
import urllib.request
from ._core import S


class LibraryRoutes:
    """搜索 / 设置 / 外观 / 队列 / 下载 / 本地与云歌单路由(Handler 的 mixin)"""

    def _get_api_search_history(self, path, parsed, qs, g):
        return self._send(200, {"items": S._load_search_history()})

    def _get_api_search_hot(self, path, parsed, qs, g):
        return self._hot_search(g)

    def _get_api_search(self, path, parsed, qs, g):
        return self._search(g)

    def _get_api_mylists(self, path, parsed, qs, g):
        return self._mylists(g)

    def _get_api_queue(self, path, parsed, qs, g):
        with S._queue_lock:
            return self._send(200, S._load_queue())

    def _get_api_settings(self, path, parsed, qs, g):
        st = S._load_settings()
        st = dict(st)
        if "appearance" in st:
            st["appearance"] = S._normalize_appearance(st.get("appearance"))
        st["audioQuality"] = S._normalize_audio_quality(st.get("audioQuality"))
        return self._send(200, st)

    def _get_api_appearance(self, path, parsed, qs, g):
        st = S._load_settings()
        cols = st.get("biliFeedCols")
        if not isinstance(cols, int) or isinstance(cols, bool) or cols not in (1, 2, 3, 4, 5):
            cols = 2
        return self._send(200, {
            "appearance": S._normalize_appearance(st.get("appearance", "classic")),
            "audioQuality": S._normalize_audio_quality(st.get("audioQuality")),
            "biliAnonymous": bool(st.get("biliAnonymous", False)),
            "biliFeedCols": cols,
            "proxy": S._normalize_proxy_out(st.get("proxy")),
            "githubAccel": S._normalize_github_accel_out(st.get("githubAccel")),
            "skin": st.get("skin") if isinstance(st.get("skin"), dict) else {
                "enabled": False, "type": "", "url": "", "data": "", "fit": "cover", "name": "", "size": 0
            },
        })

    def _get_api_locallists(self, path, parsed, qs, g):
        with S._pl_lock:
            d = S._load_pls()
        return self._send(200, {"lists": [
            {"id": l.get("id"), "name": l.get("name"),
             "icon": l.get("icon") or "",
             # 未自定义封面时, 默认取第一首歌的封面
             "cover": (l.get("icon") or
                       ((l.get("songs") or [{}])[0].get("cover") or "")),
             "count": len(l.get("songs") or [])}
            for l in d["lists"]]})

    def _get_api_dl_tasks(self, path, parsed, qs, g):
        return self._send(200, {"tasks": S.DOWNLOADS.tasks()})

    def _post_api_search_history(self, path, parsed, body):
        items = body.get("items") if isinstance(body, dict) else []
        if not isinstance(items, list):
            return self._send(400, {"error": "搜索记录格式无效"})
        saved = S._save_search_history(items)
        return self._send(200, {"ok": True, "items": saved})

    def _post_api_queue(self, path, parsed, body):
        err = S._validate_queue(body)
        if err:
            return self._send(400, {"error": "队列数据无效: " + err})
        with S._queue_lock:
            S._save_queue(body)
        return self._send(200, {"ok": True})

    def _post_api_settings(self, path, parsed, body):
        err = S._validate_settings(body)
        if err:
            return self._send(400, {"error": "设置数据无效: " + err})
        if "appearance" in body:
            body = dict(body, appearance=S._normalize_appearance(body.get("appearance")))
        if "audioQuality" in body:
            body = dict(body, audioQuality=S._normalize_audio_quality(body.get("audioQuality")))
        S._save_settings(body)
        if "audioQuality" in body:
            S._set_audio_quality(body["audioQuality"])
        if "proxy" in body:
            try:
                common.configure_proxy(body["proxy"])
            except Exception as e:
                return self._send(400, {"error": "代理配置失败: %s" % e})
        if "githubAccel" in body:
            updater.configure_github_accel(body["githubAccel"])
        return self._send(200, {"ok": True})

    def _post_api_appearance(self, path, parsed, body):
        raw_appearance = body.get("appearance")
        if raw_appearance not in S._APPEARANCE_STYLES and raw_appearance not in ("capsule", "glass-light"):
            return self._send(400, {"error": "界面样式无效"})
        appearance = S._normalize_appearance(raw_appearance)
        patch = {"appearance": appearance}
        if "audioQuality" in body:
            aq = str(body.get("audioQuality") or "").strip().lower()
            if aq not in S._AUDIO_QUALITIES:
                return self._send(400, {"error": "音乐音质选项无效"})
            patch["audioQuality"] = aq
        if "biliAnonymous" in body:
            if not isinstance(body["biliAnonymous"], bool):
                return self._send(400, {"error": "匿名观看开关值无效"})
            patch["biliAnonymous"] = body["biliAnonymous"]
        if "biliFeedCols" in body:
            cols = body["biliFeedCols"]
            if isinstance(cols, bool) or not isinstance(cols, int) or cols not in (1, 2, 3, 4, 5):
                return self._send(400, {"error": "视频卡片列数须为 1–5"})
            patch["biliFeedCols"] = cols
        if "proxy" in body:
            err = S._validate_proxy(body["proxy"])
            if err:
                return self._send(400, {"error": S._proxy_error_text(err)})
            patch["proxy"] = S._normalize_proxy_out(body["proxy"])
        if "githubAccel" in body:
            err = S._validate_github_accel(body["githubAccel"])
            if err:
                return self._send(400, {"error": S._github_accel_error_text(err)})
            patch["githubAccel"] = S._normalize_github_accel_out(body["githubAccel"])
        if "skin" in body:
            err = S._validate_skin(body["skin"])
            if err:
                return self._send(400, {"error": "皮肤配置无效: " + err})
            patch["skin"] = body["skin"]
        S._save_settings(patch, merge=True)
        if "proxy" in patch:
            try:
                common.configure_proxy(patch["proxy"])
            except Exception as e:
                return self._send(400, {"error": "代理配置失败: %s" % e})
        if "githubAccel" in patch:
            updater.configure_github_accel(patch["githubAccel"])
        if "audioQuality" in patch:
            S._set_audio_quality(patch["audioQuality"])
        st = S._load_settings()
        saved_cols = st.get("biliFeedCols")
        if not isinstance(saved_cols, int) or isinstance(saved_cols, bool) or saved_cols not in (1, 2, 3, 4, 5):
            saved_cols = 2
        return self._send(200, {
            "ok": True,
            "appearance": S._normalize_appearance(st.get("appearance", appearance)),
            "audioQuality": S._normalize_audio_quality(st.get("audioQuality")),
            "biliAnonymous": bool(st.get("biliAnonymous", False)),
            "biliFeedCols": saved_cols,
            "proxy": S._normalize_proxy_out(st.get("proxy")),
            "githubAccel": S._normalize_github_accel_out(st.get("githubAccel")),
            "skin": st.get("skin") if isinstance(st.get("skin"), dict) else {
                "enabled": False, "type": "", "url": "", "data": "", "fit": "cover", "name": "", "size": 0
            },
        })

    def _post_api_dl_add(self, path, parsed, body):
        song = body.get("song") or {}
        if not song.get("source") or not song.get("id"):
            return self._send(200, {"error": "歌曲信息无效"})
        req_q = body.get("quality") or None
        tid = S.DOWNLOADS.enqueue(song, quality=req_q)
        return self._send(200, {"ok": True, "task_id": tid})

    def _post_api_dl_clear(self, path, parsed, body):
        S.DOWNLOADS.clear_finished()
        return self._send(200, {"ok": True})

    def _post_api_dl_retry(self, path, parsed, body):
        ok = S.DOWNLOADS.retry(body.get("task_id") or "")
        return self._send(200, {"ok": True} if ok else {"error": "任务不存在或无需重试"})

    def _post_api_dl_cancel(self, path, parsed, body):
        ok = S.DOWNLOADS.cancel(body.get("task_id") or "")
        return self._send(200, {"ok": True} if ok else {"error": "任务不存在或已结束"})

    def _post_api_dl_delete(self, path, parsed, body):
        fname = os.path.basename(body.get("file") or "")
        if not fname:
            return self._send(200, {"error": "参数无效"})
        fp = os.path.join(S.DL_DIR, fname)
        try:
            with S.DOWNLOADS.lock:
                if os.path.isfile(fp):
                    os.remove(fp)
                S.DOWNLOADS.save_index([it for it in S.DOWNLOADS.load_index() if it.get("file") != fname])
        except Exception as e:
            return self._send(200, {"error": "删除失败: %s" % e})
        return self._send(200, {"ok": True})

    def _cloud_pl_action(self, action, body):
        """网易云音乐 / QQ 音乐云歌单管理(新建、重命名、删除/取消收藏、添加歌曲、移除歌曲)."""
        if not isinstance(body, dict):
            return self._send(400, {"error": "请求参数无效"})
        source = str(body.get("source") or "").strip().lower()
        if source not in ("netease", "qq"):
            return self._send(400, {"error": "仅支持网易云音乐和 QQ 音乐云歌单管理"})
        provider = registry.get(source)
        if not provider:
            return self._send(400, {"error": "音源不可用"})
        try:
            if action == "add":
                s = body.get("song") if isinstance(body.get("song"), dict) else {}
                if str(s.get("source") or source).strip().lower() != source:
                    return self._send(400, {"error": "跨平台歌曲请收藏到本地歌单"})
            out = provider.cloud_playlist_action(action, body)
            if out is None:
                return self._send(404, {"error": "未知歌单操作"})
            return self._send(200, out if isinstance(out, dict) else {"error": "操作失败"})
        except Exception as e:
            return self._send(200, {"error": "云歌单操作失败: %s" % e})

    def _hot_search(self, g):
        """各音源搜索热点推荐与 B站搜索发现(缓存, force=1 强制刷新)."""
        source = (g("source") or "bilibili").strip().lower()
        # 咪咕音乐不展示热点推荐
        if source == "migu":
            return self._send(200, {"items": [], "discover": []})
        force = g("force") in ("1", "true")
        now = time.monotonic()
        if not force:
            with self._HOT_SEARCH_LOCK:
                rec = self._HOT_SEARCH_CACHE.get(source)
            if rec and now < rec[0] and (rec[1] or rec[2]):
                return self._send(200, {"items": rec[1], "discover": rec[2]})
        items, discover = [], []
        try:
            if source == "bilibili":
                with ThreadPoolExecutor(max_workers=2) as pool:
                    f_hot = pool.submit(hot_search, 20, force)
                    f_disc = pool.submit(search_discover, 12, force)
                    try:
                        items = (f_hot.result(timeout=8) or {}).get("items") or []
                    except Exception:
                        items = []
                    try:
                        discover = (f_disc.result(timeout=8) or {}).get("items") or []
                    except Exception:
                        discover = []
            elif source == "netease":
                j = common.http_get(
                    "https://music.163.com/api/search/hot",
                    headers={"Referer": "https://music.163.com/"}, timeout=6, attempts=1)
                for h in ((j.get("result") or {}).get("hots") or []):
                    kw = str(h.get("first") or "").strip()
                    if kw:
                        items.append({"keyword": kw, "show_name": kw,
                                      "tag": "热" if h.get("iconType") == 1 else ""})
            elif source == "qq":
                j = common.http_get(
                    "https://c.y.qq.com/splcloud/fcgi-bin/gethotkey.fcg?format=json",
                    headers={"Referer": "https://y.qq.com/"}, timeout=6, attempts=1)
                for h in ((j.get("data") or {}).get("hotkey") or [])[:20]:
                    kw = str(h.get("k") or "").strip()
                    if kw:
                        items.append({"keyword": kw, "show_name": kw, "tag": ""})
            if not items and source != "bilibili":
                # 兜底: 从该音源热门歌曲提取标题作为热搜词
                src_mod = S.SRC.get(source)
                if src_mod and hasattr(src_mod, "recommend"):
                    r = src_mod.recommend(limit=16)
                    seen = set()
                    for s in (r.get("songs") or []):
                        kw = str(s.get("title") or "").strip()
                        if kw and kw not in seen:
                            seen.add(kw)
                            items.append({"keyword": kw, "show_name": kw, "tag": ""})
        except Exception:
            items, discover = [], []
        if items or discover:
            ttl = 180.0 if source == "bilibili" else 300.0
            with self._HOT_SEARCH_LOCK:
                self._HOT_SEARCH_CACHE[source] = (now + ttl, items[:20], discover[:12])
        return self._send(200, {"items": items[:20], "discover": discover[:12]})

    def _search(self, g):
        src = S.SRC.get(g("source"))
        kw = g("keyword").strip()
        if not src:
            return self._send(200, {"error": "未知音源"})
        if not kw:
            return self._send(200, {"songs": []})
        try:
            return self._send(200, src.search(kw, limit=int(g("limit", "30") or 30),
                                              page=int(g("page", "1") or 1)))
        except Exception as e:
            return self._send(200, {"error": "搜索失败: %s" % e})

    def _mylists(self, g):
        src = S.SRC.get(g("source"))
        fn = getattr(src, "list_my_playlists", None) if src else None
        if not fn:
            return self._send(200, {"playlists": [], "error": "该音源不支持我的歌单"})
        try:
            return self._send(200, fn())
        except Exception as e:
            return self._send(200, {"error": str(e)})

    def _serve_file_path(self, fp, ctype):
        size = os.path.getsize(fp)
        rng = self.headers.get("Range")
        start, end = 0, size - 1
        code = 200
        unsatisfiable = False
        if rng:
            # 只接受"单区间 bytes"范围头(单位大小写敏感, 保持现状); 语法非法/未知单位/多区间
            # 按 RFC 属于不可解析的 Range -> 忽略并返回 200 全文, 不是 416.
            m = re.match(r"^bytes=(\d*)-(\d*)$", rng)
            if m and (m.group(1) or m.group(2)):
                if m.group(1):
                    start = int(m.group(1))
                    end = min(int(m.group(2)), size - 1) if m.group(2) else size - 1
                else:
                    # 后缀区间 bytes=-N: 取末尾 N 字节; bytes=-0 不可满足
                    suffix = int(m.group(2))
                    if suffix <= 0:
                        unsatisfiable = True
                    else:
                        start = max(0, size - suffix)
                        end = size - 1
                code = 206
        if unsatisfiable or start > end or start >= size:
            self.send_response(416)
            self.send_header("Content-Range", "bytes */%d" % size)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        self.send_response(code)
        self.send_header("Content-Type", ctype or "application/octet-stream")
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("Content-Length", str(end - start + 1))
        if code == 206:
            self.send_header("Content-Range", "bytes %d-%d/%d" % (start, end, size))
        self.end_headers()
        try:
            with open(fp, "rb") as f:
                f.seek(start)
                remain = end - start + 1
                while remain > 0:
                    chunk = f.read(min(64 * 1024, remain))
                    if not chunk:
                        break
                    remain -= len(chunk)
                    self.wfile.write(chunk)
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, OSError):
            pass

    def _local_file(self, name):
        fname = os.path.basename(name or "")
        fp = os.path.join(S.DL_DIR, fname)
        if not fname or not os.path.isfile(fp):
            return self._send(404, "not found", "text/plain")
        ext = os.path.splitext(fname)[1].lower()
        return self._serve_file_path(fp, S.AUDIO_TYPES.get(ext, "application/octet-stream"))

    def _open_file(self, token):
        rec = S.resolve_open_file(token)
        if not rec:
            return self._send(404, "not found", "text/plain")
        fp, ctype = rec
        return self._serve_file_path(fp, ctype)

    def _get_api_downloads(self, path, parsed, qs, g):
        with S.DOWNLOADS.lock:
            items = S.DOWNLOADS.load_index()
            known = {it.get("file") for it in items}
            # 收编目录中未登记的音频(如旧版直接下载的文件); 下载中的 .part 不会被收编
            if os.path.isdir(S.DL_DIR):
                for fn in os.listdir(S.DL_DIR):
                    stem, ext = os.path.splitext(fn)
                    if ext.lower() not in S.AUDIO_EXTS or fn in known:
                        continue
                    fp = os.path.join(S.DL_DIR, fn)
                    if not os.path.isfile(fp):
                        continue
                    if " - " in stem:
                        title, artist = stem.split(" - ", 1)
                    else:
                        title, artist = stem, ""
                    items.append({"id": fn, "file": fn, "title": title, "artist": artist,
                                  "source": "", "size": os.path.getsize(fp),
                                  "time": os.path.getmtime(fp)})
            out = []
            for it in items:
                fp = os.path.join(S.DL_DIR, it.get("file") or "")
                if it.get("file") and os.path.isfile(fp):
                    it = dict(it)
                    it["size"] = os.path.getsize(fp)
                    out.append(it)
            out.sort(key=lambda x: x.get("time") or 0, reverse=True)
            S.DOWNLOADS.save_index(out)  # 清理已被手动删除的文件记录
        return self._send(200, {"items": out})

    def _local_pl_action(self, action, body):
        import time as _t
        # 类型违规一律在任何读写盘之前返回 HTTP 400; 业务错误仍保持既有 200 + {"error": ...} 约定
        if action in ("create", "rename"):
            name, code, err = S._validate_pl_name(body.get("name"))
            if code:
                return self._send(code, {"error": "歌单参数无效: " + err})
        if action in ("delete", "rename", "seticon", "add", "remove"):
            if not S._pl_id_ok(body.get("id")):
                return self._send(400, {"error": "歌单参数无效: id:id_type"})
        if action == "seticon":
            icon, code, err = S._validate_icon(body.get("icon"))
            if code:
                return self._send(code, {"error": "歌单参数无效: " + err})
        if action in ("add", "remove") and "song" in body and not isinstance(body["song"], dict):
            return self._send(400, {"error": "歌单参数无效: song:song_not_object"})
        with S._pl_lock:
            d = S._load_pls()
            lists = d["lists"]
            if action == "create":
                if not name:
                    return self._send(200, {"error": "歌单名不能为空"})
                pid = "pl%d" % int(_t.time() * 1000)
                lists.append({"id": pid, "name": name, "created": int(_t.time()), "songs": []})
                S._save_pls(d)
                return self._send(200, {"ok": True, "id": pid})
            if action == "delete":
                pid = body.get("id")
                d["lists"] = [l for l in lists if l.get("id") != pid]
                S._save_pls(d)
                return self._send(200, {"ok": True})
            if action == "rename":
                pid = body.get("id")
                pl = next((l for l in lists if l.get("id") == pid), None)
                if not pl or not name:
                    return self._send(200, {"error": "参数无效"})
                pl["name"] = name
                S._save_pls(d)
                return self._send(200, {"ok": True})
            if action == "seticon":
                pid = body.get("id")
                pl = next((l for l in lists if l.get("id") == pid), None)
                if not pl:
                    return self._send(200, {"error": "歌单不存在"})
                pl["icon"] = icon
                S._save_pls(d)
                return self._send(200, {"ok": True})
            if action in ("add", "remove"):
                pid = body.get("id")
                s = body.get("song") or {}
                pl = next((l for l in lists if l.get("id") == pid), None)
                if not pl and pid == S.DY_FAVORITES_PID and action == "add":
                    pl = {"id": S.DY_FAVORITES_PID, "name": "抖音收藏",
                          "created": int(_t.time()), "songs": []}
                    lists.append(pl)
                if not pl:
                    return self._send(200, {"error": "歌单不存在"})

                # 与 /api/dl 的任务身份键共用 _song_identity: 键序无关、中文值不再因
                # ensure_ascii 差异而分裂
                def key(x):
                    return S._song_identity(x.get("source"), x.get("id"), x.get("extra"))
                k = key(s)
                songs = pl.setdefault("songs", [])
                if action == "add":
                    if not s.get("source") or s.get("id") is None:
                        return self._send(200, {"error": "歌曲信息无效"})
                    if any(key(x) == k for x in songs):
                        return self._send(200, {"ok": True, "existed": True})
                    songs.append(s)
                else:
                    pl["songs"] = [x for x in songs if key(x) != k]
                S._save_pls(d)
                return self._send(200, {"ok": True})
        return self._send(200, {"error": "未知操作"})

    def _skin_upload(self, qs):
        """保存一份图片/GIF/视频皮肤并返回随机文件名。请求体为原始二进制。"""
        try:
            n = int(self.headers.get("Content-Length") or 0)
        except (TypeError, ValueError):
            n = 0
        if n <= 0:
            return self._send(400, {"error": "皮肤文件为空"})
        if n > S.SKIN_MAX:
            return self._send(413, {"error": "皮肤文件不能超过 256MB"})
        original = (qs.get("name") or [""])[0]
        original = os.path.basename(urllib.parse.unquote(original))
        ext = os.path.splitext(original)[1].lower()
        ctype = (self.headers.get("Content-Type") or "").split(";", 1)[0].strip().lower()
        if ext not in S.SKIN_TYPES:
            mime_ext = next((e for e, m in S.SKIN_TYPES.items() if m == ctype), "")
            ext = mime_ext
        if ext not in S.SKIN_TYPES:
            return self._send(415, {"error": "仅支持图片、GIF 或视频皮肤"})
        # 只使用服务端生成的名称，设置文件中的 name 不会形成路径。
        fname = secrets.token_hex(16) + ext
        os.makedirs(S.SKIN_DIR, exist_ok=True)
        fp = os.path.join(S.SKIN_DIR, fname)
        tmp = fp + ".tmp"
        got = 0
        try:
            with open(tmp, "wb") as f:
                while got < n:
                    chunk = self.rfile.read(min(1024 * 1024, n - got))
                    if not chunk:
                        break
                    got += len(chunk)
                    f.write(chunk)
            self._body_consumed = (got == n)
            if got != n:
                try:
                    os.remove(tmp)
                except OSError:
                    pass
                return self._send(400, {"error": "皮肤文件上传不完整"})
            os.replace(tmp, fp)
            S._track_uploaded_skin(fname)
        except OSError as e:
            try:
                os.remove(tmp)
            except OSError:
                pass
            return self._send(500, {"error": "保存皮肤失败: %s" % e})
        return self._send(200, {"ok": True, "name": fname,
                                "mime": S.SKIN_TYPES[ext], "size": got})
