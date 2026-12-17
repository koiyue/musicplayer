# -*- coding: utf-8 -*-
"""一起看歌曲元数据与取流适配."""
import inspect
import urllib.error
import urllib.parse
import urllib.request
from sources.providers.netease import provider as netease
from sources.core.common import UA
from sources.validation.validators import _normalize_audio_quality
from sources.watch_bridge.bridge import _watch_media_allowed
from sources.routes._core import S


def _lookup_netease_romalrc(title, artist=""):
    """为非网易云音源的日韩歌曲匹配网易云官方 romalrc(带 LRU 缓存, 失败静默返回空)."""
    key = (str(title or "").strip().lower(), str(artist or "").strip().lower())
    if not key[0]:
        return ""
    with S._ROMALRC_LOCK:
        if key in S._ROMALRC_CACHE:
            return S._ROMALRC_CACHE[key]
    rl = ""
    try:
        kw = (str(title).strip() + (" " + str(artist).strip() if artist else "")).strip()
        sr = netease.search(kw, limit=5, page=1)
        songs = (sr or {}).get("songs") or []
        t_low = key[0]
        cand = None
        for it in songs:
            it_t = str(it.get("title") or "").strip().lower()
            if it_t == t_low or t_low in it_t or it_t in t_low:
                cand = it
                break
        if not cand and songs:
            cand = songs[0]
        if cand and cand.get("id"):
            ly_res = netease.get_lyrics(cand)
            if isinstance(ly_res, dict) and ly_res.get("romalrc"):
                rl = str(ly_res.get("romalrc") or "")
    except Exception:
        rl = ""
    with S._ROMALRC_LOCK:
        if len(S._ROMALRC_CACHE) >= 128:
            S._ROMALRC_CACHE.pop(next(iter(S._ROMALRC_CACHE)))
        S._ROMALRC_CACHE[key] = rl
    return rl


def _call_get_stream(src, song, quality=None):
    q = _normalize_audio_quality(quality or S._audio_quality)
    fn = src.get_stream
    try:
        if "quality" in inspect.signature(fn).parameters:
            return fn(song, quality=q)
    except Exception:
        pass
    return fn(song)


def _watch_meta_basic(source, kind, song, g, kook=False):
    # 弹幕/评论/分P/统计/清晰度/歌词: 命中返回 (状态码, 响应体), 否则 None
    is_bili = S._sname(source) == "bilibili"
    if kind == "danmaku" and is_bili:
        return 200, source.get_danmaku(song)
    if kind == "comments" and S._sname(source) in ("bilibili", "douyin"):
        if is_bili:
            return 200, source.get_comments(
                song, page=int(g("page", "1") or 1), size=int(g("size", "20") or 20),
                sort=int(g("sort", "2") or 2), next_cursor=g("next") or None)
        if kook:
            return 200, source.comments(song["id"], g("cursor") or 0, g("count") or 20)
        return 200, source.comments(song["id"])
    if kind == "cmt_replies" and is_bili:
        return 200, source.get_comment_replies(
            song, root=int(g("root", "0") or 0),
            page=int(g("page", "1") or 1), size=int(g("size", "10") or 10))
    if kind == "parts" and is_bili:
        return 200, source.get_playlist(song["id"])
    if kind == "stats" and is_bili:
        return 200, source.get_stats(song)
    if kind == "qualities" and is_bili:
        info = source.get_video(song, qn=g("qn") or 127)
        return 200, {"qualities": info.get("qualities") or [], "picked": info.get("picked")}
    if kind == "lyrics" and source and hasattr(source, "get_lyrics"):
        return 200, source.get_lyrics(song)
    return None


def _watch_meta_is_stream(kind, source):
    return ((kind == "stream_audio" and S._sname(source) in ("netease", "qq", "migu", "bilibili", "douyin")) or
            (kind == "stream_video" and S._sname(source) in ("bilibili", "douyin")))


def _watch_meta_stream(source, kind, song, g):
    # 房主用自己的 Cookie 代解析短期 CDN 签名地址(绝不返回 Cookie),
    # 供成员本地直连拉流; 多分片或失败时返回 direct=False 回退代理。
    wkey = g("watch_key")
    if not wkey or not _watch_media_allowed(g("session"), wkey):
        return 403, {"ok": False, "error": "媒体授权无效或已过期"}
    if g("refresh") == "1" and hasattr(source, "invalidate_stream_cache"):
        source.invalidate_stream_cache(song.get("id"))
    if kind == "stream_audio":
        info = _call_get_stream(source, song)
    else:
        info = source.get_video(song, qn=g("qn") or 127)
    if not isinstance(info, dict) or info.get("error") or not info.get("url"):
        return 200, {"direct": False}
    http_ok = ("http", "https")
    segs = [u for u in (info.get("segments") or [])
            if isinstance(u, str) and u and u != info["url"] and
            urllib.parse.urlparse(u).scheme in http_ok]
    safe_hdrs = {k: v for k, v in (info.get("headers") or {}).items()
                 if k in ("Referer", "User-Agent", "Origin") and isinstance(v, str)}
    safe_hdrs.setdefault("User-Agent", UA)
    backups = [u for u in (info.get("backup_urls") or [])
               if isinstance(u, str) and urllib.parse.urlparse(u).scheme in http_ok]
    return 200, {"direct": True, "url": info["url"], "segments": segs,
                 "backup_urls": backups, "headers": safe_hdrs}
