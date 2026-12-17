# -*- coding: utf-8 -*-
"""媒体代理 / 图片代理 / 皮肤路由"""
from sources.core.common import UA
import json
import os
import re
import urllib.error
import urllib.parse
import urllib.request
from ._core import S


class MediaRoutes:
    """媒体代理 / 图片代理 / 皮肤路由(Handler 的 mixin)"""

    def _get_proxy(self, path, parsed, qs, g):
        if g("watch_session"):
            headers = {}
            if g("watch_key"):
                code, info = S._watch_proxy(g, headers)
                if code != 200:
                    return self._send(code, info)
                return self._proxy(g, resolved=info)
        return self._proxy(g)

    def _get_imgproxy(self, path, parsed, qs, g):
        return self._imgproxy(g)

    def _get_skin(self, path, parsed, qs, g):
        return self._skin_file(g("name"))

    def _skin_file(self, name):
        """以受保护的本地静态资源方式返回已上传的皮肤，支持视频 Range 请求。"""
        fname = os.path.basename(urllib.parse.unquote(name or ""))
        fp = os.path.join(S.SKIN_DIR, fname)
        if not fname or not os.path.isfile(fp):
            return self._send(404, "not found", "text/plain")
        size = os.path.getsize(fp)
        if size <= 0:
            return self._send(404, "not found", "text/plain")
        rng = self.headers.get("Range")
        start, end, code = 0, size - 1, 200
        unsatisfiable = False
        if rng:
            m = re.match(r"^bytes=(\d*)-(\d*)$", rng)
            if m and (m.group(1) or m.group(2)):
                if m.group(1):
                    start = int(m.group(1))
                    end = min(int(m.group(2)), size - 1) if m.group(2) else size - 1
                else:
                    suffix = int(m.group(2))
                    if suffix <= 0:
                        unsatisfiable = True
                    else:
                        start, end = max(0, size - suffix), size - 1
                code = 206
        if unsatisfiable or start > end or start >= size:
            self.send_response(416)
            self.send_header("Content-Range", "bytes */%d" % size)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        ext = os.path.splitext(fname)[1].lower()
        self.send_response(code)
        self.send_header("Content-Type", S.SKIN_TYPES.get(ext, "application/octet-stream"))
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("Cache-Control", "no-cache")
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

    def _proxy(self, g, resolved=None):
        """音频/视频统一代理: 后端带 Referer/Cookie 请求真实源, 优先本地分块磁盘缓存, 支持 Range."""
        source_name = g("source")
        src = S.SRC.get(source_name)
        if not src:
            return self._send(400, "unknown source", "text/plain")
        kind = g("kind") or "audio"
        qn_val = g("qn") or None
        song_id = g("id")
        try:
            extra_obj = json.loads(g("extra", "{}") or "{}")
            if not isinstance(extra_obj, dict):
                extra_obj = {}
        except Exception:
            extra_obj = {}
        if g("cid") and not extra_obj.get("cid"):
            extra_obj["cid"] = int(g("cid")) if g("cid").isdigit() else g("cid")
        if g("ep_id") and not extra_obj.get("ep_id"):
            extra_obj["ep_id"] = int(g("ep_id")) if g("ep_id").isdigit() else g("ep_id")
        cid_key = str(g("cid") or extra_obj.get("cid") or extra_obj.get("ep_id") or "")
        kook_sid = g("watch_room_session")

        def _resolve_fresh(invalidate=False):
            with S._use_kook_cookies(kook_sid):
                if invalidate and hasattr(src, "invalidate_stream_cache"):
                    try:
                        src.invalidate_stream_cache(song_id)
                    except Exception:
                        pass
                if resolved is not None and not invalidate:
                    return resolved
                if resolved is not None and g("watch_session"):
                    code, fresh = S._watch_proxy(g, {})
                    return fresh if code == 200 else {"error": fresh.get("error", "刷新流地址失败")}
                s = {"id": song_id, "extra": dict(extra_obj)}
                if kind == "video" and hasattr(src, "get_video"):
                    return src.get_video(s, qn=qn_val)
                return S._call_get_stream(src, s, quality=g("quality") or None)

        try:
            refresh = S._new_watch_retry(g("watch_retry"), (
                source_name, song_id, cid_key, kind, qn_val, kook_sid, g("watch_session")))
            info = _resolve_fresh(refresh)
        except Exception as e:
            return self._send(502, {"error": str(e)})
        if "error" in info or not info.get("url"):
            return self._send(404, info)
        headers = dict(info.get("headers") or {})
        headers.setdefault("User-Agent", UA)
        rng = self.headers.get("Range")
        # B站旧版 durl 会把一个视频拆成多个顺序分片: 顺序接力成一条流。
        # 只有从 0 开始(或无 Range)的请求能安全接力; 非零 Range 仍只代理首片。
        segs = [u for u in (info.get("segments") or []) if u and u != info["url"]]
        m = re.match(r"bytes=(\d+)-", rng or "")
        multi = bool(segs) and (not rng or (m and int(m.group(1)) == 0))

        # 单文件媒体统一走本地磁盘分块缓存(涵盖音视频全音源):
        # 房主播放与成员拉流共享同一份磁盘块, 首尾索引块常驻磁盘,
        # 既消除 WebView2 内存回收后的重拉/seek 卡死, 又彻底避免长连接背压超时。
        if not multi and source_name in ("bilibili", "douyin", "netease", "qq", "migu"):
            if self._serve_local_cache(g, source_name, info, headers, resolved, kind, qn_val,
                                       song_id, cid_key, rng, _resolve_fresh):
                return
        return self._stream_upstream(info, headers, rng, multi, segs)

    def _serve_local_cache(self, g, source_name, info, headers, resolved, kind, qn_val,
                           song_id, cid_key, rng, _resolve_fresh):
        """单文件媒体走本地磁盘分块缓存; 已命中并响应则返回 True."""
        state_box = {"info": info, "headers": headers}
        audio_q_key = (S._normalize_audio_quality(g("quality") or S._audio_quality)
                       if source_name in ("netease", "qq", "migu") and kind == "audio" else "")
        cache_key = ("local", source_name, str(song_id), cid_key, kind,
                     str(qn_val or (127 if resolved is not None and kind == "video" else "")),
                     audio_q_key)

        def _fetch_local_chunk(start, end):
            cur = state_box["info"]
            cur_headers = state_box["headers"]
            urls = [cur["url"]] + [u for u in (cur.get("backup_urls") or []) if u and u != cur["url"]]
            code, hdrs, data = S._http_fetch_range(urls, cur_headers, start, end, timeout=20)
            if code in (403, 404, 410):
                # 签名链接过期或失效: 清缓存重新取流再试一次
                try:
                    fresh = _resolve_fresh(True)
                except Exception:
                    fresh = None
                if isinstance(fresh, dict) and fresh.get("url") and "error" not in fresh:
                    fresh_headers = dict(fresh.get("headers") or {})
                    fresh_headers.setdefault("User-Agent", UA)
                    state_box["info"] = fresh
                    state_box["headers"] = fresh_headers
                    urls2 = [fresh["url"]] + [u for u in (fresh.get("backup_urls") or [])
                                              if u and u != fresh["url"]]
                    code, hdrs, data = S._http_fetch_range(urls2, fresh_headers, start, end, timeout=20)
            return code, hdrs, data

        if S.MEDIA_CACHE.serve(self, cache_key, rng, _fetch_local_chunk,
                             cache_control="private, max-age=3600", prefetch=True):
            return True
        return False

    def _stream_upstream(self, info, headers, rng, multi, segs):
        """直连上游并把响应流式转发给客户端; multi 时按顺序拼接多个分片."""
        if rng and not multi:
            headers["Range"] = rng
        urls_try = [info["url"]] + [u for u in (info.get("backup_urls") or []) if u and u != info["url"]]
        resp = None
        u_used = info["url"]
        last_exc = None
        for u_cand in urls_try:
            try:
                req = urllib.request.Request(u_cand, headers=headers)
                resp = urllib.request.urlopen(req, timeout=20)
                u_used = u_cand
                break
            except Exception as e:
                last_exc = e
        if resp is None:
            return self._send(502, {"error": "上游取流失败: %s" % last_exc})
        S._set_stream_timeout(resp, 180)
        code = resp.getcode()
        self.send_response(code if not multi else 200)
        if not multi:
            self.send_header("Accept-Ranges", "bytes")
            self.send_header("Cache-Control", "private, max-age=3600")
            ctype = S._normalize_media_content_type(resp.headers.get("Content-Type"), u_used)
            if ctype:
                self.send_header("Content-Type", ctype)
            for h in ("Content-Length", "Content-Range"):
                v = resp.headers.get(h)
                if v:
                    self.send_header(h, v)
        else:
            ctype = S._normalize_media_content_type(resp.headers.get("Content-Type"), u_used)
            if ctype:
                self.send_header("Content-Type", ctype)
            self.send_header("Accept-Ranges", "none")
            self.send_header("Connection", "close")
            self.close_connection = True
        self.end_headers()

        def _pump(r):
            try:
                while True:
                    chunk = r.read(64 * 1024)
                    if not chunk:
                        return True
                    self.wfile.write(chunk)
            except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, OSError):
                self.close_connection = True
                return False
            finally:
                try:
                    r.close()
                except Exception:
                    pass

        if not _pump(resp):
            return
        if multi:
            seg_headers = dict(headers)
            seg_headers.pop("Range", None)
            for u in segs:
                try:
                    r2 = urllib.request.urlopen(
                        urllib.request.Request(u, headers=seg_headers), timeout=20)
                    S._set_stream_timeout(r2, 180)
                except Exception:
                    break
                if not _pump(r2):
                    break

    def _imgproxy(self, g):
        """图片代理: 带 Referer 拉取防盗链图片(如B站封面)并转发."""
        url = g("url") or ""
        if url.startswith("//"):
            url = "https:" + url
        u = urllib.parse.urlparse(url)
        host = (u.hostname or "").lower()
        if u.scheme not in ("http", "https") or not any(
                host == h or host.endswith("." + h) for h in S.IMG_HOSTS):
            return self._send(400, "bad url", "text/plain")
        referer = "https://www.bilibili.com/"
        if "music.126.net" in host:
            referer = "https://music.163.com/"
        elif "gtimg.cn" in host or "qpic.cn" in host or host == "y.qq.com":
            referer = "https://y.qq.com/"
        elif host.endswith((".migu.cn", ".miguvideo.com")) or host in ("migu.cn", "miguvideo.com"):
            referer = "https://y.migu.cn/"
        elif any(x in host for x in ("bytecdn", "byteimg", "douyin", "iesdouyin", "ixigua", "pstatp", "snssdk")):
            referer = "https://www.douyin.com/"
        elif host.endswith(".douyucdn.cn") or host == "douyucdn.cn" or host.endswith(".douyu.com") or host == "douyu.com":
            referer = "https://www.douyu.com/"
        headers = {"User-Agent": S.UA, "Referer": referer}
        try:
            req = urllib.request.Request(url, headers=headers)
            with urllib.request.urlopen(req, timeout=15) as resp:
                ctype = (resp.headers.get("Content-Type") or "").split(";")[0].strip().lower()
                if not ctype.startswith("image/"):
                    return self._send(415, "not an image", "text/plain")
                data = resp.read(S.IMG_MAX + 1)
        except Exception as e:
            return self._send(502, {"error": str(e)})
        if len(data) > S.IMG_MAX:
            return self._send(413, "image too large", "text/plain")
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "private, max-age=86400")
        self.end_headers()
        try:
            self.wfile.write(data)
        except (BrokenPipeError, ConnectionResetError, OSError):
            pass

    def _stream_api(self, g):
        """返回播放地址(供前端调试); 实际播放走 /proxy."""
        src = S.SRC.get(g("source"))
        if not src:
            return self._send(200, {"error": "未知音源"})
        try:
            s = {"id": g("id"), "extra": json.loads(g("extra", "{}") or "{}")}
            return self._send(200, S._call_get_stream(src, s, quality=g("quality") or None))
        except Exception as e:
            return self._send(200, {"error": str(e)})

    def _lyrics_api(self, g):
        """返回当前歌曲歌词: {"lyric": LRC文本, "tlyric"?: ..., "romalrc"?: ...} 或 {"error": str}."""
        src_name = g("source")
        src = S.SRC.get(src_name)
        if not src:
            return self._send(200, {"error": "未知音源"})
        if not hasattr(src, "get_lyrics"):
            return self._send(200, {"error": "该音源暂不支持歌词"})
        try:
            s = {"id": g("id"), "extra": json.loads(g("extra", "{}") or "{}")}
            res = src.get_lyrics(s)
            if isinstance(res, dict) and res.get("lyric"):
                ly = str(res.get("lyric") or "")
                has_foreign = bool(re.search(r"[\u3040-\u30ff\uac00-\ud7af\u1100-\u11ff]", ly))
                if not has_foreign:
                    # 不支持中文歌曲音译: 即使平台附带拼音 romalrc 也剔除
                    res.pop("romalrc", None)
                elif not res.get("romalrc") and src_name != "netease":
                    # QQ/咪咕等音源的日韩歌曲尝试匹配网易云官方 romalrc(准确转换日文汉字读音)
                    title = (g("title") or "").strip()
                    artist = (g("artist") or "").strip()
                    if title:
                        rl = S._lookup_netease_romalrc(title, artist)
                        if rl:
                            res["romalrc"] = rl
            return self._send(200, res)
        except Exception as e:
            return self._send(200, {"error": str(e)})

    def _subtitle_api(self, g):
        """视频字幕(B站官方/AI 字幕): {"lines":[{t,text}], ai} 或 {"error": str}."""
        src = S.SRC.get(g("source"))
        if not src or not hasattr(src, "get_subtitles"):
            return self._send(200, {"error": "该音源暂不支持字幕"})
        try:
            return self._send(200, src.get_subtitles(g("id"), g("cid") or None))
        except Exception as e:
            return self._send(200, {"error": str(e)})
