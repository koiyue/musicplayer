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
_watch_lan_beacon_started = False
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


def _is_safe_public_url(url):
    """校验成员直连 CDN URL: 仅允许公网 http(s) 域名或公网 IP, 拒绝本机/内网地址防 SSRF, 兼容 Clash Fake-IP 及全量省级 CDN 镜像."""
    try:
        u = urllib.parse.urlsplit(url)
        if u.scheme not in ("http", "https") or not u.hostname or u.username is not None:
            return False
        host = u.hostname.strip().lower().rstrip(".")
        if (not host or host == "localhost" or "." not in host or
                host.endswith((".local", ".internal", ".lan", ".home.arpa", ".localhost"))):
            return False
        try:
            ip = ipaddress.ip_address(host)
            return bool(ip.is_global)
        except ValueError:
            pass
        return True
    except Exception:
        return False


class _UpstreamPool:
    """线程安全的 HTTP/1.1 Keep-Alive 连接池: 复用 CDN TLS 会话与 TCP 连接, 避免每分块重握手与慢启动."""

    def __init__(self, max_per_host=8, idle_ttl=25.0):
        self._lock = threading.Lock()
        self._pools = {}  # (scheme, host, port) -> [(ts, conn), ...]
        self._max_per_host = max_per_host
        self._idle_ttl = idle_ttl

    def _acquire(self, scheme, host, port, timeout):
        key = (scheme, host, port)
        now = time.monotonic()
        with self._lock:
            bucket = self._pools.get(key)
            while bucket:
                ts, conn = bucket.pop()
                if now - ts < self._idle_ttl and conn.sock is not None:
                    conn.timeout = timeout
                    try:
                        conn.sock.settimeout(timeout)
                        return conn, True
                    except OSError:
                        pass
                try:
                    conn.close()
                except Exception:
                    pass
        cls = http.client.HTTPSConnection if scheme == "https" else http.client.HTTPConnection
        return cls(host, port, timeout=timeout), False

    def _release(self, scheme, host, port, conn):
        if conn.sock is None:
            return
        key = (scheme, host, port)
        now = time.monotonic()
        with self._lock:
            bucket = self._pools.setdefault(key, [])
            if len(bucket) >= self._max_per_host:
                old = bucket.pop(0)[1]
                try:
                    old.close()
                except Exception:
                    pass
            bucket.append((now, conn))

    def get_range(self, url, headers, start, end, timeout=20):
        u = urllib.parse.urlsplit(url)
        scheme = u.scheme.lower()
        host = u.hostname
        port = u.port or (443 if scheme == "https" else 80)
        path = (u.path or "/") + ("?" + u.query if u.query else "")
        req_headers = dict(headers)
        req_headers["Range"] = "bytes=%d-%d" % (start, end)
        req_headers["Connection"] = "keep-alive"
        # 复用连接若恰好被远端空闲关闭, 透明重试一次新建连接
        for attempt in range(2):
            conn, reused = self._acquire(scheme, host, port, timeout)
            try:
                conn.request("GET", path, headers=req_headers)
                if not reused and conn.sock is not None:
                    try:
                        conn.sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
                    except OSError:
                        pass
                resp = conn.getresponse()
                code = resp.status
                hdrs = {
                    "Content-Type": resp.getheader("Content-Type") or "",
                    "Content-Range": resp.getheader("Content-Range") or "",
                    "Content-Length": resp.getheader("Content-Length") or "",
                }
                data = resp.read()
                keep = (not resp.will_close) and (resp.getheader("Connection") or "").lower() != "close"
                if keep:
                    self._release(scheme, host, port, conn)
                else:
                    conn.close()
                return code, hdrs, data
            except (http.client.HTTPException, OSError):
                try:
                    conn.close()
                except Exception:
                    pass
                if reused and attempt == 0:
                    continue
                raise


_UPSTREAM_POOL = _UpstreamPool()


def _order_cdn_urls(urls):
    """将近期被标记为限速/慢速的 CDN 节点临时降权, 优先尝试更快的备用镜像."""
    if len(urls) <= 1:
        return urls
    now = time.monotonic()
    with _SLOW_CDN_LOCK:
        slow = {h for h, exp in list(_SLOW_CDN.items()) if exp > now}
    if not slow:
        return urls
    fast = [u for u in urls if (urllib.parse.urlsplit(u).hostname or "").lower() not in slow]
    demoted = [u for u in urls if (urllib.parse.urlsplit(u).hostname or "").lower() in slow]
    return fast + demoted


def _mark_slow_cdn(url, elapsed, nbytes):
    # 512KB 分块耗时 > 1.8s (< ~280KB/s) 时临时降权该节点 60s
    if nbytes >= 256 * 1024 and elapsed > 1.8:
        host = (urllib.parse.urlsplit(url).hostname or "").lower()
        if host:
            with _SLOW_CDN_LOCK:
                _SLOW_CDN[host] = time.monotonic() + 60.0


def _set_stream_timeout(sock_owner, seconds=180):
    """响应头已收到后放宽流式读超时, 避免 Chromium 媒体背压触发过早断流."""
    try:
        sock = getattr(sock_owner, "sock", None)
        if sock is None:
            fp = getattr(sock_owner, "fp", None)
            raw = getattr(fp, "raw", None)
            sock = getattr(raw, "_sock", None)
        if sock is not None:
            sock.settimeout(seconds)
    except Exception:
        pass


def _normalize_media_content_type(ctype, url="", data=b""):
    """纠偏音频/视频流响应头(先魔数嗅探, 再按 URL 扩展名兜底)."""
    sniffed = media_cache.sniff_media_type(ctype, data)
    mime = (sniffed or "").split(";", 1)[0].strip().lower()
    if mime.startswith(("audio/", "video/")):
        return sniffed
    if not mime or mime in ("application/x-www-form-urlencoded", "application/octet-stream", "binary/octet-stream"):
        ext = os.path.splitext(urllib.parse.urlsplit(url or "").path)[1].lower()
        if ext in AUDIO_TYPES:
            return AUDIO_TYPES[ext]
        if ext in (".mp4", ".m4v", ".webm"):
            return SKIN_TYPES[ext]
    return sniffed


def _http_fetch_range(urls, headers, start, end, timeout=20):
    """按候选 URL 顺序拉取固定字节区间 [start, end]; 无代理时走 Keep-Alive 连接池."""
    ordered = _order_cdn_urls(urls)
    last_err = None
    for idx, url in enumerate(ordered):
        scheme = (urllib.parse.urlsplit(url).scheme or "https").lower()
        t0 = time.monotonic()
        if common.use_direct_pool(scheme):
            try:
                code, hdrs, data = _UPSTREAM_POOL.get_range(url, headers, start, end, timeout=timeout)
                if code in (200, 206):
                    nt = _normalize_media_content_type(hdrs.get("Content-Type"), url, data)
                    if nt:
                        hdrs["Content-Type"] = nt
                    if len(ordered) > 1:
                        _mark_slow_cdn(url, time.monotonic() - t0, len(data))
                    return code, hdrs, data
                if code in (301, 302, 303, 307, 308):
                    # 遇重定向时退回 urllib 自动跟随
                    pass
                elif code in (403, 410, 404) or code >= 500:
                    last_err = (code, hdrs, b"")
                    if idx + 1 < len(ordered):
                        continue
                    return last_err
                else:
                    return code, hdrs, data
            except Exception as e:
                last_err = (502, {"Content-Type": "application/json; charset=utf-8"},
                            json.dumps({"error": "上游取流失败: %s" % e}, ensure_ascii=False).encode("utf-8"))
                if idx + 1 < len(ordered):
                    continue
                return last_err
        req_headers = dict(headers)
        req_headers["Range"] = "bytes=%d-%d" % (start, end)
        req = urllib.request.Request(url, headers=req_headers)
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                code = resp.getcode()
                hdrs = {
                    "Content-Type": resp.headers.get("Content-Type") or "",
                    "Content-Range": resp.headers.get("Content-Range") or "",
                    "Content-Length": resp.headers.get("Content-Length") or "",
                }
                data = resp.read()
                nt = _normalize_media_content_type(hdrs.get("Content-Type"), url, data)
                if nt:
                    hdrs["Content-Type"] = nt
                if len(ordered) > 1:
                    _mark_slow_cdn(url, time.monotonic() - t0, len(data))
                return code, hdrs, data
        except urllib.error.HTTPError as e:
            code = e.code
            hdrs = {}
            if e.headers:
                for k in ("Content-Type", "Content-Range", "Content-Length"):
                    v = e.headers.get(k)
                    if v:
                        hdrs[k] = v
            if code in (403, 410, 404) or code >= 500:
                last_err = (code, hdrs, b"")
                if idx + 1 < len(ordered):
                    continue
                return last_err
            return code, hdrs, b""
        except Exception as e:
            last_err = (502, {"Content-Type": "application/json; charset=utf-8"},
                        json.dumps({"error": "上游取流失败: %s" % e}, ensure_ascii=False).encode("utf-8"))
            if idx + 1 < len(ordered):
                continue
    return last_err or (502, {}, b"")


class _WatchLanServer(ThreadingHTTPServer):
    allow_reuse_address = False

    def server_bind(self):
        if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        super().server_bind()


def _watch_stop_relay(sid):
    with _watch_relay_lock:
        relay = _watch_relays.pop(sid, None)
    if relay:
        httpd, agent = relay
        agent.closed.set()
        httpd.shutdown()
        httpd.server_close()
        threading.Thread(target=agent.close, daemon=True).start()


_watch_kook_lock = threading.Lock()
_watch_kook_cookies = {}   # sid -> {"code": code, "roomId": room_id, "cookies": {...}} (仅存内存, 绝不落盘)
_device_owner_cache = None  # (owner_token, owner_tag) 缓存


def _read_device_unique_id():
    """读取跨卸载重装稳定的本机设备唯一标识(仅用于本地 HMAC 派生, 绝不明文上传).

    - Android: Settings.Secure.ANDROID_ID (通过 MUSICHUB_DEVICE_ID 传入, 同一签名证书卸载重装不变)
    - Windows: 注册表 MachineGuid (卸载重装或清空 data/ 不变)
    - Linux/macOS: /etc/machine-id 或 /var/lib/dbus/machine-id
    """
    env_id = (os.environ.get("MUSICHUB_DEVICE_ID") or "").strip()
    if env_id:
        return "android:" + env_id
    if os.name == "nt":
        try:
            import winreg
            with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Cryptography") as key:
                val, _ = winreg.QueryValueEx(key, "MachineGuid")
                val = str(val or "").strip()
                if val:
                    return "win:" + val.lower()
        except Exception:
            pass
    for fp in ("/etc/machine-id", "/var/lib/dbus/machine-id"):
        try:
            with open(fp, "r", encoding="utf-8") as f:
                val = f.read().strip()
            if val:
                return "machine:" + val.lower()
        except OSError:
            continue
    return ""


def _device_kook_owner_identity():
    """返回 (device_owner_token, device_owner_tag); 无法读取设备标识时返回 ('', '')."""
    global _device_owner_cache
    if _device_owner_cache is not None:
        return _device_owner_cache
    raw_id = _read_device_unique_id()
    if not raw_id:
        _device_owner_cache = ("", "")
        return _device_owner_cache
    digest = hmac.new(b"galaxveil-kook-device-owner-v1", raw_id.encode("utf-8"), hashlib.sha256).hexdigest()
    tok = "dev_" + digest
    tok_hash = hashlib.sha256(tok.encode("utf-8")).hexdigest()
    tag = hashlib.sha256(("owner-tag|" + tok_hash).encode("ascii")).hexdigest()[:16]
    _device_owner_cache = (tok, tag)
    return _device_owner_cache


def _device_kook_owner_token():
    return _device_kook_owner_identity()[0]


def _device_kook_owner_tag():
    return _device_kook_owner_identity()[1]


def _kook_owner_tokens_load():
    data = secure_store.load_json(WATCH_KOOK_OWNERS_FILE)
    return data if isinstance(data, dict) else {}


def _kook_save_owner_token(room_id, token):
    if not room_id or not token:
        return
    with _watch_kook_lock:
        data = _kook_owner_tokens_load()
        data[str(room_id)] = str(token)
        if len(data) > 64:
            for k in list(data.keys())[:-64]:
                data.pop(k, None)
        try:
            secure_store.save_json(WATCH_KOOK_OWNERS_FILE, data)
        except Exception:
            pass


def _kook_get_owner_token(room_id):
    """优先取本地保存的旧房间 ownerToken(兼容历史房间), 否则自动回退本机设备唯一派生 ownerToken."""
    if room_id:
        with _watch_kook_lock:
            saved = str(_kook_owner_tokens_load().get(str(room_id)) or "")
            if saved:
                return saved
    return _device_kook_owner_token()


def _kook_del_owner_token(room_id):
    if not room_id:
        return
    with _watch_kook_lock:
        data = _kook_owner_tokens_load()
        if str(room_id) in data:
            data.pop(str(room_id), None)
            try:
                secure_store.save_json(WATCH_KOOK_OWNERS_FILE, data)
            except Exception:
                pass


def _kook_member_tokens_load():
    data = secure_store.load_json(WATCH_KOOK_MEMBERS_FILE)
    return data if isinstance(data, dict) else {}


def _kook_save_member_token(room_id, token):
    if not room_id or not token:
        return
    with _watch_kook_lock:
        data = _kook_member_tokens_load()
        data[str(room_id)] = str(token)
        if len(data) > 128:
            for k in list(data.keys())[:-128]:
                data.pop(k, None)
        try:
            secure_store.save_json(WATCH_KOOK_MEMBERS_FILE, data)
        except Exception:
            pass


def _kook_get_member_token(room_id):
    if not room_id:
        return ""
    with _watch_kook_lock:
        return str(_kook_member_tokens_load().get(str(room_id)) or "")


def _kook_del_member_token(room_id):
    if not room_id:
        return
    with _watch_kook_lock:
        data = _kook_member_tokens_load()
        if str(room_id) in data:
            data.pop(str(room_id), None)
            try:
                secure_store.save_json(WATCH_KOOK_MEMBERS_FILE, data)
            except Exception:
                pass


def _kook_has_saved_access(room_id, owner_tag=""):
    rid = str(room_id or "")
    if owner_tag:
        my_tag = _device_kook_owner_tag()
        if my_tag and hmac.compare_digest(str(owner_tag), my_tag):
            return True
    if not rid:
        return False
    with _watch_kook_lock:
        return bool(_kook_owner_tokens_load().get(rid) or _kook_member_tokens_load().get(rid))


def _collect_shareable_cookies():
    out = {}
    for name, mod in (("bilibili", bilibili), ("netease", netease), ("qq", qq), ("douyin", douyin), ("douyu", douyu)):
        try:
            ck = mod.export_cookie()
            if isinstance(ck, dict) and ck:
                out[name] = ck
        except Exception:
            pass
    return out


def _probe_cookie(platform, ck):
    """探测 Cookie 的有效性 / 会员 / 账号标识.

    返回 (valid, vip, uid); valid=None 表示无法判断(网络异常等).
    uid 只用于判断"是不是同一个账号", 便于同账号刷新登录态。
    """
    if not isinstance(ck, dict) or not ck:
        return False, False, ""
    try:
        if platform == "bilibili":
            with bilibili.use_cookie(ck):
                st = bilibili.status()
            if st.get("logged_in"):
                return True, bool(st.get("vip")), str(st.get("mid") or "")
            # 有登录字段但接口报错(风控/网络)时不算失效, 避免把有效 Cookie 拦在上传之外
            if ck.get("SESSDATA"):
                return None, False, str(st.get("mid") or "")
            return False, False, ""
        if platform == "netease":
            j = netease._get("https://music.163.com/api/nuser/account/get",
                             cookie=ck, timeout=5, attempts=1)
            acc = j.get("account") or {}
            prof = j.get("profile") or {}
            uid = str(acc.get("id") or "")
            if not uid:
                return False, False, ""
            try:
                return True, int(prof.get("vipType") or acc.get("vipType") or 0) > 0, uid
            except (TypeError, ValueError):
                return True, False, uid
        if platform == "qq":
            refreshed_box = {}
            with qq.use_cookie(ck, on_update=lambda u: refreshed_box.update(u)):
                uin = str(qq._uin() or "").lstrip("0")
                if not uin or not qq._cookie_str():
                    return False, False, ""
                exp = qq.check_expired(force=True)
                if exp is True:
                    if qq.can_refresh() and qq.refresh_cookie(force=True).get("ok"):
                        if refreshed_box:
                            ck.clear()
                            ck.update(refreshed_box)
                        uin = str(qq._uin() or uin).lstrip("0")
                    else:
                        return False, False, uin
                out = qq.list_my_playlists()
                if "error" in out:
                    # 歌单接口失败多为风控/网络, 有取流密钥就当作可用
                    return None, False, uin
                return True, _qq_vip_by_song(), uin
        if platform == "douyu":
            uid = str(ck.get("acf_uid") or "")
            has_auth = bool(ck.get("acf_auth") or ck.get("acf_ltkid") or ck.get("acf_stk"))
            if not uid or not has_auth:
                return False, False, uid
            with douyu.use_cookie(ck):
                st = douyu.status()
            if st.get("logged_in"):
                return True, False, str(st.get("uid") or uid)
            # 状态接口报错(限流/网络)不等于 Cookie 失效: 保留上传, 否则会"同步漏掉斗鱼"
            return None, False, uid
        if platform == "douyin":
            if not (ck.get("sessionid") or ck.get("sessionid_ss") or ck.get("uid_tt")):
                return False, False, ""
            with douyin.use_cookie(ck):
                st = douyin.status()
            return bool(st.get("logged_in")), False, str(st.get("uin") or "")
    except Exception:
        return None, False, ""
    return None, False, ""


# 探测用的会员曲目: 均为 2003-2008 年的老专辑, 当年不存在"数字专辑"售卖,
# 不会因为账号买过数字专辑而被误判成会员; 正常会员账号才能取到 320k。
_QQ_VIP_PROBE_MIDS = ("0027oMO61wWi55",  # 发如雪 · 十一月的萧邦(2005)
                      "0039MnYb0qxYhV",  # 晴天 · 叶惠美(2003)
                      "004Z8Ihr0JIu5s",  # 七里香 · 七里香(2004)
                      "00128N3r2SYKMF")  # 兰亭序 · 魔杰座(2008)


def _qq_vip_by_song():
    """QQ 音乐会员判定: 用固定会员曲目的 320k 播放地址做"当前账号 vs 真匿名"对比.

    只请求 vkey(不下载音频、不出声): 匿名也能取到说明这首当前限免, 换下一首;
    只有"登录能取到、匿名取不到"才认定当前 Cookie 有会员权益。
    """
    for song_mid in _QQ_VIP_PROBE_MIDS:
        try:
            logged = qq.hq_purl(song_mid)
            with qq.use_cookie({}):
                anonymous = qq.hq_purl(song_mid)
        except Exception:
            continue
        if anonymous:
            continue
        if logged:
            return True
    return False


# 会员优先型音源: 只有"当前为 VIP 且原 Cookie 不是 VIP"时才替换
_VIP_COOKIE_PLATFORMS = ("netease", "qq", "migu", "bilibili")
# 基线超过这个时长就允许刷新一次, 避免房间里那份 Cookie 早已失效却因为"记录显示有效"永远不更新
_COOKIE_META_MAX_AGE = 3 * 86400
_WATCH_COOKIE_META_FILE = os.path.join(DATA_DIR, "watch_cookie_meta.json")
BUNDLED_RELAYS_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "relays.json")
DATA_RELAYS_FILE = os.path.join(DATA_DIR, "relays.json")


def _watch_cookie_meta_load():
    data = secure_store.load_json(_WATCH_COOKIE_META_FILE)
    return data if isinstance(data, dict) else {}


def _watch_cookie_meta_save(room_id, meta):
    all_meta = _watch_cookie_meta_load()
    all_meta[str(room_id or "")] = meta
    if len(all_meta) > 32:
        for key in list(all_meta.keys())[:-32]:
            all_meta.pop(key, None)
    try:
        secure_store.save_json(_WATCH_COOKIE_META_FILE, all_meta)
    except Exception:
        pass


def _select_room_cookies(new_cookies, prev_meta, room_id=""):
    """挑选要写进房间的 Cookie, 并返回最新元数据.

    规则:
    - 新 Cookie 自身失效 -> 不上传;
    - 房间原本没有该平台 / 原 Cookie 已失效 -> 无条件覆盖;
    - 同一账号(uid 相同)重新登录 -> 允许刷新登录态;
    - 网易云/QQ/咪咕/哔哩哔哩: 仅当"当前 VIP 且原本不是 VIP"才覆盖;
    - 基线超过 3 天 -> 允许刷新一次(房间那份可能已过期);
    - 斗鱼/抖音: 除上面几条外不主动替换, 保留房间原账号身份.
    """
    out, meta = {}, {}
    items = list((new_cookies or {}).items())
    probes = {}
    if items:
        workers = min(4, len(items))
        try:
            with ThreadPoolExecutor(max_workers=workers) as pool:
                results = list(pool.map(lambda kv: _probe_cookie(kv[0], kv[1]), items))
            probes = {items[i][0]: results[i] for i in range(len(items))}
        except Exception:
            probes = {}
    now = time.time()
    for plat, ck in items:
        prev = (prev_meta or {}).get(plat) or {}
        valid, vip, uid = probes.get(plat, (None, False, ""))
        if valid is False:
            continue
        prev_valid = bool(prev.get("valid"))
        prev_vip = bool(prev.get("vip"))
        prev_uid = str(prev.get("uid") or "")
        try:
            prev_ts = float(prev.get("ts") or 0)
        except (TypeError, ValueError):
            prev_ts = 0.0
        keep = False
        if not prev:
            keep = True
        elif not prev_valid:
            keep = True  # 原 Cookie 已验证失效, 无条件覆盖
        elif uid and prev_uid and uid == prev_uid:
            keep = True  # 同一账号重新登录: 允许刷新登录态(斗鱼/抖音也适用)
        elif plat in _VIP_COOKIE_PLATFORMS and vip and not prev_vip:
            keep = True  # 仅 VIP 升级时才覆盖
        elif now - prev_ts > _COOKIE_META_MAX_AGE:
            keep = True  # 基线过旧, 房间里那份可能早已失效, 允许刷新
        if keep:
            # 探测失败(valid=None)不能记成"已失效", 否则下次会允许换掉房间原账号
            stored_valid = bool(prev.get("valid", True)) if valid is None else bool(valid)
            out[plat] = ck
            meta[plat] = {"valid": stored_valid, "vip": bool(vip), "uid": uid, "ts": int(now)}
        else:
            meta[plat] = dict(prev)
    return out, meta


def _watch_attach_host_cookies(out):
    """局域网/即时服务器房间: 把房主 Cookie 用信道加密信封塞进入房响应.

    这类房间中继不落盘, 成员只在入房时拿一次, 之后本机取流(含直播)都用房主账号,
    弹幕接口不读取该信封, 仍走各成员自己的账号。
    """
    sid = str((out or {}).get("sessionId") or "")
    if not sid or out.get("persistent"):
        return out
    try:
        cookies = _collect_shareable_cookies()
        if not cookies:
            return out
        nonce = secrets.token_urlsafe(12)
        out["cookieNonce"] = nonce
        out["cookieEnvelope"] = watch_relay.seal_wire("host|%s|%s" % (sid, nonce), cookies)
    except Exception:
        pass
    return out


def _watch_log(msg):
    """一起看账号/取流诊断日志, 写到 data/musichub.log, 便于定位"没用到房主账号"的问题."""
    try:
        with open(os.path.join(DATA_DIR, "musichub.log"), "a", encoding="utf-8") as f:
            f.write("[watch] %s\n" % msg)
    except Exception:
        pass


def _watch_cache_host_cookies(payload):
    """成员端: 解开入房响应里的 Cookie 信封并缓存(仅内存), 供本机取流使用."""
    if not isinstance(payload, dict):
        return False
    envelope = str(payload.pop("cookieEnvelope", "") or "")
    nonce = str(payload.pop("cookieNonce", "") or "")
    session = str(payload.get("sessionId") or "")
    if not session:
        return False
    if not envelope or not nonce:
        # 房主未登录或该房间不共享账号: 清掉旧缓存, 避免继续用失效 Cookie
        with _watch_kook_lock:
            _watch_kook_cookies.pop(session, None)
        _watch_log("入房响应没有账号信封 session=%s" % session)
        return False
    try:
        cookies = watch_relay.open_wire("host|%s|%s" % (session, nonce), envelope)
    except Exception as e:
        _watch_log("账号信封解开失败 session=%s err=%s" % (session, e))
        return False
    if isinstance(cookies, dict) and isinstance(cookies.get("qq"), dict):
        try:
            if qq.sync_if_newer(cookies["qq"]):
                _watch_log("已将房间较新的同账号 QQ Cookie 同步至本机 session=%s" % session)
        except Exception:
            pass
    with _watch_kook_lock:
        _watch_kook_cookies[session] = {
            "code": "",
            "roomId": str(payload.get("roomId") or ""),
            "cookies": cookies,
        }
    _watch_log("已缓存房主账号 session=%s platforms=%s" % (session, ",".join(sorted(cookies)) or "-"))
    return True


def _kook_push_cookies_bg(sid, code, room_id, relay_url, merged_cookies):
    """后台把续期后的房间 Cookie 写回 KOOK 持久房(静默失败, 不阻塞播放)."""
    if not (sid and code and room_id and isinstance(merged_cookies, dict) and merged_cookies):
        return

    def _run():
        try:
            nonce = secrets.token_urlsafe(16)
            envelope = watch_relay.seal_wire("upload|%s|%s" % (room_id, nonce), merged_cookies)
            status, data = _relay_json_request(
                "POST",
                "/w/%s/api/watch/cookie" % code,
                {"session": sid, "cookieEnvelope": envelope, "cookieNonce": nonce, "merge": True},
                timeout=10,
                relay_url=relay_url or None,
            )
            if status == 200 and isinstance(data, dict) and data.get("ok"):
                _watch_log("已回写续期后的 QQ Cookie 到持久房 room=%s" % room_id)
        except Exception as e:
            _watch_log("回写续期 Cookie 失败 room=%s err=%s" % (room_id, e))

    threading.Thread(target=_run, name="watch-qq-cookie-sync", daemon=True).start()


def _on_watch_qq_cookie_refreshed(sid, updated_qq):
    """一起看房间内 QQ Cookie 续期成功: 更新内存缓存、回写持久房, 若与本机同账号且更新则同步本机."""
    if not sid or not isinstance(updated_qq, dict) or not updated_qq:
        return
    push_args = None
    with _watch_kook_lock:
        rec = _watch_kook_cookies.get(str(sid))
        if isinstance(rec, dict):
            cookies = dict(rec.get("cookies") or {})
            cur_qq = cookies.get("qq")
            cur_uin = str(qq._uin_of(cur_qq) or "").lstrip("0") if isinstance(cur_qq, dict) else ""
            new_uin = str(qq._uin_of(updated_qq) or "").lstrip("0")
            cur_ts = qq.cookie_created_ts(cur_qq) if isinstance(cur_qq, dict) else 0
            new_ts = qq.cookie_created_ts(updated_qq)
            if cur_uin and new_uin and cur_uin == new_uin and cur_ts > new_ts > 0:
                return
            cookies["qq"] = dict(updated_qq)
            rec["cookies"] = cookies
            code = str(rec.get("code") or "")
            rid = str(rec.get("roomId") or "")
            rurl = str(rec.get("relayUrl") or "")
            if code and rid:
                push_args = (str(sid), code, rid, rurl, dict(cookies))
    try:
        if qq.sync_if_newer(updated_qq):
            _watch_log("一起看续期后的同账号 QQ Cookie 已同步回本机 session=%s" % sid)
    except Exception:
        pass
    _watch_log("一起看 QQ Cookie 自动续期成功 session=%s" % sid)
    if push_args:
        _kook_push_cookies_bg(*push_args)


def _on_local_qq_cookie_refreshed(updated_qq):
    """本机 QQ Cookie 自动续期后, 同步刷新当前所在一起看房间内同账号的 QQ Cookie."""
    if not isinstance(updated_qq, dict) or not updated_qq:
        return
    my_uin = str(qq._uin_of(updated_qq) or "").lstrip("0")
    if not my_uin:
        return
    pushes = []
    with _watch_kook_lock:
        for sid, rec in list(_watch_kook_cookies.items()):
            if not isinstance(rec, dict):
                continue
            cookies = dict(rec.get("cookies") or {})
            cur_qq = cookies.get("qq")
            cur_uin = str(qq._uin_of(cur_qq) or "").lstrip("0") if isinstance(cur_qq, dict) else ""
            if cur_uin and cur_uin == my_uin:
                cur_ts = qq.cookie_created_ts(cur_qq) if isinstance(cur_qq, dict) else 0
                new_ts = qq.cookie_created_ts(updated_qq)
                if cur_ts > 0 and new_ts <= cur_ts:
                    continue
                cookies["qq"] = dict(updated_qq)
                rec["cookies"] = cookies
                code = str(rec.get("code") or "")
                rid = str(rec.get("roomId") or "")
                rurl = str(rec.get("relayUrl") or "")
                if code and rid:
                    pushes.append((str(sid), code, rid, rurl, dict(cookies)))
    for args in pushes:
        _kook_push_cookies_bg(*args)


@contextlib.contextmanager
def _use_kook_cookies(sid):
    """为一起看房间的媒体/元数据请求临时注入内存解密的房间 Cookie(仅覆盖房间有提供的平台)."""
    if not sid:
        yield
        return
    with _watch_kook_lock:
        rec = _watch_kook_cookies.get(str(sid))
        cookies = dict(rec.get("cookies") or {}) if isinstance(rec, dict) else {}
    if not cookies:
        yield
        return
    mod_map = {"bilibili": bilibili, "netease": netease, "qq": qq, "douyin": douyin, "douyu": douyu}
    with contextlib.ExitStack() as stack:
        for plat, ck in cookies.items():
            mod = mod_map.get(plat)
            if mod and isinstance(ck, dict) and ck:
                if plat == "qq":
                    stack.enter_context(qq.use_cookie(
                        ck, on_update=lambda u, _s=str(sid): _on_watch_qq_cookie_refreshed(_s, u)))
                else:
                    stack.enter_context(mod.use_cookie(ck))
        yield


def _kook_clear_session(sid):
    if not sid:
        return
    with _watch_kook_lock:
        _watch_kook_cookies.pop(str(sid), None)


_relays_lock = threading.Lock()
_relays_state = {
    "loaded": False,
    "version": 0,
    "nodes": [],
    "probes": {},       # node_id -> {"ok": bool, "latencyMs": int|None, "at": float}
}


def _reload_relays():
    ver, nodes = watch_relay.load_local_relays(BUNDLED_RELAYS_FILE, DATA_RELAYS_FILE)
    with _relays_lock:
        _relays_state["loaded"] = True
        _relays_state["version"] = ver
        _relays_state["nodes"] = list(nodes)
    return ver, nodes


def _get_relay_pool():
    with _relays_lock:
        if _relays_state["loaded"]:
            return _relays_state["version"], list(_relays_state["nodes"])
    return _reload_relays()


def _find_relay_node(node_id):
    _, nodes = _get_relay_pool()
    nid = str(node_id or "").strip() or "default"
    for n in nodes:
        if n["id"] == nid:
            return n
    if nid == "default":
        for n in nodes:
            if n.get("enabled", True):
                return n
        if nodes:
            return nodes[0]
    return None


def _is_allowed_relay_origin(scheme, netloc):
    _, nodes = _get_relay_pool()
    for n in nodes:
        p = urllib.parse.urlsplit(n["url"])
        if p.scheme == scheme and p.netloc == netloc:
            return n
    return None


def _latency_status_level(ok, ms):
    if ok is None:
        return "unknown"
    if not ok:
        return "offline"
    if ms is None or ms < 150:
        return "good"
    if ms < 400:
        return "warn"
    return "slow"


def _get_relays_status(probe=False):
    ver, nodes = _get_relay_pool()
    if probe:
        probed = watch_relay.probe_relays(nodes, timeout=2.0)
        now = time.monotonic()
        with _relays_lock:
            for item in probed:
                _relays_state["probes"][item["id"]] = {
                    "ok": bool(item.get("ok")),
                    "latencyMs": item.get("latencyMs"),
                    "at": now,
                }
    with _relays_lock:
        probes = dict(_relays_state["probes"])
    out_nodes = []
    for n in nodes:
        if not n.get("enabled", True):
            continue
        p = probes.get(n["id"])
        ok = p["ok"] if p is not None else None
        ms = p["latencyMs"] if p is not None else None
        # 严格剥离 url/IP, 前端仅展示友好名称、区域、状态颜色与延迟
        out_nodes.append({
            "id": n["id"],
            "name": n["name"],
            "region": n.get("region") or "",
            "ok": ok,
            "latencyMs": ms,
            "status": _latency_status_level(ok, ms),
        })
    return {"ok": True, "version": ver, "nodes": out_nodes}


def _select_register_relay(preferred_node_id=None):
    """在注册/创建房间时选择节点: 指定了 nodeId 时按白名单校验直连该节点, 否则测速选延迟最低节点."""
    _, nodes = _get_relay_pool()
    enabled = [n for n in nodes if n.get("enabled", True)]
    if not enabled:
        raise ValueError("没有可用的中继服务器节点")
    pref = str(preferred_node_id or "").strip()
    if pref and pref != "auto":
        chosen = next((n for n in enabled if n["id"] == pref), None)
        if not chosen:
            raise ValueError("所选服务器节点不可用，请刷新节点列表后重试")
        with _relays_lock:
            probe = _relays_state["probes"].get(chosen["id"])
        return chosen, (probe["latencyMs"] if probe and probe.get("ok") else None)
    if len(enabled) == 1:
        return enabled[0], None
    probed = watch_relay.probe_relays(enabled, timeout=2.0)
    now = time.monotonic()
    with _relays_lock:
        for item in probed:
            _relays_state["probes"][item["id"]] = {
                "ok": bool(item.get("ok")),
                "latencyMs": item.get("latencyMs"),
                "at": now,
            }
    healthy = [n for n in probed if n.get("ok") and isinstance(n.get("latencyMs"), int)]
    if healthy:
        healthy.sort(key=lambda x: x["latencyMs"])
        return healthy[0], healthy[0]["latencyMs"]
    return enabled[0], None


def _relay_json_request(method, path, body=None, timeout=10, relay_url=None):
    target_url = relay_url
    if not target_url:
        node = _find_relay_node("default")
        target_url = node["url"] if node else watch_relay.DEFAULT_RELAY
    parsed, connect = watch_relay.endpoint(target_url)
    conn = connect()
    conn.timeout = timeout
    try:
        hdrs = {}
        payload = None
        if method == "POST":
            payload = json.dumps(body if body is not None else {}).encode("utf-8")
            hdrs["Content-Type"] = "application/json"
        conn.request(method, path, payload, hdrs)
        resp = conn.getresponse()
        raw = resp.read(watch_relay.MAX_BODY)
        try:
            data = json.loads(raw.decode("utf-8", "replace"))
        except Exception:
            data = {"ok": False, "error": "服务器返回异常 (HTTP %s)" % resp.status}
        return resp.status, data if isinstance(data, dict) else {"ok": False, "error": "服务器返回格式无效"}
    finally:
        conn.close()


def _kook_fetch_and_cache_cookies(code, sid, media_key, room_id="", relay_url=None):
    """从服务器拉取信道加密的房间 Cookie 并仅解密保存在本地内存 RAM."""
    if not code or not sid or not media_key:
        return False
    nonce = secrets.token_urlsafe(16)
    try:
        status, data = _relay_json_request(
            "POST",
            "/w/%s/api/watch/cookie-grant" % code,
            {"session": sid, "mediaKey": media_key, "nonce": nonce},
            timeout=8,
            relay_url=relay_url,
        )
    except Exception:
        return False
    if status != 200 or not data.get("ok"):
        return False
    cookies = {}
    env = data.get("cookieEnvelope") or ""
    if env:
        try:
            ctx = "grant|%s|%s|%s|%s" % (code, sid, media_key, nonce)
            cookies = watch_relay.open_wire(ctx, env)
        except Exception:
            cookies = {}
    push_cookies = None
    if isinstance(cookies, dict) and isinstance(cookies.get("qq"), dict):
        qq_ck = cookies["qq"]
        try:
            if qq.sync_if_newer(qq_ck):
                _watch_log("已将持久房较新的同账号 QQ Cookie 同步至本机 sid=%s" % sid)
        except Exception:
            pass
        try:
            local_qq = qq.local_cookie_snapshot()
        except Exception:
            local_qq = {}
        if local_qq:
            room_uin = str(qq._uin_of(qq_ck) or "").lstrip("0")
            loc_uin = str(qq._uin_of(local_qq) or "").lstrip("0")
            if room_uin and loc_uin and room_uin == loc_uin:
                if qq.cookie_created_ts(local_qq) > qq.cookie_created_ts(qq_ck):
                    cookies = dict(cookies)
                    cookies["qq"] = dict(local_qq)
                    push_cookies = dict(cookies)
    with _watch_kook_lock:
        _watch_kook_cookies[str(sid)] = {
            "code": str(code),
            "roomId": str(room_id or ""),
            "relayUrl": str(relay_url or ""),
            "cookies": cookies if isinstance(cookies, dict) else {},
        }
    _watch_log("持久房间账号缓存 sid=%s platforms=%s"
               % (sid, ",".join(sorted(cookies)) if isinstance(cookies, dict) else "-"))
    if push_cookies:
        _kook_push_cookies_bg(str(sid), str(code), str(room_id or ""), str(relay_url or ""), push_cookies)
    if isinstance(cookies, dict) and isinstance(cookies.get("qq"), dict):
        qq_ck = cookies["qq"]
        if qq.can_refresh(qq_ck) and qq._needs_proactive_refresh(qq_ck):
            server_may_refresh = watch_relay._qq_needs_refresh(qq_ck)
            orig_ts = qq.cookie_created_ts(qq_ck)

            def _bg_refresh(_sid=str(sid), _wait=server_may_refresh, _orig_ts=orig_ts):
                try:
                    if _wait:
                        time.sleep(6.0)
                        with _watch_kook_lock:
                            cur_rec = _watch_kook_cookies.get(_sid)
                            cur_qq = (cur_rec.get("cookies") or {}).get("qq") if isinstance(cur_rec, dict) else None
                        if isinstance(cur_qq, dict):
                            if qq.cookie_created_ts(cur_qq) > _orig_ts or not qq._needs_proactive_refresh(cur_qq):
                                return
                    with _use_kook_cookies(_sid):
                        qq.maybe_auto_refresh(force=False)
                except Exception:
                    pass

            threading.Thread(target=_bg_refresh, name="watch-qq-proactive", daemon=True).start()
    return bool(cookies)


def _kook_confirmed_cookies(response, uploaded):
    # 老版中继只返回 hasCookie，且会过滤斗鱼。不能把本机上传列表当作服务端保存结果。
    platforms = response.get("platforms")
    if not isinstance(platforms, list):
        platforms = [k for k in uploaded if k != "douyu"] if response.get("hasCookie") else []
    saved = {k: v for k, v in uploaded.items() if k in platforms}
    response["platforms"] = list(saved)
    if "douyu" in uploaded and "douyu" not in saved:
        response["cookieWarning"] = "服务器未确认保存斗鱼登录信息，请更新房间服务器后重新同步"
    return saved


def _kook_sync_cookies_to_room(code, sid, room_id, relay_url=None):
    """将当前客户端已登录的平台 Cookie 信道加密后上传至 KOOK 持久房间.

    上传前按"仅 VIP 升级 / 原 Cookie 失效才替换"筛选, 避免把房间里的会员账号
    覆盖成普通账号, 也避免斗鱼/抖音这类身份型 Cookie 被随意换掉。
    """
    cookies = _collect_shareable_cookies()
    if not cookies:
        return 400, {"ok": False, "error": "本机尚未登录任何平台账号（如哔哩哔哩/网易云等），无法同步 Cookie"}
    prev_meta = _watch_cookie_meta_load().get(str(room_id or "")) or {}
    cookies, meta = _select_room_cookies(cookies, prev_meta, room_id)
    if not cookies:
        return 200, {"ok": False, "skipped": True,
                     "error": "本机登录信息没有需要更新的项（仅 VIP 升级或原账号失效时才替换）"}
    nonce = secrets.token_urlsafe(16)
    try:
        envelope = watch_relay.seal_wire("upload|%s|%s" % (room_id, nonce), cookies)
        status, data = _relay_json_request(
            "POST",
            "/w/%s/api/watch/cookie" % code,
            {"session": sid, "cookieEnvelope": envelope, "cookieNonce": nonce},
            timeout=10,
            relay_url=relay_url,
        )
    except (OSError, http.client.HTTPException, ValueError) as e:
        return 502, {"ok": False, "error": "上传 Cookie 失败: %s" % e}
    if status == 200 and data.get("ok"):
        cookies = _kook_confirmed_cookies(data, cookies)
        with _watch_kook_lock:
            _watch_kook_cookies[str(sid)] = {
                "code": str(code),
                "roomId": str(room_id or ""),
                "relayUrl": str(relay_url or ""),
                "cookies": cookies,
            }
        _watch_cookie_meta_save(room_id, meta)
    return status, data


def _watch_start_relay(sid, preferred_node_id=None):
    with WATCH.cond:
        if not sid or sid != WATCH.host_id:
            return {"ok": False, "error": "仅房主可以开启异地邀请"}
        info = WATCH.discovery_info()
        if not info:
            return {"ok": False, "error": "房主连接已中断"}
    _watch_stop_relay(sid)
    httpd = _WatchLanServer(("127.0.0.1", 0), _WatchRelayIngress)
    httpd.watch_bound_ips = ("127.0.0.1",)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    try:
        node, latency_ms = _select_register_relay(preferred_node_id)
        agent = watch_relay.RelayAgent(
            node["url"], httpd.server_address[1], info["roomId"], info["name"], node_id=node["id"])
    except (OSError, http.client.HTTPException, ValueError) as error:
        httpd.shutdown()
        httpd.server_close()
        return {"ok": False, "error": "无法开启异地邀请：" + str(error)}
    with WATCH.cond:
        with _watch_relay_lock:
            if sid == WATCH.host_id:
                _watch_relays[sid] = (httpd, agent)
                return {
                    "ok": True,
                    "relayUrl": agent.opaque_url,
                    "nodeId": node["id"],
                    "nodeName": node["name"],
                    "latencyMs": latency_ms,
                }
    httpd.shutdown()
    httpd.server_close()
    threading.Thread(target=agent.close, daemon=True).start()
    return {"ok": False, "error": "房间已关闭"}


def _watch_lan_beacon():
    while True:
        with _watch_lan_lock:
            endpoint = _watch_lan_servers[0].server_address if _watch_lan_servers else None
        if endpoint:
            info = WATCH.discovery_info()
            if info:
                try:
                    discovery.watch_beacon(dict(info, port=endpoint[1]), endpoint[0])
                except OSError:
                    pass
        time.sleep(discovery.BEACON_EVERY)


def _fetch_node_directory(node):
    parsed, connect = watch_relay.endpoint(node["url"])
    connection = connect()
    connection.timeout = 3
    try:
        connection.request("GET", "/rooms")
        response = connection.getresponse()
        if response.status != 200:
            raise ValueError("HTTP %s" % response.status)
        rooms = json.loads(response.read(watch_relay.MAX_BODY)).get("rooms", [])
        out_rooms = []
        for room in rooms[:64]:
            if not (isinstance(room, dict) and
                    re.fullmatch(r"[A-Za-z0-9_-]{32}", str(room.get("code", ""))) and
                    re.fullmatch(r"[A-Za-z0-9_-]{8,32}", str(room.get("roomId", "")))):
                continue
            item = {
                "roomId": room["roomId"],
                "name": room.get("name") or ("持久房间" if room.get("persistent") else "房主"),
                "base": "relay://%s/%s" % (node["id"], room["code"]),
                "nodeId": node["id"],
                "nodeName": node["name"],
                "source": "server",
                "persistent": bool(room.get("persistent")),
                "roomType": room.get("roomType") or ("kook" if room.get("persistent") else "instant"),
            }
            if room.get("title"):
                item["title"] = str(room["title"])[:100]
            if room.get("persistent"):
                item["onlineCount"] = int(room.get("onlineCount") or 0)
                item["memberCount"] = int(room.get("memberCount") or item["onlineCount"] or 0)
                item["memberLimit"] = int(room.get("memberLimit") or 20)
                item["mediaMode"] = str(room.get("mediaMode") or "all")
                item["hasPassword"] = bool(room.get("hasPassword"))
                item["hasCookie"] = bool(room.get("hasCookie"))
                otag = str(room.get("ownerTag") or "")
                item["savedAccess"] = _kook_has_saved_access(room["roomId"], otag)
                my_tag = _device_kook_owner_tag()
                if otag and my_tag and hmac.compare_digest(otag, my_tag):
                    item["isOwner"] = True
            out_rooms.append(item)
        return True, out_rooms
    except (OSError, http.client.HTTPException, ValueError, AttributeError, TypeError):
        return False, []
    finally:
        connection.close()


def _watch_directory(source):
    if source == "lan":
        return {"ok": True, "rooms": [dict(room, source="lan") for room in discovery.watch_rooms()]}
    _, nodes = _get_relay_pool()
    enabled = [n for n in nodes if n.get("enabled", True)]
    if not enabled:
        return {"ok": False, "error": "房间服务器未配置"}
    if len(enabled) == 1:
        ok, rooms = _fetch_node_directory(enabled[0])
        return {"ok": True, "rooms": rooms} if ok else {"ok": False, "error": "房间服务器未连接"}
    any_ok = False
    merged = []
    seen = set()
    with ThreadPoolExecutor(max_workers=min(8, len(enabled))) as pool:
        futs = [pool.submit(_fetch_node_directory, n) for n in enabled]
        for fut in futs:
            try:
                ok, rooms = fut.result(timeout=4.0)
            except Exception:
                ok, rooms = False, []
            if ok:
                any_ok = True
                for item in rooms:
                    key = (item["nodeId"], item["base"])
                    if key not in seen:
                        seen.add(key)
                        merged.append(item)
    if not any_ok:
        return {"ok": False, "error": "房间服务器未连接"}
    return {"ok": True, "rooms": merged}


def _watch_public_id(sid, create=False):
    with _watch_sessions_lock:
        found = next((key for key, value in _watch_sessions.items() if value == sid), None)
        if create and sid and not found:
            found = secrets.token_urlsafe(18)
            _watch_sessions[found] = sid
        return found


def _watch_private_id(public_id):
    with _watch_sessions_lock:
        return _watch_sessions.get(public_id or "")


def _watch_grant(sid):
    return WATCH.media_grant(_watch_private_id(sid))


def _watch_media_allowed(sid, key):
    with _watch_sessions_lock:
        return _watch_media_keys.get((sid, key), 0) > time.time()


def _watch_public_media_key(sid, key):
    with _watch_sessions_lock:
        _watch_media_keys[(sid, key)] = time.time() + 3600
        for item, exp in list(_watch_media_keys.items()):
            if exp <= time.time():
                del _watch_media_keys[item]


def _watch_ensure_lan(ips=None):
    global _watch_lan_beacon_started
    if not WATCH.room:
        return []
    with _watch_lan_lock:
        if _watch_lan_servers:
            httpd = _watch_lan_servers[0]
            old_ip, old_port = httpd.server_address
            if ips is None or old_ip in ips:
                return ["http://%s:%d" % (old_ip, old_port)]
            httpd.shutdown()
            httpd.server_close()
            _watch_lan_servers.clear()
        for ip in _room_lan_ips() if ips is None else ips:
            for port in list(range(8820, 8830)) + [0]:
                try:
                    httpd = _WatchLanServer((ip, port), Handler)
                except OSError:
                    continue
                httpd.watch_bound_ips = (ip,)
                _watch_lan_servers.append(httpd)
                threading.Thread(target=httpd.serve_forever, daemon=True).start()
                if not _watch_lan_beacon_started:
                    _watch_lan_beacon_started = True
                    threading.Thread(target=_watch_lan_beacon, daemon=True).start()
                return ["http://%s:%d" % (ip, httpd.server_address[1])]
        return []


def _watch_native_lan_ips(values):
    addresses = []
    for value in values[:8]:
        try:
            ip = ipaddress.IPv4Address(value) if isinstance(value, str) else None
        except ipaddress.AddressValueError:
            continue
        if ip and any(ip in network for network in _ROOM_RFC1918) and str(ip) not in addresses:
            addresses.append(str(ip))
    return addresses


def _watch_proxy(g, headers):
    sid = g("watch_session")
    key = g("watch_key")
    if key and not _watch_media_allowed(sid, key):
        return 403, {"error": "媒体授权无效或已过期"}
    sid = _watch_private_id(sid)
    song = WATCH.media_song(sid, g("source"), g("id"), g("cid"))
    if not song:
        return 403, {"error": "资源不属于当前一起看房间"}
    src = SRC.get(g("source"))
    if not src:
        return 400, {"error": "该资源不支持一起看"}
    try:
        # 本调用始终运行在提供解析的房主进程, 因此 src 使用房主自己的 Cookie。
        if g("kind") == "audio":
            info = _call_get_stream(src, song, quality=g("quality") or None)
        else:
            info = src.get_video(song, qn=g("qn") or 127)
    except Exception as exc:
        return 502, {"error": str(exc)}
    if not isinstance(info, dict) or info.get("error") or not info.get("url"):
        return 502, info if isinstance(info, dict) else {"error": "无可用视频流"}
    headers.update(dict(info.get("headers") or {}))
    headers.setdefault("User-Agent", UA)
    urls = [info["url"]] + [u for u in (info.get("segments") or []) if u != info["url"]]
    backups = [u for u in (info.get("backup_urls") or [])
               if isinstance(u, str) and urllib.parse.urlparse(u).scheme in ("http", "https")]
    if any(urllib.parse.urlparse(u).scheme not in ("http", "https") for u in urls):
        return 502, {"error": "上游地址无效"}
    return 200, {"url": info["url"], "segments": urls, "backup_urls": backups, "headers": headers}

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


def _sanitize_search_history(items):
    if not isinstance(items, list):
        return []
    out, seen = [], set()
    for it in items:
        if not isinstance(it, dict):
            continue
        kw = str(it.get("kw") or "").strip()[:120]
        if not kw:
            continue
        src = str(it.get("source") or "").strip().lower()
        if src and src not in _QUEUE_SOURCES:
            src = ""
        key = (kw, src)
        if key in seen:
            continue
        seen.add(key)
        ts = it.get("ts")
        ts = int(ts) if isinstance(ts, (int, float)) and not isinstance(ts, bool) else int(time.time() * 1000)
        out.append({"kw": kw, "source": src, "ts": ts})
        if len(out) >= _MAX_SEARCH_HISTORY:
            break
    return out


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


def _is_number(v):
    """int/float 且排除 bool(Python 里 isinstance(True, int) 为 True)."""
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def _validate_queue(obj):
    """校验 POST /api/queue 请求体. 合法返回 None, 非法返回 "<字段>:<原因码>".
    只做校验、不改数据; 未知字段(如 vip)原样保留, 不做白名单裁剪."""
    songs = obj.get("songs")
    if not isinstance(songs, list):
        return "songs:songs_not_array"
    if len(songs) > _MAX_QUEUE_SONGS:
        return "songs:songs_too_many"
    for i, s in enumerate(songs):
        if not isinstance(s, dict):
            return "song[%d]:song_not_object" % i
        src = s.get("source")
        if not isinstance(src, str) or src not in _QUEUE_SOURCES:
            return "song[%d].source:song_source" % i
        sid = s.get("id")
        if isinstance(sid, bool) or not isinstance(sid, (str, int)):
            return "song[%d].id:song_id" % i
        sid = str(sid)
        if not sid or len(sid) > _MAX_SONG_ID_LEN:
            return "song[%d].id:song_id" % i
        if "extra" in s and s["extra"] is not None:
            ex = s["extra"]
            if isinstance(ex, bool) or not isinstance(ex, dict):
                return "song[%d].extra:song_extra" % i
        for k in ("title", "artist", "cover"):
            if k in s and not isinstance(s[k], str):
                return "song[%d].%s:song_field_type" % (i, k)
        if "duration" in s:
            d = s["duration"]
            if not _is_number(d) or d < 0:
                return "song[%d].duration:song_field_type" % i
        if "file" in s:
            f = s["file"]
            if not isinstance(f, str):
                return "song[%d].file:song_field_type" % i
            # 与 _local_file 的 basename 口径一致, 拒绝路径穿越
            if os.path.basename(f) != f:
                return "song[%d].file:song_file_path" % i
    idx = obj.get("index", -1)
    if isinstance(idx, bool) or not isinstance(idx, int):
        return "index:index_type"
    if not songs:
        if idx != -1:
            return "index:index_on_empty_queue" if idx > -1 else "index:index_range"
    if idx < -1 or idx > len(songs) - 1:
        return "index:index_range"
    return None


FONT_FAMILIES = ("Microsoft YaHei", "Microsoft YaHei UI", "SimHei", "SimSun",
                 "KaiTi", "DengXian", "PingFang SC", "Segoe UI", "Arial", "Consolas")


def _validate_proxy(v):
    """代理配置: 只接受 http/https 代理地址(本机回环不受代理影响)."""
    if not isinstance(v, dict):
        return "proxy:proxy_shape"
    if v.get("mode") not in ("system", "none", "custom"):
        return "proxy:proxy_mode"
    for key in ("http", "https"):
        s = v.get(key, "")
        if s is None:
            s = ""
        if not isinstance(s, str) or len(s) > 300:
            return "proxy:%s_length" % key
        s = s.strip()
        if s:
            u = urllib.parse.urlparse(s)
            if u.scheme not in ("http", "https") or not u.hostname or " " in s:
                return "proxy:%s_url" % key
    if v.get("mode") == "custom" and not (v.get("http") or "").strip():
        return "proxy:proxy_missing"
    return None


def _normalize_proxy_out(v):
    if not isinstance(v, dict):
        return {"mode": "system", "http": "", "https": ""}
    mode = v.get("mode") if v.get("mode") in ("system", "none", "custom") else "system"
    return {
        "mode": mode,
        "http": str(v.get("http") or "").strip(),
        "https": str(v.get("https") or "").strip(),
    }


def _proxy_error_text(err):
    mapping = {
        "proxy:proxy_missing": "自定义代理须填写 HTTP 代理地址",
        "proxy:http_url": "HTTP 代理地址格式无效（例：http://127.0.0.1:7890）",
        "proxy:https_url": "HTTPS 代理地址格式无效（例：http://127.0.0.1:7890）",
        "proxy:http_length": "HTTP 代理地址过长",
        "proxy:https_length": "HTTPS 代理地址过长",
        "proxy:proxy_mode": "代理模式无效",
    }
    return mapping.get(err, "代理配置无效: " + str(err))


def _validate_github_accel(v):
    """GitHub 加速配置: mode ∈ {auto, cn, direct, custom}, 可选自定义加速前缀."""
    if not isinstance(v, dict):
        return "githubAccel:shape"
    mode = v.get("mode")
    if mode not in updater.GITHUB_ACCEL_MODES:
        return "githubAccel:mode"
    s = v.get("mirror", "")
    if s is None:
        s = ""
    if not isinstance(s, str) or len(s) > 300:
        return "githubAccel:mirror_length"
    s = s.strip()
    if s:
        u = urllib.parse.urlparse(s if "://" in s else ("https://" + s))
        if u.scheme not in ("http", "https") or not u.hostname or " " in s:
            return "githubAccel:mirror_url"
    if mode == "custom" and not s:
        return "githubAccel:mirror_missing"
    return None


def _normalize_github_accel_out(v):
    return updater.normalize_github_accel(v)


def _github_accel_error_text(err):
    mapping = {
        "githubAccel:mirror_missing": "自定义 GitHub 加速须填写加速地址前缀",
        "githubAccel:mirror_url": "GitHub 加速地址格式无效（例：https://gh-proxy.org/）",
        "githubAccel:mirror_length": "GitHub 加速地址过长",
        "githubAccel:mode": "GitHub 加速模式无效",
    }
    return mapping.get(err, "GitHub 加速配置无效: " + str(err))


def _validate_font(v):
    if not isinstance(v, dict):
        return "font:font_shape"
    for key in ("ui_family", "lyrics_family"):
        s = v.get(key)
        if not isinstance(s, str) or not s.strip() or len(s.strip()) > 60:
            return "font:%s_length" % key
        if any(c in s for c in "\"'{};<>\\\n\r"):
            return "font:%s_chars" % key
        if key == "lyrics_family" and len(s.strip()) >= 32:  # LOGFONT.lfFaceName
            return "font:%s_length" % key
    scale = v.get("ui_scale")
    if not _is_number(scale) or not 0.8 <= scale <= 1.5:
        return "font:ui_scale_range"
    size = v.get("lyrics_size")
    if isinstance(size, bool) or not isinstance(size, int) or not 16 <= size <= 72:
        return "font:lyrics_size_range"
    return None


def _validate_skin(v):
    """校验皮肤元数据；媒体本体通过 /api/skin 原始二进制接口上传。"""
    if not isinstance(v, dict):
        return "skin:skin_shape"
    if "enabled" in v and not isinstance(v.get("enabled"), bool):
        return "skin:skin_enabled"
    typ = v.get("type", "")
    if typ not in ("", "image", "video"):
        return "skin:skin_type"
    fit = v.get("fit", "cover")
    if fit not in ("fill", "contain", "cover"):
        return "skin:skin_fit"
    name = v.get("name", "")
    if not isinstance(name, str) or len(name) > 180:
        return "skin:skin_name"
    data = v.get("data", "")
    if not isinstance(data, str) or len(data) > 512:
        # 旧版 Data URL 仍允许在 16MB JSON 上限内使用，避免拒绝升级前的设置。
        if not (isinstance(data, str) and len(data) <= 16 * 1024 * 1024):
            return "skin:skin_data"
    if data:
        if data.startswith("/skin"):
            parsed = None
            try:
                parsed = urllib.parse.urlparse(data)
                stored = (urllib.parse.parse_qs(parsed.query).get("name") or [""])[0]
            except Exception:
                stored = ""
            if (not parsed or parsed.scheme or parsed.netloc or parsed.fragment or
                    parsed.path != "/skin" or
                    not stored or
                    os.path.basename(stored) != stored):
                return "skin:skin_path"
        elif not re.match(r"^data:(?:image|video)/[a-z0-9.+-]+(?:;[^,]*)?,", data, re.I):
            return "skin:skin_data"
    url = v.get("url", "")
    if not isinstance(url, str) or len(url) > 512:
        return "skin:skin_url"
    if url:
        try:
            parsed_url = urllib.parse.urlparse(url)
            stored = (urllib.parse.parse_qs(parsed_url.query).get("name") or [""])[0]
        except Exception:
            stored = ""
            parsed_url = None
        if (not parsed_url or parsed_url.scheme or parsed_url.netloc or
                parsed_url.fragment or
                parsed_url.path != "/skin" or
                os.path.basename(stored) != stored or not stored):
            return "skin:skin_url"
    size = v.get("size", 0)
    if isinstance(size, bool) or not isinstance(size, (int, float)) or size < 0 or size > SKIN_MAX:
        return "skin:skin_size"
    return None


_APPEARANCE_STYLES = ("classic", "classic-light", "capsule-light")
_AUDIO_QUALITIES = ("standard", "higher", "exhigh", "lossless", "hires")
_audio_quality = "exhigh"


def _normalize_appearance(v):
    """已移除黑色胶囊玻璃(capsule)及独立白色玻璃(glass-light); 历史配置自动迁移."""
    if v == "glass-light":
        return "capsule-light"
    return v if v in _APPEARANCE_STYLES else "classic"


def _normalize_audio_quality(v):
    s = str(v or "").strip().lower()
    return s if s in _AUDIO_QUALITIES else "exhigh"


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


def _validate_window_size(ws):
    if not isinstance(ws, dict):
        return "windowSize:invalid_type"
    if "preset" in ws:
        preset = ws["preset"]
        if not isinstance(preset, str) or preset not in _WINDOW_SIZE_PRESETS:
            return "windowSize:invalid_preset"
    if "width" in ws:
        w = ws["width"]
        if isinstance(w, bool) or not isinstance(w, int) or not (_WINDOW_MIN_W <= w <= _WINDOW_MAX_W):
            return "windowSize:invalid_width"
    if "height" in ws:
        h = ws["height"]
        if isinstance(h, bool) or not isinstance(h, int) or not (_WINDOW_MIN_H <= h <= _WINDOW_MAX_H):
            return "windowSize:invalid_height"
    return None


def _validate_settings(obj):
    """校验 POST /api/settings 请求体(JSON 对象已由 _json_body 保证).
    合法返回 None, 非法返回 "<字段>:<原因码>"; 未知字段原样保留."""
    if "proxy" in obj:
        err = _validate_proxy(obj["proxy"])
        if err:
            return err
    if "githubAccel" in obj:
        err = _validate_github_accel(obj["githubAccel"])
        if err:
            return err
    if "font" in obj:
        err = _validate_font(obj["font"])
        if err:
            return err
    if "skin" in obj:
        err = _validate_skin(obj["skin"])
        if err:
            return err
    if "appearance" in obj and obj["appearance"] not in _APPEARANCE_STYLES and obj["appearance"] not in ("capsule", "glass-light"):
        return "appearance:invalid_style"
    if "windowSize" in obj:
        err = _validate_window_size(obj["windowSize"])
        if err:
            return err
    if "audioQuality" in obj and str(obj["audioQuality"] or "").strip().lower() not in _AUDIO_QUALITIES:
        return "audioQuality:invalid_value"
    if "biliAnonymous" in obj and not isinstance(obj["biliAnonymous"], bool):
        return "biliAnonymous:invalid_type"
    if "biliFeedCols" in obj:
        cols = obj["biliFeedCols"]
        if isinstance(cols, bool) or not isinstance(cols, int) or cols not in (1, 2, 3, 4, 5):
            return "biliFeedCols:invalid_value"
    if "volume" in obj:
        v = obj["volume"]
        if not _is_number(v):
            return "volume:volume_type"
        if not 0 <= v <= 1:
            return "volume:volume_range"
    if "rate" in obj:
        v = obj["rate"]
        if not _is_number(v):
            return "rate:rate_type"
        if not 0.5 <= v <= 2:
            return "rate:rate_range"
    if "qn" in obj:
        v = obj["qn"]
        if isinstance(v, bool) or not isinstance(v, int):
            return "qn:qn_type"
        if v < 16:
            return "qn:qn_range"
    if "pos" in obj and obj["pos"] is not None:
        p = obj["pos"]
        if not isinstance(p, dict):
            return "pos:pos_shape"
        if "key" in p:
            k = p["key"]
            if not isinstance(k, str) or not k:
                return "pos:pos_key"
        if "time" in p:
            t = p["time"]
            if not _is_number(t) or t < 0:
                return "pos:pos_time"
    return None


def _validate_pl_name(raw):
    """歌单名: 非 str(且非 None) = 类型违规(HTTP 400); str 但空白 = 既有业务错误(200), 保持不变.
    返回 (name, http_status, error); http_status 为 None 表示合法."""
    if raw is None:
        return "", None, None
    if not isinstance(raw, str):
        return None, 400, "name:name_type"
    name = raw.strip()
    if not name:
        return "", None, None
    if len(name) > _MAX_PL_NAME_LEN:
        return None, 400, "name:name_type"
    return name, None, None


def _pl_id_ok(raw):
    """歌单 id: 缺失保持既有语义(查不到歌单), 传了非 str 则类型违规."""
    return raw is None or isinstance(raw, str)


def _validate_icon(raw):
    """seticon 的 icon: 缺失/None 视为清空; 非空必须是 http:/https:/data:image/ 开头."""
    if raw is None:
        return "", None, None
    if not isinstance(raw, str):
        return None, 400, "icon:icon_type"
    if raw and not raw.startswith(("http:", "https:", "data:image/")):
        return None, 400, "icon:icon_type"
    return raw, None, None


# ---------- 下载管理器 ----------
_dl_lock = threading.Lock()
_dl_state = {}          # task_id -> task dict
_dl_queue = []          # 待执行 task_id
_dl_worker = None
_SAFE = lambda x: re.sub(r'[\\/:*?"<>|]', "_", x).strip() or "song"
_DL_KEEP = ("pending", "downloading", "error", "cancelled")  # 需要写盘的任务状态


class _Cancelled(Exception):
    pass


def _dl_load():
    try:
        with open(DL_FILE, "r", encoding="utf-8") as f:
            d = json.load(f)
        if isinstance(d, list):
            return d
    except Exception:
        pass
    return []


def _dl_save(items):
    """写下载索引; 读、修改与写入全过程由调用方持有 _dl_lock."""
    os.makedirs(DL_DIR, exist_ok=True)
    tmp = DL_FILE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(items, f, ensure_ascii=False)
    os.replace(tmp, DL_FILE)


def _dl_persist():
    """把未完成的任务写盘, 重启后可续传/重试. 调用方需持有 _dl_lock."""
    os.makedirs(DL_DIR, exist_ok=True)
    keep = [dict(t) for t in _dl_state.values() if t.get("status") in _DL_KEEP]
    tmp = DL_TASKS_FILE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(keep, f, ensure_ascii=False)
    os.replace(tmp, DL_TASKS_FILE)


def _dl_set(t, **kw):
    with _dl_lock:
        t.update(kw)
        _dl_persist()


def _dl_kick():
    """确保工作线程在运行. 调用方需持有 _dl_lock."""
    global _dl_worker
    if _dl_worker is None or not _dl_worker.is_alive():
        _dl_worker = threading.Thread(target=_dl_run, daemon=True)
        try:
            _dl_worker.start()
        except Exception:
            _dl_worker = None
            raise


def _dl_unique_name(title, artist, ext):
    base = "%s - %s" % (_SAFE(title), _SAFE(artist)) if artist else _SAFE(title)
    name = base + ext
    n = 1
    while os.path.exists(os.path.join(DL_DIR, name)):
        name = "%s (%d)%s" % (base, n, ext)
        n += 1
    return name


def _sniff_ext(head):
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


def _dl_drop_part(t):
    """清理分片与进度. 调用方需持有 _dl_lock."""
    if t.get("part"):
        try:
            os.remove(os.path.join(DL_DIR, t["part"]))
        except FileNotFoundError:
            pass
    t.update(part="", received=0)


def _dl_run():
    """后台工作线程: 串行下载队列中的任务."""
    global _dl_worker
    worker = threading.current_thread()
    try:
        while True:
            with _dl_lock:
                if not _dl_queue:
                    return
                tid = _dl_queue.pop(0)
                t = _dl_state.get(tid)
                if not t or t.get("status") != "pending":
                    continue
                t.update(status="downloading", error="")
                t.pop("cancel", None)
            try:
                with _dl_lock:
                    _dl_persist()
                _dl_fetch(t)
            except Exception as e:
                with _dl_lock:
                    if isinstance(e, _Cancelled) or t.get("cancel"):
                        error = ""
                        try:
                            _dl_drop_part(t)
                        except OSError as cleanup_error:
                            error = "残片清理失败: %s" % cleanup_error
                        t.update(status="cancelled", size=0, error=error)
                    else:
                        # 保留 .part, 重试时按已收字节续传
                        t.update(status="error", error=str(e))
                    try:
                        _dl_persist()
                    except OSError as persist_error:
                        t["error"] = (t.get("error") + "; " if t.get("error") else "") + \
                            "任务状态保存失败: %s" % persist_error
    finally:
        with _dl_lock:
            if _dl_worker is worker:
                _dl_worker = None
                if _dl_queue:
                    _dl_kick()


def _dl_validator(t):
    """续传用的实体校验器: 优先强 ETag, 其次 Last-Modified; 都没有则不可安全续传."""
    etag = (t.get("etag") or "").strip()
    if etag and not etag.lower().startswith("w/"):
        return etag
    return (t.get("last_modified") or "").strip() or None


def _dl_fetch(t):
    """下载单个任务: 写 .part(Range 续传+实体校验) -> 校验 -> 原子改名为最终文件."""
    if t.get("cancel"):
        raise _Cancelled()
    src = SRC.get(t["source"])
    if not src:
        raise RuntimeError("未知音源")
    info = _call_get_stream(src, {"id": t["id"], "extra": t.get("extra") or {}}, quality=t.get("quality") or None)
    if t.get("cancel"):
        raise _Cancelled()
    if "error" in info or not info.get("url"):
        raise RuntimeError((info or {}).get("error") or "无法获取播放地址")
    headers = dict(info.get("headers") or {})
    headers.setdefault("User-Agent", UA)
    os.makedirs(DL_DIR, exist_ok=True)
    part = t.get("part") or (hashlib.md5(t["task_id"].encode("utf-8")).hexdigest()[:16] + ".part")
    pp = os.path.join(DL_DIR, part)
    have = os.path.getsize(pp) if os.path.isfile(pp) else 0
    validator = _dl_validator(t)
    if have and not validator:
        # 旧任务没有实体标识, 无法确认 .part 属于同一资源, 从头下载
        have = 0
        with _dl_lock:
            _dl_drop_part(t)
    resp = None
    for _attempt in range(2):
        hdrs = dict(headers)
        if have:
            hdrs["Range"] = "bytes=%d-" % have
            hdrs["If-Range"] = validator
        try:
            resp = urllib.request.urlopen(urllib.request.Request(info["url"], headers=hdrs),
                                          timeout=30)
        except urllib.error.HTTPError as e:
            if e.code != 416 or not have:
                raise
            resp = None  # 416: .part 已不匹配上游, 丢弃后从头下载
        if resp is not None:
            code = resp.getcode()
            m = re.match(r"bytes (\d+)-(\d+)/(\d+)$",
                         (resp.headers.get("Content-Range") or "").strip())
            bad = False
            if have:
                if code != 206 or not m:
                    bad = True  # 上游忽略 Range/实体已变: 全量响应不能追加到旧分片
                else:
                    r_start, r_end, r_total = (int(x) for x in m.groups())
                    if r_start != have or r_end < r_start or r_end + 1 > r_total:
                        bad = True  # 响应范围与本地分片不一致
                    elif t.get("size") and r_total != t["size"]:
                        bad = True  # 总长度与已记录任务不一致
            if not bad:
                break
            resp.close()
            resp = None
        have = 0
        with _dl_lock:
            _dl_drop_part(t)
    if resp is None:
        raise RuntimeError("续传校验失败")
    with resp:
        if t.get("cancel"):
            raise _Cancelled()
        code = resp.getcode()
        if code != 206:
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
        _dl_set(t, part=part, received=have, size=total,
                etag=(resp.headers.get("ETag") or "").strip(),
                last_modified=(resp.headers.get("Last-Modified") or "").strip())
        last = time.time()
        with open(pp, "ab" if have else "wb") as f:
            while True:
                if t.get("cancel"):
                    raise _Cancelled()
                chunk = resp.read(64 * 1024)
                if t.get("cancel"):
                    raise _Cancelled()
                if not chunk:
                    break
                f.write(chunk)
                t["received"] += len(chunk)
                if time.time() - last > 2:
                    last = time.time()
                    with _dl_lock:
                        _dl_persist()
    got = os.path.getsize(pp)
    if not got:
        raise RuntimeError("下载内容为空")
    if total and got != total:
        raise RuntimeError("下载不完整(%d/%d 字节), 可点重试续传" % (got, total))
    with open(pp, "rb") as f:
        ext = _sniff_ext(f.read(16))
    if not ext:
        with _dl_lock:
            _dl_drop_part(t)
        raise RuntimeError("下载内容不是可识别的音频格式")
    with _dl_lock:
        if t.get("cancel"):
            raise _Cancelled()
        fname = _dl_unique_name(t["title"], t["artist"], ext)
        fp = os.path.join(DL_DIR, fname)
        done_at = time.time()
        items = _dl_load()
        items.append({
            "id": fname, "file": fname, "title": t["title"], "artist": t["artist"],
            "source": t["source"], "size": got, "time": done_at,
            "quality": info.get("quality") or t.get("quality") or "",
        })
        os.replace(pp, fp)
        try:
            _dl_save(items)
        except OSError:
            os.replace(fp, pp)  # 索引未登记成功, 恢复分片供重试
            raise
        t.update(status="done", file=fname, part="", size=got, received=got, done_at=done_at)
        try:
            _dl_persist()
        except OSError as e:
            # 文件和索引已经提交, 状态保存失败不能把成功下载伪标为失败
            t["error"] = "任务状态保存失败: %s" % e


def _dl_enqueue(song, quality=None):
    tid = _song_identity(song.get("source"), song.get("id"), song.get("extra"))
    q = _normalize_audio_quality(quality or _audio_quality) if song.get("source") in ("netease", "qq", "migu") else ""
    with _dl_lock:
        exist = _dl_state.get(tid)
        if exist and exist.get("status") in ("pending", "downloading"):
            _dl_kick()
            return tid
        if exist and exist.get("status") == "error" and (not q or exist.get("quality") == q):
            # 失败任务再次添加 = 重试(保留 .part 续传)
            task = exist
            task.update(status="pending", error="")
        else:
            if exist and exist.get("part"):
                try:
                    _dl_drop_part(exist)
                except OSError:
                    pass
            task = {
                "task_id": tid, "source": song.get("source"), "id": song.get("id"),
                "extra": song.get("extra") or {}, "title": song.get("title") or "",
                "artist": song.get("artist") or "", "quality": q, "status": "pending",
                "received": 0, "size": 0, "part": "", "queued_at": time.time(),
            }
            _dl_state[tid] = task
        _dl_queue.append(tid)
        try:
            _dl_persist()
        except OSError as e:
            task["error"] = "任务状态保存失败: %s" % e
        _dl_kick()
    return tid


def _dl_retry(tid):
    with _dl_lock:
        t = _dl_state.get(tid)
        if not t or t.get("status") not in ("error", "cancelled"):
            return False
        t.update(status="pending", error="")
        _dl_queue.append(tid)
        try:
            _dl_persist()
        except OSError as e:
            t["error"] = "任务状态保存失败: %s" % e
        _dl_kick()
    return True


def _dl_cancel(tid):
    """取消排队/下载中的任务, 删除 .part; 对失败任务则直接丢弃."""
    with _dl_lock:
        t = _dl_state.get(tid)
        if not t:
            return False
        st = t.get("status")
        if st == "downloading":
            t["cancel"] = True  # 工作线程在下一个分块检查后退出并清理
            try:
                _dl_persist()  # 立即落盘取消意图, 防止进程退出后重启"复活"
            except OSError as e:
                t["error"] = "任务状态保存失败: %s" % e
            return True
        if st not in ("pending", "error"):
            return False
        if tid in _dl_queue:
            _dl_queue.remove(tid)
        error = ""
        try:
            _dl_drop_part(t)
        except OSError as e:
            error = "残片清理失败: %s" % e
        t.update(status="cancelled", size=0, error=error)
        try:
            _dl_persist()
        except OSError as e:
            t["error"] = (error + "; " if error else "") + "任务状态保存失败: %s" % e
    return True


def _dl_restore():
    """启动时恢复上次未完成的任务: 排队/下载中的重新排队续传, 失败的保留以便重试."""
    try:
        with open(DL_TASKS_FILE, "r", encoding="utf-8") as f:
            saved = json.load(f)
    except Exception:
        return
    if not isinstance(saved, list):
        return
    with _dl_lock:
        for t in saved:
            if not isinstance(t, dict) or not t.get("task_id"):
                continue
            if t.get("status") == "cancelled":
                continue
            if t.get("cancel"):
                # 上次进程退出前已持久化的取消意图: 不重新排队, 落为终态并清理分片
                t.update(status="cancelled", size=0, error="")
                t.pop("cancel", None)
                if t.get("part"):
                    try:
                        os.remove(os.path.join(DL_DIR, t["part"]))
                    except FileNotFoundError:
                        pass
                    t.update(part="", received=0)
                _dl_state[t["task_id"]] = t
                continue
            t.pop("cancel", None)
            if t.get("status") in ("pending", "downloading"):
                t["status"] = "pending"
                _dl_queue.append(t["task_id"])
            _dl_state[t["task_id"]] = t
        try:
            _dl_persist()
        except OSError as e:
            for t in _dl_state.values():
                t["error"] = "任务状态保存失败: %s" % e
        if _dl_queue:
            _dl_kick()


def _dl_tasks():
    with _dl_lock:
        return sorted((dict(t) for t in _dl_state.values()),
                      key=lambda t: t.get("queued_at", 0), reverse=True)


def _dl_clear_finished():
    with _dl_lock:
        for tid in [k for k, v in _dl_state.items()
                    if v.get("status") in ("done", "error", "cancelled")]:
            t = _dl_state.pop(tid)
            if t.get("part"):
                try:
                    os.remove(os.path.join(DL_DIR, t["part"]))
                except OSError:
                    pass
        _dl_persist()


# ---------- P2P 一起听: 权威房间状态 + 独立 LAN 监听 ----------
ROOM_MAX_MEMBERS = 3
ROOM_PORT_FIRST = 8797
ROOM_PORT_LAST = 8806
ROOM_GRANT_TTL = 600
ROOM_FIREWALL_HINT = ("若局域网设备无法连接，请在 Windows 防火墙中允许 Python 的专用网络入站连接，"
                      "或临时关闭防火墙；本程序不会自动修改防火墙规则。")
_ROOM_PROPOSAL_RE = re.compile(r"^[A-Za-z0-9_.-]{1,32}$")
_ROOM_RFC1918 = tuple(ipaddress.ip_network(x) for x in
                      ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16"))

_room_cond = threading.Condition(threading.RLock())
_room_state = None
_room_stopping = []
_room_beacon_started = False


def _room_beacon_info(room):
    with _room_cond:
        state = room.state if isinstance(room.state, dict) else {}
        song = state.get("song") if isinstance(state.get("song"), dict) else {}
        return {
            "room_id": room.room_id,
            "host_id": room.host_id,
            "epoch": room.epoch,
            "room_port": room.room_port,
            "fallback_urls": list(room.fallback_urls),
            "lan_available": bool(room.lan_available),
            "members": len(room.members),
            "max_members": room.max_members,
            "song": song.get("title") or "",
            "artist": song.get("artist") or "",
            "status": state.get("status") or "idle",
        }


def _room_beacon():
    """房主在线时每 3 秒广播房间 beacon, 供局域网内其他实例直接发现并加入."""
    while True:
        time.sleep(3.0)
        room = _room_state
        if room is None:
            continue
        try:
            discovery.beacon(_room_beacon_info(room))
        except Exception:
            continue


def _room_start_beacon():
    global _room_beacon_started
    if _room_beacon_started:
        return
    _room_beacon_started = True
    # 即使还没创建房间也先监听组播, 这样房主端能收到其他人的 join 请求
    discovery.start()
    threading.Thread(target=_room_beacon, daemon=True).start()


class RoomState:
    def __init__(self, epoch=1):
        self.room_id = secrets.token_urlsafe(12)
        self.host_id = secrets.token_urlsafe(9)
        self.epoch = epoch
        self.room_secret = secrets.token_bytes(32)
        self.max_members = ROOM_MAX_MEMBERS
        self.seq = 0
        self.rev = 0
        self.generation = 0
        self.transport = "http"
        self.state = {}
        self.members = []
        self.chat_tail = []
        self.events = []
        self.proposals = []
        self.proposal_seq = 0
        self.nonces = {}
        self.revoked_nonces = set()
        self.used_ops = {}
        self.rate = {}
        self.slots = []
        self.lan_ips = []
        self.lan_available = False
        self.firewall_hint = ROOM_FIREWALL_HINT
        self.room_port = 0
        self.bound_ips = ["127.0.0.1"]
        self.servers = []
        self.fallback_urls = []
        self.loopback_url = ""
        self.start_error = ""
        self.saved_at = 0.0


ROOM_STATE_FILE = os.path.join(DATA_DIR, "room.json")


def _room_save_locked(room, force=False):
    """把房间持久化到 data/room.json, 关闭应用后还能恢复同一个房间.

    只有纯进度更新走 2 秒节流; 切歌/播放状态变化必须立即落盘,
    否则刚切歌就退出会丢失当前歌曲。
    """
    now = time.time()
    if not force and now - room.saved_at < 2.0:
        return
    room.saved_at = now
    data = {
        "room_id": room.room_id,
        "host_id": room.host_id,
        "epoch": room.epoch,
        "secret": base64.b64encode(room.room_secret).decode("ascii"),
        "seq": room.seq,
        "rev": room.rev,
        "state": room.state,
        "members": room.members,
        "chat_tail": room.chat_tail[-50:],
        "slots": [{"slot": s["slot"], "member_id": s["member_id"]}
                  for s in room.slots],
        "saved_at": now,
    }
    try:
        os.makedirs(DATA_DIR, exist_ok=True)
        tmp = ROOM_STATE_FILE + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False)
        os.replace(tmp, ROOM_STATE_FILE)
    except Exception:
        pass


def _room_drop_saved():
    try:
        os.remove(ROOM_STATE_FILE)
    except OSError:
        pass


def _room_restore_on_boot():
    """启动时恢复上次没解散的房间: 重新监听端口并广播, 成员可直接连回."""
    global _room_state
    with _room_cond:
        if _room_state is not None:
            return
        room = _room_restore_locked()
        if room is None:
            return
        _room_state = room
        _room_cond.notify_all()
    try:
        _room_save_locked(room, force=True)
        discovery.beacon(_room_beacon_info(room))
    except Exception:
        pass


def _room_refresh_slot(room, slot):
    """签发短期 HMAC grant; nonce 为一次性凭据, 轮换/重置后旧凭据立即撤销."""
    old = slot.get("nonce")
    if old:
        room.revoked_nonces.add(old)
        room.nonces.pop(old, None)
    nonce = secrets.token_urlsafe(12)
    exp = int(time.time()) + ROOM_GRANT_TTL
    payload = {"room_id": room.room_id, "member_id": slot["member_id"],
               "epoch": room.epoch, "scope": "member", "exp": exp,
               "nonce": nonce, "slot": slot["slot"]}
    raw = json.dumps(payload, sort_keys=True, separators=(",", ":"),
                     ensure_ascii=False).encode("utf-8")
    b64 = base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")
    sig = base64.urlsafe_b64encode(
        hmac.new(room.room_secret, b64.encode("ascii"), hashlib.sha256).digest()
    ).rstrip(b"=").decode("ascii")
    slot["grant"] = b64 + "." + sig
    slot["exp"] = exp
    slot["nonce"] = nonce
    room.nonces[nonce] = {"exp": exp, "member_id": slot["member_id"],
                          "epoch": room.epoch}


def _room_new_slots(room):
    room.slots = []
    for i in range(1, ROOM_MAX_MEMBERS + 1):
        slot = {"slot": i, "member_id": secrets.token_urlsafe(9),
                "grant": "", "exp": 0, "nonce": ""}
        room.slots.append(slot)
        _room_refresh_slot(room, slot)


class _RoomServer(ThreadingHTTPServer):
    allow_reuse_address = False
    daemon_threads = True

    def __init__(self, addr, bound_ips):
        self.room_bound_ips = tuple(bound_ips)
        super().__init__(addr, RoomHandler)


def _room_lan_ips():
    """默认路由探测 + 主机名解析, 排除无效地址, RFC1918 优先, 最多 3 个."""
    found = []
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            s.connect(("223.5.5.5", 80))
            found.append(s.getsockname()[0])
        finally:
            s.close()
    except Exception:
        pass
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None,
                                       socket.AF_INET, socket.SOCK_DGRAM):
            ip = info[4][0]
            if ip not in found:
                found.append(ip)
    except Exception:
        pass
    out = []
    for ip in found:
        try:
            a = ipaddress.IPv4Address(ip)
        except Exception:
            continue
        if (a.is_loopback or a.is_link_local or a.is_reserved or
                a.is_multicast or a.is_unspecified or ip in out):
            continue
        out.append(ip)
    out.sort(key=lambda ip: 0 if any(ipaddress.IPv4Address(ip) in n
                                     for n in _ROOM_RFC1918) else 1)
    usable = []
    for ip in out[:3]:
        try:
            t = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            try:
                t.bind((ip, 0))
            finally:
                t.close()
            usable.append(ip)
        except OSError:
            continue
    return usable[:3]


def _room_stop_servers(servers, port):
    """后台 shutdown + server_close, 不阻塞请求线程."""
    if not servers:
        return
    ev = threading.Event()
    with _room_cond:
        _room_stopping.append({"port": port, "event": ev})

    def _run():
        for httpd, _ in servers:
            try:
                httpd.shutdown()
            except Exception:
                pass
            try:
                httpd.server_close()
            except Exception:
                pass
        ev.set()
        with _room_cond:
            for d in list(_room_stopping):
                if d["event"] is ev:
                    _room_stopping.remove(d)

    threading.Thread(target=_run, daemon=True).start()


def _room_start_locked(room):
    lan = _room_lan_ips()
    room.lan_ips = lan
    room.lan_available = bool(lan)
    ips = ["127.0.0.1"] + [ip for ip in lan if ip != "127.0.0.1"]
    busy = {d["port"] for d in _room_stopping if not d["event"].is_set()}
    servers = []
    chosen = 0
    last = None
    for port in range(ROOM_PORT_FIRST, ROOM_PORT_LAST + 1):
        if port in busy:
            continue
        try:
            for ip in ips:
                servers.append([_RoomServer((ip, port), ips), None])
            chosen = port
            break
        except OSError as e:
            last = e
            for srv, _ in servers:
                try:
                    srv.server_close()
                except Exception:
                    pass
            servers = []
    if not chosen:
        room.start_error = str(last or "端口均被占用")
        return False
    room.room_port = chosen
    room.bound_ips = ips
    room.loopback_url = "http://127.0.0.1:%d" % chosen
    room.fallback_urls = (["http://%s:%d" % (ip, chosen) for ip in lan]
                          if lan else ["http://127.0.0.1:%d" % chosen])
    for item in servers:
        t = threading.Thread(target=item[0].serve_forever,
                             kwargs={"poll_interval": 0.2}, daemon=True)
        t.start()
        item[1] = t
    room.servers = [tuple(x) for x in servers]
    return True


def _room_restore_locked():
    """启动时恢复上次未解散的房间: 复用 room_id/密钥/播放状态, 端口重新监听.

    成员侧保存的邀请码里有 room_id 与 epoch, 只要房间没解散, 重新打开应用后仍能连上。
    """
    try:
        with open(ROOM_STATE_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
    except Exception:
        return None
    if not isinstance(data, dict) or not data.get("room_id"):
        return None
    room = RoomState(epoch=int(data.get("epoch") or 1))
    try:
        room.room_id = str(data["room_id"])
        room.host_id = str(data.get("host_id") or room.host_id)
        room.room_secret = base64.b64decode(data.get("secret") or "") or room.room_secret
        room.seq = int(data.get("seq") or 0)
        room.rev = int(data.get("rev") or 0)
        room.state = data.get("state") if isinstance(data.get("state"), dict) else {}
        room.members = data.get("members") if isinstance(data.get("members"), list) else []
        room.chat_tail = data.get("chat_tail") if isinstance(data.get("chat_tail"), list) else []
    except Exception:
        return None
    # 席位 member_id 必须沿用, 否则已发出去的邀请码对不上
    room.slots = []
    saved = data.get("slots") if isinstance(data.get("slots"), list) else []
    for i in range(1, ROOM_MAX_MEMBERS + 1):
        old = next((s for s in saved if int(s.get("slot") or 0) == i), None)
        slot = {"slot": i,
                "member_id": str((old or {}).get("member_id") or secrets.token_urlsafe(9)),
                "grant": "", "exp": 0, "nonce": ""}
        room.slots.append(slot)
        _room_refresh_slot(room, slot)
    if not _room_start_locked(room):
        return None
    return room


def _room_status():
    """查询当前房间. 若磁盘上有未解散的房间但还没加载, 顺手恢复, 保证房主总能接管."""
    global _room_state
    with _room_cond:
        room = _room_state
        if room is None and os.path.exists(ROOM_STATE_FILE):
            room = _room_restore_locked()
            if room is not None:
                _room_state = room
                _room_cond.notify_all()
                try:
                    discovery.beacon(_room_beacon_info(room))
                except Exception:
                    pass
        if room is None:
            return {"ok": True, "active": False, "saved": False}
        return {"ok": True, "active": True,
                "room_id": room.room_id, "host_id": room.host_id,
                "epoch": room.epoch, "seq": room.seq, "rev": room.rev,
                "state": copy.deepcopy(room.state),
                "members": copy.deepcopy(room.members),
                "chat_tail": copy.deepcopy(room.chat_tail[-50:]),
                "room_port": room.room_port, "loopback_url": room.loopback_url,
                "fallback_urls": list(room.fallback_urls),
                "lan_available": bool(room.lan_available),
                "max_members": room.max_members,
                "firewall_hint": room.firewall_hint}


def _room_local(reset):
    global _room_state
    with _room_cond:
        room = _room_state
        restored = False
        existing = room is not None
        if room is None:
            # reset=1 表示显式新建房间, 不复用磁盘上的旧房间
            room = None if reset else _room_restore_locked()
            if room is not None:
                _room_state = room
                restored = True
                existing = True
            else:
                room = RoomState(epoch=1)
                _room_state = room
                _room_new_slots(room)
                if not _room_start_locked(room):
                    _room_state = None
                    return {"ok": False, "error": "无法启动房间监听: " + room.start_error}
        elif reset:
            old_room = room
            room = RoomState(epoch=old_room.epoch + 1)
            room.room_port = old_room.room_port
            room.loopback_url = old_room.loopback_url
            room.bound_ips = old_room.bound_ips
            room.servers = old_room.servers
            room.lan_ips = old_room.lan_ips
            room.lan_available = old_room.lan_available
            room.fallback_urls = old_room.fallback_urls
            _room_state = room
            _room_new_slots(room)
            _room_cond.notify_all()
        now = int(time.time())
        for slot in room.slots:
            if slot["exp"] - now < 30:
                _room_refresh_slot(room, slot)
        _room_save_locked(room, force=True)
        _room_start_beacon()
        # 新建/恢复后立刻广播一次, 不必等下一个 3 秒周期
        try:
            discovery.beacon(_room_beacon_info(room))
        except Exception:
            pass
        return {"ok": True, "restored": restored or existing,
                "members": copy.deepcopy(room.members),
                "chat_tail": copy.deepcopy(room.chat_tail[-50:]),
                "seq": room.seq, "rev": room.rev,
                "room_id": room.room_id, "host_id": room.host_id,
                "epoch": room.epoch, "max_members": room.max_members,
                "room_port": room.room_port, "loopback_url": room.loopback_url,
                "fallback_urls": list(room.fallback_urls),
                "lan_available": bool(room.lan_available),
                "firewall_hint": room.firewall_hint,
                "slots": [{"slot": s["slot"], "member_id": s["member_id"],
                           "grant": s["grant"]} for s in room.slots]}


def _room_grant_slot(num):
    with _room_cond:
        room = _room_state
        if room is None:
            return {"ok": False, "error": "房间不存在"}
        slot = next((s for s in room.slots if s["slot"] == num), None)
        if not slot:
            return {"ok": False, "error": "slot 无效"}
        _room_refresh_slot(room, slot)
        return {"ok": True, "member_id": slot["member_id"],
                "grant": slot["grant"], "firewall_hint": room.firewall_hint}


def _room_proposal_view(p):
    return {"id": p["id"], "member_id": p["member_id"], "type": p["type"],
            "payload": copy.deepcopy(p["payload"]), "actor": p["actor"],
            "ts": p["ts"], "op_id": p["op_id"]}


def _room_proposals(since, wait):
    try:
        deadline = time.monotonic() + min(max(float(wait or 0), 0.0), 5.0)
    except (TypeError, ValueError):
        deadline = time.monotonic()
    with _room_cond:
        while True:
            room = _room_state
            if room is None:
                return {"ok": True, "proposals": [], "seq": 0}
            items = [_room_proposal_view(p) for p in room.proposals
                     if p["_seq"] > since]
            if items or time.monotonic() >= deadline:
                return {"ok": True, "proposals": items, "seq": room.proposal_seq}
            rem = deadline - time.monotonic()
            if rem > 0:
                _room_cond.wait(rem)


def _room_commit(body):
    ev_in, state_in = body.get("event"), body.get("state")
    if not isinstance(ev_in, dict) or not isinstance(state_in, dict):
        return {"ok": False, "error": "请求体无效"}
    q, fq = state_in.get("queue") or [], state_in.get("feedQueue") or []
    if not isinstance(q, list) or not isinstance(fq, list):
        return {"ok": False, "error": "queue 无效"}
    err = _validate_queue({"songs": q, "index": -1})
    if err:
        return {"ok": False, "error": "queue 数据无效: " + err}
    err = _validate_queue({"songs": fq, "index": -1})
    if err:
        return {"ok": False, "error": "feedQueue 数据无效: " + err}
    state = copy.deepcopy(state_in)
    song = state.get("song")
    if (isinstance(song, dict) and song.get("source") and
            song.get("id") is not None and not state.get("song_key")):
        try:
            state["song_key"] = _song_identity(song.get("source"),
                                               str(song.get("id")),
                                               song.get("extra"))
        except Exception:
            pass
    members = body.get("members") if isinstance(body.get("members"), list) else []
    chat = body.get("chat_tail") if isinstance(body.get("chat_tail"), list) else []
    try:
        gen = int(body.get("generation") or 0)
    except (TypeError, ValueError):
        gen = 0
    transport = body.get("transport") if body.get("transport") in ("webrtc", "http") else "http"
    with _room_cond:
        room = _room_state
        if room is None:
            return {"ok": False, "error": "房间不存在"}
        # 陈旧状态守卫: 旧歌曲版本、旧状态序号或旧墙钟锚点不得覆盖权威状态。
        prev = room.state if isinstance(room.state, dict) else {}
        try:
            cur_rev = int(prev.get("song_rev") or 0)
            cur_seq = int(prev.get("state_seq") or room.seq)
            cur_wall = int(prev.get("anchor_wall_ms") or 0)
            in_rev = int(state.get("song_rev") or ev_in.get("song_rev") or cur_rev)
            in_seq = int(state.get("state_seq") or ev_in.get("state_seq") or cur_seq)
            in_wall = int(state.get("anchor_wall_ms") or ev_in.get("anchor_wall_ms") or 0)
        except (TypeError, ValueError):
            cur_rev = cur_seq = cur_wall = 0
            in_rev, in_seq, in_wall = cur_rev, cur_seq, 0
        if in_rev < cur_rev or (in_rev == cur_rev and in_seq < cur_seq) or \
                (in_rev == cur_rev and in_seq == cur_seq and in_wall and cur_wall and in_wall < cur_wall):
            return {"ok": False, "error": "陈旧状态已丢弃"}
        state["song_rev"] = in_rev
        state["state_seq"] = in_seq
        state["anchor_wall_ms"] = in_wall or int(time.time() * 1000)
        state.setdefault("server_time_ms", int(time.time() * 1000))
        ev_in["song_key"] = state.get("song_key") or ev_in.get("song_key") or ""
        ev_in["song_rev"] = in_rev
        ev_in["state_seq"] = in_seq
        ev_in["status"] = state.get("status") or ev_in.get("status") or "playing"
        ev_in["anchor_wall_ms"] = state["anchor_wall_ms"]
        ev_in["server_time_ms"] = state["server_time_ms"]
        try:
            want = int(ev_in.get("seq") or 0)
        except (TypeError, ValueError):
            want = 0
        if ev_in.get("type") == "anchor":
            # 心跳只刷新同一歌曲版本的权威快照, 不增加事件序号。
            ev = copy.deepcopy(ev_in)
            ev["seq"] = room.seq
            ev["rev"] = room.rev
            ev["room_id"] = room.room_id
            ev.setdefault("v", 1)
            ev.setdefault("actor", room.host_id)
            ev.setdefault("ts", time.time())
            ev["transport"] = ev.get("transport") if ev.get("transport") in ("webrtc", "http") else transport
            room.state = state
            room.members = copy.deepcopy(members[:ROOM_MAX_MEMBERS + 1])
            room.chat_tail = copy.deepcopy(chat[-50:])
            room.generation = gen
            room.transport = transport
            # anchor 每 2 秒一次, 只在歌曲或状态发生变化时落盘
            changed = (state.get("song_key") != (prev.get("song_key") if isinstance(prev, dict) else None)
                       or state.get("status") != (prev.get("status") if isinstance(prev, dict) else None))
            _room_save_locked(room, force=changed)
            _room_cond.notify_all()
            return {"ok": True, "event": ev, "seq": room.seq, "rev": room.rev}
        seq = max(want, room.seq + 1)
        ev = copy.deepcopy(ev_in)
        ev["seq"] = seq
        ev["rev"] = seq
        ev["room_id"] = room.room_id
        ev.setdefault("v", 1)
        ev.setdefault("type", "commit")
        ev.setdefault("actor", "host")
        ev.setdefault("ts", time.time())
        ev["transport"] = ev.get("transport") if ev.get("transport") in ("webrtc", "http") else transport
        room.events.append(ev)
        if len(room.events) > 500:
            del room.events[:-500]
        room.seq = room.rev = seq
        room.state = state
        room.members = copy.deepcopy(members[:ROOM_MAX_MEMBERS + 1])
        room.chat_tail = copy.deepcopy(chat[-50:])
        room.generation = gen
        room.transport = transport
        # 正常 commit(切歌/播放/暂停/拖动)立即落盘
        _room_save_locked(room, force=True)
        _room_cond.notify_all()
    return {"ok": True, "event": ev, "seq": seq, "rev": seq}


def _room_debug_state():
    with _room_cond:
        room = _room_state
        if room is None:
            return {"ok": True, "active": False, "events": [], "seq": 0, "rev": 0}
        return {"ok": True, "active": True, "room_id": room.room_id,
                "host_id": room.host_id, "epoch": room.epoch,
                "seq": room.seq, "rev": room.rev,
                "generation": room.generation, "transport": room.transport,
                "state": copy.deepcopy(room.state),
                "members": copy.deepcopy(room.members),
                "chat_tail": copy.deepcopy(room.chat_tail),
                "events": copy.deepcopy(room.events[-100:]),
                "event_count": len(room.events),
                "proposal_count": len(room.proposals),
                "room_port": room.room_port,
                "lan_available": room.lan_available,
                "server_time": time.time()}


def _room_close():
    global _room_state
    with _room_cond:
        room = _room_state
        _room_state = None
        if room is not None:
            _room_cond.notify_all()
            _room_stop_servers(room.servers, room.room_port)
    # 解散后删除持久化文件, 下次启动不会恢复这个房间
    _room_drop_saved()
    return {"ok": True}


def _room_verify_locked(room, token):
    try:
        b64, sig = (token or "").split(".", 1)
        want = hmac.new(room.room_secret, b64.encode("ascii"), hashlib.sha256).digest()
        got = base64.urlsafe_b64decode(sig + "=" * (-len(sig) % 4))
        if not hmac.compare_digest(want, got):
            return None
        p = json.loads(base64.urlsafe_b64decode(
            b64 + "=" * (-len(b64) % 4)).decode("utf-8"))
    except Exception:
        return None
    if not isinstance(p, dict):
        return None
    if p.get("room_id") != room.room_id or p.get("epoch") != room.epoch:
        return None
    if p.get("scope") not in ("member", "guest"):
        return None
    try:
        exp = int(p.get("exp") or 0)
    except (TypeError, ValueError):
        return None
    if exp <= int(time.time()):
        return None
    nonce = p.get("nonce")
    if not isinstance(nonce, str) or not nonce or nonce in room.revoked_nonces:
        return None
    rec = room.nonces.get(nonce)
    if (not rec or rec["exp"] != exp or rec["epoch"] != room.epoch or
            rec["member_id"] != p.get("member_id")):
        return None
    return p


def _room_auth(token):
    with _room_cond:
        room = _room_state
        if room is None:
            return None
        p = _room_verify_locked(room, token)
        if not p:
            return None
        return room, p


def _room_replay_locked(room, p, key):
    """nonce + 操作键的一次性防重放; 只针对写请求."""
    now = time.time()
    for k, v in list(room.used_ops.items()):
        if v <= now:
            del room.used_ops[k]
    k = (p["nonce"],) + tuple(key)
    if k in room.used_ops:
        return False
    room.used_ops[k] = now + 60
    return True


def _room_append_proposal(room, p, body, typ, payload):
    now = time.time()
    times = [t for t in room.rate.get(p["member_id"], []) if now - t < 60]
    if len(times) >= 20:
        return False, "请求过于频繁"
    times.append(now)
    room.rate[p["member_id"]] = times
    room.proposal_seq += 1
    room.proposals.append({
        "id": secrets.token_urlsafe(9), "member_id": p["member_id"],
        "type": typ, "payload": copy.deepcopy(payload),
        "actor": body.get("actor"), "ts": body.get("ts"),
        "op_id": body.get("op_id"), "_seq": room.proposal_seq})
    if len(room.proposals) > 200:
        del room.proposals[:-200]
    _room_cond.notify_all()
    return True, None


class RoomHandler(BaseHTTPRequestHandler):
    """独立 LAN 房间接口: 仅 /room/*, 不复用主服务令牌与路由."""
    protocol_version = "HTTP/1.1"
    server_version = "MusicHubRoom/1.0"
    sys_version = ""

    def log_message(self, *a):
        pass

    def _host_ok(self):
        host = (self.headers.get("Host") or "").strip().lower()
        port = self.server.server_address[1]
        allowed = {"127.0.0.1:%d" % port, "localhost:%d" % port}
        for ip in getattr(self.server, "room_bound_ips", ()):
            allowed.add(("%s:%d" % (ip, port)).lower())
        return host in allowed

    def _origin_ok(self, origin):
        o = origin.strip().rstrip("/")
        if re.match(r"^http://(?:127\.0\.0\.1|localhost):\d+$", o, re.I):
            return True
        port = self.server.server_address[1]
        for ip in getattr(self.server, "room_bound_ips", ("127.0.0.1",)):
            if o.lower() == ("http://%s:%d" % (ip, port)).lower():
                return True
        return False

    def _cors(self):
        h = {}
        origin = self.headers.get("Origin")
        if not origin or not self._origin_ok(origin):
            return h
        h["Access-Control-Allow-Origin"] = origin
        h["Vary"] = "Origin"
        h["Access-Control-Allow-Headers"] = "X-Room-Grant, Content-Type"
        h["Access-Control-Allow-Methods"] = "GET, POST, OPTIONS"
        if (self.headers.get("Access-Control-Request-Private-Network") or
                "").strip().lower() == "true":
            h["Access-Control-Allow-Private-Network"] = "true"
        return h

    def _common(self):
        h = {"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"}
        h.update(self._cors())
        return h

    def _send(self, code, body, ctype="application/json; charset=utf-8", extra=None):
        if isinstance(body, (dict, list)):
            body = json.dumps(body, ensure_ascii=False).encode("utf-8")
        elif isinstance(body, str):
            body = body.encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", ctype or "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        for k, v in self._common().items():
            self.send_header(k, v)
        self.end_headers()
        if body:
            try:
                self.wfile.write(body)
            except (BrokenPipeError, ConnectionResetError,
                    ConnectionAbortedError, OSError):
                pass

    def _begin_stream(self, code, ctype, extra, length=None):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        for k, v in self._common().items():
            self.send_header(k, v)
        if length is not None:
            self.send_header("Content-Length", str(length))
        else:
            self.send_header("Connection", "close")
            self.close_connection = True
        self.end_headers()

    def _grant_token(self, qs):
        return (qs.get("grant") or [""])[0] or self.headers.get("X-Room-Grant") or ""

    def do_OPTIONS(self):
        if not self._host_ok():
            return self._send(403, {"ok": False, "error": "forbidden"})
        path = urllib.parse.urlparse(self.path).path
        if not path.startswith("/room/"):
            return self._send(403, {"ok": False, "error": "forbidden"})
        return self._send(204, b"", ctype=None)

    def do_GET(self):
        if not self._host_ok():
            return self._send(403, {"ok": False, "error": "forbidden"})
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path
        qs = urllib.parse.parse_qs(parsed.query)
        g = lambda k, d="": (qs.get(k) or [d])[0]
        if path == "/room/":
            with _room_cond:
                rid = _room_state.room_id if _room_state else "-"
            return self._send(200, "ok\nroom_id: %s\n" % rid,
                              "text/plain; charset=utf-8")
        if not path.startswith("/room/"):
            return self._send(404, {"ok": False, "error": "not found"})
        auth = _room_auth(self._grant_token(qs))
        if not auth:
            return self._send(403, {"ok": False, "error": "grant 无效或已过期"})
        room, p = auth
        with _room_cond:
            if room is not _room_state:
                return self._send(403, {"ok": False, "error": "房间已重置"})
        if path == "/room/ping":
            return self._send(200, {"ok": True, "room_id": room.room_id,
                                    "member_id": p["member_id"],
                                    "epoch": room.epoch,
                                    "server_time": time.time(),
                                    "transport": "http"})
        if path == "/room/state":
            with _room_cond:
                if room is not _room_state:
                    return self._send(403, {"ok": False, "error": "房间已重置"})
                out = {"ok": True, "room_id": room.room_id,
                       "state": copy.deepcopy(room.state),
                       "members": copy.deepcopy(room.members),
                       "chat_tail": copy.deepcopy(room.chat_tail),
                       "seq": room.seq, "rev": room.rev,
                       "transport": room.transport,
                       "generation": room.generation,
                       "server_time": time.time()}
            return self._send(200 if out.get("ok") else 403, out)
        if path == "/room/events":
            try:
                since = int(g("since", "0") or 0)
            except ValueError:
                since = 0
            try:
                wait = min(max(float(g("wait", "0") or 0), 0.0), 5.0)
            except ValueError:
                wait = 0.0
            deadline = time.monotonic() + wait
            with _room_cond:
                while True:
                    if room is not _room_state:
                        return self._send(403, {"ok": False, "error": "房间已重置"})
                    evs = [e for e in room.events if (e.get("seq") or 0) > since]
                    if evs or time.monotonic() >= deadline:
                        out = {"ok": True, "events": copy.deepcopy(evs),
                               "seq": room.seq, "rev": room.rev,
                               "state": copy.deepcopy(room.state),
                               "members": copy.deepcopy(room.members),
                               "chat_tail": copy.deepcopy(room.chat_tail),
                               "server_time": time.time()}
                        break
                    rem = deadline - time.monotonic()
                    if rem > 0:
                        _room_cond.wait(rem)
            return self._send(200, out)
        if path == "/room/stream":
            return self._room_stream(g("kind"), room)
        return self._send(404, {"ok": False, "error": "not found"})

    def do_POST(self):
        if not self._host_ok():
            return self._send(403, {"ok": False, "error": "forbidden"})
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path
        qs = urllib.parse.parse_qs(parsed.query)
        if path not in ("/room/propose", "/room/chat"):
            return self._send(404, {"ok": False, "error": "not found"})
        raw = b""
        try:
            n = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            n = 0
        if n <= 0 or n > 4096:
            self.close_connection = True
            return self._send(413, {"ok": False, "error": "请求体无效或过大"})
        raw = self.rfile.read(n)
        try:
            body = json.loads(raw.decode("utf-8"))
        except Exception:
            return self._send(400, {"ok": False, "error": "请求体无效"})
        if not isinstance(body, dict):
            return self._send(400, {"ok": False, "error": "请求体无效"})
        auth = _room_auth(self._grant_token(qs))
        if not auth:
            return self._send(403, {"ok": False, "error": "grant 无效或已过期"})
        room, p = auth
        if body.get("member_id") != p["member_id"]:
            return self._send(403, {"ok": False, "error": "member_id 不匹配"})
        if path == "/room/chat":
            typ = "chat"
            text = str(body.get("text") or "")[:200]
            payload = {"text": text,
                       "nickname": str(body.get("nickname") or "")[:40]}
        else:
            typ = body.get("type")
            payload = body.get("payload")
            if not isinstance(typ, str) or not _ROOM_PROPOSAL_RE.match(typ):
                return self._send(400, {"ok": False, "error": "type 无效"})
            if not isinstance(payload, dict):
                return self._send(400, {"ok": False, "error": "payload 无效"})
            try:
                if len(json.dumps(payload, ensure_ascii=False)) > 2048:
                    return self._send(400, {"ok": False, "error": "payload 过大"})
            except (TypeError, ValueError):
                return self._send(400, {"ok": False, "error": "payload 无效"})
        op_id = str(body.get("op_id") or "")[:80]
        replay = ("POST", path, op_id or hashlib.sha256(raw).hexdigest())
        with _room_cond:
            if room is not _room_state:
                return self._send(403, {"ok": False, "error": "房间已重置"})
            if not _room_replay_locked(room, p, replay):
                return self._send(409, {"ok": False, "error": "重复请求"})
            ok, err = _room_append_proposal(room, p, body, typ, payload)
        if not ok:
            return self._send(429, {"ok": False, "error": err})
        return self._send(200, {"ok": True})

    def _room_local_file(self, name):
        fname = os.path.basename(name or "")
        fp = os.path.join(DL_DIR, fname)
        root = os.path.realpath(DL_DIR)
        real = os.path.realpath(fp)
        if (not fname or not real.startswith(root + os.sep) or
                not os.path.isfile(real)):
            return self._send(404, {"ok": False, "error": "not found"})
        size = os.path.getsize(real)
        rng = self.headers.get("Range")
        start, end, code = 0, size - 1, 200
        bad = False
        if rng:
            m = re.match(r"^bytes=(\d*)-(\d*)$", rng)
            if m and (m.group(1) or m.group(2)):
                if m.group(1):
                    start = int(m.group(1))
                    end = min(int(m.group(2)), size - 1) if m.group(2) else size - 1
                else:
                    suffix = int(m.group(2))
                    if suffix <= 0:
                        bad = True
                    else:
                        start, end = max(0, size - suffix), size - 1
                code = 206
        if bad or start > end or start >= size:
            return self._send(416, {"ok": False, "error": "range not satisfiable"},
                              extra={"Content-Range": "bytes */%d" % size})
        ext = os.path.splitext(fname)[1].lower()
        ctype = AUDIO_TYPES.get(ext, "application/octet-stream")
        extra = {"Accept-Ranges": "bytes"}
        if code == 206:
            extra["Content-Range"] = "bytes %d-%d/%d" % (start, end, size)
        self._begin_stream(code, ctype, extra, length=end - start + 1)
        try:
            with open(real, "rb") as f:
                f.seek(start)
                remain = end - start + 1
                while remain > 0:
                    chunk = f.read(min(64 * 1024, remain))
                    if not chunk:
                        break
                    remain -= len(chunk)
                    self.wfile.write(chunk)
        except (BrokenPipeError, ConnectionResetError,
                ConnectionAbortedError, OSError):
            pass

    def _room_stream(self, kind, room):
        if kind not in ("audio", "video"):
            return self._send(400, {"ok": False, "error": "kind 无效"})
        with _room_cond:
            if room is not _room_state:
                return self._send(403, {"ok": False, "error": "房间已重置"})
            state = copy.deepcopy(room.state)
        song = state.get("song") if isinstance(state, dict) else None
        if not isinstance(song, dict) or not song.get("source") or song.get("id") is None:
            return self._send(502, {"ok": False, "error": "当前无歌曲"})
        source = song.get("source")
        if source == "local":
            return self._room_local_file(song.get("file") or song.get("id"))
        src = SRC.get(source)
        if not src:
            return self._send(502, {"ok": False, "error": "未知音源"})
        s = {"id": str(song.get("id")), "extra": song.get("extra") or {}}
        try:
            qn = int(state.get("qn") or 16)
        except (TypeError, ValueError):
            qn = 16
        try:
            if kind == "video" and hasattr(src, "get_video"):
                args = inspect.signature(src.get_video).parameters
                if "room" in args:
                    info = src.get_video(s, qn=qn, room=True)
                else:
                    info = src.get_video(s, qn=qn)
            else:
                info = _call_get_stream(src, s)
        except Exception as e:
            return self._send(502, {"ok": False, "error": "取流失败: %s" % e})
        if (not isinstance(info, dict) or info.get("error") or
                not info.get("url")):
            err = info.get("error") if isinstance(info, dict) else "无可用流"
            return self._send(502, {"ok": False,
                                    "error": str(err or "无可用流")})
        url = info["url"]
        segs = [u for u in (info.get("segments") or []) if u and u != url]
        headers = dict(info.get("headers") or {})
        headers.setdefault("User-Agent", UA)
        for u in [url] + segs:
            if urllib.parse.urlparse(u).scheme not in ("http", "https"):
                return self._send(502, {"ok": False, "error": "上游地址无效"})
        rng = self.headers.get("Range")
        m = re.match(r"bytes=(\d+)-", rng or "")
        multi = bool(segs) and (not rng or (m and int(m.group(1)) == 0))
        if rng and not multi:
            headers["Range"] = rng if rng.lower().startswith("bytes=") else "bytes=" + rng.strip()
        try:
            resp = urllib.request.urlopen(
                urllib.request.Request(url, headers=headers), timeout=20)
        except urllib.error.HTTPError as e:
            if e.code == 416:
                cr = e.headers.get("Content-Range") if e.headers else None
                return self._send(416, {"ok": False, "error": "range not satisfiable"},
                                  extra={"Content-Range": cr or "bytes */0"})
            return self._send(502, {"ok": False, "error": "上游取流失败: %s" % e})
        except Exception as e:
            return self._send(502, {"ok": False, "error": "上游取流失败: %s" % e})
        code = 200 if multi else resp.getcode()
        default_type = "video/mp4" if kind == "video" else "audio/mpeg"
        ctype = (resp.headers.get("Content-Type") or default_type).split(";")[0].strip()
        extra = {}
        if multi:
            extra["Accept-Ranges"] = "none"
            length = None
        else:
            extra["Accept-Ranges"] = resp.headers.get("Accept-Ranges") or "bytes"
            for k in ("Content-Range", "Content-Encoding"):
                v = resp.headers.get(k)
                if v:
                    extra[k] = v
            try:
                length = int(resp.headers.get("Content-Length"))
            except (TypeError, ValueError):
                length = None
        self._begin_stream(code, ctype, extra, length=length)

        def _pump(r):
            try:
                while True:
                    chunk = r.read(64 * 1024)
                    if not chunk:
                        return True
                    self.wfile.write(chunk)
            except (BrokenPipeError, ConnectionResetError,
                    ConnectionAbortedError, OSError):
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
                except Exception:
                    break
                if not _pump(r2):
                    break


class Handler(BaseHTTPRequestHandler):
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
    def _watch_cors_headers(self):
        origin = (self.headers.get("Origin") or "").strip().rstrip("/")
        if not re.match(r"^https?://(?:127\.0\.0\.1|localhost):\d+$", origin, re.I):
            return {}
        return {"Access-Control-Allow-Origin": origin, "Vary": "Origin",
                "Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"}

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

    def _get_api_room_local(self, path, parsed, qs, g):
        try:
            out = _room_local(g("reset", "0") == "1")
        except Exception as e:
            return self._send(500, {"ok": False, "error": str(e)})
        return self._send(200 if out.get("ok") else 500, out)

    def _get_api_room_status(self, path, parsed, qs, g):
        return self._send(200, _room_status())

    def _get_api_room_grant(self, path, parsed, qs, g):
        try:
            slot = int(g("slot", "1") or 1)
        except ValueError:
            slot = 0
        out = _room_grant_slot(slot)
        return self._send(200 if out.get("ok") else 400, out)

    def _get_api_room_proposals(self, path, parsed, qs, g):
        try:
            since = int(g("since", "0") or 0)
        except ValueError:
            since = 0
        return self._send(200, _room_proposals(since, g("wait", "0")))

    def _get_api_room_state(self, path, parsed, qs, g):
        return self._send(200, _room_debug_state())

    def _get_api_watch_session(self, path, parsed, qs, g):
        sid = g("session")
        return self._send(200, WATCH.status(_watch_private_id(sid)))

    def _get_api_watch_nickname(self, path, parsed, qs, g):
        try:
            return self._send(200, {"nickname": _watch_client_nickname()}, extra={"Cache-Control": "no-store"})
        except OSError:
            return self._send(500, {"error": "无法读取本地昵称"})

    def _get_api_watch_last_room(self, path, parsed, qs, g):
        saved = secure_store.load_json(WATCH_LAST_ROOM_FILE)
        return self._send(200, {"room": saved or None}, extra={"Cache-Control": "no-store"})

    def _get_api_watch_rooms(self, path, parsed, qs, g):
        source = g("source")
        if source not in ("lan", "server"):
            return self._send(400, {"error": "房间来源无效"})
        return self._send(200, _watch_directory(source))

    def _get_api_watch_events(self, path, parsed, qs, g):
        sid = g("session")
        try:
            since = int(g("since", "0") or 0)
        except ValueError:
            since = 0
        try:
            wait = float(g("wait", "0") or 0)
        except ValueError:
            wait = 0.0
        return self._send(200, WATCH.poll(_watch_private_id(sid), since, wait, keepalive=g("keepalive") == "1"))

    def _get_api_watch_kook_metadata(self, path, parsed, qs, g):
        ksid = g("session")
        with _watch_kook_lock:
            has_kook = ksid in _watch_kook_cookies
        if not has_kook:
            return self._send(403, {"ok": False, "error": "持久房间会话无效"})
        source = SRC.get(g("source"))
        if not source:
            return self._send(400, {"ok": False, "error": "不支持的音源"})
        extra_m = {}
        if g("cid"):
            extra_m["cid"] = int(g("cid")) if g("cid").isdigit() else g("cid")
        if g("ep_id"):
            extra_m["ep_id"] = int(g("ep_id")) if g("ep_id").isdigit() else g("ep_id")
        song_m = {"source": g("source"), "id": g("id"), "extra": extra_m}
        try:
            with _use_kook_cookies(ksid):
                kind = g("kind")
                r = _watch_meta_basic(source, kind, song_m, g, kook=True)
                if r:
                    return self._send(*r)
        except Exception as e:
            return self._send(502, {"ok": False, "error": str(e)})
        return self._send(400, {"ok": False, "error": "不支持的元数据"})

    def _get_api_watch_media_grant(self, path, parsed, qs, g):
        sid = g("session")
        out = _watch_grant(sid)
        if out.get("ok"):
            _watch_public_media_key(sid, out["mediaKey"])
        return self._send(200, out)

    def _get_api_watch_search(self, path, parsed, qs, g):
        state = WATCH.status(_watch_private_id(g("session")))
        if not state.get("ok"):
            return self._send(403, {"ok": False, "error": "会话无效"})
        source = SRC.get(g("source"))
        if _sname(source) not in ("bilibili", "douyin"):
            return self._send(400, {"ok": False, "error": "不支持的音源"})
        try:
            out = source.search(g("keyword"), limit=min(30, int(g("limit", "20") or 20)), page=1)
            out["songs"] = [watch.public_song(s) for s in out.get("songs") or []]
            return self._send(200, out)
        except Exception as e:
            return self._send(502, {"ok": False, "error": str(e)})

    def _get_api_watch_metadata(self, path, parsed, qs, g):
        out = WATCH.media_song(_watch_private_id(g("session")), g("source"), g("id"), g("cid"))
        if not out:
            return self._send(403, {"ok": False, "error": "资源不属于当前一起看房间"})
        source = SRC.get(g("source"))
        try:
            kind = g("kind")
            r = _watch_meta_basic(source, kind, out, g)
            if r:
                return self._send(*r)
            if _watch_meta_is_stream(kind, source):
                return self._send(*_watch_meta_stream(source, kind, out, g))
        except Exception as e:
            return self._send(502, {"ok": False, "error": str(e)})
        return self._send(400, {"ok": False, "error": "不支持的元数据"})

    def _get_api_watch_parts(self, path, parsed, qs, g):
        state = WATCH.status(_watch_private_id(g("session")))
        song = (state.get("state") or {}).get("song") if state.get("ok") else None
        if not song or song.get("source") != "bilibili" or str(song.get("id")) != g("id"):
            return self._send(403, {"error": "资源不属于当前一起看房间"})
        return self._send(200, bilibili.get_playlist(g("id")))

    def _get_api_douyin_resolve(self, path, parsed, qs, g):
        return self._send(200, douyin.resolve_share(g("text") or g("url") or ""))

    def _get_api_douyin_status(self, path, parsed, qs, g):
        return self._send(200, douyin.status())

    def _get_api_douyin_history(self, path, parsed, qs, g):
        try:
            return self._send(200, douyin.history(int(g("limit", "30") or 30)))
        except Exception as e:
            return self._send(200, {"songs": [], "error": str(e)})

    def _get_api_douyin_feed(self, path, parsed, qs, g):
        try:
            return self._send(200, douyin.feed_page(
                int(g("limit", "20") or 20), int(g("index", "1") or 1)))
        except Exception as e:
            return self._send(200, {"songs": [], "has_more": False, "error": str(e)})

    def _get_api_douyin_comments(self, path, parsed, qs, g):
        try:
            return self._send(200, douyin.comments(
                g("id") or "", g("cursor") or 0, g("count") or 20))
        except Exception as e:
            return self._send(200, {"comments": [], "cursor": 0,
                                    "has_more": False, "total": 0, "error": str(e)})

    def _get_api_douyin_qr(self, path, parsed, qs, g):
        return self._send(200, {"code": 0, "message": "扫码登录在桌面客户端内运行；浏览器模式请使用应用内登录或粘贴 Cookie"})

    def _get_api_douyin_poll(self, path, parsed, qs, g):
        return self._send(200, {"code": 0, "message": "扫码状态由桌面客户端监控"})

    def _get_api_sources(self, path, parsed, qs, g):
        return self._send(200, {"sources": list(SRC.keys())})

    def _get_api_version(self, path, parsed, qs, g):
        from .version import VERSION
        return self._send(200, {"version": VERSION, "platform": "android" if MOBILE_UI else "desktop"})

    def _get_api_watch_relays_status(self, path, parsed, qs, g):
        if g("reload") == "1":
            _reload_relays()
        return self._send(200, _get_relays_status(probe=(g("probe") == "1")))

    def _get_api_update_check(self, path, parsed, qs, g):
        from .version import VERSION
        plat = "android" if MOBILE_UI else "desktop"
        return self._send(200, updater.check_update(VERSION, platform_name=plat, force=(g("force") == "1")))

    def _get_api_update_progress(self, path, parsed, qs, g):
        return self._send(200, updater.get_download_progress())

    def _get_api_room_discovery(self, path, parsed, qs, g):
        try:
            since = int(g("since", "0") or 0)
        except ValueError:
            since = 0
        return self._send(200, discovery.events(since))

    def _get_api_room_discovery_status(self, path, parsed, qs, g):
        return self._send(200, discovery.status())

    def _get_api_fonts(self, path, parsed, qs, g):
        return self._send(200, {"families": list(FONT_FAMILIES),
                                "lyrics_min": 16, "lyrics_max": 72})

    def _get_api_search_history(self, path, parsed, qs, g):
        return self._send(200, {"items": _load_search_history()})

    def _get_api_search_hot(self, path, parsed, qs, g):
        return self._hot_search(g)

    def _get_api_search(self, path, parsed, qs, g):
        return self._search(g)

    def _get_api_recommend(self, path, parsed, qs, g):
        return self._recommend(g)

    def _get_api_home(self, path, parsed, qs, g):
        return self._home(g)

    def _get_api_playlist(self, path, parsed, qs, g):
        return self._playlist(g)

    def _get_api_mylists(self, path, parsed, qs, g):
        return self._mylists(g)

    def _get_api_stream(self, path, parsed, qs, g):
        return self._stream_api(g)

    def _get_api_lyrics(self, path, parsed, qs, g):
        return self._lyrics_api(g)

    def _get_api_subtitle(self, path, parsed, qs, g):
        return self._subtitle_api(g)

    def _get_api_asr_poll(self, path, parsed, qs, g):
        return self._send(200, asr.poll(g("after")))

    def _get_api_queue(self, path, parsed, qs, g):
        with _queue_lock:
            return self._send(200, _load_queue())

    def _get_api_settings(self, path, parsed, qs, g):
        st = _load_settings()
        st = dict(st)
        if "appearance" in st:
            st["appearance"] = _normalize_appearance(st.get("appearance"))
        st["audioQuality"] = _normalize_audio_quality(st.get("audioQuality"))
        return self._send(200, st)

    def _get_api_appearance(self, path, parsed, qs, g):
        st = _load_settings()
        cols = st.get("biliFeedCols")
        if not isinstance(cols, int) or isinstance(cols, bool) or cols not in (1, 2, 3, 4, 5):
            cols = 2
        return self._send(200, {
            "appearance": _normalize_appearance(st.get("appearance", "classic")),
            "audioQuality": _normalize_audio_quality(st.get("audioQuality")),
            "biliAnonymous": bool(st.get("biliAnonymous", False)),
            "biliFeedCols": cols,
            "proxy": _normalize_proxy_out(st.get("proxy")),
            "githubAccel": _normalize_github_accel_out(st.get("githubAccel")),
            "skin": st.get("skin") if isinstance(st.get("skin"), dict) else {
                "enabled": False, "type": "", "url": "", "data": "", "fit": "cover", "name": "", "size": 0
            },
        })

    def _get_api_locallists(self, path, parsed, qs, g):
        with _pl_lock:
            d = _load_pls()
        return self._send(200, {"lists": [
            {"id": l.get("id"), "name": l.get("name"),
             "icon": l.get("icon") or "",
             # 未自定义封面时, 默认取第一首歌的封面
             "cover": (l.get("icon") or
                       ((l.get("songs") or [{}])[0].get("cover") or "")),
             "count": len(l.get("songs") or [])}
            for l in d["lists"]]})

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
        with _dl_lock:
            items = _dl_load()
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
            _dl_save(out)  # 清理已被手动删除的文件记录
        return self._send(200, {"items": out})

    def _get_api_dl_tasks(self, path, parsed, qs, g):
        return self._send(200, {"tasks": _dl_tasks()})

    def _get_file(self, path, parsed, qs, g):
        return self._local_file(g("name"))

    def _get_proxy(self, path, parsed, qs, g):
        if g("watch_session"):
            headers = {}
            if g("watch_key"):
                code, info = _watch_proxy(g, headers)
                if code != 200:
                    return self._send(code, info)
                return self._proxy(g, resolved=info)
        return self._proxy(g)

    def _get_imgproxy(self, path, parsed, qs, g):
        return self._imgproxy(g)

    def _get_skin(self, path, parsed, qs, g):
        return self._skin_file(g("name"))

    def _get_api_netease_status(self, path, parsed, qs, g):
        return self._send(200, netease.status())

    def _get_api_netease_qr(self, path, parsed, qs, g):
        try:
            png, link = netease.new_qr()
            if png:
                return self._send(200, png, "image/png", {"X-QR-Link": link})
            return self._send(200, {"image_error": True, "link": link})
        except Exception as e:
            return self._send(200, {"error": str(e)})

    def _get_api_netease_poll(self, path, parsed, qs, g):
        try:
            return self._send(200, netease.poll())
        except Exception as e:
            return self._send(200, {"error": str(e)})

    def _get_api_qq_status(self, path, parsed, qs, g):
        return self._send(200, qq.status())

    def _get_api_bili_status(self, path, parsed, qs, g):
        return self._send(200, bilibili.status())

    def _get_api_bili_history(self, path, parsed, qs, g):
        try:
            return self._send(200, bilibili.history(
                int(g("limit", "30") or 30),
                max_id=int(g("max", "0") or 0),
                view_at=int(g("view_at", "0") or 0),
                business=g("business") or ""))
        except Exception as e:
            return self._send(200, {"songs": [], "has_more": False, "cursor": {}, "error": str(e)})

    def _get_api_bili_history_shadow(self, path, parsed, qs, g):
        try:
            return self._send(200, bilibili.history_shadow_status())
        except Exception as e:
            return self._send(200, {"ok": False, "paused": False, "error": str(e)})

    def _get_api_bili_qr(self, path, parsed, qs, g):
        try:
            png, link = bilibili.new_qr()
            if png:
                return self._send(200, png, "image/png", {"X-QR-Link": link})
            return self._send(200, {"image_error": True, "link": link})
        except Exception as e:
            return self._send(200, {"error": str(e)})

    def _get_api_bili_poll(self, path, parsed, qs, g):
        try:
            return self._send(200, bilibili.poll_qr())
        except Exception as e:
            return self._send(200, {"error": str(e)})

    def _get_api_bili_emotes(self, path, parsed, qs, g):
        out = bilibili.emote_packages()
        return self._send(200 if "packages" in out else 502, out)

    def _get_api_bili_emotes_resolve(self, path, parsed, qs, g):
        raw_ids = [x.strip() for x in g("ids").split(",") if x.strip()]
        return self._send(200, bilibili.resolve_emotes(raw_ids))

    def _get_api_bili_bangumi_list(self, path, parsed, qs, g):
        try:
            if path.endswith("/list"):
                page = max(1, min(int(g("page") or 1), 100))
                ps = max(1, min(int(g("pagesize") or 20), 30))
                return self._send(200, bilibili.bangumi_list(page, ps))
            if path.endswith("/search"):
                page = max(1, min(int(g("page") or 1), 100))
                return self._send(200, bilibili.search_bangumi(g("keyword"), page))
            season_id = int(g("season") or 0)
            ep_id = int(g("ep_id") or 0)
            if season_id <= 0 and ep_id <= 0:
                return self._send(400, {"error": "番剧编号无效"})
            return self._send(200, bilibili.bangumi_episodes(
                season_id=season_id if season_id > 0 else None,
                ep_id=ep_id if ep_id > 0 else None))
        except (ValueError, OSError) as error:
            return self._send(200, {"error": str(error)})

    def _get_api_bili_playinfo(self, path, parsed, qs, g):
        try:
            s = {"id": g("id"), "extra": json.loads(g("extra", "{}") or "{}")}
            info = bilibili.get_video(s, qn=g("qn") or None)
            return self._send(200, {"qualities": info.get("qualities") or [],
                                    "picked": info.get("picked"),
                                    "error": info.get("error")})
        except Exception as e:
            return self._send(200, {"error": str(e)})

    def _get_api_bili_danmaku(self, path, parsed, qs, g):
        try:
            s = {"id": g("id"), "extra": json.loads(g("extra", "{}") or "{}")}
            return self._send(200, bilibili.get_danmaku(s))
        except Exception as e:
            return self._send(200, {"danmaku": [], "error": str(e)})

    def _get_api_bili_recommend(self, path, parsed, qs, g):
        try:
            return self._send(200, bilibili.recommend(
                g("bvid") or None, int(g("limit", "30") or 30),
                int(g("pn", "1") or 1), mode=g("mode") or None))
        except Exception as e:
            return self._send(200, {"songs": [], "error": str(e)})

    def _get_api_bili_stats(self, path, parsed, qs, g):
        try:
            s = {"id": g("id"), "extra": json.loads(g("extra", "{}") or "{}")}
            return self._send(200, bilibili.get_stats(s))
        except Exception as e:
            return self._send(200, {"error": str(e)})

    def _get_api_bili_comments(self, path, parsed, qs, g):
        try:
            s = {"id": g("id"), "extra": json.loads(g("extra", "{}") or "{}")}
            return self._send(200, bilibili.get_comments(
                s, page=int(g("page", "1") or 1), size=int(g("size", "20") or 20),
                sort=int(g("sort", "2") or 2), next_cursor=g("next") or None))
        except Exception as e:
            return self._send(200, {"comments": [], "error": str(e)})

    def _get_api_bili_cmt_replies(self, path, parsed, qs, g):
        try:
            s = {"id": g("id"), "extra": json.loads(g("extra", "{}") or "{}")}
            return self._send(200, bilibili.get_comment_replies(
                s, root=int(g("root", "0") or 0),
                page=int(g("page", "1") or 1), size=int(g("size", "10") or 10)))
        except Exception as e:
            return self._send(200, {"replies": [], "total": 0, "has_more": False, "error": str(e)})

    def _get_api_bili_up_profile(self, path, parsed, qs, g):
        try:
            return self._send(200, bilibili.up_profile(
                bvid=g("bvid") or None,
                mid=g("mid") or None))
        except Exception as e:
            return self._send(200, {"error": str(e)})

    def _get_api_bili_up_videos(self, path, parsed, qs, g):
        try:
            return self._send(200, bilibili.up_videos(
                bvid=g("bvid") or None,
                mid=g("mid") or None,
                page=int(g("page", "1") or 1),
                size=int(g("size", "20") or 20),
                order=g("order") or "pubdate"))
        except Exception as e:
            return self._send(200, {"songs": [], "error": str(e)})

    def _get_api_bili_live_areas(self, path, parsed, qs, g):
        try:
            return self._send(200, bilibili.live_areas())
        except Exception as e:
            return self._send(200, {"areas": [], "error": str(e)})

    def _get_api_bili_live_list(self, path, parsed, qs, g):
        try:
            return self._send(200, bilibili.live_list(
                area_id=int(g("area", "0") or 0),
                page=int(g("page", "1") or 1),
                page_size=int(g("size", "24") or 24)))
        except Exception as e:
            return self._send(200, {"rooms": [], "has_more": False, "error": str(e)})

    def _get_api_bili_live_search(self, path, parsed, qs, g):
        try:
            return self._send(200, bilibili.live_search(
                g("keyword") or "", page=int(g("page", "1") or 1)))
        except Exception as e:
            return self._send(200, {"rooms": [], "has_more": False, "error": str(e)})

    def _get_api_bili_live_info(self, path, parsed, qs, g):
        try:
            kook_ck = None
            ksid = g("watch_room_session")
            if ksid:
                with _watch_kook_lock:
                    rec = _watch_kook_cookies.get(ksid)
                    if rec:
                        kook_ck = (rec.get("cookies") or {}).get("bilibili")
            if kook_ck:
                with bilibili.use_cookie(kook_ck):
                    return self._send(200, bilibili.live_room_info(g("room_id") or g("id") or ""))
            return self._send(200, bilibili.live_room_info(g("room_id") or g("id") or ""))
        except Exception as e:
            return self._send(200, {"ok": False, "error": str(e)})

    def _get_api_bili_live_manifest(self, path, parsed, qs, g):
        try:
            kook_ck = None
            ksid = g("watch_room_session")
            if ksid:
                with _watch_kook_lock:
                    rec = _watch_kook_cookies.get(ksid)
                    if rec:
                        kook_ck = (rec.get("cookies") or {}).get("bilibili")
            if kook_ck:
                with bilibili.use_cookie(kook_ck):
                    res = bilibili.live_play_manifest(
                        g("room_id") or g("id") or "",
                        qn=int(g("qn", "10000") or 10000),
                        line=int(g("line", "0") or 0),
                        force_refresh=g("refresh") == "1")
            else:
                res = bilibili.live_play_manifest(
                    g("room_id") or g("id") or "",
                    qn=int(g("qn", "10000") or 10000),
                    line=int(g("line", "0") or 0),
                    force_refresh=g("refresh") == "1")
            return self._send(200, res, extra={"Cache-Control": "no-store"})
        except Exception as e:
            return self._send(200, {"ok": False, "error": str(e)})

    def _get_api_bili_live_seg(self, path, parsed, qs, g):
        data, err = bilibili.live_fetch_segment(g("k") or g("token") or "")
        if data is None:
            return self._send(404 if err == "segment expired" else 502,
                              {"error": err or "分片拉取失败"})
        return self._send(200, data, "video/mp4", {"Cache-Control": "no-store"})

    def _get_api_bili_live_danmaku(self, path, parsed, qs, g):
        try:
            return self._send(200, bilibili.live_danmaku_poll(
                g("room_id") or g("id") or "",
                since=int(g("since", "0") or 0)),
                extra={"Cache-Control": "no-store"})
        except Exception as e:
            return self._send(200, {"ok": False, "items": [], "seq": 0, "error": str(e)})

    def _get_api_bili_live_danmaku_close(self, path, parsed, qs, g):
        try:
            return self._send(200, bilibili.live_danmaku_close(g("room_id") or g("id") or ""))
        except Exception as e:
            return self._send(200, {"ok": False, "error": str(e)})

    def _get_api_douyu_status(self, path, parsed, qs, g):
        return self._send(200, douyu.status())

    def _get_api_douyu_live_history(self, path, parsed, qs, g):
        return self._send(200, douyu.watch_history(), extra={"Cache-Control": "no-store"})

    def _get_api_douyu_live_areas(self, path, parsed, qs, g):
        try:
            return self._send(200, douyu.live_areas())
        except Exception as e:
            return self._send(200, {"areas": [], "error": str(e)})

    def _get_api_douyu_live_list(self, path, parsed, qs, g):
        try:
            return self._send(200, douyu.live_list(
                area_id=int(g("area", "0") or 0),
                page=int(g("page", "1") or 1),
                page_size=int(g("size", "24") or 24)))
        except Exception as e:
            return self._send(200, {"rooms": [], "has_more": False, "error": str(e)})

    def _get_api_douyu_live_search(self, path, parsed, qs, g):
        try:
            return self._send(200, douyu.live_search(
                g("keyword") or "", page=int(g("page", "1") or 1)))
        except Exception as e:
            return self._send(200, {"rooms": [], "has_more": False, "error": str(e)})

    def _get_api_douyu_live_info(self, path, parsed, qs, g):
        try:
            kook_ck = None
            ksid = g("watch_room_session")
            if ksid:
                with _watch_kook_lock:
                    rec = _watch_kook_cookies.get(ksid)
                    if rec:
                        kook_ck = (rec.get("cookies") or {}).get("douyu")
            if kook_ck:
                with douyu.use_cookie(kook_ck):
                    return self._send(200, douyu.live_room_info(g("room_id") or g("id") or ""))
            return self._send(200, douyu.live_room_info(g("room_id") or g("id") or ""))
        except Exception as e:
            return self._send(200, {"ok": False, "error": str(e)})

    def _get_api_douyu_live_stream(self, path, parsed, qs, g):
        try:
            kook_ck = None
            ksid = g("watch_room_session")
            if ksid:
                with _watch_kook_lock:
                    rec = _watch_kook_cookies.get(ksid)
                    if rec:
                        kook_ck = (rec.get("cookies") or {}).get("douyu")
            if ksid:
                _watch_log("斗鱼取流 session=%s 房间账号=%s" % (ksid, "有" if kook_ck else "无"))
            if kook_ck:
                with douyu.use_cookie(kook_ck):
                    res = douyu.live_stream_info(
                        g("room_id") or g("id") or "",
                        rate=int(g("qn", g("rate", "0")) or 0),
                        cdn=g("cdn") or "")
            else:
                res = douyu.live_stream_info(
                    g("room_id") or g("id") or "",
                    rate=int(g("qn", g("rate", "0")) or 0),
                    cdn=g("cdn") or "")
                if ksid and res.get("ok") and res.get("quality_notice"):
                    res["quality_notice"] = ("未取到房间的斗鱼登录信息，当前使用%s。%s" %
                                             (res["account_source"], res["quality_notice"]))
            return self._send(200, res, extra={"Cache-Control": "no-store"})
        except Exception as e:
            return self._send(200, {"ok": False, "error": str(e)})

    def _get_api_douyu_live_flv(self, path, parsed, qs, g):
        return self._proxy_douyu_flv(g("k") or g("token") or "")

    def _get_api_douyu_live_danmaku(self, path, parsed, qs, g):
        try:
            # 打开直播间期间保活发送用页面(切房间会重建)
            keep = globals().get("douyu_page_keep")
            if keep:
                try:
                    keep(g("room_id") or g("id") or "")
                except Exception:
                    pass
            return self._send(200, douyu.live_danmaku_poll(
                g("room_id") or g("id") or "",
                since=int(g("since", "0") or 0)),
                extra={"Cache-Control": "no-store"})
        except Exception as e:
            return self._send(200, {"ok": False, "items": [], "seq": 0, "error": str(e)})

    def _get_api_douyu_live_danmaku_close(self, path, parsed, qs, g):
        try:
            release = globals().get("douyu_page_release")
            if release:
                try:
                    release()
                except Exception:
                    pass
            return self._send(200, douyu.live_danmaku_close(g("room_id") or g("id") or ""))
        except Exception as e:
            return self._send(200, {"ok": False, "error": str(e)})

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

    def _post_api_watch_nickname(self, path, parsed, body):
        nickname = body.get("nickname")
        if not isinstance(nickname, str) or len(nickname.strip()) > 20:
            return self._send(400, {"error": "请输入不超过 20 个字符的昵称"})
        try:
            return self._send(200, {"nickname": _watch_client_nickname(nickname.strip())})
        except OSError:
            return self._send(500, {"error": "无法保存本地昵称"})

    def _post_api_watch_last_room(self, path, parsed, body):
        # 只保存恢复所需的信息，不记录房间密码、媒体密钥或 Cookie。
        saved = {}
        if body.get("session"):
            saved = {k: str(body.get(k) or "")[:256] for k in ("session", "base", "roomId", "name")}
            saved["persistent"] = body.get("persistent") is True
        try:
            secure_store.save_json(WATCH_LAST_ROOM_FILE, saved)
            return self._send(200, {"ok": True})
        except OSError:
            return self._send(500, {"error": "无法保存房间连接"})

    def _post_api_update_relays(self, path, parsed, body):
        cur_ver, _ = _get_relay_pool()
        out = updater.update_relays_from_github(
            DATA_RELAYS_FILE, current_relays_version=cur_ver, force=bool(body.get("force")))
        if out.get("ok"):
            _reload_relays()
            out["relays"] = _get_relays_status(probe=True)
        return self._send(200 if out.get("ok") else 502, out)

    def _post_api_update_download(self, path, parsed, body):
        out = updater.start_download(
            body.get("assetUrl"), body.get("assetName"),
            body.get("version"), body.get("sha256"), DATA_DIR)
        return self._send(200 if out.get("ok") else 400, out)

    def _post_api_update_install(self, path, parsed, body):
        fp = str(body.get("filePath") or "")
        if MOBILE_UI:
            updates_dir = os.path.abspath(os.path.join(DATA_DIR, "updates"))
            ap = os.path.abspath(fp)
            if not ap.startswith(updates_dir + os.sep) or not os.path.isfile(ap):
                return self._send(400, {"ok": False, "error": "安装包不存在，请重新下载"})
            return self._send(200, {"ok": True, "nativeInstall": True, "filePath": ap})
        out = updater.install_desktop_update(fp, DATA_DIR)
        if out.get("ok") and out.get("shouldExit"):
            threading.Timer(1.2, os._exit, args=(0,)).start()
        return self._send(200 if out.get("ok") else 400, out)

    def _post_api_watch_kook_switch_node(self, path, parsed, body):
        raw_base = str(body.get("base") or "").strip()
        parsed_opaque = watch_relay.parse_opaque_relay(raw_base)
        ksid = str(body.get("session") or "").strip()
        room_id = str(body.get("roomId") or "").strip()
        target_id = str(body.get("targetNodeId") or "").strip()
        nickname = str(body.get("nickname") or "").strip()
        if not parsed_opaque or not ksid or not room_id or not target_id:
            return self._send(400, {"ok": False, "error": "切换节点参数无效"})
        old_node_id, old_code = parsed_opaque
        old_node = _find_relay_node(old_node_id)
        target_node = _find_relay_node(target_id)
        if not old_node or not target_node or not target_node.get("enabled", True):
            return self._send(400, {"ok": False, "error": "目标服务器节点不可用"})
        if old_node["id"] == target_node["id"]:
            return self._send(200, {
                "ok": True, "unchanged": True,
                "relayUrl": "relay://%s/%s" % (old_node["id"], old_code),
                "nodeId": old_node["id"], "nodeName": old_node["name"],
            })
        owner_tok = _kook_get_owner_token(room_id)
        # 1) 从原节点导出完整快照(含成员凭证哈希、聊天记录、播放状态与信道重加密 Cookie)
        try:
            st_exp, snap = _relay_json_request(
                "POST",
                "/w/%s/api/watch/export" % old_code,
                {"session": ksid, "ownerToken": owner_tok},
                timeout=10,
                relay_url=old_node["url"],
            )
        except (OSError, http.client.HTTPException, ValueError) as e:
            return self._send(502, {"ok": False, "error": "无法从原节点导出房间：" + str(e)})
        if st_exp == 404:
            return self._send(502, {"ok": False, "error": "原服务器暂不支持迁移接口，请上传最新版 watch_relay.py 并重启"})
        if st_exp != 200 or not snap.get("ok"):
            return self._send(st_exp if st_exp >= 400 else 400, snap)
        # 2) 导入到目标节点并建立新创建者会话
        import_payload = dict(snap)
        import_payload["ownerToken"] = owner_tok
        import_payload["nickname"] = nickname or snap.get("name") or ""
        try:
            st_imp, joined = _relay_json_request(
                "POST",
                "/api/watch/kook/import",
                import_payload,
                timeout=12,
                relay_url=target_node["url"],
            )
        except (OSError, http.client.HTTPException, ValueError) as e:
            return self._send(502, {"ok": False, "error": "无法连接目标服务器节点：" + str(e)})
        if st_imp == 404:
            return self._send(502, {"ok": False, "error": "目标服务器暂不支持迁移接口，请上传最新版 watch_relay.py 并重启"})
        if st_imp != 200 or not joined.get("ok"):
            return self._send(st_imp if st_imp >= 400 else 400, joined)
        new_code = str(joined.get("code") or "")
        new_sid = str(joined.get("sessionId") or "")
        new_base = "relay://%s/%s" % (target_node["id"], new_code)
        # 3) 迁移本机内存中的房间 Cookie 缓存至新会话
        with _watch_kook_lock:
            prev_ck = _watch_kook_cookies.pop(ksid, None)
            if new_sid:
                _watch_kook_cookies[new_sid] = {
                    "code": new_code,
                    "roomId": str(joined.get("roomId") or room_id),
                    "relayUrl": str(target_node.get("url") or ""),
                    "cookies": (prev_ck.get("cookies") if isinstance(prev_ck, dict) else {}) or {},
                }
        if new_sid and joined.get("hasCookie") and joined.get("mediaKey"):
            if not (_watch_kook_cookies.get(new_sid) or {}).get("cookies"):
                _kook_fetch_and_cache_cookies(
                    new_code, new_sid, joined.get("mediaKey"), room_id, relay_url=target_node["url"])
        # 4) 通知旧节点向所有在线成员广播 room-migrated 并在 2 秒后清理旧房间
        try:
            _relay_json_request(
                "POST",
                "/w/%s/api/watch/migrate-done" % old_code,
                {
                    "session": ksid,
                    "ownerToken": owner_tok,
                    "newBase": new_base,
                    "newNodeId": target_node["id"],
                    "newNodeName": target_node["name"],
                },
                timeout=6,
                relay_url=old_node["url"],
            )
        except Exception:
            pass
        joined["relayUrl"] = new_base
        joined["nodeId"] = target_node["id"]
        joined["nodeName"] = target_node["name"]
        return self._send(200, joined)

    def _post_api_watch_kook_cookie_sync(self, path, parsed, body):
        raw_base = str(body.get("base") or "").strip()
        parsed_opaque = watch_relay.parse_opaque_relay(raw_base)
        ksid = str(body.get("session") or "").strip()
        room_id = str(body.get("roomId") or "").strip()
        if not parsed_opaque or not ksid or not room_id:
            return self._send(400, {"ok": False, "error": "持久房间参数无效"})
        node = _find_relay_node(parsed_opaque[0])
        if not node:
            return self._send(400, {"ok": False, "error": "房间所属节点不在允许列表中"})
        status, out = _kook_sync_cookies_to_room(parsed_opaque[1], ksid, room_id, relay_url=node["url"])
        return self._send(status, out)

    def _post_api_watch_kook_cookie_refresh(self, path, parsed, body):
        raw_base = str(body.get("base") or "").strip()
        parsed_opaque = watch_relay.parse_opaque_relay(raw_base)
        ksid = str(body.get("session") or "").strip()
        mkey = str(body.get("mediaKey") or "").strip()
        room_id = str(body.get("roomId") or "").strip()
        if not parsed_opaque or not ksid or not mkey:
            return self._send(400, {"ok": False, "error": "持久房间参数无效"})
        node = _find_relay_node(parsed_opaque[0])
        if not node:
            return self._send(400, {"ok": False, "error": "房间所属节点不在允许列表中"})
        ok = _kook_fetch_and_cache_cookies(parsed_opaque[1], ksid, mkey, room_id, relay_url=node["url"])
        return self._send(200, {"ok": True, "hasCookie": bool(ok)})

    def _post_api_watch_create(self, path, parsed, body):
        scope = body.get("scope")
        if scope == "kook":
            # KOOK 持久房间: 仅在注册时选择延迟最低的允许节点创建并持久化
            payload = {
                "nickname": body.get("nickname") or "",
                "roomName": body.get("roomName") or body.get("nickname") or "",
                "roomCode": body.get("roomCode") or "",
                "password": body.get("password") or "",
                "memberLimit": body.get("memberLimit", 0),
                "mediaMode": body.get("mediaMode") or "all",
            }
            dev_owner_tok = _device_kook_owner_token()
            if dev_owner_tok:
                payload["ownerToken"] = dev_owner_tok
            cookies = _collect_shareable_cookies()
            cookies, cookie_meta = _select_room_cookies(cookies, {})
            if cookies:
                nonce = secrets.token_urlsafe(16)
                try:
                    payload["cookieEnvelope"] = watch_relay.seal_wire("create|" + nonce, cookies)
                    payload["cookieNonce"] = nonce
                except ValueError:
                    cookies = {}
            try:
                node, latency_ms = _select_register_relay(body.get("nodeId"))
                status, out = _relay_json_request(
                    "POST", "/api/watch/kook/create", payload, timeout=10, relay_url=node["url"])
            except (ConnectionResetError, http.client.RemoteDisconnected) as e:
                return self._send(502, {
                    "ok": False,
                    "error": "服务器断开了持久房间创建连接（请确认已将最新 watch_relay.py 上传到服务器并重启）：" + str(e),
                })
            except (OSError, http.client.HTTPException, ValueError) as e:
                return self._send(502, {"ok": False, "error": "无法连接持久房间服务器：" + str(e)})
            if status == 404:
                return self._send(502, {
                    "ok": False,
                    "error": "服务器暂不支持 KOOK 持久房间接口，请将最新版 watch_relay.py 上传到服务器并重启",
                })
            if status != 200 or not out.get("ok"):
                return self._send(status if status >= 400 else 400, out)
            owner_token = out.pop("ownerToken", "")
            if owner_token and out.get("roomId"):
                _kook_save_owner_token(out["roomId"], owner_token)
            code = out.get("code") or ""
            ksid = out.get("sessionId") or ""
            if code and ksid:
                cookies = _kook_confirmed_cookies(out, cookies)
                with _watch_kook_lock:
                    _watch_kook_cookies[ksid] = {
                        "code": code,
                        "roomId": str(out.get("roomId") or ""),
                        "relayUrl": str(node.get("url") or ""),
                        "cookies": cookies,
                    }
                out["relayUrl"] = "relay://%s/%s" % (node["id"], code)
                out["nodeId"] = node["id"]
                out["nodeName"] = node["name"]
                out["latencyMs"] = latency_ms
                _watch_cookie_meta_save(out.get("roomId"), cookie_meta)
            return self._send(200, out)
        native_ips = body.get("lanIps") if MOBILE_UI else None
        server_room = scope == "server"
        if isinstance(native_ips, list):
            native_ips = _watch_native_lan_ips(native_ips)
            if not native_ips and not server_room:
                return self._send(409, {"error": "手机未取得 Wi-Fi 局域网地址，请连上 Wi-Fi 后重试"})
        else:
            native_ips = None
        with WATCH.cond:
            previous_host = WATCH.host_id
            out = WATCH.create(body)
        if not out.get("ok"):
            return self._send(400, out)
        _watch_stop_relay(previous_host)
        sid = out.get("sessionId")
        if sid:
            if server_room:
                with _watch_lan_lock:
                    old_listeners = _watch_lan_servers[:]
                    _watch_lan_servers.clear()
                for listener in old_listeners:
                    listener.shutdown()
                    listener.server_close()
                relay = _watch_start_relay(sid, preferred_node_id=body.get("nodeId"))
                if not relay["ok"]:
                    WATCH.leave(sid)
                    return self._send(502, relay)
                out.update(relay)
                out["sessionId"] = _watch_public_id(sid, create=True)
                return self._send(200, out)
            urls = _watch_ensure_lan() if native_ips is None else _watch_ensure_lan(native_ips)
            if native_ips is not None and not urls:
                WATCH.leave(sid)
                return self._send(503, {"error": "无法在手机的 Wi-Fi 地址上启动房间，请重新连接 Wi-Fi 后重试"})
            out["sessionId"] = _watch_public_id(sid, create=True)
            out["lanUrls"] = urls
        return self._send(200, out)

    def _post_api_watch_host_restore(self, path, parsed, body):
        public_sid = str(body.get("session") or "")
        private_sid = _watch_private_id(public_sid)
        if public_sid and not private_sid:
            with WATCH.cond:
                if public_sid in WATCH.sessions:
                    private_sid = public_sid
        body = dict(body, session=private_sid)
        out = WATCH.reconnect_host(body)
        sid = out.get("sessionId")
        if sid:
            out["sessionId"] = _watch_public_id(sid, create=True)
            out["lanUrls"] = _watch_ensure_lan()
        return self._send(200 if out.get("ok") else 403, out)

    def _post_api_watch_join(self, path, parsed, body):
        out = WATCH.join(body)
        sid = out.get("sessionId")
        if sid:
            out["sessionId"] = _watch_public_id(sid, create=True)
        return self._send(200, out)

    def _post_api_room_commit(self, path, parsed, body):
        out = _room_commit(body)
        return self._send(200 if out.get("ok") else 400, out)

    def _post_api_room_discovery(self, path, parsed, body):
        if body.get("t") not in ("join", "offer", "answer", "bye"):
            return self._send(400, {"ok": False, "error": "类型无效"})
        return self._send(200, {"ok": discovery.send(body)})

    def _post_api_search_history(self, path, parsed, body):
        items = body.get("items") if isinstance(body, dict) else []
        if not isinstance(items, list):
            return self._send(400, {"error": "搜索记录格式无效"})
        saved = _save_search_history(items)
        return self._send(200, {"ok": True, "items": saved})

    def _post_api_queue(self, path, parsed, body):
        err = _validate_queue(body)
        if err:
            return self._send(400, {"error": "队列数据无效: " + err})
        with _queue_lock:
            _save_queue(body)
        return self._send(200, {"ok": True})

    def _post_api_settings(self, path, parsed, body):
        err = _validate_settings(body)
        if err:
            return self._send(400, {"error": "设置数据无效: " + err})
        if "appearance" in body:
            body = dict(body, appearance=_normalize_appearance(body.get("appearance")))
        if "audioQuality" in body:
            body = dict(body, audioQuality=_normalize_audio_quality(body.get("audioQuality")))
        _save_settings(body)
        if "audioQuality" in body:
            _set_audio_quality(body["audioQuality"])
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
        if raw_appearance not in _APPEARANCE_STYLES and raw_appearance not in ("capsule", "glass-light"):
            return self._send(400, {"error": "界面样式无效"})
        appearance = _normalize_appearance(raw_appearance)
        patch = {"appearance": appearance}
        if "audioQuality" in body:
            aq = str(body.get("audioQuality") or "").strip().lower()
            if aq not in _AUDIO_QUALITIES:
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
            err = _validate_proxy(body["proxy"])
            if err:
                return self._send(400, {"error": _proxy_error_text(err)})
            patch["proxy"] = _normalize_proxy_out(body["proxy"])
        if "githubAccel" in body:
            err = _validate_github_accel(body["githubAccel"])
            if err:
                return self._send(400, {"error": _github_accel_error_text(err)})
            patch["githubAccel"] = _normalize_github_accel_out(body["githubAccel"])
        if "skin" in body:
            err = _validate_skin(body["skin"])
            if err:
                return self._send(400, {"error": "皮肤配置无效: " + err})
            patch["skin"] = body["skin"]
        _save_settings(patch, merge=True)
        if "proxy" in patch:
            try:
                common.configure_proxy(patch["proxy"])
            except Exception as e:
                return self._send(400, {"error": "代理配置失败: %s" % e})
        if "githubAccel" in patch:
            updater.configure_github_accel(patch["githubAccel"])
        if "audioQuality" in patch:
            _set_audio_quality(patch["audioQuality"])
        st = _load_settings()
        saved_cols = st.get("biliFeedCols")
        if not isinstance(saved_cols, int) or isinstance(saved_cols, bool) or saved_cols not in (1, 2, 3, 4, 5):
            saved_cols = 2
        return self._send(200, {
            "ok": True,
            "appearance": _normalize_appearance(st.get("appearance", appearance)),
            "audioQuality": _normalize_audio_quality(st.get("audioQuality")),
            "biliAnonymous": bool(st.get("biliAnonymous", False)),
            "biliFeedCols": saved_cols,
            "proxy": _normalize_proxy_out(st.get("proxy")),
            "githubAccel": _normalize_github_accel_out(st.get("githubAccel")),
            "skin": st.get("skin") if isinstance(st.get("skin"), dict) else {
                "enabled": False, "type": "", "url": "", "data": "", "fit": "cover", "name": "", "size": 0
            },
        })

    def _post_api_netease_manual(self, path, parsed, body):
        return self._send(200, netease.manual_cookie(body.get("cookie", "")))

    def _post_api_netease_sms_send(self, path, parsed, body):
        try:
            return self._send(200, netease.sms_send(
                body.get("phone", ""), body.get("ctcode", "86")))
        except Exception as e:
            return self._send(200, {"error": str(e)})

    def _post_api_netease_sms_login(self, path, parsed, body):
        try:
            return self._send(200, netease.login_cellphone(
                body.get("phone", ""), body.get("captcha", ""),
                body.get("ctcode", "86")))
        except Exception as e:
            return self._send(200, {"error": str(e)})

    def _post_api_netease_logout(self, path, parsed, body):
        return self._send(200, netease.logout())

    def _post_api_qq_manual(self, path, parsed, body):
        return self._send(200, qq.manual_cookie(body.get("cookie", "")))

    def _post_api_qq_refresh(self, path, parsed, body):
        return self._send(200, qq.refresh_cookie(force=True))

    def _post_api_qq_logout(self, path, parsed, body):
        return self._send(200, qq.logout())

    def _post_api_bili_logout(self, path, parsed, body):
        return self._send(200, bilibili.logout())

    def _post_api_bili_manual(self, path, parsed, body):
        return self._send(200, bilibili.manual_cookie(body.get("cookie", "")))

    def _post_api_douyin_manual(self, path, parsed, body):
        return self._send(200, douyin.manual_cookie(body.get("cookie", "")))

    def _post_api_douyin_logout(self, path, parsed, body):
        return self._send(200, douyin.logout())

    def _post_api_douyu_manual(self, path, parsed, body):
        return self._send(200, douyu.manual_cookie(body.get("cookie", "")))

    def _post_api_douyu_logout(self, path, parsed, body):
        return self._send(200, douyu.logout())

    def _post_api_douyu_live_history(self, path, parsed, body):
        try:
            return self._send(200, douyu.update_live_history(body))
        except OSError:
            return self._send(500, {"ok": False, "error": "无法保存斗鱼观看历史"})

    def _post_api_douyu_live_send_dm(self, path, parsed, body):
        try:
            room = body.get("room_id") or body.get("id") or 0
            text = body.get("text") or body.get("msg") or ""
            res = douyu.live_send_danmaku(room, text, color=body.get("color", 0))
            if not res.get("ok"):
                # ws 直连会被斗鱼按会话风控拒绝(288), 回退到官方页面内真实输入发送
                hook = globals().get("douyu_page_sender")
                if hook:
                    alt = hook(room, text)
                    if alt and alt.get("ok"):
                        res = alt
            if res.get("ok"):
                # 自己发的弹幕立即本地回显, 不必等服务端广播回来
                try:
                    ck = douyu.export_cookie() or {}
                    nick = douyu._decode_name(
                        ck.get("acf_nickname") or ck.get("acf_username") or "") or "我"
                    douyu.queue_local_danmaku(room, text, nick)
                except Exception:
                    pass
            return self._send(200, res)
        except Exception as e:
            return self._send(200, {"ok": False, "error": str(e)})

    def _post_api_bili_send_dm(self, path, parsed, body):
        try:
            s = {"id": body.get("id"), "extra": body.get("extra") or {}}
            return self._send(200, bilibili.send_danmaku(
                s, body.get("text", ""), body.get("mode", 1),
                body.get("color", 16777215), body.get("fontsize", 25),
                body.get("progress", 0), body.get("length", 0)))
        except Exception as e:
            return self._send(200, {"ok": False, "error": str(e)})

    def _post_api_bili_share(self, path, parsed, body):
        try:
            s = {"id": body.get("id"), "extra": body.get("extra") or {}}
            return self._send(200, bilibili.share_url(s))
        except Exception as e:
            return self._send(200, {"ok": False, "error": str(e)})

    def _post_api_bili_like(self, path, parsed, body):
        try:
            s = {"id": body.get("id"), "extra": body.get("extra") or {}}
            return self._send(200, bilibili.like_video(s, body.get("like", 1)))
        except Exception as e:
            return self._send(200, {"ok": False, "error": str(e)})

    def _post_api_bili_coin(self, path, parsed, body):
        try:
            s = {"id": body.get("id"), "extra": body.get("extra") or {}}
            return self._send(200, bilibili.coin_video(
                s, body.get("multiply", 1), body.get("select_like", 0)))
        except Exception as e:
            return self._send(200, {"ok": False, "error": str(e)})

    def _post_api_bili_cmt_like(self, path, parsed, body):
        try:
            s = {"id": body.get("id"), "extra": body.get("extra") or {}}
            return self._send(200, bilibili.like_comment(
                s, body.get("rpid"), body.get("like", 1)))
        except Exception as e:
            return self._send(200, {"ok": False, "error": str(e)})

    def _post_api_bili_cmt_post(self, path, parsed, body):
        try:
            s = {"id": body.get("id"), "extra": body.get("extra") or {}}
            return self._send(200, bilibili.post_comment(
                s, body.get("text", ""), body.get("root", 0), body.get("parent", 0)))
        except Exception as e:
            return self._send(200, {"ok": False, "error": str(e)})

    def _post_api_bili_cmt_del(self, path, parsed, body):
        try:
            s = {"id": body.get("id"), "extra": body.get("extra") or {}}
            return self._send(200, bilibili.delete_comment(
                s, body.get("rpid")))
        except Exception as e:
            return self._send(200, {"ok": False, "error": str(e)})

    def _post_api_bili_follow(self, path, parsed, body):
        try:
            return self._send(200, bilibili.follow_up(
                mid=body.get("mid"),
                bvid=body.get("bvid"),
                follow=body.get("follow", 1)))
        except Exception as e:
            return self._send(200, {"ok": False, "error": str(e)})

    def _post_api_bili_live_send_dm(self, path, parsed, body):
        try:
            return self._send(200, bilibili.live_send_danmaku(
                body.get("room_id") or body.get("id") or 0,
                body.get("text") or body.get("msg") or "",
                color=body.get("color", 16777215)))
        except Exception as e:
            return self._send(200, {"ok": False, "error": str(e)})

    def _post_api_bili_history_report(self, path, parsed, body):
        if bool(_load_settings().get("biliAnonymous", False)):
            return self._send(200, {"ok": True, "skipped": True, "anonymous": True})
        try:
            s = {"id": body.get("id"), "extra": body.get("extra") or {}}
            return self._send(200, bilibili.report_history(
                s, progress=body.get("progress", 0),
                finished=bool(body.get("finished")),
                started=bool(body.get("started"))))
        except Exception as e:
            return self._send(200, {"ok": False, "error": str(e)})

    def _post_api_bili_history_delete(self, path, parsed, body):
        try:
            return self._send(200, bilibili.delete_history(
                kid=body.get("kid") or "",
                aid=body.get("aid") or 0,
                bvid=body.get("bvid") or body.get("id") or "",
                business=body.get("business") or "archive"))
        except Exception as e:
            return self._send(200, {"ok": False, "error": str(e)})

    def _post_api_bili_history_clear(self, path, parsed, body):
        try:
            return self._send(200, bilibili.clear_history())
        except Exception as e:
            return self._send(200, {"ok": False, "error": str(e)})

    def _post_api_bili_history_shadow(self, path, parsed, body):
        try:
            return self._send(200, bilibili.set_history_shadow(bool(body.get("paused"))))
        except Exception as e:
            return self._send(200, {"ok": False, "error": str(e)})

    def _post_api_dl_add(self, path, parsed, body):
        song = body.get("song") or {}
        if not song.get("source") or not song.get("id"):
            return self._send(200, {"error": "歌曲信息无效"})
        req_q = body.get("quality") or None
        tid = _dl_enqueue(song, quality=req_q)
        return self._send(200, {"ok": True, "task_id": tid})

    def _post_api_dl_clear(self, path, parsed, body):
        _dl_clear_finished()
        return self._send(200, {"ok": True})

    def _post_api_dl_retry(self, path, parsed, body):
        ok = _dl_retry(body.get("task_id") or "")
        return self._send(200, {"ok": True} if ok else {"error": "任务不存在或无需重试"})

    def _post_api_dl_cancel(self, path, parsed, body):
        ok = _dl_cancel(body.get("task_id") or "")
        return self._send(200, {"ok": True} if ok else {"error": "任务不存在或已结束"})

    def _post_api_dl_delete(self, path, parsed, body):
        fname = os.path.basename(body.get("file") or "")
        if not fname:
            return self._send(200, {"error": "参数无效"})
        fp = os.path.join(DL_DIR, fname)
        try:
            with _dl_lock:
                if os.path.isfile(fp):
                    os.remove(fp)
                _dl_save([it for it in _dl_load() if it.get("file") != fname])
        except Exception as e:
            return self._send(200, {"error": "删除失败: %s" % e})
        return self._send(200, {"ok": True})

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

    def _watch_peer(self, path, qs):
        endpoint = path.removeprefix("/api/watch/peer/")
        allowed = ({"events", "media-grant", "metadata", "proxy", "search", "chat-history"} if self.command == "GET"
                   else {"join", "resume", "chat", "leave", "command", "permissions", "delete"})
        if endpoint not in allowed:
            return self._send(404, {"error": "不支持的一起看请求"})
        try:
            raw_host = (qs.get("host") or [""])[0].strip()
            parsed_opaque = watch_relay.parse_opaque_relay(raw_host)
            if parsed_opaque:
                # 不透明中继地址由后端内部按加密白名单映射为真实中继, 前端与网络面板不暴露服务器 IP
                node = _find_relay_node(parsed_opaque[0])
                if not node:
                    raise ValueError
                configured = urllib.parse.urlsplit(node["url"])
                target = urllib.parse.urlsplit("%s://%s/w/%s" % (configured.scheme, configured.netloc, parsed_opaque[1]))
                relayed = True
                hostname = target.hostname
                port = target.port or (443 if target.scheme == "https" else 80)
            else:
                target = urllib.parse.urlsplit(raw_host)
                relayed = bool(re.fullmatch(r"/w/[A-Za-z0-9_-]{32}", target.path))
                hostname = target.hostname
                port = target.port or (443 if target.scheme == "https" else 80)
                if (target.scheme not in ("http", "https") or not hostname or target.username is not None or
                        target.query or target.fragment or (target.path and not relayed)):
                    raise ValueError
                if not relayed:
                    ip = ipaddress.IPv4Address(hostname)
                    if not target.port or not any(ip in network for network in _ROOM_RFC1918):
                        raise ValueError
                else:
                    if not _is_allowed_relay_origin(target.scheme, target.netloc):
                        raise ValueError
        except (TypeError, ValueError):
            return self._send(400, {"error": "请填写房主分享的完整地址"})
        query = urllib.parse.urlencode({key: value for key, value in qs.items() if key not in ("host", "t")},
                                       doseq=True)
        route = "/proxy" if endpoint == "proxy" else "/api/watch/" + endpoint
        if relayed:
            route = target.path + route
        headers = {}
        data = None
        post_body = None
        if self.command == "POST":
            body = self._json_body()
            if body is None:
                return self._send(400, {"error": "请求体无效"})
            post_body = body
            uses_identity = endpoint in ("join", "delete") or (endpoint == "resume" and body.get("persistent") is True)
            if relayed and uses_identity and body.get("roomId"):
                saved_owner = _kook_get_owner_token(body.get("roomId"))
                saved_member = _kook_get_member_token(body.get("roomId")) if endpoint != "delete" else ""
                if saved_owner or saved_member:
                    body = dict(body)
                    if saved_owner:
                        body["ownerToken"] = saved_owner
                    if saved_member:
                        body["memberToken"] = saved_member
            if relayed and endpoint in ("leave", "delete") and body.get("session"):
                _kook_clear_session(body.get("session"))
            data = json.dumps(body).encode()
            headers["Content-Type"] = "application/json"
        elif endpoint == "proxy" and self.headers.get("Range"):
            headers["Range"] = self.headers["Range"]
        def open_peer_conn(conn_timeout):
            return common.open_http_connection(target.scheme, hostname, port,
                                               timeout=conn_timeout, use_proxy=relayed)
        if endpoint == "proxy":
            cache_key = (
                "peer",
                "%s://%s%s" % (target.scheme, target.netloc, target.path),
                (qs.get("source") or [""])[0],
                (qs.get("id") or [""])[0],
                (qs.get("cid") or [""])[0],
                (qs.get("kind") or ["audio"])[0],
                (qs.get("qn") or [""])[0],
            )
            peer_path = route + ("?" + query if query else "")
            meta_route = (target.path if relayed else "") + "/api/watch/metadata"
            kind_str = (qs.get("kind") or ["audio"])[0]
            meta_kind = "stream_video" if kind_str == "video" else "stream_audio"
            watch_sid = (qs.get("watch_session") or [""])[0]
            watch_key = (qs.get("watch_key") or [""])[0]
            source_q = (qs.get("source") or [""])[0]
            id_q = (qs.get("id") or [""])[0]
            cid_q = (qs.get("cid") or [""])[0]
            ep_id_q = (qs.get("ep_id") or [""])[0]
            qn_q = (qs.get("qn") or [""])[0]

            def _resolve_local_fallback(refresh=False):
                """当房主无法给出直链时, 尝试由成员本机音源直接解析公网流."""
                src_mod = SRC.get(source_q)
                allowed_mods = (bilibili, douyin) if kind_str == "video" else (netease, qq, migu, bilibili, douyin)
                if src_mod not in allowed_mods or not id_q:
                    return None
                extra_local = {}
                extra_raw = (qs.get("extra") or [""])[0]
                if extra_raw:
                    try:
                        parsed_extra = json.loads(extra_raw)
                        if isinstance(parsed_extra, dict):
                            extra_local.update(parsed_extra)
                    except Exception:
                        pass
                if cid_q:
                    extra_local["cid"] = int(cid_q) if cid_q.isdigit() else cid_q
                if ep_id_q:
                    extra_local["ep_id"] = int(ep_id_q) if ep_id_q.isdigit() else ep_id_q
                song_local = {"id": id_q, "extra": extra_local}
                try:
                    if refresh and hasattr(src_mod, "invalidate_stream_cache"):
                        src_mod.invalidate_stream_cache(id_q)
                    if kind_str == "video":
                        info = src_mod.get_video(song_local, qn=qn_q or 127)
                    else:
                        info = _call_get_stream(src_mod, song_local)
                except Exception:
                    return None
                if not isinstance(info, dict) or info.get("error") or not info.get("url"):
                    return None
                segs = [u for u in (info.get("segments") or []) if isinstance(u, str) and u and u != info["url"]]
                cands = [info["url"]] + [u for u in (info.get("backup_urls") or [])
                                         if isinstance(u, str) and u != info["url"]]
                safe_urls = [u for u in cands if _is_safe_public_url(u)]
                safe_segs = [u for u in segs if _is_safe_public_url(u)]
                if not safe_urls:
                    return None
                safe_hdrs = {"User-Agent": UA}
                for hk in ("Referer", "User-Agent", "Origin"):
                    hv = (info.get("headers") or {}).get(hk)
                    if isinstance(hv, str) and hv and "\r" not in hv and "\n" not in hv:
                        safe_hdrs[hk] = hv
                return {"urls": safe_urls, "segments": safe_segs, "headers": safe_hdrs,
                        "source": "local", "failed": False, "fails": 0}

            def _resolve_direct_from_host(refresh=False, force_local=False):
                allowed_srcs = ("bilibili", "douyin") if kind_str == "video" else ("netease", "qq", "migu", "bilibili", "douyin")
                if not watch_sid or not watch_key or source_q not in allowed_srcs:
                    return None
                now = time.monotonic()
                if not refresh and not force_local:
                    with _PEER_DIRECT_LOCK:
                        rec = _PEER_DIRECT_CACHE.get(cache_key)
                    if rec:
                        ttl = _PEER_DIRECT_FAIL_TTL if rec[1].get("failed") else _PEER_DIRECT_TTL
                        if now - rec[0] < ttl:
                            return None if rec[1].get("failed") else rec[1]
                entry_val = None
                if force_local:
                    entry_val = _resolve_local_fallback(refresh)
                else:
                    params = {
                        "session": watch_sid,
                        "watch_key": watch_key,
                        "kind": meta_kind,
                        "source": source_q,
                        "id": id_q,
                        "cid": cid_q,
                        "qn": qn_q,
                    }
                    if refresh:
                        params["refresh"] = "1"
                    info = None
                    host_unsupported = False
                    for attempt in range(2):
                        conn = open_peer_conn(8)
                        try:
                            conn.request("GET", meta_route + "?" + urllib.parse.urlencode(params))
                            resp = conn.getresponse()
                            raw = resp.read(256 * 1024)
                            if resp.status == 200:
                                info = json.loads(raw.decode("utf-8", "replace"))
                                break
                            if resp.status in (400, 404):
                                host_unsupported = True
                                break
                        except Exception:
                            if attempt == 0:
                                time.sleep(0.2)
                                continue
                        finally:
                            conn.close()

                    if isinstance(info, dict) and info.get("direct") and info.get("url"):
                        cands = [info["url"]] + [u for u in (info.get("backup_urls") or [])
                                                 if isinstance(u, str) and u != info["url"]]
                        segs = [u for u in (info.get("segments") or [])
                                if isinstance(u, str) and u and u != info["url"]]
                        safe_urls = [u for u in cands if _is_safe_public_url(u)]
                        safe_segs = [u for u in segs if _is_safe_public_url(u)]
                        if safe_urls:
                            safe_hdrs = {"User-Agent": UA}
                            for hk in ("Referer", "User-Agent", "Origin"):
                                hv = (info.get("headers") or {}).get(hk)
                                if isinstance(hv, str) and hv and "\r" not in hv and "\n" not in hv:
                                    safe_hdrs[hk] = hv
                            entry_val = {"urls": safe_urls, "segments": safe_segs, "headers": safe_hdrs,
                                         "source": "host", "failed": False, "fails": 0}
                    if entry_val is None and (relayed or host_unsupported or
                                              (isinstance(info, dict) and info.get("direct") is False)):
                        # 服务器开房或旧版/安卓房主无法给出直链时, 用成员本机音源解析直连 CDN(不消耗中继流量)
                        entry_val = _resolve_local_fallback(refresh)
                if entry_val is None:
                    with _PEER_DIRECT_LOCK:
                        _PEER_DIRECT_CACHE[cache_key] = (now, {"failed": True, "fails": 2})
                    return None
                with _PEER_DIRECT_LOCK:
                    if len(_PEER_DIRECT_CACHE) >= 128:
                        oldest = min(_PEER_DIRECT_CACHE.items(), key=lambda kv: kv[1][0])[0]
                        _PEER_DIRECT_CACHE.pop(oldest, None)
                    _PEER_DIRECT_CACHE[cache_key] = (now, entry_val)
                return entry_val

            def _stream_direct_fallback(direct):
                """直连 CDN 非分块/多分片流式转发(成员本机直连公网 CDN, 零中继服务器流量)."""
                rng = self.headers.get("Range")
                segs = list(direct.get("segments") or [])
                m = re.match(r"bytes=(\d+)-", rng or "")
                multi = bool(segs) and (not rng or (m and int(m.group(1)) == 0))
                req_headers = dict(direct["headers"])
                if rng and not multi:
                    req_headers["Range"] = rng
                resp = None
                last_exc = None
                for u_cand in _order_cdn_urls(direct["urls"]):
                    try:
                        resp = urllib.request.urlopen(
                            urllib.request.Request(u_cand, headers=req_headers), timeout=20)
                        break
                    except Exception as e:
                        last_exc = e
                if resp is None:
                    return self._send(502, {"error": "直连视频源失败: %s" % last_exc})
                _set_stream_timeout(resp, 180)
                code = resp.getcode()
                self.send_response(code if not multi else 200)
                if not multi:
                    self.send_header("Accept-Ranges", "bytes")
                    self.send_header("Cache-Control", "private, max-age=3600")
                    for h in ("Content-Type", "Content-Length", "Content-Range"):
                        v = resp.headers.get(h)
                        if v:
                            self.send_header(h, v)
                else:
                    ctype = resp.headers.get("Content-Type")
                    if ctype:
                        self.send_header("Content-Type", ctype)
                    self.send_header("Accept-Ranges", "none")
                    self.send_header("Connection", "close")
                    self.close_connection = True
                self.end_headers()

                def _pump_direct(r):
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

                if not _pump_direct(resp):
                    return
                if multi:
                    seg_headers = dict(direct["headers"])
                    for u in segs:
                        try:
                            r2 = urllib.request.urlopen(
                                urllib.request.Request(u, headers=seg_headers), timeout=20)
                            _set_stream_timeout(r2, 180)
                        except Exception:
                            break
                        if not _pump_direct(r2):
                            break

            def _fetch_peer_chunk(start, end):
                # 1) 优先直连公网 CDN 拉取 512KB 分块(Keep-Alive 复用, 零房主上行/零中继流量)
                direct = _resolve_direct_from_host(False)
                if direct:
                    code, hdrs, body_bytes = _http_fetch_range(
                        direct["urls"], direct["headers"], start, end, timeout=15)
                    if code in (200, 206) and body_bytes:
                        return code, hdrs, body_bytes
                    if code in (403, 410):
                        refreshed = _resolve_direct_from_host(True)
                        if refreshed:
                            code2, hdrs2, body2 = _http_fetch_range(
                                refreshed["urls"], refreshed["headers"], start, end, timeout=15)
                            if code2 in (200, 206) and body2:
                                return code2, hdrs2, body2
                    # 若房主直链受 IP 校验/网络限制, 在走代理前先尝试成员本机解析直连 CDN
                    if direct.get("source") != "local":
                        local_direct = _resolve_direct_from_host(force_local=True)
                        if local_direct:
                            code3, hdrs3, body3 = _http_fetch_range(
                                local_direct["urls"], local_direct["headers"], start, end, timeout=15)
                            if code3 in (200, 206) and body3:
                                return code3, hdrs3, body3
                    if not relayed:
                        with _PEER_DIRECT_LOCK:
                            fails = int(direct.get("fails", 0)) + 1
                            if fails >= 2:
                                _PEER_DIRECT_CACHE[cache_key] = (time.monotonic(), {"failed": True, "fails": fails})
                            else:
                                direct["fails"] = fails

                # 服务器开房严禁回退走中继服务器转发音视频流(避免产生服务器大流量)
                if relayed:
                    return (502, {"Content-Type": "application/json; charset=utf-8"},
                            json.dumps({"error": "直连视频源失败（中继服务器不转发音视频流）"},
                                       ensure_ascii=False).encode("utf-8"))

                # 2) 纯局域网房间才允许回退走房主内网 /proxy (零公网服务器流量)
                peer_url_full = "%s://%s:%d%s" % (target.scheme, hostname, port, peer_path)
                last = (502, {"Content-Type": "application/json; charset=utf-8"},
                        json.dumps({"error": "无法连接房主，请确认在同一局域网"},
                                   ensure_ascii=False).encode("utf-8"))
                for attempt in range(2):
                    try:
                        code, hdrs, body_bytes = _UPSTREAM_POOL.get_range(
                            peer_url_full, {}, start, end, timeout=27)
                        if code in (429, 502, 503, 504) and attempt == 0:
                            last = (code, hdrs, body_bytes)
                            time.sleep(0.25)
                            continue
                        return code, hdrs, body_bytes
                    except (OSError, http.client.HTTPException):
                        if attempt == 0:
                            time.sleep(0.25)
                            continue
                        return last
                return last

            # 多分片旧版流直接由成员本机直连 CDN 接力, 不走磁盘分块缓存也不走中继
            refresh = _new_watch_retry((qs.get("watch_retry") or [""])[0], cache_key)
            direct_meta = _resolve_direct_from_host(refresh)
            if direct_meta and direct_meta.get("segments"):
                return _stream_direct_fallback(direct_meta)

            if MEDIA_CACHE.serve(self, cache_key, self.headers.get("Range"),
                                 _fetch_peer_chunk, cache_control="private, max-age=3600",
                                 prefetch=True):
                return
            if relayed:
                direct_meta = _resolve_direct_from_host(False) or _resolve_direct_from_host(force_local=True)
                if direct_meta:
                    return _stream_direct_fallback(direct_meta)
                return self._send(502, {"error": "无法直连视频源（中继服务器不转发音视频流）"})

        timeout = 8 if endpoint in ("join", "resume", "media-grant", "chat", "leave", "command", "permissions", "delete") else 27
        connection = open_peer_conn(timeout)
        try:
            try:
                connection.request(self.command, route + ("?" + query if query else ""), body=data, headers=headers)
                response = connection.getresponse()
            except (OSError, http.client.HTTPException):
                return self._send(502, {"error": "无法连接中继服务器" if relayed else "无法连接房主，请确认在同一局域网"})
            if not relayed and endpoint in ("join", "resume") and response.status == 200:
                # 局域网房间: 直接从房主入房响应里取账号信封, 无需额外监听服务
                raw_resp = response.read(watch_relay.MAX_BODY)
                try:
                    parsed_resp = json.loads(raw_resp.decode("utf-8", "replace"))
                except Exception:
                    parsed_resp = None
                if isinstance(parsed_resp, dict):
                    _watch_cache_host_cookies(parsed_resp)
                    raw_resp = json.dumps(parsed_resp, ensure_ascii=False).encode("utf-8")
                connection.close()
                return self._send(200, raw_resp, response.getheader("Content-Type") or "application/json",
                                  {"Cache-Control": "no-store"})
            if relayed and endpoint in ("join", "resume") and response.status == 403:
                raw_error = response.read(watch_relay.MAX_BODY)
                try:
                    error = json.loads(raw_error)
                except ValueError:
                    error = {}
                if endpoint == "resume":
                    _kook_clear_session(post_body.get("session"))
                # 满员不影响成员身份，不能清除下一次重连所需的凭证。
                if isinstance(error, dict) and (error.get("code") == "watch-session-ended" or
                        (not post_body.get("password") and "密码" in str(error.get("error") or ""))):
                    _kook_del_member_token(post_body.get("roomId"))
                return self._send(403, raw_error)
            if relayed and endpoint in ("join", "resume", "delete") and response.status == 200:
                raw_resp = response.read(watch_relay.MAX_BODY)
                try:
                    parsed_resp = json.loads(raw_resp.decode("utf-8", "replace"))
                except Exception:
                    parsed_resp = None
                if isinstance(parsed_resp, dict):
                    if endpoint in ("join", "resume") and parsed_resp.get("persistent"):
                        ksid = str(parsed_resp.get("sessionId") or "")
                        if endpoint == "resume" and ksid and ksid != post_body.get("session"):
                            _kook_clear_session(post_body.get("session"))
                        mkey = str(parsed_resp.get("mediaKey") or "")
                        rcode = target.path.removeprefix("/w/")
                        rid = str(parsed_resp.get("roomId") or "")
                        member_tok = parsed_resp.pop("memberToken", "")
                        if member_tok and rid:
                            _kook_save_member_token(rid, member_tok)
                            raw_resp = json.dumps(parsed_resp, ensure_ascii=False).encode("utf-8")
                        if ksid and mkey and rcode:
                            if parsed_resp.get("hasCookie"):
                                _kook_fetch_and_cache_cookies(
                                    rcode, ksid, mkey, rid,
                                    relay_url="%s://%s" % (target.scheme, target.netloc))
                            else:
                                with _watch_kook_lock:
                                    _watch_kook_cookies[ksid] = {
                                        "code": rcode,
                                        "roomId": rid,
                                        "relayUrl": "%s://%s" % (target.scheme, target.netloc),
                                        "cookies": {},
                                    }
                    elif endpoint in ("join", "resume"):
                        # 即时服务器房间(非持久): 房主把账号信封随入房响应带回来, 解开后本机取流
                        _watch_cache_host_cookies(parsed_resp)
                        raw_resp = json.dumps(parsed_resp, ensure_ascii=False).encode("utf-8")
                    elif endpoint == "delete" and parsed_resp.get("ok") and isinstance(post_body, dict):
                        _kook_del_owner_token(post_body.get("roomId"))
                        _kook_del_member_token(post_body.get("roomId"))
                return self._send(200, raw_resp, response.getheader("Content-Type") or "application/json",
                                  {"Cache-Control": "no-store"})
            if endpoint == "proxy":
                _set_stream_timeout(connection, 180)
            self.send_response(response.status)
            for name in ("Content-Type", "Content-Length", "Content-Range", "Accept-Ranges"):
                value = response.getheader(name)
                if value:
                    self.send_header(name, value)
            if endpoint == "proxy" and response.status in (200, 206):
                self.send_header("Cache-Control", "private, max-age=3600")
            else:
                self.send_header("Cache-Control", "no-store")
            self.end_headers()
            try:
                while chunk := response.read1(64 * 1024):
                    self.wfile.write(chunk)
            except (OSError, http.client.HTTPException):
                self.close_connection = True
        finally:
            connection.close()

    def _watch_lan_get(self):
        """一起看 LAN 只读接口: 不注入主服务 TOKEN, 不开放其他 /api 或静态资源."""
        parsed = urllib.parse.urlparse(self.path)
        qs = urllib.parse.parse_qs(parsed.query)
        g = lambda k, d="": (qs.get(k) or [d])[0]
        path = parsed.path
        expected = {"%s:%d" % (ip, self.server.server_address[1])
                    for ip in getattr(self.server, "watch_bound_ips", ())}
        origin = (self.headers.get("Origin") or "").strip().lower().rstrip("/")
        if ((self.headers.get("Host") or "").lower() not in expected or
                self.headers.get("X-MH-Token") or g("t") or
                (origin and not re.match(r"^https?://(?:127\.0\.0\.1|localhost):\d+$", origin))):
            return self._send(403, {"error": "forbidden"})
        if path == "/api/watch/session":
            out = WATCH.status(_watch_private_id(g("session")))
            if out.get("ok"):
                out["mediaKey"] = _watch_grant(g("session")).get("mediaKey", "")
                if out["mediaKey"]:
                    _watch_public_media_key(g("session"), out["mediaKey"])
            return self._send(200, out)
        if path == "/api/watch/events":
            try:
                since = int(g("since", "0") or 0)
                wait = min(20.0, max(0.0, float(g("wait", "0") or 0)))
            except ValueError:
                return self._send(400, {"ok": False, "error": "轮询参数无效"})
            return self._send(200, WATCH.poll(_watch_private_id(g("session")), since, wait, keepalive=g("keepalive") == "1"))
        if path == "/api/watch/media-grant":
            out = _watch_grant(g("session"))
            if out.get("ok"):
                _watch_public_media_key(g("session"), out["mediaKey"])
            return self._send(200, out)
        if path == "/api/watch/search":
            if not WATCH.can_control(_watch_private_id(g("session"))):
                return self._send(403, {"ok": False, "error": "当前没有房间操作权限"})
            source = SRC.get(g("source"))
            if _sname(source) not in ("bilibili", "douyin"):
                return self._send(400, {"ok": False, "error": "不支持的音源"})
            try:
                out = source.search(g("keyword"), limit=min(30, int(g("limit", "20") or 20)), page=1)
                out["songs"] = [watch.public_song(s) for s in out.get("songs") or []]
                return self._send(200, out)
            except Exception as e:
                return self._send(502, {"ok": False, "error": str(e)})
        if path == "/api/watch/metadata":
            out = WATCH.media_song(_watch_private_id(g("session")), g("source"), g("id"), g("cid"))
            if not out:
                return self._send(403, {"ok": False, "error": "资源不属于当前一起看房间"})
            source = SRC.get(g("source"))
            try:
                kind = g("kind")
                r = _watch_meta_basic(source, kind, out, g)
                if r:
                    return self._send(*r)
                if _watch_meta_is_stream(kind, source):
                    return self._send(*_watch_meta_stream(source, kind, out, g))
            except Exception as e:
                return self._send(502, {"ok": False, "error": str(e)})
            return self._send(400, {"ok": False, "error": "不支持的元数据"})
        if path == "/proxy" and g("watch_session") and g("watch_key"):
            code, info = _watch_proxy(g, {})
            if code != 200:
                return self._send(code, info)
            return self._proxy(g, resolved=info)
        return self._send(403, {"error": "forbidden"})

    def _watch_lan_post(self):
        parsed = urllib.parse.urlparse(self.path)
        if parsed.path not in ("/api/watch/join", "/api/watch/resume", "/api/watch/chat", "/api/watch/leave", "/api/watch/command"):
            return self._send(403, {"error": "forbidden"})
        body = self._json_body()
        if body is None:
            return self._send(400, {"error": "请求体无效或过大"})
        if parsed.path == "/api/watch/chat":
            out = WATCH.chat(_watch_private_id(str(body.get("session") or "")), body.get("text"), body.get("image"))
            return self._send(200 if out.get("ok") else 403, out)
        if parsed.path == "/api/watch/command":
            out = WATCH.command(_watch_private_id(str(body.get("session") or "")), body)
            return self._send(200 if out.get("ok") else 403, out)
        if parsed.path == "/api/watch/leave":
            sid = _watch_private_id(str(body.get("session") or ""))
            with WATCH.cond:
                if sid == WATCH.host_id:
                    return self._send(403, {"error": "只能从本机关闭房间"})
                out = WATCH.leave(sid)
            return self._send(200, out)
        if parsed.path == "/api/watch/resume":
            sid = _watch_private_id(str(body.get("session") or ""))
            out = WATCH.resume(sid, body.get("roomId"))
        else:
            out = WATCH.join(body)
        sid = out.get("sessionId")
        if sid:
            out["sessionId"] = _watch_public_id(sid, create=True)
            # 局域网/即时服务器房间没有中继落盘, 入房时直接把房主账号信封交给成员本机
            _watch_attach_host_cookies(out)
        return self._send(200, out)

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
                    f_hot = pool.submit(bilibili.hot_search, 20, force)
                    f_disc = pool.submit(bilibili.search_discover, 12, force)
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
                src_mod = SRC.get(source)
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
        src = SRC.get(g("source"))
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

    def _mylists(self, g):
        src = SRC.get(g("source"))
        fn = getattr(src, "list_my_playlists", None) if src else None
        if not fn:
            return self._send(200, {"playlists": [], "error": "该音源不支持我的歌单"})
        try:
            return self._send(200, fn())
        except Exception as e:
            return self._send(200, {"error": str(e)})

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
    def _skin_file(self, name):
        """以受保护的本地静态资源方式返回已上传的皮肤，支持视频 Range 请求。"""
        fname = os.path.basename(urllib.parse.unquote(name or ""))
        fp = os.path.join(SKIN_DIR, fname)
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
        self.send_header("Content-Type", SKIN_TYPES.get(ext, "application/octet-stream"))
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
    def _local_file(self, name):
        fname = os.path.basename(name or "")
        fp = os.path.join(DL_DIR, fname)
        if not fname or not os.path.isfile(fp):
            return self._send(404, "not found", "text/plain")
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
        ext = os.path.splitext(fname)[1].lower()
        self.send_header("Content-Type", AUDIO_TYPES.get(ext, "application/octet-stream"))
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

    def _proxy_douyu_flv(self, token):
        """流式转发斗鱼 HTTP-FLV 直播流(补齐 Referer/UA 与兼容 TLS 套件, 供前端 mpegts.js 低延迟播放)."""
        url, hdrs, err = douyu.live_resolve_flv(token)
        if not url:
            return self._send(404 if err == "stream expired" else 400, {"error": err or "无效直播流令牌"})
        if not _is_safe_public_url(url):
            return self._send(403, {"error": "不允许的上游地址"})
        req = urllib.request.Request(url, headers=hdrs or {"User-Agent": UA, "Referer": "https://www.douyu.com/"})

        def _open_flv():
            ctx = ssl.create_default_context()
            try:
                ctx.set_ciphers("DEFAULT:@SECLEVEL=0")
            except Exception:
                pass
            try:
                return urllib.request.urlopen(req, timeout=15, context=ctx)
            except Exception:
                # 兜底兼容部分省级斗鱼 CDN 证书/套件异常
                ctx2 = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
                ctx2.check_hostname = False
                ctx2.verify_mode = ssl.CERT_NONE
                try:
                    ctx2.set_ciphers("DEFAULT:@SECLEVEL=0")
                except Exception:
                    pass
                return urllib.request.urlopen(req, timeout=15, context=ctx2)

        streaming = False
        try:
            with _open_flv() as resp:
                _set_stream_timeout(resp, 90)
                self.close_connection = True
                self.send_response(200)
                self.send_header("Content-Type", resp.headers.get("Content-Type") or "video/x-flv")
                self.send_header("Cache-Control", "no-store")
                self.send_header("Connection", "close")
                self.end_headers()
                streaming = True
                read_fn = getattr(resp, "read1", None) or resp.read
                while True:
                    chunk = read_fn(16384)
                    if not chunk:
                        break
                    try:
                        self.wfile.write(chunk)
                        self.wfile.flush()
                    except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, OSError):
                        break
        except Exception as e:
            if streaming:
                # FLV 响应已开始，只能断开，让播放器重连。再写 HTTP 错误页会污染音视频流。
                return
            try:
                self._send(502, {"error": "拉取斗鱼直播流失败: %s" % e})
            except Exception:
                pass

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

    def _proxy(self, g, resolved=None):
        """音频/视频统一代理: 后端带 Referer/Cookie 请求真实源, 优先本地分块磁盘缓存, 支持 Range."""
        source_name = g("source")
        src = SRC.get(source_name)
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
            with _use_kook_cookies(kook_sid):
                if invalidate and hasattr(src, "invalidate_stream_cache"):
                    try:
                        src.invalidate_stream_cache(song_id)
                    except Exception:
                        pass
                if resolved is not None and not invalidate:
                    return resolved
                if resolved is not None and g("watch_session"):
                    code, fresh = _watch_proxy(g, {})
                    return fresh if code == 200 else {"error": fresh.get("error", "刷新流地址失败")}
                s = {"id": song_id, "extra": dict(extra_obj)}
                if kind == "video" and hasattr(src, "get_video"):
                    return src.get_video(s, qn=qn_val)
                return _call_get_stream(src, s, quality=g("quality") or None)

        try:
            refresh = _new_watch_retry(g("watch_retry"), (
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
            state_box = {"info": info, "headers": headers}
            audio_q_key = (_normalize_audio_quality(g("quality") or _audio_quality)
                           if source_name in ("netease", "qq", "migu") and kind == "audio" else "")
            cache_key = ("local", source_name, str(song_id), cid_key, kind,
                         str(qn_val or (127 if resolved is not None and kind == "video" else "")),
                         audio_q_key)

            def _fetch_local_chunk(start, end):
                cur = state_box["info"]
                cur_headers = state_box["headers"]
                urls = [cur["url"]] + [u for u in (cur.get("backup_urls") or []) if u and u != cur["url"]]
                code, hdrs, data = _http_fetch_range(urls, cur_headers, start, end, timeout=20)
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
                        code, hdrs, data = _http_fetch_range(urls2, fresh_headers, start, end, timeout=20)
                return code, hdrs, data

            if MEDIA_CACHE.serve(self, cache_key, rng, _fetch_local_chunk,
                                 cache_control="private, max-age=3600", prefetch=True):
                return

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
        _set_stream_timeout(resp, 180)
        code = resp.getcode()
        self.send_response(code if not multi else 200)
        if not multi:
            self.send_header("Accept-Ranges", "bytes")
            self.send_header("Cache-Control", "private, max-age=3600")
            ctype = _normalize_media_content_type(resp.headers.get("Content-Type"), u_used)
            if ctype:
                self.send_header("Content-Type", ctype)
            for h in ("Content-Length", "Content-Range"):
                v = resp.headers.get(h)
                if v:
                    self.send_header(h, v)
        else:
            ctype = _normalize_media_content_type(resp.headers.get("Content-Type"), u_used)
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
                    _set_stream_timeout(r2, 180)
                except Exception:
                    break
                if not _pump(r2):
                    break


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
    _dl_restore()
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
    _dl_restore()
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
