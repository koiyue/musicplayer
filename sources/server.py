# -*- coding: utf-8 -*-
"""本地 HTTP 服务: 标准库 http.server, 提供 /api/* 音源接口 + /proxy 音频代理 + 静态前端."""
import base64
import contextlib
import copy
import hashlib
import hmac
import http.client
import inspect
import ipaddress
import json
import os
import re
import secrets
import socket
import sqlite3
import ssl
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from . import netease, qq, migu, bilibili, douyin, douyu, asr, common, discovery, watch, watch_relay, media_cache, secure_store, updater
from .common import UA
from .providers.registry import registry
from .routes import AccountRoutes, BilibiliRoutes, DouyinRoutes, DouyuRoutes, LibraryRoutes, MediaRoutes, RoomRoutes, UpdateRoutes, WatchRoutes

# 一起看中继/持久房客户端连接统一接入应用内代理设置
watch_relay.CONNECTION_FACTORY = common.open_http_connection

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
WEB_DIR = os.path.join(BASE_DIR, "web")
# Android 独立前端; MUSICHUB_CLIENT=android 时根路径返回该界面
WEB_ANDROID_DIR = os.path.join(BASE_DIR, "web-android")
MOBILE_UI = os.environ.get("MUSICHUB_CLIENT") == "android"
# Android 等场景下代码目录只读, 通过环境变量指定可写的数据目录
DATA_DIR = (os.path.abspath(os.path.expanduser(os.environ["MUSICHUB_DATA_DIR"]))
            if os.environ.get("MUSICHUB_DATA_DIR")
            else os.path.join(BASE_DIR, "data"))
SKIN_DIR = os.path.join(DATA_DIR, "skins")
QUEUE_FILE = os.path.join(DATA_DIR, "queue.json")
SETTINGS_FILE = os.path.join(DATA_DIR, "settings.json")
WATCH_PROFILE_FILE = os.path.join(DATA_DIR, "watch_profile.json")
WATCH_KOOK_OWNERS_FILE = os.path.join(DATA_DIR, "watch_kook_owners.json")
WATCH_KOOK_MEMBERS_FILE = os.path.join(DATA_DIR, "watch_kook_members.json")
WATCH_LAST_ROOM_FILE = os.path.join(DATA_DIR, "watch_last_room.json")
PLAYLISTS_FILE = os.path.join(DATA_DIR, "playlists.json")
SEARCH_HISTORY_DB = os.path.join(DATA_DIR, "search_history.db")
SEARCH_HISTORY_LEGACY_JSON = os.path.join(DATA_DIR, "search_history.json")
DY_FAVORITES_PID = "dy_favorites"
DL_DIR = os.path.join(DATA_DIR, "downloads")
DL_FILE = os.path.join(DL_DIR, "index.json")
DL_TASKS_FILE = os.path.join(DL_DIR, "tasks.json")
AUDIO_EXTS = (".mp3", ".m4a", ".flac", ".ogg", ".aac", ".wav")
AUDIO_TYPES = {".mp3": "audio/mpeg", ".m4a": "audio/mp4", ".flac": "audio/flac",
               ".ogg": "audio/ogg", ".aac": "audio/aac", ".wav": "audio/wav"}
SKIN_TYPES = {
    ".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg",
    ".gif": "image/gif", ".webp": "image/webp", ".bmp": "image/bmp",
    ".apng": "image/apng", ".svg": "image/svg+xml", ".ico": "image/x-icon",
    ".avif": "image/avif", ".mp4": "video/mp4", ".webm": "video/webm",
    ".ogg": "video/ogg", ".mov": "video/quicktime", ".m4v": "video/mp4",
}
SKIN_MAX = 256 * 1024 * 1024

# 本地 API 访问令牌与网页入口随机码: 每次启动随机生成.
# - ENTRY_CODE 用于构成当次启动专属网页入口 /app/<ENTRY_CODE>/, 拒绝根路径与静态资源盲扫探测.
# - TOKEN 仅注入到合法入口页中, 跨域网页无法读取且无 CORS 头, 无法调用本地 API.
TOKEN = secrets.token_urlsafe(24)
ENTRY_CODE = secrets.token_urlsafe(16)
ENTRY_PREFIX = "/app/" + ENTRY_CODE


def entry_path():
    return ENTRY_PREFIX + "/"


def entry_url(port):
    return "http://127.0.0.1:%d%s" % (int(port), entry_path())
# 图片代理白名单(B站封面防盗链); 只允许这些域名及其子域
IMG_HOSTS = ("hdslb.com", "biliimg.com", "bilibili.com",
             "music.126.net", "p1.music.126.net", "p2.music.126.net",
             "gtimg.cn", "y.gtimg.cn", "qpic.cn", "y.qq.com",
             "migu.cn", "miguvideo.com",
             "bytecdn.cn", "byteimg.com", "douyincdn.com", "douyinpic.com",
             "douyinstatic.com", "ixigua.com",
             "pstatp.com", "snssdk.com", "iesdouyin.com",
             "douyucdn.cn", "douyu.com")
IMG_MAX = 10 * 1024 * 1024

# 音源统一经注册表取 provider(导入上面的兼容模块即触发注册)
SRC = {n: registry.get(n) for n in ("netease", "qq", "migu", "bilibili", "douyin", "douyu")}


def _sname(source):
    """provider 的音源名; None 表示未知音源."""
    return getattr(source, "name", None)

_queue_lock = threading.Lock()
_pl_lock = threading.Lock()
_settings_lock = threading.Lock()
WATCH = watch.WatchService(DATA_DIR)
_watch_sessions_lock = threading.Lock()
_watch_sessions = {}  # 随机公开 ID -> 房主私有会话; 成员不需要知道房主身份
_watch_media_keys = {}
_watch_lan_lock = threading.Lock()
_watch_lan_servers = []
_watch_relay_lock = threading.Lock()
_watch_relays = {}
_IS_ANDROID = (os.environ.get("MUSICHUB_CLIENT") or "").strip().lower() == "android"
MEDIA_CACHE = media_cache.MediaDiskCache(
    os.path.join(DATA_DIR, "cache", "media"),
    max_bytes=96 * 1024 * 1024 if _IS_ANDROID else media_cache.MAX_CACHE_BYTES,
    max_entries=6 if _IS_ANDROID else media_cache.MAX_ENTRIES,
    prefetch_workers=3 if _IS_ANDROID else media_cache.PREFETCH_WORKERS,
)
_PEER_DIRECT_LOCK = threading.Lock()
_PEER_DIRECT_CACHE = {}   # cache_key -> (ts, {"urls": [...], "headers": {...}, "failed": bool, "fails": int})
_PEER_DIRECT_TTL = 240
_PEER_DIRECT_FAIL_TTL = 45
_WATCH_RETRIES = {}
_SLOW_CDN_LOCK = threading.Lock()
_SLOW_CDN = {}              # hostname -> expire_monotonic


def _new_watch_retry(stamp, key):
    """同一次播放器重载可能触发多次 Range 请求，只刷新一次播放地址。"""
    if not stamp or len(stamp) > 16 or not stamp.isdigit():
        return False
    with _PEER_DIRECT_LOCK:
        if (key, stamp) in _WATCH_RETRIES:
            return False
        if len(_WATCH_RETRIES) >= 128:
            _WATCH_RETRIES.pop(next(iter(_WATCH_RETRIES)))
        _WATCH_RETRIES[key, stamp] = None
        return True


def reclaim_backend_caches(aggressive=False):
    """清理后端过期内存缓存并确保一起看房间状态落盘, 不影响当前活跃播放与一起看会话."""
    now_mono = time.monotonic()
    now_wall = time.time()
    cleared = 0
    # 1) 一起看状态及时落盘(不清空活跃会话/媒体凭证)
    try:
        WATCH.flush_to_disk()
    except Exception:
        pass
    # 2) 清理过期的慢速 CDN 标记与成员直连缓存
    try:
        with _SLOW_CDN_LOCK:
            expired = [h for h, exp in _SLOW_CDN.items() if exp <= now_mono]
            for h in expired:
                _SLOW_CDN.pop(h, None)
            cleared += len(expired)
    except Exception:
        pass
    try:
        with _PEER_DIRECT_LOCK:
            expired = [
                k for k, (ts, info) in _PEER_DIRECT_CACHE.items()
                if now_mono - ts >= (_PEER_DIRECT_FAIL_TTL if info.get("failed") else _PEER_DIRECT_TTL)
            ]
            for k in expired:
                _PEER_DIRECT_CACHE.pop(k, None)
            cleared += len(expired)
    except Exception:
        pass
    # 3) 清理热搜缓存
    try:
        for k in list(_HOT_SEARCH_CACHE.keys()):
            rec = _HOT_SEARCH_CACHE.get(k)
            if not rec or aggressive or rec[0] <= now_wall:
                _HOT_SEARCH_CACHE.pop(k, None)
                cleared += 1
    except Exception:
        pass
    # 4) 清理各音源模块过期内存缓存(保留当前活跃流地址防重拉)
    try:
        with bilibili._CACHE_LOCK:
            for k in [k for k, (ts, _) in bilibili._CID_CACHE.items() if now_wall - ts >= 600 or aggressive]:
                bilibili._CID_CACHE.pop(k, None)
                cleared += 1
            for k in [k for k, (ts, _) in bilibili._PLAY_CACHE.items() if now_wall - ts >= 300]:
                bilibili._PLAY_CACHE.pop(k, None)
                cleared += 1
    except Exception:
        pass
    try:
        with douyin._CACHE_LOCK:
            for k in [k for k, (ts, _) in douyin._HOME_CACHE.items() if now_wall - ts >= 300 or aggressive]:
                douyin._HOME_CACHE.pop(k, None)
                cleared += 1
            for k in [k for k, (ts, _) in douyin._STREAM_CACHE.items() if now_wall - ts >= 300]:
                douyin._STREAM_CACHE.pop(k, None)
                cleared += 1
            for k in [k for k, (ts, _) in douyin._VIDEO_CACHE.items() if now_wall - ts >= 300]:
                douyin._VIDEO_CACHE.pop(k, None)
                cleared += 1
    except Exception:
        pass
    for mod in (netease, qq):
        try:
            lock = getattr(mod, "_HOME_CACHE_LOCK", None)
            cache = getattr(mod, "_HOME_CACHE", None)
            if lock is not None and isinstance(cache, dict):
                with lock:
                    for k in [k for k, (exp, _) in cache.items() if exp <= now_wall or aggressive]:
                        cache.pop(k, None)
                        cleared += 1
        except Exception:
            pass
    # 5) 清理已过期未活跃的磁盘媒体缓存条目与错误记录
    try:
        cleared += MEDIA_CACHE.prune_expired()
    except Exception:
        pass
    return cleared


from sources.net.cdn import (
    _UpstreamPool,
    _http_fetch_range,
    _is_safe_public_url,
    _mark_slow_cdn,
    _normalize_media_content_type,
    _order_cdn_urls,
    _set_stream_timeout,
)




_UPSTREAM_POOL = _UpstreamPool()







class _WatchLanServer(ThreadingHTTPServer):
    allow_reuse_address = False

    def server_bind(self):
        if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        super().server_bind()


# ---------- 一起看桥接(实现见 sources/watch_bridge/bridge.py) ----------
from .watch_bridge.bridge import (
    DATA_RELAYS_FILE,
    _collect_shareable_cookies,
    _device_kook_owner_token,
    _find_relay_node,
    _get_relay_pool,
    _get_relays_status,
    _is_allowed_relay_origin,
    _kook_clear_session,
    _kook_confirmed_cookies,
    _kook_del_member_token,
    _kook_del_owner_token,
    _kook_fetch_and_cache_cookies,
    _kook_get_member_token,
    _kook_get_owner_token,
    _kook_save_member_token,
    _kook_save_owner_token,
    _kook_sync_cookies_to_room,
    _on_local_qq_cookie_refreshed,
    _relay_json_request,
    _reload_relays,
    _select_register_relay,
    _select_room_cookies,
    _use_kook_cookies,
    _watch_attach_host_cookies,
    _watch_cache_host_cookies,
    _watch_cookie_meta_save,
    _watch_directory,
    _watch_ensure_lan,
    _watch_grant,
    _watch_kook_cookies,
    _watch_kook_lock,
    _watch_log,
    _watch_media_allowed,
    _watch_native_lan_ips,
    _watch_private_id,
    _watch_proxy,
    _watch_public_id,
    _watch_public_media_key,
    _watch_start_relay,
    _watch_stop_relay,
)

STATIC_TYPES = {
    ".html": "text/html; charset=utf-8",
    ".js": "application/javascript; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".json": "application/json; charset=utf-8",
    ".svg": "image/svg+xml",
    ".png": "image/png",
    ".ico": "image/x-icon",
    ".woff2": "font/woff2",
}


# ---------- 统一歌曲身份 ----------
def _song_identity(source, sid, extra):
    """歌曲唯一身份键. 必须与前端 JSON.stringify 口径一致:
    紧凑分隔符(默认分隔符是 ", " / ": ", 不显式指定就对不上)、非 ASCII 原样、键递归排序;
    %s 渲染 sid 等价于前端 String(id)(整数不带引号)."""
    return "%s:%s:%s" % (source, sid,
                         json.dumps(extra or {}, sort_keys=True, ensure_ascii=False,
                                    separators=(",", ":")))


def _load_queue():
    try:
        with open(QUEUE_FILE, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {"songs": [], "index": -1}


def _save_queue(obj):
    os.makedirs(DATA_DIR, exist_ok=True)
    tmp = QUEUE_FILE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False)
    os.replace(tmp, QUEUE_FILE)


def _load_settings():
    try:
        with open(SETTINGS_FILE, "r", encoding="utf-8") as f:
            d = json.load(f)
        if isinstance(d, dict):
            return d
    except Exception:
        pass
    return {}


def _save_settings(obj, merge=False):
    os.makedirs(DATA_DIR, exist_ok=True)
    with _settings_lock:
        if merge:
            obj = dict(_load_settings(), **obj)
        tmp = SETTINGS_FILE + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(obj if isinstance(obj, dict) else {}, f, ensure_ascii=False)
        os.replace(tmp, SETTINGS_FILE)


def _watch_client_nickname(value=None):
    with _settings_lock:
        try:
            with open(WATCH_PROFILE_FILE, encoding="utf-8") as profile:
                current = json.load(profile)
        except (FileNotFoundError, ValueError):
            current = ""
        if not isinstance(current, str) or len(current) > 20:
            current = ""
        if value is None:
            return current
        nickname = value or current or "用户-" + secrets.token_hex(2).upper()
        if nickname != current:
            os.makedirs(DATA_DIR, exist_ok=True)
            temporary = WATCH_PROFILE_FILE + ".tmp"
            with open(temporary, "w", encoding="utf-8") as profile:
                json.dump(nickname, profile)
            os.replace(temporary, WATCH_PROFILE_FILE)
        return nickname


def _load_pls():
    try:
        with open(PLAYLISTS_FILE, "r", encoding="utf-8") as f:
            d = json.load(f)
        if isinstance(d, dict) and isinstance(d.get("lists"), list):
            return d
    except Exception:
        pass
    return {"lists": []}


def _save_pls(obj):
    os.makedirs(DATA_DIR, exist_ok=True)
    tmp = PLAYLISTS_FILE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False)
    os.replace(tmp, PLAYLISTS_FILE)


_search_hist_lock = threading.Lock()
_search_hist_db_ready = False
_MAX_SEARCH_HISTORY = 50


from sources.validation.validators import (
    _github_accel_error_text,
    _is_number,
    _normalize_appearance,
    _normalize_audio_quality,
    _normalize_github_accel_out,
    _normalize_proxy_out,
    _pl_id_ok,
    _proxy_error_text,
    _sanitize_search_history,
    _validate_font,
    _validate_github_accel,
    _validate_icon,
    _validate_pl_name,
    _validate_proxy,
    _validate_queue,
    _validate_settings,
    _validate_skin,
    _validate_window_size,
)



def _open_search_history_db():
    """打开/初始化搜索记录 SQLite 数据库(需在 _search_hist_lock 内调用)."""
    global _search_hist_db_ready
    os.makedirs(DATA_DIR, exist_ok=True)
    conn = sqlite3.connect(SEARCH_HISTORY_DB, timeout=5.0)
    try:
        if not _search_hist_db_ready:
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute("PRAGMA synchronous=NORMAL")
            conn.execute(
                "CREATE TABLE IF NOT EXISTS search_history ("
                "  kw TEXT NOT NULL,"
                "  source TEXT NOT NULL DEFAULT '',"
                "  ts INTEGER NOT NULL,"
                "  PRIMARY KEY (kw, source)"
                ")"
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_search_history_ts "
                "ON search_history (ts DESC)"
            )
            # 兼容迁移旧版 JSON 搜索记录到 SQLite
            if os.path.exists(SEARCH_HISTORY_LEGACY_JSON):
                cur = conn.execute("SELECT COUNT(1) FROM search_history")
                if (cur.fetchone() or (0,))[0] == 0:
                    try:
                        with open(SEARCH_HISTORY_LEGACY_JSON, "r", encoding="utf-8") as f:
                            raw = json.load(f)
                        legacy = raw.get("items") if isinstance(raw, dict) else raw
                        clean = _sanitize_search_history(legacy)
                        if clean:
                            conn.executemany(
                                "INSERT OR REPLACE INTO search_history (kw, source, ts) VALUES (?, ?, ?)",
                                [(x["kw"], x["source"], x["ts"]) for x in clean],
                            )
                    except Exception:
                        pass
                try:
                    os.remove(SEARCH_HISTORY_LEGACY_JSON)
                except OSError:
                    pass
            conn.commit()
            _search_hist_db_ready = True
        return conn
    except Exception:
        conn.close()
        raise


def _load_search_history(limit=_MAX_SEARCH_HISTORY):
    limit = max(1, min(int(limit or _MAX_SEARCH_HISTORY), _MAX_SEARCH_HISTORY))
    with _search_hist_lock:
        conn = None
        try:
            conn = _open_search_history_db()
            rows = conn.execute(
                "SELECT kw, source, ts FROM search_history ORDER BY ts DESC LIMIT ?",
                (limit,),
            ).fetchall()
            return [{"kw": r[0], "source": r[1], "ts": r[2]} for r in rows]
        except Exception:
            return []
        finally:
            if conn is not None:
                conn.close()


def _save_search_history(items):
    clean = _sanitize_search_history(items)
    with _search_hist_lock:
        conn = None
        try:
            conn = _open_search_history_db()
            with conn:
                conn.execute("DELETE FROM search_history")
                if clean:
                    conn.executemany(
                        "INSERT OR REPLACE INTO search_history (kw, source, ts) VALUES (?, ?, ?)",
                        [(x["kw"], x["source"], x["ts"]) for x in clean],
                    )
        finally:
            if conn is not None:
                conn.close()
    return clean


# ---------- 写接口业务校验 ----------
_QUEUE_SOURCES = ("netease", "qq", "migu", "bilibili", "douyin", "local")
_MAX_QUEUE_SONGS = 2000
_MAX_SONG_ID_LEN = 300
_MAX_PL_NAME_LEN = 120




FONT_FAMILIES = ("Microsoft YaHei", "Microsoft YaHei UI", "SimHei", "SimSun",
                 "KaiTi", "DengXian", "PingFang SC", "Segoe UI", "Arial", "Consolas")










_APPEARANCE_STYLES = ("classic", "classic-light", "capsule-light")
_AUDIO_QUALITIES = ("standard", "higher", "exhigh", "lossless", "hires")
_audio_quality = "exhigh"




def _set_audio_quality(v):
    global _audio_quality
    _audio_quality = _normalize_audio_quality(v)
    return _audio_quality


_ROMALRC_CACHE = {}
_ROMALRC_LOCK = threading.Lock()


def _lookup_netease_romalrc(title, artist=""):
    """为非网易云音源的日韩歌曲匹配网易云官方 romalrc(带 LRU 缓存, 失败静默返回空)."""
    key = (str(title or "").strip().lower(), str(artist or "").strip().lower())
    if not key[0]:
        return ""
    with _ROMALRC_LOCK:
        if key in _ROMALRC_CACHE:
            return _ROMALRC_CACHE[key]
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
    with _ROMALRC_LOCK:
        if len(_ROMALRC_CACHE) >= 128:
            _ROMALRC_CACHE.pop(next(iter(_ROMALRC_CACHE)))
        _ROMALRC_CACHE[key] = rl
    return rl


def _call_get_stream(src, song, quality=None):
    q = _normalize_audio_quality(quality or _audio_quality)
    fn = src.get_stream
    try:
        if "quality" in inspect.signature(fn).parameters:
            return fn(song, quality=q)
    except Exception:
        pass
    return fn(song)


# ---------- 一起看元数据(三处入口共用) ----------
def _watch_meta_basic(source, kind, song, g, kook=False):
    # 弹幕/评论/分P/统计/清晰度/歌词: 命中返回 (状态码, 响应体), 否则 None
    is_bili = _sname(source) == "bilibili"
    if kind == "danmaku" and is_bili:
        return 200, source.get_danmaku(song)
    if kind == "comments" and _sname(source) in ("bilibili", "douyin"):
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
    return ((kind == "stream_audio" and _sname(source) in ("netease", "qq", "migu", "bilibili", "douyin")) or
            (kind == "stream_video" and _sname(source) in ("bilibili", "douyin")))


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



_WINDOW_SIZE_PRESETS = ("default", "compact", "standard", "wide", "large", "custom")
_WINDOW_MIN_W, _WINDOW_MAX_W = 860, 3840
_WINDOW_MIN_H, _WINDOW_MAX_H = 580, 2160







# ---------- 下载管理器(实现见 sources/downloads/manager.py) ----------
from .downloads.manager import DownloadManager
DOWNLOADS = DownloadManager(DL_DIR)


# ---------- 房间服务(实现见 sources/room/service.py) ----------
from .room import service as _room_service
_ROOM_RFC1918 = _room_service._ROOM_RFC1918
_room_close = _room_service._room_close
_room_lan_ips = _room_service._room_lan_ips
_room_proposals = _room_service._room_proposals
_room_commit = _room_service._room_commit
_room_local = _room_service._room_local
_room_status = _room_service._room_status
_room_grant_slot = _room_service._room_grant_slot
_room_debug_state = _room_service._room_debug_state


_PEER_FALLTHROUGH = object()  # _watch_peer_proxy 未处理时的返回哨兵


class Handler(AccountRoutes, BilibiliRoutes, DouyinRoutes, DouyuRoutes, LibraryRoutes, MediaRoutes, RoomRoutes, UpdateRoutes, WatchRoutes, BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = ""
    sys_version = ""
    timeout = 60

    def version_string(self):
        return ""

    def setup(self):
        super().setup()
        try:
            self.connection.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        except OSError:
            pass

    def handle_one_request(self):
        self._body_consumed = False
        return super().handle_one_request()

    def end_headers(self):
        if self.protocol_version == "HTTP/1.1":
            raw = b"".join(getattr(self, "_headers_buffer", ()))
            low = raw.lower()
            first = raw.split(b"\r\n", 1)[0]
            no_body = b" 204 " in first or b" 304 " in first
            unread_post = False
            if getattr(self, "command", "") == "POST" and not getattr(self, "_body_consumed", False):
                try:
                    unread_post = int(self.headers.get("Content-Length") or 0) > 0
                except (TypeError, ValueError):
                    unread_post = True
            if (unread_post or (not no_body and b"\r\ncontent-length:" not in low and
                    b"\r\ntransfer-encoding:" not in low)) and b"\r\nconnection:" not in low:
                self.send_header("Connection", "close")
                self.close_connection = True
        super().end_headers()

    def log_message(self, *a):
        pass

    # ---------- 响应工具 ----------
    def _send(self, code, body, ctype="application/json; charset=utf-8", extra=None):
        if isinstance(body, (dict, list)):
            body = json.dumps(body, ensure_ascii=False).encode("utf-8")
        elif isinstance(body, str):
            body = body.encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        for k, v in self._watch_cors_headers().items():
            self.send_header(k, v)
        self.end_headers()
        try:
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, OSError):
            pass

    _MAX_BODY = 16 * 1024 * 1024  # 歌单封面 Data URL 最大约 12MB 图片裁切后远小于此

    def _json_body(self):
        """解析 JSON 请求体; 非法/超限返回 None."""
        try:
            n = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            return None
        if n <= 0:
            return {}
        if n > self._MAX_BODY:
            return None
        try:
            body = json.loads(self.rfile.read(n).decode("utf-8"))
            self._body_consumed = True
        except Exception:
            self._body_consumed = True
            return None
        return body if isinstance(body, dict) else None

    def _expected_hosts(self):
        """当前监听端口上合法的回环 Host 与对应 Origin 集合(DNS rebinding 防线)."""
        port = self.server.server_address[1]
        hosts = ("127.0.0.1:%d" % port, "localhost:%d" % port, "[::1]:%d" % port)
        return hosts, tuple("http://" + h for h in hosts)

    def _host_ok(self):
        host = (self.headers.get("Host") or "").strip().lower()
        return host in self._expected_hosts()[0]

    def _authorized(self, qs):
        """校验回环 Host + 来源 Origin + 本地访问令牌. 令牌只注入到合法首页中."""
        if not self._host_ok():
            return False
        origin = (self.headers.get("Origin") or "").strip().lower().rstrip("/")
        if origin and origin not in self._expected_hosts()[1]:
            return False
        tok = self.headers.get("X-MH-Token") or (qs.get("t") or [""])[0]
        return hmac.compare_digest(tok.encode("utf-8"), TOKEN.encode("utf-8"))

    def _entry_path_ok(self, path):
        """仅当次启动生成的随机入口路径 /app/<ENTRY_CODE>[/] 允许进入首页."""
        if not path.startswith("/app/"):
            return False
        seg = path[5:].rstrip("/")
        if not seg or "/" in seg:
            return False
        return hmac.compare_digest(seg.encode("utf-8"), ENTRY_CODE.encode("utf-8"))

    def _entry_cookie_ok(self):
        """校验静态资源请求携带当次启动入口 Cookie 或同源入口 Referer, 防止外部/本地盲扫探测静态文件."""
        if not self._host_ok():
            return False
        raw_ck = self.headers.get("Cookie") or ""
        for part in raw_ck.split(";"):
            k, sep, v = part.strip().partition("=")
            if sep and k == "mh_entry" and hmac.compare_digest(v.encode("utf-8"), ENTRY_CODE.encode("utf-8")):
                return True
        ref = (self.headers.get("Referer") or "").strip()
        if ref:
            try:
                pr = urllib.parse.urlparse(ref)
                if (pr.netloc or "").lower() in self._expected_hosts()[0]:
                    if self._entry_path_ok(pr.path):
                        return True
            except Exception:
                pass
        return False

    def _index(self):
        # 非预期 Host(如 DNS rebinding)不返回首页, 更不注入令牌
        if not self._host_ok():
            return self._send(404, b"", "text/plain")
        root = WEB_ANDROID_DIR if MOBILE_UI else WEB_DIR
        fp = os.path.join(root, "index.html")
        with open(fp, "r", encoding="utf-8") as f:
            html = f.read()
        tag = '<meta name="mh-token" content="%s">' % TOKEN
        html = html.replace("<head>", "<head>\n" + tag, 1)
        return self._send(200, html, "text/html; charset=utf-8", {
            "Cache-Control": "no-store",
            "Set-Cookie": "mh_entry=%s; Path=/; HttpOnly; SameSite=Strict" % ENTRY_CODE,
        })

    # ---------- 路由 ----------
    _GET_ROUTES = {
        '/api/room/local': '_get_api_room_local',
        '/api/room/status': '_get_api_room_status',
        '/api/room/grant': '_get_api_room_grant',
        '/api/room/proposals': '_get_api_room_proposals',
        '/api/room/state': '_get_api_room_state',
        '/api/watch/session': '_get_api_watch_session',
        '/api/watch/nickname': '_get_api_watch_nickname',
        '/api/watch/last-room': '_get_api_watch_last_room',
        '/api/watch/rooms': '_get_api_watch_rooms',
        '/api/watch/events': '_get_api_watch_events',
        '/api/watch/kook/metadata': '_get_api_watch_kook_metadata',
        '/api/watch/media-grant': '_get_api_watch_media_grant',
        '/api/watch/search': '_get_api_watch_search',
        '/api/watch/metadata': '_get_api_watch_metadata',
        '/api/watch/parts': '_get_api_watch_parts',
        '/api/douyin/resolve': '_get_api_douyin_resolve',
        '/api/douyin/status': '_get_api_douyin_status',
        '/api/douyin/history': '_get_api_douyin_history',
        '/api/douyin/feed': '_get_api_douyin_feed',
        '/api/douyin/comments': '_get_api_douyin_comments',
        '/api/douyin/qr': '_get_api_douyin_qr',
        '/api/douyin/poll': '_get_api_douyin_poll',
        '/api/sources': '_get_api_sources',
        '/api/version': '_get_api_version',
        '/api/watch/relays/status': '_get_api_watch_relays_status',
        '/api/update/check': '_get_api_update_check',
        '/api/update/progress': '_get_api_update_progress',
        '/api/room/discovery': '_get_api_room_discovery',
        '/api/room/discovery/status': '_get_api_room_discovery_status',
        '/api/fonts': '_get_api_fonts',
        '/api/search/history': '_get_api_search_history',
        '/api/search/hot': '_get_api_search_hot',
        '/api/search': '_get_api_search',
        '/api/recommend': '_get_api_recommend',
        '/api/home': '_get_api_home',
        '/api/playlist': '_get_api_playlist',
        '/api/mylists': '_get_api_mylists',
        '/api/stream': '_get_api_stream',
        '/api/lyrics': '_get_api_lyrics',
        '/api/subtitle': '_get_api_subtitle',
        '/api/asr/poll': '_get_api_asr_poll',
        '/api/queue': '_get_api_queue',
        '/api/settings': '_get_api_settings',
        '/api/appearance': '_get_api_appearance',
        '/api/locallists': '_get_api_locallists',
        '/api/localplaylist': '_get_api_localplaylist',
        '/api/downloads': '_get_api_downloads',
        '/api/dl/tasks': '_get_api_dl_tasks',
        '/file': '_get_file',
        '/proxy': '_get_proxy',
        '/imgproxy': '_get_imgproxy',
        '/skin': '_get_skin',
        '/api/netease/status': '_get_api_netease_status',
        '/api/netease/qr': '_get_api_netease_qr',
        '/api/netease/poll': '_get_api_netease_poll',
        '/api/qq/status': '_get_api_qq_status',
        '/api/bili/status': '_get_api_bili_status',
        '/api/bili/history': '_get_api_bili_history',
        '/api/bili/history/shadow': '_get_api_bili_history_shadow',
        '/api/bili/qr': '_get_api_bili_qr',
        '/api/bili/poll': '_get_api_bili_poll',
        '/api/bili/emotes': '_get_api_bili_emotes',
        '/api/bili/emotes/resolve': '_get_api_bili_emotes_resolve',
        '/api/bili/bangumi/list': '_get_api_bili_bangumi_list',
        '/api/bili/bangumi/search': '_get_api_bili_bangumi_list',
        '/api/bili/bangumi/episodes': '_get_api_bili_bangumi_list',
        '/api/bili/playinfo': '_get_api_bili_playinfo',
        '/api/bili/danmaku': '_get_api_bili_danmaku',
        '/api/bili/recommend': '_get_api_bili_recommend',
        '/api/bili/stats': '_get_api_bili_stats',
        '/api/bili/comments': '_get_api_bili_comments',
        '/api/bili/cmt_replies': '_get_api_bili_cmt_replies',
        '/api/bili/up_profile': '_get_api_bili_up_profile',
        '/api/bili/up_videos': '_get_api_bili_up_videos',
        '/api/bili/live/areas': '_get_api_bili_live_areas',
        '/api/bili/live/list': '_get_api_bili_live_list',
        '/api/bili/live/search': '_get_api_bili_live_search',
        '/api/bili/live/info': '_get_api_bili_live_info',
        '/api/bili/live/manifest': '_get_api_bili_live_manifest',
        '/api/bili/live/seg': '_get_api_bili_live_seg',
        '/api/bili/live/danmaku': '_get_api_bili_live_danmaku',
        '/api/bili/live/danmaku/close': '_get_api_bili_live_danmaku_close',
        '/api/douyu/status': '_get_api_douyu_status',
        '/api/douyu/live/history': '_get_api_douyu_live_history',
        '/api/douyu/live/areas': '_get_api_douyu_live_areas',
        '/api/douyu/live/list': '_get_api_douyu_live_list',
        '/api/douyu/live/search': '_get_api_douyu_live_search',
        '/api/douyu/live/info': '_get_api_douyu_live_info',
        '/api/douyu/live/stream': '_get_api_douyu_live_stream',
        '/api/douyu/live/flv': '_get_api_douyu_live_flv',
        '/api/douyu/live/danmaku': '_get_api_douyu_live_danmaku',
        '/api/douyu/live/danmaku/close': '_get_api_douyu_live_danmaku_close',
    }

    def _get_api_sources(self, path, parsed, qs, g):
        return self._send(200, {"sources": list(SRC.keys())})

    def _get_api_version(self, path, parsed, qs, g):
        from .version import VERSION
        return self._send(200, {"version": VERSION, "platform": "android" if MOBILE_UI else "desktop"})

    def _get_api_fonts(self, path, parsed, qs, g):
        return self._send(200, {"families": list(FONT_FAMILIES),
                                "lyrics_min": 16, "lyrics_max": 72})

    def _get_api_recommend(self, path, parsed, qs, g):
        return self._recommend(g)

    def _get_api_home(self, path, parsed, qs, g):
        return self._home(g)

    def _get_api_playlist(self, path, parsed, qs, g):
        return self._playlist(g)

    def _get_api_stream(self, path, parsed, qs, g):
        return self._stream_api(g)

    def _get_api_lyrics(self, path, parsed, qs, g):
        return self._lyrics_api(g)

    def _get_api_subtitle(self, path, parsed, qs, g):
        return self._subtitle_api(g)

    def _get_api_asr_poll(self, path, parsed, qs, g):
        return self._send(200, asr.poll(g("after")))

    def _get_api_localplaylist(self, path, parsed, qs, g):
        with _pl_lock:
            d = _load_pls()
        pl = next((l for l in d["lists"] if l.get("id") == g("pid")), None)
        if not pl and g("pid") == DY_FAVORITES_PID:
            pl = {"id": DY_FAVORITES_PID, "name": "抖音收藏",
                  "created": 0, "songs": []}
        if not pl:
            return self._send(200, {"error": "歌单不存在"})
        return self._send(200, {"id": pl.get("id"), "name": pl.get("name"),
                                "icon": pl.get("icon") or "",
                                "songs": pl.get("songs") or []})

    def _get_api_downloads(self, path, parsed, qs, g):
        with DOWNLOADS.lock:
            items = DOWNLOADS.load_index()
            known = {it.get("file") for it in items}
            # 收编目录中未登记的音频(如旧版直接下载的文件); 下载中的 .part 不会被收编
            if os.path.isdir(DL_DIR):
                for fn in os.listdir(DL_DIR):
                    stem, ext = os.path.splitext(fn)
                    if ext.lower() not in AUDIO_EXTS or fn in known:
                        continue
                    fp = os.path.join(DL_DIR, fn)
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
                fp = os.path.join(DL_DIR, it.get("file") or "")
                if it.get("file") and os.path.isfile(fp):
                    it = dict(it)
                    it["size"] = os.path.getsize(fp)
                    out.append(it)
            out.sort(key=lambda x: x.get("time") or 0, reverse=True)
            DOWNLOADS.save_index(out)  # 清理已被手动删除的文件记录
        return self._send(200, {"items": out})

    def _get_file(self, path, parsed, qs, g):
        return self._local_file(g("name"))

    def _get_api_bili_emotes_resolve(self, path, parsed, qs, g):
        raw_ids = [x.strip() for x in g("ids").split(",") if x.strip()]
        return self._send(200, bilibili.resolve_emotes(raw_ids))

    def do_GET(self):
        if self.server.server_address[0] not in ("127.0.0.1", "localhost", "::1"):
            return self._watch_lan_get()
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path
        qs = urllib.parse.parse_qs(parsed.query)
        g = lambda k, d="": (qs.get(k) or [d])[0]

        if self._entry_path_ok(path):
            return self._index()
        if path in ("/", "/index.html"):
            # 拒绝默认根路径盲扫探测, 不暴露应用特征
            return self._send(404, b"", "text/plain")
        if path.startswith("/m/"):
            if not (self._entry_cookie_ok() or self._authorized(qs)):
                return self._send(404, b"", "text/plain")
            return self._static_from(WEB_ANDROID_DIR, path[3:])
        if path.startswith("/web/"):
            if not (self._entry_cookie_ok() or self._authorized(qs)):
                return self._send(404, b"", "text/plain")
            return self._static_from(WEB_DIR, path[5:])
        if not self._authorized(qs):
            return self._send(404, b"", "text/plain")
        if path.startswith("/api/watch/peer/"):
            return self._watch_peer(path, qs)
        _route = self._GET_ROUTES.get(path)
        if _route:
            return getattr(self, _route)(path, parsed, qs, g)
        # 网易云登录
        # QQ音乐登录
        # B站登录 + 视频清晰度
        return self._send(404, {"error": "not found"})

    _POST_ROUTES = {
        '/api/watch/nickname': '_post_api_watch_nickname',
        '/api/watch/last-room': '_post_api_watch_last_room',
        '/api/update/relays': '_post_api_update_relays',
        '/api/update/download': '_post_api_update_download',
        '/api/update/install': '_post_api_update_install',
        '/api/watch/kook/switch-node': '_post_api_watch_kook_switch_node',
        '/api/watch/kook/cookie-sync': '_post_api_watch_kook_cookie_sync',
        '/api/watch/kook/cookie-refresh': '_post_api_watch_kook_cookie_refresh',
        '/api/watch/create': '_post_api_watch_create',
        '/api/watch/host-restore': '_post_api_watch_host_restore',
        '/api/watch/join': '_post_api_watch_join',
        '/api/room/commit': '_post_api_room_commit',
        '/api/room/discovery': '_post_api_room_discovery',
        '/api/search/history': '_post_api_search_history',
        '/api/queue': '_post_api_queue',
        '/api/settings': '_post_api_settings',
        '/api/appearance': '_post_api_appearance',
        '/api/netease/manual': '_post_api_netease_manual',
        '/api/netease/sms/send': '_post_api_netease_sms_send',
        '/api/netease/sms/login': '_post_api_netease_sms_login',
        '/api/netease/logout': '_post_api_netease_logout',
        '/api/qq/manual': '_post_api_qq_manual',
        '/api/qq/refresh': '_post_api_qq_refresh',
        '/api/qq/logout': '_post_api_qq_logout',
        '/api/bili/logout': '_post_api_bili_logout',
        '/api/bili/manual': '_post_api_bili_manual',
        '/api/douyin/manual': '_post_api_douyin_manual',
        '/api/douyin/logout': '_post_api_douyin_logout',
        '/api/douyu/manual': '_post_api_douyu_manual',
        '/api/douyu/logout': '_post_api_douyu_logout',
        '/api/douyu/live/history': '_post_api_douyu_live_history',
        '/api/douyu/live/send_dm': '_post_api_douyu_live_send_dm',
        '/api/bili/send_dm': '_post_api_bili_send_dm',
        '/api/bili/share': '_post_api_bili_share',
        '/api/bili/like': '_post_api_bili_like',
        '/api/bili/coin': '_post_api_bili_coin',
        '/api/bili/cmt_like': '_post_api_bili_cmt_like',
        '/api/bili/cmt_post': '_post_api_bili_cmt_post',
        '/api/bili/cmt_del': '_post_api_bili_cmt_del',
        '/api/bili/follow': '_post_api_bili_follow',
        '/api/bili/live/send_dm': '_post_api_bili_live_send_dm',
        '/api/bili/history/report': '_post_api_bili_history_report',
        '/api/bili/history/delete': '_post_api_bili_history_delete',
        '/api/bili/history/clear': '_post_api_bili_history_clear',
        '/api/bili/history/shadow': '_post_api_bili_history_shadow',
        '/api/dl/add': '_post_api_dl_add',
        '/api/dl/clear': '_post_api_dl_clear',
        '/api/dl/retry': '_post_api_dl_retry',
        '/api/dl/cancel': '_post_api_dl_cancel',
        '/api/dl/delete': '_post_api_dl_delete',
    }

    def do_POST(self):
        if self.server.server_address[0] not in ("127.0.0.1", "localhost", "::1"):
            return self._watch_lan_post()
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path
        if not self._authorized(urllib.parse.parse_qs(parsed.query)):
            return self._send(404, b"", "text/plain")
        if path.startswith("/api/watch/peer/"):
            return self._watch_peer(path, urllib.parse.parse_qs(parsed.query))
        # ASR 控制接口无请求体, 放在 JSON 体校验之前
        if path == "/api/asr/start":
            return self._send(200, asr.start())
        if path == "/api/asr/stop":
            return self._send(200, asr.stop())
        if path == "/api/room/close":
            return self._send(200, _room_close())
        # 自定义皮肤以原始二进制上传，避免把视频编码成巨大的 JSON/Data URL。
        if path == "/api/skin":
            return self._skin_upload(urllib.parse.parse_qs(parsed.query))
        body = self._json_body()
        if body is None:
            return self._send(400, {"error": "请求体无效或过大"})
        _route = self._POST_ROUTES.get(path)
        if _route:
            return getattr(self, _route)(path, parsed, body)
        if path.startswith("/api/watch/"):
            sid = _watch_private_id(str(body.get("session") or ""))
            if path == "/api/watch/state":
                out = WATCH.set_state(sid, body)
            elif path == "/api/watch/control":
                out = WATCH.control(sid, body)
            elif path == "/api/watch/heartbeat":
                out = WATCH.heartbeat(sid, body)
            elif path == "/api/watch/chat":
                out = WATCH.chat(sid, body.get("text"), body.get("image"))
            elif path == "/api/watch/command":
                out = WATCH.command(sid, body)
            elif path == "/api/watch/permissions":
                out = WATCH.permissions(sid, body)
            elif path == "/api/watch/leave":
                _watch_stop_relay(sid)
                out = WATCH.leave(sid)
            else:
                return self._send(404, {"ok": False, "error": "not found"})
            return self._send(200 if out.get("ok") else 403, out)
        if path.startswith("/api/localplaylist/"):
            return self._local_pl_action(path.split("/")[-1], body)
        if path.startswith("/api/cloudplaylist/"):
            return self._cloud_pl_action(path.split("/")[-1], body)
        return self._send(404, {"error": "not found"})

    def do_OPTIONS(self):
        if (self.server.server_address[0] not in ("127.0.0.1", "localhost", "::1") and
                urllib.parse.urlparse(self.path).path in
                ("/api/watch/join", "/api/watch/resume", "/api/watch/chat", "/api/watch/leave", "/api/watch/command", "/api/watch/session", "/api/watch/events",
                 "/api/watch/media-grant", "/api/watch/search", "/api/watch/metadata", "/proxy")):
            headers = self._watch_cors_headers()
            if not headers:
                return self._send(403, {"error": "forbidden"})
            if (self.headers.get("Access-Control-Request-Private-Network") or "").strip().lower() == "true":
                headers["Access-Control-Allow-Private-Network"] = "true"
            headers.update({"Access-Control-Allow-Methods": "GET, POST, OPTIONS",
                            "Access-Control-Allow-Headers": "Content-Type"})
            return self._send(204, b"", ctype=None, extra=headers)
        # 不允许跨域预检: 前端与服务同源, 不需要 CORS
        self.send_response(403)
        self.send_header("Content-Length", "0")
        self.end_headers()

    # ---------- 业务 ----------
    def _static_from(self, root_dir, rel):
        # 用真实路径包含关系替代字符串前缀, 拒绝 .. 与兄弟目录(如 web_backup)越界
        root = os.path.realpath(root_dir)
        fp = os.path.realpath(os.path.join(root_dir, rel))
        if not (fp == root or fp.startswith(root + os.sep)) or not os.path.isfile(fp):
            return self._send(404, "not found", "text/plain")
        ext = os.path.splitext(fp)[1].lower()
        with open(fp, "rb") as f:
            return self._send(200, f.read(), STATIC_TYPES.get(ext, "application/octet-stream"))

    def _static(self, rel):
        return self._static_from(WEB_DIR, rel)

    _HOT_SEARCH_LOCK = threading.Lock()
    _HOT_SEARCH_CACHE = {}  # source -> (exp, items, discover)

    def _recommend(self, g):
        src = SRC.get(g("source"))
        fn = getattr(src, "recommend", None) if src else None
        if not src:
            return self._send(200, {"songs": [], "error": "未知音源"})
        if not fn:
            return self._send(200, {"songs": [], "error": "该音源暂无推荐"})
        try:
            limit = max(1, min(int(g("limit", "30") or 30), 300))
            kwargs = {"limit": limit, "mode": g("mode") or None,
                      "topid": g("topid") or None,
                      "albumid": g("albumid") or None}
            # 仅对支持分页的音源(如 B站)透传 pn, 其余音源不分页
            try:
                params = inspect.signature(fn).parameters
            except (TypeError, ValueError):
                params = {}
            if "pn" in params:
                kwargs["pn"] = max(1, int(g("pn", "1") or 1))
            return self._send(200, fn(**kwargs))
        except Exception as e:
            return self._send(200, {"songs": [], "error": "获取推荐失败: %s" % e})

    def _home(self, g):
        src = SRC.get(g("source"))
        fn = getattr(src, "home", None) if src else None
        if not fn:
            return self._send(200, {"quick": [], "playlists": [], "charts": [],
                                    "activities": [], "error": "该音源暂无首页"})
        try:
            limit = max(1, min(int(g("limit", "30") or 30), 50))
            kwargs = {"limit": limit}
            # 仅对支持跳缓存的音源(网易云/QQ)透传 nocache
            try:
                params = inspect.signature(fn).parameters
            except (TypeError, ValueError):
                params = {}
            if "nocache" in params:
                kwargs["nocache"] = g("nocache") == "1"
            return self._send(200, fn(**kwargs))
        except Exception as e:
            return self._send(200, {"quick": [], "playlists": [], "charts": [],
                                    "activities": [], "error": "获取首页失败: %s" % e})

    def _playlist(self, g):
        src = SRC.get(g("source"))
        if not src:
            return self._send(200, {"error": "未知音源"})
        try:
            return self._send(200, src.get_playlist(g("ref")))
        except Exception as e:
            return self._send(200, {"error": "获取歌单失败: %s" % e})

    # ---------- 本地歌单 ----------
    def _local_pl_action(self, action, body):
        import time as _t
        # 类型违规一律在任何读写盘之前返回 HTTP 400; 业务错误仍保持既有 200 + {"error": ...} 约定
        if action in ("create", "rename"):
            name, code, err = _validate_pl_name(body.get("name"))
            if code:
                return self._send(code, {"error": "歌单参数无效: " + err})
        if action in ("delete", "rename", "seticon", "add", "remove"):
            if not _pl_id_ok(body.get("id")):
                return self._send(400, {"error": "歌单参数无效: id:id_type"})
        if action == "seticon":
            icon, code, err = _validate_icon(body.get("icon"))
            if code:
                return self._send(code, {"error": "歌单参数无效: " + err})
        if action in ("add", "remove") and "song" in body and not isinstance(body["song"], dict):
            return self._send(400, {"error": "歌单参数无效: song:song_not_object"})
        with _pl_lock:
            d = _load_pls()
            lists = d["lists"]
            if action == "create":
                if not name:
                    return self._send(200, {"error": "歌单名不能为空"})
                pid = "pl%d" % int(_t.time() * 1000)
                lists.append({"id": pid, "name": name, "created": int(_t.time()), "songs": []})
                _save_pls(d)
                return self._send(200, {"ok": True, "id": pid})
            if action == "delete":
                pid = body.get("id")
                d["lists"] = [l for l in lists if l.get("id") != pid]
                _save_pls(d)
                return self._send(200, {"ok": True})
            if action == "rename":
                pid = body.get("id")
                pl = next((l for l in lists if l.get("id") == pid), None)
                if not pl or not name:
                    return self._send(200, {"error": "参数无效"})
                pl["name"] = name
                _save_pls(d)
                return self._send(200, {"ok": True})
            if action == "seticon":
                pid = body.get("id")
                pl = next((l for l in lists if l.get("id") == pid), None)
                if not pl:
                    return self._send(200, {"error": "歌单不存在"})
                pl["icon"] = icon
                _save_pls(d)
                return self._send(200, {"ok": True})
            if action in ("add", "remove"):
                pid = body.get("id")
                s = body.get("song") or {}
                pl = next((l for l in lists if l.get("id") == pid), None)
                if not pl and pid == DY_FAVORITES_PID and action == "add":
                    pl = {"id": DY_FAVORITES_PID, "name": "抖音收藏",
                          "created": int(_t.time()), "songs": []}
                    lists.append(pl)
                if not pl:
                    return self._send(200, {"error": "歌单不存在"})

                # 与 /api/dl 的任务身份键共用 _song_identity: 键序无关、中文值不再因
                # ensure_ascii 差异而分裂
                def key(x):
                    return _song_identity(x.get("source"), x.get("id"), x.get("extra"))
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
                _save_pls(d)
                return self._send(200, {"ok": True})
        return self._send(200, {"error": "未知操作"})

    # ---------- 自定义皮肤文件 ----------
    def _skin_upload(self, qs):
        """保存一份图片/GIF/视频皮肤并返回随机文件名。请求体为原始二进制。"""
        try:
            n = int(self.headers.get("Content-Length") or 0)
        except (TypeError, ValueError):
            n = 0
        if n <= 0:
            return self._send(400, {"error": "皮肤文件为空"})
        if n > SKIN_MAX:
            return self._send(413, {"error": "皮肤文件不能超过 256MB"})
        original = (qs.get("name") or [""])[0]
        original = os.path.basename(urllib.parse.unquote(original))
        ext = os.path.splitext(original)[1].lower()
        ctype = (self.headers.get("Content-Type") or "").split(";", 1)[0].strip().lower()
        if ext not in SKIN_TYPES:
            mime_ext = next((e for e, m in SKIN_TYPES.items() if m == ctype), "")
            ext = mime_ext
        if ext not in SKIN_TYPES:
            return self._send(415, {"error": "仅支持图片、GIF 或视频皮肤"})
        # 只使用服务端生成的名称，设置文件中的 name 不会形成路径。
        fname = secrets.token_hex(16) + ext
        os.makedirs(SKIN_DIR, exist_ok=True)
        fp = os.path.join(SKIN_DIR, fname)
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
        except OSError as e:
            try:
                os.remove(tmp)
            except OSError:
                pass
            return self._send(500, {"error": "保存皮肤失败: %s" % e})
        return self._send(200, {"ok": True, "name": fname,
                                "mime": SKIN_TYPES[ext], "size": got})

    # ---------- 本地文件(已下载歌曲) ----------
    def _stream_api(self, g):
        """返回播放地址(供前端调试); 实际播放走 /proxy."""
        src = SRC.get(g("source"))
        if not src:
            return self._send(200, {"error": "未知音源"})
        try:
            s = {"id": g("id"), "extra": json.loads(g("extra", "{}") or "{}")}
            return self._send(200, _call_get_stream(src, s, quality=g("quality") or None))
        except Exception as e:
            return self._send(200, {"error": str(e)})

    def _lyrics_api(self, g):
        """返回当前歌曲歌词: {"lyric": LRC文本, "tlyric"?: ..., "romalrc"?: ...} 或 {"error": str}."""
        src_name = g("source")
        src = SRC.get(src_name)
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
                        rl = _lookup_netease_romalrc(title, artist)
                        if rl:
                            res["romalrc"] = rl
            return self._send(200, res)
        except Exception as e:
            return self._send(200, {"error": str(e)})

    def _subtitle_api(self, g):
        """视频字幕(B站官方/AI 字幕): {"lines":[{t,text}], ai} 或 {"error": str}."""
        src = SRC.get(g("source"))
        if not src or not hasattr(src, "get_subtitles"):
            return self._send(200, {"error": "该音源暂不支持字幕"})
        try:
            return self._send(200, src.get_subtitles(g("id"), g("cid") or None))
        except Exception as e:
            return self._send(200, {"error": str(e)})

    def _imgproxy(self, g):
        """图片代理: 带 Referer 拉取防盗链图片(如B站封面)并转发."""
        url = g("url") or ""
        if url.startswith("//"):
            url = "https:" + url
        u = urllib.parse.urlparse(url)
        host = (u.hostname or "").lower()
        if u.scheme not in ("http", "https") or not any(
                host == h or host.endswith("." + h) for h in IMG_HOSTS):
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
        headers = {"User-Agent": UA, "Referer": referer}
        try:
            req = urllib.request.Request(url, headers=headers)
            with urllib.request.urlopen(req, timeout=15) as resp:
                ctype = (resp.headers.get("Content-Type") or "").split(";")[0].strip().lower()
                if not ctype.startswith("image/"):
                    return self._send(415, "not an image", "text/plain")
                data = resp.read(IMG_MAX + 1)
        except Exception as e:
            return self._send(502, {"error": str(e)})
        if len(data) > IMG_MAX:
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


class _WatchRelayIngress(Handler):
    def do_GET(self):
        self._watch_lan_get()

    def do_POST(self):
        self._watch_lan_post()


class _ExclusiveServer(ThreadingHTTPServer):
    """Windows 下 SO_REUSEADDR 允许两个进程绑定同一端口, 请求会被旧进程截获.

    关闭地址复用(Windows 默认即独占), 让"端口被占用"能被正确检测并顺延。
    """
    allow_reuse_address = os.name != "nt"


def free_port(preferred=8787):
    """优先用 preferred, 被占用时在 preferred..preferred+19 内顺延, 最后退回系统分配."""
    for p in [preferred] + [preferred + i for i in range(1, 20)] + [0]:
        try:
            s = socket.socket()
            s.bind(("127.0.0.1", p))
            port = s.getsockname()[1]
            s.close()
            return port
        except OSError:
            continue
    return 0


def serve_auto(preferred=8787):
    """直接绑定并启动服务(端口被占用自动顺延), 返回 (httpd, 实际端口).

    与 serve() 的区别: 绑定失败会继续尝试后续端口, 避免 free_port 与 bind
    之间的竞态; Android 入口用它拿到实际端口后再交给 WebView 加载。
    """
    os.makedirs(DATA_DIR, exist_ok=True)
    _boot_st = _load_settings()
    common.configure_proxy(_boot_st.get("proxy"))
    updater.configure_github_accel(_boot_st.get("githubAccel"))
    _set_audio_quality(_boot_st.get("audioQuality"))
    try:
        from .version import VERSION as _BOOT_VERSION
        updater.cleanup_installed_updates(DATA_DIR, _BOOT_VERSION)
    except Exception:
        pass
    DOWNLOADS.restore()
    try:
        qq.register_refresh_hook(_on_local_qq_cookie_refreshed)
        qq.start_auto_refresh_loop()
    except Exception:
        pass
    try:
        discovery.start()
    except Exception:
        pass
    last = None
    for p in [preferred] + [preferred + i for i in range(1, 20)] + [0]:
        try:
            httpd = _ExclusiveServer(("127.0.0.1", p), Handler)
        except OSError as e:
            last = e
            continue
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        return httpd, httpd.server_address[1]
    raise last or OSError("没有可用端口")


def serve(port):
    os.makedirs(DATA_DIR, exist_ok=True)
    _boot_st = _load_settings()
    common.configure_proxy(_boot_st.get("proxy"))
    updater.configure_github_accel(_boot_st.get("githubAccel"))
    _set_audio_quality(_boot_st.get("audioQuality"))
    try:
        from .version import VERSION as _BOOT_VERSION
        updater.cleanup_installed_updates(DATA_DIR, _BOOT_VERSION)
    except Exception:
        pass
    DOWNLOADS.restore()
    try:
        qq.register_refresh_hook(_on_local_qq_cookie_refreshed)
        qq.start_auto_refresh_loop()
    except Exception:
        pass
    # 启动即开始局域网发现监听(供一起看房间列表使用)
    try:
        discovery.start()
    except Exception:
        pass
    httpd = _ExclusiveServer(("127.0.0.1", port), Handler)
    t = threading.Thread(target=httpd.serve_forever, daemon=True)
    t.start()
    return httpd
