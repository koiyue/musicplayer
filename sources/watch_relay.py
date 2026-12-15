"""HTTP reverse relay & KOOK-style persistent room server for MusicHub watch rooms.

纯标准库实现, 可独立部署在远端服务器:
1. 即时服务器房间 (instant): 房主开启中继代理, 房主离线或关闭后自动失效(纯内存、不落盘)。
2. KOOK 持久房间 (kook): 房间、片单进度、加密 Cookie、聊天记录(表情仅存资源 ID)持久化在服务器 SQLite,
   无需房主在线, 任意成员随时进房、点播、控制与聊天, 视频流仍由成员本机直连上游 CDN(零服务器视频流量)。
"""

import argparse
import base64
import concurrent.futures
import copy
import hashlib
import hmac
import http.client
import json
import math
import os
import queue
import re
import secrets
import socket
import sqlite3
import threading
import time
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


PUBLIC_PATH = re.compile(r"^/w/([A-Za-z0-9_-]{32})(/.*)$")
NODE_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,16}$")
OPAQUE_RELAY_V2_RE = re.compile(r"^relay://([A-Za-z0-9_-]{1,16})/([A-Za-z0-9_-]{32})$")
OPAQUE_RELAY_V1_RE = re.compile(r"^relay://([A-Za-z0-9_-]{32})$")
EMOTE_ID_RE = re.compile(r"^bili:[0-9]{1,12}(?::[0-9]{1,12})?$")
_RELAY_SEED = b"MusicHub.WatchRelay.v1"
_RELAY_BLOB = "F@8@lt{K!G^ln7OPlDG?$Fcg}x&M-5Yy"
_MANIFEST_FORMAT = "galaxveil-relays-v1"
_MANIFEST_ENC_KEY = hashlib.sha256(_RELAY_SEED + b":relays.json:enc:v1").digest()
_MANIFEST_MAC_KEY = hashlib.sha256(_RELAY_SEED + b":relays.json:mac:v1").digest()

SHARED_SOURCES = ("netease", "qq", "migu", "bilibili", "bilibili_live", "douyin", "douyu", "douyu_live")
VIDEO_SOURCES = frozenset(("bilibili", "bilibili_live", "douyin", "douyu", "douyu_live"))
ALLOWED_MEDIA_MODES = ("all", "music", "video")


def normalize_media_mode(value):
    s = str(value or "all").strip().lower()
    return s if s in ALLOWED_MEDIA_MODES else "all"


def is_video_song(song):
    if not isinstance(song, dict):
        return False
    src = str(song.get("source") or "").strip().lower()
    if src in VIDEO_SOURCES:
        return True
    extra = song.get("extra") if isinstance(song.get("extra"), dict) else {}
    return bool(extra.get("is_live") or extra.get("is_video"))


def song_allowed_in_mode(song, mode):
    m = normalize_media_mode(mode)
    if m == "all":
        return True
    is_vid = is_video_song(song)
    return (not is_vid) if m == "music" else is_vid
SECRET_KEYS = (
    "headers", "cookie", "authorization", "sourceurl", "source_url",
    "audio_url", "video_url", "stream_url", "signed_url", "play_url", "playurl",
)
ALLOWED_COOKIE_PLATFORMS = ("bilibili", "netease", "qq", "douyin", "douyu")


def _relay_keystream(n):
    out, ctr = bytearray(), 0
    while len(out) < n:
        out.extend(hashlib.sha256(_RELAY_SEED + ctr.to_bytes(4, "big")).digest())
        ctr += 1
    return bytes(out[:n])


def encode_relay_url(url):
    """将中继地址编码为密文串, 避免源码与仓库直接暴露明文服务器 IP."""
    raw = str(url).strip().encode("utf-8")
    ks = _relay_keystream(len(raw))
    return base64.b85encode(bytes(a ^ b for a, b in zip(raw, ks))).decode("ascii")


def decode_relay_url(blob):
    enc = base64.b85decode(str(blob).strip().encode("ascii"))
    ks = _relay_keystream(len(enc))
    return bytes(a ^ b for a, b in zip(enc, ks)).decode("utf-8")


def get_default_relay():
    env_url = (os.environ.get("MUSICHUB_RELAY_URL") or "").strip()
    if env_url:
        return env_url
    return decode_relay_url(_RELAY_BLOB)


DEFAULT_RELAY = get_default_relay()


def _manifest_keystream(salt_bytes, n):
    out, ctr = bytearray(), 0
    while len(out) < n:
        out.extend(hashlib.sha256(_MANIFEST_ENC_KEY + salt_bytes + ctr.to_bytes(4, "big")).digest())
        ctr += 1
    return bytes(out[:n])


def _normalize_relay_nodes(nodes):
    if not isinstance(nodes, list) or not nodes:
        raise ValueError("节点列表不能为空")
    out = []
    seen_ids = set()
    for idx, item in enumerate(nodes[:32]):
        if not isinstance(item, dict):
            raise ValueError("第 %d 个节点格式无效" % (idx + 1))
        nid = str(item.get("id") or "").strip()
        if not NODE_ID_RE.fullmatch(nid):
            raise ValueError("节点 id 无效: %r" % (nid,))
        if nid in seen_ids:
            raise ValueError("节点 id 重复: %s" % nid)
        url = str(item.get("url") or "").strip().rstrip("/")
        endpoint(url)
        seen_ids.add(nid)
        out.append({
            "id": nid,
            "url": url,
            "name": str(item.get("name") or nid).strip()[:40] or nid,
            "region": str(item.get("region") or "").strip()[:24],
            "enabled": bool(item.get("enabled", True)),
        })
    return out


def pack_relays_manifest(nodes, version=None):
    """将允许的中继节点列表加密并用 HMAC-SHA256 签名, 生成可安全落盘/分发的 relays.json."""
    cleaned = _normalize_relay_nodes(nodes)
    ver = int(version) if version is not None else int(time.strftime("%Y%m%d%H%M%S"))
    if ver <= 0:
        raise ValueError("version 必须为正整数")
    salt = secrets.token_hex(16)
    raw = json.dumps({"nodes": cleaned}, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    ks = _manifest_keystream(bytes.fromhex(salt), len(raw))
    payload = base64.b85encode(bytes(a ^ b for a, b in zip(raw, ks))).decode("ascii")
    sig_input = ("v1|%d|%s|%s" % (ver, salt, payload)).encode("ascii")
    sig = hmac.new(_MANIFEST_MAC_KEY, sig_input, hashlib.sha256).hexdigest()
    return {
        "format": _MANIFEST_FORMAT,
        "version": ver,
        "salt": salt,
        "payload": payload,
        "sig": sig,
    }


def unpack_relays_manifest(obj):
    """验签并解密 relays.json, 返回 (version, nodes); 任意篡改均抛出 ValueError."""
    if isinstance(obj, (bytes, bytearray)):
        obj = json.loads(obj.decode("utf-8"))
    elif isinstance(obj, str):
        obj = json.loads(obj)
    if not isinstance(obj, dict) or obj.get("format") != _MANIFEST_FORMAT:
        raise ValueError("节点配置格式不受支持")
    ver = obj.get("version")
    if isinstance(ver, bool) or not isinstance(ver, int) or ver <= 0:
        raise ValueError("节点配置版本号无效")
    salt = str(obj.get("salt") or "").strip()
    payload = str(obj.get("payload") or "").strip()
    sig = str(obj.get("sig") or "").strip().lower()
    if not re.fullmatch(r"[0-9a-f]{32}", salt) or not payload or not re.fullmatch(r"[0-9a-f]{64}", sig):
        raise ValueError("节点配置结构不完整")
    sig_input = ("v1|%d|%s|%s" % (ver, salt, payload)).encode("ascii")
    expected = hmac.new(_MANIFEST_MAC_KEY, sig_input, hashlib.sha256).hexdigest()
    if not hmac.compare_digest(sig, expected):
        raise ValueError("节点配置签名校验失败")
    enc = base64.b85decode(payload.encode("ascii"))
    ks = _manifest_keystream(bytes.fromhex(salt), len(enc))
    raw = bytes(a ^ b for a, b in zip(enc, ks))
    body = json.loads(raw.decode("utf-8"))
    nodes = _normalize_relay_nodes(body.get("nodes") if isinstance(body, dict) else None)
    return ver, nodes


def default_relay_nodes():
    return [{
        "id": "default",
        "url": get_default_relay().rstrip("/"),
        "name": "亚太-香港",
        "region": "中国香港",
        "enabled": True,
    }]


def load_local_relays(bundled_path, data_path=None):
    """加载本地加密 relays.json(在随包默认与数据目录更新版之间取最高合法版本)."""
    best_ver = 0
    best_nodes = None
    for fp in (bundled_path, data_path):
        if not fp or not os.path.isfile(fp):
            continue
        try:
            with open(fp, "rb") as f:
                ver, nodes = unpack_relays_manifest(f.read())
            if ver > best_ver:
                best_ver = ver
                best_nodes = nodes
        except Exception:
            continue
    if best_nodes:
        return best_ver, best_nodes
    return 1, default_relay_nodes()


def parse_opaque_relay(raw_host):
    """解析不透明中继地址, 兼容 relay://<nodeId>/<code32> 与旧版 relay://<code32>."""
    s = str(raw_host or "").strip()
    m2 = OPAQUE_RELAY_V2_RE.fullmatch(s)
    if m2:
        return m2.group(1), m2.group(2)
    m1 = OPAQUE_RELAY_V1_RE.fullmatch(s)
    if m1:
        return "default", m1.group(1)
    return None


def probe_relay_latency(url, timeout=2.0):
    """探测单个中继节点单次 RTT 延迟(ms), 自动走当前应用内代理; 兼容旧版无 /ping 服务端."""
    try:
        _, connect = endpoint(url)
    except ValueError:
        return False, None
    conn = connect()
    conn.timeout = timeout
    try:
        # 先建立 TCP/代理连接，再计时单次 HTTP 往返(1×RTT)，避免把三次握手算进来导致延迟翻倍
        conn.connect()
        t0 = time.monotonic()
        conn.request("GET", "/ping")
        resp = conn.getresponse()
        resp.read(4096)
        if resp.status == 200:
            return True, max(1, int(round((time.monotonic() - t0) * 1000)))
        if resp.status == 404:
            # 兼容尚未升级 /ping 的老版本服务端: 回退探测 /rooms (同样只计单次 HTTP RTT)
            conn.close()
            conn = connect()
            conn.timeout = timeout
            conn.connect()
            t0 = time.monotonic()
            conn.request("GET", "/rooms")
            resp2 = conn.getresponse()
            resp2.read(MAX_BODY)
            if resp2.status == 200:
                return True, max(1, int(round((time.monotonic() - t0) * 1000)))
        return False, None
    except (OSError, http.client.HTTPException, ValueError):
        return False, None
    finally:
        try:
            conn.close()
        except Exception:
            pass


def probe_relays(nodes, timeout=2.0):
    """并发探测所有节点状态与延迟, 返回带 ok/latencyMs 的结果列表(不改原对象)."""
    enabled = [dict(n) for n in (nodes or []) if isinstance(n, dict) and n.get("enabled", True)]
    if not enabled:
        return []
    results = [None] * len(enabled)

    def _one(idx, node):
        ok, ms = probe_relay_latency(node["url"], timeout=timeout)
        item = dict(node)
        item["ok"] = ok
        item["latencyMs"] = ms
        results[idx] = item

    with concurrent.futures.ThreadPoolExecutor(max_workers=min(8, len(enabled))) as pool:
        futs = [pool.submit(_one, i, n) for i, n in enumerate(enabled)]
        concurrent.futures.wait(futs, timeout=timeout + 1.0)
    return [r for r in results if r is not None]


def select_fastest_relay(nodes, timeout=2.0):
    """仅在注册/创建房间时调用: 并发测速并选择延迟最低的可用中继节点."""
    enabled = [n for n in (nodes or []) if isinstance(n, dict) and n.get("enabled", True)]
    if not enabled:
        raise ValueError("没有可用的中继服务器节点")
    if len(enabled) == 1:
        return enabled[0], None
    probed = probe_relays(enabled, timeout=timeout)
    healthy = [n for n in probed if n.get("ok") and isinstance(n.get("latencyMs"), int)]
    if healthy:
        healthy.sort(key=lambda x: x["latencyMs"])
        return healthy[0], healthy[0]["latencyMs"]
    return enabled[0], None

# 中继服务器仅转发轻量级房间信令与元数据, 严禁转发 /proxy 音视频流, 彻底避免服务器流量消耗
METHODS = {
    "GET": {"/api/watch/events", "/api/watch/session", "/api/watch/media-grant",
            "/api/watch/metadata", "/api/watch/search"},
    "POST": {"/api/watch/join", "/api/watch/resume", "/api/watch/chat", "/api/watch/leave", "/api/watch/command"},
}
KOOK_METHODS = {
    "GET": {"/api/watch/events", "/api/watch/session", "/api/watch/media-grant", "/api/watch/chat-history"},
    "POST": {"/api/watch/join", "/api/watch/resume", "/api/watch/chat", "/api/watch/leave", "/api/watch/command",
             "/api/watch/permissions", "/api/watch/cookie", "/api/watch/cookie-grant", "/api/watch/delete",
             "/api/watch/export", "/api/watch/migrate-done"},
}
RESPONSE_HEADERS = ("Content-Type", "Content-Length", "Content-Range", "Accept-Ranges", "ETag")
CHUNK_SIZE = 64 * 1024
MAX_BODY = 256 * 1024
MAX_PENDING = 32
RESERVED_CONTROL = 8
PULL_WORKERS = 4
LEASE = 45

MAX_SONGS = 100
EVENT_LIMIT = 300
MAX_MEMBERS = 20
MAX_CHAT_PER_ROOM = 500
MAX_KOOK_ROOMS = 64
MEMBER_OFFLINE_SECONDS = 90.0
COOKIE_MAX_JSON = 32 * 1024


# ---------- 纯标准库 Encrypt-then-MAC (SHA256-CTR + HMAC-SHA256) ----------

def _ctr_keystream(enc_key, nonce, length):
    out = bytearray()
    ctr = 0
    while len(out) < length:
        out.extend(hashlib.sha256(enc_key + nonce + ctr.to_bytes(4, "big")).digest())
        ctr += 1
    return bytes(out[:length])


def seal_bytes(key, plaintext, aad=b""):
    """使用 32 字节密钥对明文字节执行 Encrypt-then-MAC, 返回 'v1:<urlsafe-b64>'."""
    if not isinstance(key, (bytes, bytearray)) or len(key) < 16:
        raise ValueError("invalid key")
    if isinstance(plaintext, str):
        plaintext = plaintext.encode("utf-8")
    if isinstance(aad, str):
        aad = aad.encode("utf-8")
    nonce = secrets.token_bytes(16)
    enc_key = hmac.new(key, b"enc|" + nonce, hashlib.sha256).digest()
    mac_key = hmac.new(key, b"mac|" + nonce, hashlib.sha256).digest()
    ks = _ctr_keystream(enc_key, nonce, len(plaintext))
    ct = bytes(a ^ b for a, b in zip(plaintext, ks))
    tag = hmac.new(mac_key, b"v1|" + aad + b"|" + nonce + b"|" + ct, hashlib.sha256).digest()
    return "v1:" + base64.urlsafe_b64encode(nonce + ct + tag).decode("ascii")


def open_bytes(key, token, aad=b""):
    """校验 MAC 并解密 'v1:<urlsafe-b64>', 失败抛出 ValueError."""
    if not isinstance(token, str) or not token.startswith("v1:"):
        raise ValueError("invalid token")
    if isinstance(aad, str):
        aad = aad.encode("utf-8")
    try:
        raw = base64.urlsafe_b64decode(token[3:].encode("ascii"))
    except Exception:
        raise ValueError("invalid base64")
    if len(raw) < 48:
        raise ValueError("truncated token")
    nonce, ct, tag = raw[:16], raw[16:-32], raw[-32:]
    enc_key = hmac.new(key, b"enc|" + nonce, hashlib.sha256).digest()
    mac_key = hmac.new(key, b"mac|" + nonce, hashlib.sha256).digest()
    expected = hmac.new(mac_key, b"v1|" + aad + b"|" + nonce + b"|" + ct, hashlib.sha256).digest()
    if not hmac.compare_digest(tag, expected):
        raise ValueError("mac mismatch")
    ks = _ctr_keystream(enc_key, nonce, len(ct))
    return bytes(a ^ b for a, b in zip(ct, ks))


def _wire_key(context):
    ctx = context.encode("utf-8") if isinstance(context, str) else bytes(context)
    return hmac.new(_RELAY_SEED + b".CookieWire.v1", ctx, hashlib.sha256).digest()


def seal_wire(context, obj):
    """客户端 <-> 中继服务器传输 Cookie 时的信道加密封装(避免明文 HTTP 暴露 Cookie)."""
    raw = json.dumps(obj, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    if len(raw) > COOKIE_MAX_JSON:
        raise ValueError("Cookie 数据过大")
    ctx = context.encode("utf-8") if isinstance(context, str) else bytes(context)
    return seal_bytes(_wire_key(ctx), raw, aad=ctx)


def open_wire(context, token):
    ctx = context.encode("utf-8") if isinstance(context, str) else bytes(context)
    raw = open_bytes(_wire_key(ctx), token, aad=ctx)
    obj = json.loads(raw.decode("utf-8"))
    if not isinstance(obj, dict):
        raise ValueError("invalid cookie payload")
    return obj


def sanitize_cookies(raw):
    """规范化并过滤可共享的平台 Cookie 字典."""
    if not isinstance(raw, dict):
        return {}
    out = {}
    for plat in ALLOWED_COOKIE_PLATFORMS:
        val = raw.get(plat)
        if not isinstance(val, dict):
            continue
        clean = {}
        for k, v in val.items():
            ks = str(k or "").strip()[:64]
            vs = str(v or "").strip()[:2048]
            if ks and vs and "\r" not in ks and "\n" not in ks and "\r" not in vs and "\n" not in vs:
                clean[ks] = vs
            if len(clean) >= 48:
                break
        if clean:
            out[plat] = clean
    encoded = json.dumps(out, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    if len(encoded) > COOKIE_MAX_JSON:
        raise ValueError("Cookie 数据过大")
    return out


# ---------- 持久房间 QQ 音乐 Cookie 服务端自动续期(纯标准库) ----------

_QQ_ZZC_P1 = (23, 14, 6, 36, 16, 7, 19)
_QQ_ZZC_P2 = (16, 1, 32, 12, 19, 27, 8, 5)
_QQ_ZZC_SCR = (89, 39, 179, 150, 218, 82, 58, 252, 177, 52, 186, 123, 120, 64, 242, 133, 143, 161, 121, 179)
_QQ_KEY_KEYS = ("qqmusic_key", "qm_keyst", "music_key", "skey", "qm36")
_QQ_NON_HEADER_KEYS = frozenset((
    "refresh_key", "musickeyCreateTime", "keyExpiresIn", "expired_at",
    "str_musicid", "openid", "unionid", "access_token", "refresh_token",
))
_QQ_UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
          "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36")


def _qq_zzc_sign(payload_bytes):
    h = hashlib.sha1(payload_bytes).hexdigest().upper()
    p1 = "".join(h[i] for i in _QQ_ZZC_P1)
    p2 = "".join(h[i] for i in _QQ_ZZC_P2)
    p3 = bytes(v ^ int(h[i * 2:i * 2 + 2], 16) for i, v in enumerate(_QQ_ZZC_SCR))
    b64 = re.sub(rb"[\\/+=]", b"", base64.b64encode(p3)).decode("utf-8")
    return ("zzc%s%s%s" % (p1, b64, p2)).lower()


def _qq_uin(ck):
    u = str((ck or {}).get("uin") or (ck or {}).get("p_uin") or (ck or {}).get("luin") or (ck or {}).get("wxuin") or "")
    m = re.match(r"^[ouOU]0*(\d+)$", u.strip())
    return (m.group(1) if m else u.strip()) or "0"


def _qq_gtk(skey):
    h = 5381
    for ch in (skey or ""):
        h = (h + ((h << 5) & 0xFFFFFFFF) + ord(ch)) & 0xFFFFFFFF
    return h & 0x7fffffff


def _qq_tme_login_type(ck):
    key = str((ck or {}).get("qqmusic_key") or (ck or {}).get("qm_keyst") or (ck or {}).get("music_key") or "")
    if key.startswith("W_X"):
        return 1
    if key.startswith("Q_H_L"):
        return 2
    if (ck or {}).get("wxrefresh_token") or (ck or {}).get("wxopenid") or (ck or {}).get("wxuin"):
        return 1
    if (ck or {}).get("psrf_qqrefresh_token") or (ck or {}).get("psrf_qqopenid"):
        return 2
    tme = str((ck or {}).get("tmeLoginType") or "").strip()
    if tme in ("1", "2"):
        return int(tme)
    lt = str((ck or {}).get("login_type") or "").strip()
    return 1 if lt == "2" else 2


def _qq_can_refresh(ck):
    if not isinstance(ck, dict) or not any(ck.get(k) for k in _QQ_KEY_KEYS):
        return False
    return bool(
        ck.get("refresh_key")
        or ck.get("wxrefresh_token")
        or ck.get("psrf_qqrefresh_token")
        or ck.get("refresh_token")
    )


def _qq_created_ts(ck):
    if not isinstance(ck, dict):
        return 0
    for k in ("musickeyCreateTime", "psrf_musickey_createtime", "_last_refresh_at", "_saved_at"):
        v = ck.get(k)
        if v:
            try:
                ts = int(v)
                if ts > 1_000_000_000:
                    return ts
            except (TypeError, ValueError):
                pass
    return 0


def _qq_needs_refresh(ck):
    """持久房服务端错峰续期窗口: 75% 有效期(至少提前 4 小时)或未知有效期满 16 小时, 晚于客户端(60%/12h), 尽量由在线端优先续期并同步, 离线时由服务端兜底."""
    if not _qq_can_refresh(ck):
        return False
    created = _qq_created_ts(ck)
    if created <= 0:
        return True
    age = time.time() - created
    try:
        exp_in = int(ck.get("keyExpiresIn") or 0)
    except (TypeError, ValueError):
        exp_in = 0
    if exp_in > 0:
        threshold = max(3600, min(exp_in - 4 * 3600, int(exp_in * 0.75)))
        return age >= threshold
    return age >= 16 * 3600


def _qq_refresh_cookie_dict(ck, timeout=10):
    """纯标准库调用 QQ 音乐 LoginServer.Login 刷新持久房 QQ Cookie, 成功返回新字典."""
    if not _qq_can_refresh(ck):
        return None
    uin = _qq_uin(ck)
    key = str(ck.get("qqmusic_key") or ck.get("qm_keyst") or ck.get("music_key") or "")
    gk = _qq_gtk(key)
    tme_type = _qq_tme_login_type(ck)
    if tme_type == 1:
        param = {
            "openid": str(ck.get("wxopenid") or ck.get("openid") or ""),
            "refresh_token": str(ck.get("wxrefresh_token") or ck.get("refresh_token") or ""),
            "str_musicid": str(ck.get("str_musicid") or uin),
            "musickey": key,
            "unionid": str(ck.get("wxunionid") or ck.get("unionid") or ""),
            "refresh_key": str(ck.get("refresh_key") or ""),
            "loginMode": 2,
        }
    else:
        try:
            musicid_int = int(uin)
        except (TypeError, ValueError):
            musicid_int = 0
        try:
            expired_in = int(ck.get("psrf_access_token_expiresAt") or ck.get("expired_at") or 0)
        except (TypeError, ValueError):
            expired_in = 0
        param = {
            "openid": str(ck.get("psrf_qqopenid") or ck.get("openid") or ""),
            "access_token": str(ck.get("psrf_qqaccess_token") or ck.get("access_token") or ""),
            "refresh_token": str(ck.get("psrf_qqrefresh_token") or ck.get("refresh_token") or ""),
            "expired_in": expired_in,
            "musicid": musicid_int,
            "musickey": key,
            "refresh_key": str(ck.get("refresh_key") or ""),
            "loginMode": 2,
        }
    payload = {
        "comm": {
            "ct": "24", "cv": "4747474", "platform": "yqq.json", "chid": "0",
            "uin": str(uin), "authst": key, "g_tk": str(gk), "g_tk_new_20200303": str(gk),
            "format": "json", "inCharset": "utf-8", "outCharset": "utf-8",
            "notice": "0", "need_new_code": "1", "tmeLoginType": str(tme_type),
        },
        "req_0": {
            "module": "music.login.LoginServer",
            "method": "Login",
            "param": param,
        },
    }
    raw = json.dumps(payload, separators=(",", ":")).encode("utf-8")
    url = "https://u.y.qq.com/cgi-bin/musics.fcg?_=%d&sign=%s" % (int(time.time() * 1000), _qq_zzc_sign(raw))
    ck_header = "; ".join(
        "%s=%s" % (k, v)
        for k, v in ck.items()
        if v and not str(k).startswith("_") and k not in _QQ_NON_HEADER_KEYS
    )
    headers = {
        "Referer": "https://y.qq.com/",
        "Origin": "https://y.qq.com",
        "User-Agent": _QQ_UA,
        "Content-Type": "application/json; charset=UTF-8",
    }
    if ck_header:
        headers["Cookie"] = ck_header
    req = urllib.request.Request(url, data=raw, headers=headers, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            j = json.loads(resp.read(256 * 1024).decode("utf-8", "replace"))
    except Exception:
        return None
    req0 = j.get("req_0") if isinstance(j, dict) else None
    if not isinstance(req0, dict) or req0.get("code") != 0:
        return None
    data = req0.get("data") if isinstance(req0.get("data"), dict) else {}
    new_key = str(data.get("musickey") or "").strip()
    if not new_key:
        return None
    now_ts = int(time.time())
    updated = dict(ck)
    updated["qqmusic_key"] = new_key
    updated["qm_keyst"] = new_key
    ctime = int(data.get("musickeyCreateTime") or now_ts)
    updated["psrf_musickey_createtime"] = str(ctime)
    updated["musickeyCreateTime"] = str(ctime)
    if data.get("keyExpiresIn"):
        updated["keyExpiresIn"] = str(data["keyExpiresIn"])
    if data.get("refresh_key"):
        updated["refresh_key"] = str(data["refresh_key"])
    if data.get("refresh_token"):
        rt = str(data["refresh_token"])
        updated["refresh_token"] = rt
        updated["wxrefresh_token" if tme_type == 1 else "psrf_qqrefresh_token"] = rt
    if data.get("access_token"):
        at = str(data["access_token"])
        updated["access_token"] = at
        updated["psrf_qqaccess_token"] = at
    if data.get("expired_at"):
        ea = str(data["expired_at"])
        updated["expired_at"] = ea
        updated["psrf_access_token_expiresAt"] = ea
    if data.get("openid"):
        oid = str(data["openid"])
        updated["openid"] = oid
        updated["wxopenid" if tme_type == 1 else "psrf_qqopenid"] = oid
    if data.get("unionid"):
        uid_s = str(data["unionid"])
        updated["unionid"] = uid_s
        updated["wxunionid" if tme_type == 1 else "psrf_qqunionid"] = uid_s
    if data.get("encryptUin"):
        updated["euin"] = str(data["encryptUin"])
    new_uid = str(data.get("str_musicid") or data.get("musicid") or "").strip()
    if new_uid and new_uid != "0":
        updated["str_musicid"] = new_uid
        updated["uin"] = new_uid
        if tme_type == 1:
            updated["wxuin"] = new_uid
    if data.get("loginType"):
        updated["tmeLoginType"] = str(data["loginType"])
    return updated


def default_db_path():
    env_db = (os.environ.get("MUSICHUB_RELAY_DB") or "").strip()
    if env_db:
        return env_db
    return os.path.join(os.path.dirname(os.path.abspath(__file__)), "watch_relay.db")


def _load_master_key(db_path):
    """加载服务端静态加密主密钥: 优先环境变量 MUSICHUB_RELAY_KEY, 否则自动生成 0600 密钥文件."""
    env_key = (os.environ.get("MUSICHUB_RELAY_KEY") or "").strip()
    if env_key:
        return hashlib.pbkdf2_hmac("sha256", env_key.encode("utf-8"), b"MusicHub.RelayMaster.v1", 100_000, dklen=32)
    key_path = os.path.abspath(db_path) + ".key"
    try:
        with open(key_path, "rb") as f:
            raw = f.read().strip()
        decoded = base64.urlsafe_b64decode(raw)
        if len(decoded) >= 32:
            return decoded[:32]
    except Exception:
        pass
    key = secrets.token_bytes(32)
    parent = os.path.dirname(key_path)
    if parent:
        os.makedirs(parent, exist_ok=True)
    tmp = key_path + ".tmp"
    with open(tmp, "wb") as f:
        f.write(base64.urlsafe_b64encode(key))
    try:
        os.chmod(tmp, 0o600)
    except OSError:
        pass
    os.replace(tmp, key_path)
    return key


def normalize_emote_id(value):
    """校验并规范化表情包资源 ID(仅允许轻量 ID, 严禁持久化图片 URL)."""
    raw = str(value or "").strip()
    if not raw or len(raw) > 40:
        return ""
    return raw if EMOTE_ID_RE.fullmatch(raw) else ""


# ---------- 公共状态/歌曲校验工具(用于 KOOK 持久房间) ----------

def public_song(song):
    if not isinstance(song, dict):
        return None
    out = copy.deepcopy(song)
    for key in list(out):
        if key.lower() in SECRET_KEYS:
            out.pop(key, None)
    extra = out.get("extra")
    if isinstance(extra, dict):
        for key in list(extra):
            if key.lower() in SECRET_KEYS:
                extra.pop(key, None)
    return out


def validate_song(song):
    if not isinstance(song, dict) or song.get("source") not in SHARED_SOURCES:
        return False
    sid = song.get("id")
    return not isinstance(sid, bool) and isinstance(sid, (str, int)) and 0 < len(str(sid)) <= 300


def new_state():
    return {
        "song": None, "queue": [], "index": -1, "isPlaying": False,
        "currentTime": 0.0, "playbackRate": 1.0, "duration": 0.0,
        "currentQn": 127, "seq": 0, "mediaRevision": 0,
        "hostOnline": True, "hostStatus": "online", "hostBuffering": False,
        "seekRevision": 0, "updatedAt": int(time.time() * 1000),
        "allowMemberControl": True, "controlEpoch": 0,
        "mediaMode": "all",
    }


def advance_state(state, now_ms=None):
    out = copy.deepcopy(state)
    now_ms = int(time.time() * 1000 if now_ms is None else now_ms)
    if out.get("song") and out.get("isPlaying"):
        elapsed = max(0.0, (now_ms - int(out.get("updatedAt") or now_ms)) / 1000.0)
        elapsed = min(elapsed, 86400.0)
        pos = max(0.0, float(out.get("currentTime") or 0.0) + elapsed * float(out.get("playbackRate") or 1.0))
        duration = float(out.get("duration") or 0.0)
        if duration > 0 and pos >= duration:
            pos = duration
            out["isPlaying"] = False
        out["currentTime"] = pos
    out["hostOnline"] = True
    out["hostStatus"] = "online"
    out["hostBuffering"] = False
    out["updatedAt"] = now_ms
    return out


def _password_hash(password, salt):
    return hashlib.pbkdf2_hmac("sha256", password.encode("utf-8", errors="surrogatepass"), salt, 120_000)


def _token_hash(token):
    return hashlib.sha256(str(token or "").encode("utf-8")).hexdigest()


# ---------- SQLite 持久化层(仅服务于 KOOK 持久房间) ----------

class KookStore:
    """KOOK 持久房间 SQLite 存储: 房间配置、播放状态、加密 Cookie、聊天记录(表情仅存资源 ID)."""

    def __init__(self, db_path):
        self.db_path = db_path
        self.master_key = _load_master_key(db_path)
        self._lock = threading.Lock()
        parent = os.path.dirname(os.path.abspath(db_path))
        if parent:
            os.makedirs(parent, exist_ok=True)
        self._conn = sqlite3.connect(db_path, timeout=10.0, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        with self._lock:
            self._conn.execute("PRAGMA journal_mode=WAL")
            self._conn.execute("PRAGMA synchronous=NORMAL")
            self._conn.execute(
                """CREATE TABLE IF NOT EXISTS kook_rooms (
                    room_id TEXT PRIMARY KEY,
                    code TEXT UNIQUE NOT NULL,
                    name TEXT NOT NULL,
                    member_limit INTEGER NOT NULL DEFAULT 0,
                    password_salt TEXT NOT NULL DEFAULT '',
                    password_hash TEXT NOT NULL DEFAULT '',
                    owner_token_hash TEXT NOT NULL DEFAULT '',
                    state_json TEXT NOT NULL,
                    cookie_enc TEXT NOT NULL DEFAULT '',
                    seq INTEGER NOT NULL DEFAULT 0,
                    created_at REAL NOT NULL,
                    updated_at REAL NOT NULL
                )"""
            )
            self._conn.execute(
                """CREATE TABLE IF NOT EXISTS kook_chat (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    room_id TEXT NOT NULL,
                    sender TEXT NOT NULL,
                    text TEXT NOT NULL,
                    emote_id TEXT NOT NULL DEFAULT '',
                    ts INTEGER NOT NULL
                )"""
            )
            self._conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_kook_chat_room ON kook_chat(room_id, id)"
            )
            self._conn.execute(
                """CREATE TABLE IF NOT EXISTS kook_members (
                    room_id TEXT NOT NULL,
                    member_token_hash TEXT NOT NULL,
                    member_id TEXT NOT NULL,
                    name TEXT NOT NULL,
                    is_owner INTEGER NOT NULL DEFAULT 0,
                    joined_at REAL NOT NULL,
                    last_seen REAL NOT NULL,
                    PRIMARY KEY (room_id, member_token_hash)
                )"""
            )
            self._conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_kook_members_room ON kook_members(room_id, joined_at)"
            )
            self._conn.commit()

    def close(self):
        with self._lock:
            try:
                self._conn.close()
            except Exception:
                pass

    def encrypt_cookies(self, room_id, cookies_dict):
        clean = sanitize_cookies(cookies_dict)
        if not clean:
            return ""
        raw = json.dumps(clean, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        return seal_bytes(self.master_key, raw, aad=("kook:" + str(room_id)).encode("utf-8"))

    def decrypt_cookies(self, room_id, cookie_enc):
        if not cookie_enc:
            return {}
        try:
            raw = open_bytes(self.master_key, cookie_enc, aad=("kook:" + str(room_id)).encode("utf-8"))
            data = json.loads(raw.decode("utf-8"))
            return sanitize_cookies(data)
        except Exception:
            return {}

    def load_all_rooms(self):
        with self._lock:
            rows = self._conn.execute(
                """SELECT room_id, code, name, member_limit, password_salt, password_hash,
                          owner_token_hash, state_json, cookie_enc, seq
                   FROM kook_rooms ORDER BY created_at ASC"""
            ).fetchall()
        return [dict(r) for r in rows]

    def create_room(self, room_id, code, name, member_limit, pw_salt_hex, pw_hash_hex,
                    owner_hash, state_dict, cookie_enc):
        now = time.time()
        state_json = json.dumps(state_dict, ensure_ascii=False, separators=(",", ":"))
        with self._lock:
            self._conn.execute(
                """INSERT INTO kook_rooms
                   (room_id, code, name, member_limit, password_salt, password_hash,
                    owner_token_hash, state_json, cookie_enc, seq, created_at, updated_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 0, ?, ?)""",
                (room_id, code, name, int(member_limit), pw_salt_hex, pw_hash_hex,
                 owner_hash, state_json, cookie_enc, now, now),
            )
            self._conn.commit()

    def save_state(self, room_id, state_dict, seq):
        now = time.time()
        state_json = json.dumps(state_dict, ensure_ascii=False, separators=(",", ":"))
        with self._lock:
            self._conn.execute(
                "UPDATE kook_rooms SET state_json = ?, seq = ?, updated_at = ? WHERE room_id = ?",
                (state_json, int(seq), now, room_id),
            )
            self._conn.commit()

    def save_cookie_enc(self, room_id, cookie_enc):
        now = time.time()
        with self._lock:
            self._conn.execute(
                "UPDATE kook_rooms SET cookie_enc = ?, updated_at = ? WHERE room_id = ?",
                (cookie_enc, now, room_id),
            )
            self._conn.commit()

    def rename_room(self, room_id, name):
        now = time.time()
        clean = str(name or "").strip()[:32]
        if not room_id or not clean:
            return
        with self._lock:
            self._conn.execute(
                "UPDATE kook_rooms SET name = ?, updated_at = ? WHERE room_id = ?",
                (clean, now, room_id),
            )
            self._conn.commit()

    def delete_room(self, room_id):
        with self._lock:
            self._conn.execute("DELETE FROM kook_members WHERE room_id = ?", (room_id,))
            self._conn.execute("DELETE FROM kook_chat WHERE room_id = ?", (room_id,))
            cur = self._conn.execute("DELETE FROM kook_rooms WHERE room_id = ?", (room_id,))
            self._conn.commit()
            return cur.rowcount

    def list_room_ids(self):
        with self._lock:
            rows = self._conn.execute("SELECT room_id FROM kook_rooms").fetchall()
        return {str(r["room_id"]) for r in rows}

    def list_rooms_summary(self):
        with self._lock:
            rows = self._conn.execute(
                """SELECT r.room_id, r.name, r.code, r.member_limit, r.created_at, r.updated_at,
                          (SELECT COUNT(*) FROM kook_members m WHERE m.room_id = r.room_id) AS member_count
                   FROM kook_rooms r
                   ORDER BY r.created_at ASC"""
            ).fetchall()
        return [dict(r) for r in rows]

    def get_member_by_hash(self, room_id, token_hash):
        if not room_id or not token_hash:
            return None
        with self._lock:
            row = self._conn.execute(
                """SELECT member_token_hash, member_id, name, is_owner
                   FROM kook_members WHERE room_id = ? AND member_token_hash = ?""",
                (room_id, token_hash),
            ).fetchone()
        return dict(row) if row else None

    def upsert_member(self, room_id, token_hash, member_id, name, is_owner=False):
        now = time.time()
        clean_name = str(name or "观众").strip()[:20] or "观众"
        with self._lock:
            self._conn.execute(
                """INSERT INTO kook_members
                   (room_id, member_token_hash, member_id, name, is_owner, joined_at, last_seen)
                   VALUES (?, ?, ?, ?, ?, ?, ?)
                   ON CONFLICT(room_id, member_token_hash) DO UPDATE SET
                     name = excluded.name,
                     is_owner = MAX(kook_members.is_owner, excluded.is_owner),
                     last_seen = excluded.last_seen""",
                (room_id, token_hash, member_id, clean_name, 1 if is_owner else 0, now, now),
            )
            self._conn.commit()

    def rename_member(self, room_id, member_id, name):
        now = time.time()
        clean_name = str(name or "").strip()[:20]
        if not room_id or not member_id or not clean_name:
            return
        with self._lock:
            self._conn.execute(
                "UPDATE kook_members SET name = ?, last_seen = ? WHERE room_id = ? AND member_id = ?",
                (clean_name, now, room_id, member_id),
            )
            self._conn.commit()

    def remove_member(self, room_id, member_id):
        if not room_id or not member_id:
            return
        with self._lock:
            self._conn.execute(
                "DELETE FROM kook_members WHERE room_id = ? AND member_id = ? AND is_owner = 0",
                (room_id, member_id),
            )
            self._conn.commit()

    def list_members(self, room_id):
        with self._lock:
            rows = self._conn.execute(
                """SELECT member_id, name, is_owner, last_seen
                   FROM kook_members WHERE room_id = ?
                   ORDER BY is_owner DESC, joined_at ASC""",
                (room_id,),
            ).fetchall()
        return [dict(r) for r in rows]

    def list_members_full(self, room_id):
        with self._lock:
            rows = self._conn.execute(
                """SELECT member_token_hash, member_id, name, is_owner, joined_at, last_seen
                   FROM kook_members WHERE room_id = ?
                   ORDER BY is_owner DESC, joined_at ASC""",
                (room_id,),
            ).fetchall()
        return [dict(r) for r in rows]

    def import_room_extras(self, room_id, members, chats):
        now = time.time()
        with self._lock:
            for m in (members or [])[:MAX_MEMBERS * 4]:
                if not isinstance(m, dict):
                    continue
                th = str(m.get("member_token_hash") or "").strip()
                mid = str(m.get("member_id") or "").strip()
                if not th or not mid:
                    continue
                clean_name = str(m.get("name") or "观众").strip()[:20] or "观众"
                is_owner = 1 if m.get("is_owner") else 0
                joined_at = float(m.get("joined_at") or now)
                last_seen = float(m.get("last_seen") or now)
                self._conn.execute(
                    """INSERT OR REPLACE INTO kook_members
                       (room_id, member_token_hash, member_id, name, is_owner, joined_at, last_seen)
                       VALUES (?, ?, ?, ?, ?, ?, ?)""",
                    (room_id, th, mid, clean_name, is_owner, joined_at, last_seen),
                )
            for c in (chats or [])[-MAX_CHAT_PER_ROOM:]:
                if not isinstance(c, dict):
                    continue
                sender = str(c.get("name") or "观众").strip()[:20] or "观众"
                text = str(c.get("text") or "").strip()[:200]
                if not text:
                    continue
                eid = normalize_emote_id(c.get("emoteId") or "")
                ts_val = int(c.get("ts") or now * 1000)
                self._conn.execute(
                    "INSERT INTO kook_chat (room_id, sender, text, emote_id, ts) VALUES (?, ?, ?, ?, ?)",
                    (room_id, sender, text, eid, ts_val),
                )
            self._conn.commit()

    def count_members(self, room_id):
        with self._lock:
            row = self._conn.execute(
                "SELECT COUNT(*) AS cnt FROM kook_members WHERE room_id = ?",
                (room_id,),
            ).fetchone()
        return int(row["cnt"] if row else 0)

    def add_chat(self, room_id, sender, text, emote_id="", ts=None):
        room_id = str(room_id or "").strip()
        sender = str(sender or "观众").strip()[:20] or "观众"
        text = str(text or "").strip()[:200]
        if not room_id or not text:
            return None
        eid = normalize_emote_id(emote_id)
        ts_val = int(ts if ts is not None else time.time() * 1000)
        with self._lock:
            cur = self._conn.execute(
                "INSERT INTO kook_chat (room_id, sender, text, emote_id, ts) VALUES (?, ?, ?, ?, ?)",
                (room_id, sender, text, eid, ts_val),
            )
            msg_id = int(cur.lastrowid or 0)
            self._conn.execute(
                """DELETE FROM kook_chat
                   WHERE room_id = ? AND id NOT IN (
                       SELECT id FROM kook_chat WHERE room_id = ? ORDER BY id DESC LIMIT ?
                   )""",
                (room_id, room_id, MAX_CHAT_PER_ROOM),
            )
            self._conn.commit()
        out = {"id": msg_id, "name": sender, "text": text, "ts": ts_val}
        if eid:
            out["emoteId"] = eid
        return out

    def list_chat(self, room_id, limit=100):
        room_id = str(room_id or "").strip()
        if not room_id:
            return []
        lim = max(1, min(int(limit or 100), MAX_CHAT_PER_ROOM))
        with self._lock:
            rows = self._conn.execute(
                """SELECT id, sender, text, emote_id, ts FROM (
                       SELECT id, sender, text, emote_id, ts
                       FROM kook_chat
                       WHERE room_id = ?
                       ORDER BY id DESC
                       LIMIT ?
                   ) ORDER BY id ASC""",
                (room_id, lim),
            ).fetchall()
        out = []
        for r in rows:
            item = {"id": int(r["id"]), "name": r["sender"], "text": r["text"], "ts": int(r["ts"])}
            if r["emote_id"]:
                item["emoteId"] = r["emote_id"]
            out.append(item)
        return out


# ---------- KOOK 持久房间运行态 ----------

class PersistentRoom:
    """KOOK 风格无房主持久房间: 服务端维护权威播放状态、在线成员、聊天记录与加密 Cookie."""

    def __init__(self, store, row):
        self.store = store
        self.room_id = str(row["room_id"])
        self.code = str(row["code"])
        self.name = str(row["name"] or "持久房间")[:32]
        self.member_limit = int(row.get("member_limit") or 0)
        self.password_salt = bytes.fromhex(row.get("password_salt") or "")
        self.password_hash = bytes.fromhex(row.get("password_hash") or "")
        self.owner_token_hash = str(row.get("owner_token_hash") or "")
        self.cookie_enc = str(row.get("cookie_enc") or "")
        try:
            loaded_state = json.loads(row.get("state_json") or "{}")
            if not isinstance(loaded_state, dict) or "queue" not in loaded_state:
                loaded_state = new_state()
        except Exception:
            loaded_state = new_state()
        # 服务启动时无人在线, 恢复为暂停状态
        loaded_state["isPlaying"] = False
        loaded_state["hostOnline"] = True
        loaded_state["hostStatus"] = "online"
        loaded_state["hostBuffering"] = False
        self.state = loaded_state
        self.seq = int(row.get("seq") or 0)
        self.events = []
        self.sessions = {}   # sid -> {id, name, owner, lastSeen, mediaKey, tokenHash}
        self.revoked = set()
        self.deleted = False
        self.cond = threading.Condition(threading.RLock())
        self._qq_refresh_lock = threading.Lock()
        self._qq_refresh_fail_at = 0.0
        # 兼容升级前已创建的持久房间: 若 kook_members 尚为空, 补录创建者为首位永久成员
        if self.owner_token_hash and self.store.count_members(self.room_id) == 0:
            self.store.upsert_member(
                self.room_id, self.owner_token_hash, secrets.token_urlsafe(12), self.name[:20], is_owner=True
            )

    def media_mode(self):
        return normalize_media_mode((self.state or {}).get("mediaMode"))

    def directory_entry(self):
        with self.cond:
            song = self.state.get("song") or {}
            online_cnt = len(self.sessions)
            member_cnt = max(online_cnt, self.store.count_members(self.room_id))
            owner_tag = (
                hashlib.sha256(("owner-tag|" + self.owner_token_hash).encode("ascii")).hexdigest()[:16]
                if self.owner_token_hash else ""
            )
            return {
                "code": self.code,
                "roomId": self.room_id,
                "name": self.name,
                "title": str(song.get("title") or "")[:100],
                "persistent": True,
                "roomType": "kook",
                "mediaMode": self.media_mode(),
                "onlineCount": online_cnt,
                "memberCount": member_cnt,
                "memberLimit": self.member_limit or MAX_MEMBERS,
                "hasPassword": bool(self.password_hash),
                "hasCookie": bool(self.cookie_enc),
                "ownerTag": owner_tag,
            }

    def _members_locked(self, sid):
        online_by_id = {}
        for key, m in self.sessions.items():
            mid = m["id"]
            # 若同一永久成员多端/重连, 标记 self 优先
            prev = online_by_id.get(mid)
            if prev is None or key == sid:
                online_by_id[mid] = {"id": mid, "name": m["name"], "host": m["owner"], "self": key == sid, "online": True}
        reg_rows = self.store.list_members(self.room_id)
        reg_ids = set()
        online_list = []
        offline_list = []
        for r in reg_rows:
            mid = r["member_id"]
            reg_ids.add(mid)
            if mid in online_by_id:
                online_list.append(online_by_id[mid])
            else:
                offline_list.append({
                    "id": mid,
                    "name": r["name"],
                    "host": bool(r["is_owner"]),
                    "self": False,
                    "online": False,
                })
        for mid, item in online_by_id.items():
            if mid not in reg_ids:
                online_list.append(item)
        members = online_list + offline_list
        online_cnt = len(self.sessions)
        member_cnt = max(online_cnt, len(members))
        return {
            "onlineCount": online_cnt,
            "memberCount": member_cnt,
            "memberLimit": self.member_limit or MAX_MEMBERS,
            "members": members,
        }

    def _session_locked(self, sid):
        if self.deleted:
            return None
        rec = self.sessions.get(sid or "")
        if not rec or sid in self.revoked:
            return None
        return rec

    def _can_control_locked(self, rec):
        return bool(rec and (rec["owner"] or self.state.get("allowMemberControl", True)))

    def _event_locked(self, typ, payload):
        self.seq += 1
        ev = {
            "seq": self.seq,
            "type": typ,
            "payload": copy.deepcopy(payload),
            "serverTs": int(time.time() * 1000),
        }
        self.events.append(ev)
        del self.events[:-EVENT_LIMIT]
        self.cond.notify_all()
        return ev

    def _persist_state_locked(self):
        self.store.save_state(self.room_id, self.state, self.seq)

    def _is_owner_token(self, token):
        if not self.owner_token_hash or not isinstance(token, str) or not token:
            return False
        return hmac.compare_digest(_token_hash(token), self.owner_token_hash)

    def join(self, body, force_owner=False, resume=False):
        with self.cond:
            if self.deleted:
                return {"ok": False, "error": "房间已解散"}
            if body.get("roomId") and body["roomId"] != self.room_id:
                return {"ok": False, "error": "房间码不匹配，请刷新列表"}
            owner_tok = body.get("ownerToken", "")
            member_tok = body.get("memberToken", "")
            is_owner = force_owner or self._is_owner_token(owner_tok)
            existing_member = None
            if is_owner and self.owner_token_hash:
                existing_member = self.store.get_member_by_hash(self.room_id, self.owner_token_hash)
            elif isinstance(member_tok, str) and member_tok:
                existing_member = self.store.get_member_by_hash(self.room_id, _token_hash(member_tok))
                if existing_member and existing_member.get("is_owner"):
                    is_owner = True

            # 恢复时必须验证仍有效的永久身份。即使是公开房间也不能把被移出的成员当新人加入。
            previous = str(body.get("session") or "") if resume else ""
            if resume and (not existing_member or not previous or previous in self.revoked):
                return {"ok": False, "code": "watch-session-ended", "error": "房间成员身份已失效，请重新加入"}
            if resume:
                # 前一次应答可能丢失，重试同一请求不应再占一个名额。
                for sid, rec in self.sessions.items():
                    if (rec["tokenHash"] == existing_member["member_token_hash"] and
                            previous in (sid, rec.get("resumeFrom"))):
                        rec["lastSeen"] = time.monotonic()
                        return self._joined_locked(sid)

            # 已加入过该持久房间的永久成员(含创建者)永久免密码进入
            if self.password_hash and not is_owner and not existing_member:
                pw = body.get("password", "")
                if not isinstance(pw, str) or not pw or len(pw) > 64:
                    return {"ok": False, "error": "请输入房间密码"}
                if not hmac.compare_digest(_password_hash(pw, self.password_salt), self.password_hash):
                    return {"ok": False, "error": "房间密码错误"}

            limit = self.member_limit or MAX_MEMBERS
            if len(self.sessions) >= limit:
                return {"ok": False, "code": "watch-room-full", "error": "房间在线人数已满"}

            nickname = str(body.get("nickname") or ("房主" if is_owner else "观众")).strip()[:20] or "观众"
            if resume:
                nickname = existing_member["name"]
            issued_member_token = ""
            if existing_member:
                member_id = existing_member["member_id"]
                tok_hash = existing_member["member_token_hash"]
                self.store.upsert_member(self.room_id, tok_hash, member_id, nickname, is_owner=is_owner)
            elif is_owner and self.owner_token_hash:
                member_id = secrets.token_urlsafe(12)
                tok_hash = self.owner_token_hash
                self.store.upsert_member(self.room_id, tok_hash, member_id, nickname, is_owner=True)
            else:
                member_id = secrets.token_urlsafe(12)
                issued_member_token = secrets.token_urlsafe(24)
                tok_hash = _token_hash(issued_member_token)
                self.store.upsert_member(self.room_id, tok_hash, member_id, nickname, is_owner=False)

            sid = secrets.token_urlsafe(24)
            mkey = secrets.token_urlsafe(24)
            self.sessions[sid] = {
                "id": member_id,
                "name": nickname,
                "owner": bool(is_owner),
                "lastSeen": time.monotonic(),
                "mediaKey": mkey,
                "tokenHash": tok_hash,
                "resumeFrom": previous,
            }
            self._event_locked("viewer-joined", {"name": nickname})
            out = self._joined_locked(sid)
            if issued_member_token:
                out["memberToken"] = issued_member_token
            return out

    def _joined_locked(self, sid):
        rec = self.sessions[sid]
        self.state = advance_state(self.state)
        return {
            "ok": True, "persistent": True, "roomType": "kook", "code": self.code,
            "roomId": self.room_id, "name": self.name, "sessionId": sid,
            "mediaKey": rec["mediaKey"], "isOwner": rec["owner"], "hasCookie": bool(self.cookie_enc),
            "state": self.state, "seq": self.seq, "chat": self.store.list_chat(self.room_id, limit=100),
            **self._members_locked(sid),
        }

    def status(self, sid):
        with self.cond:
            rec = self._session_locked(sid)
            if not rec:
                return {"ok": False, "error": "会话无效，请重新加入"}
            snap = advance_state(self.state)
            return {
                "ok": True,
                "persistent": True,
                "roomName": self.name,
                "state": snap,
                "serverTs": int(time.time() * 1000),
                "hostOnline": True,
                "hasCookie": bool(self.cookie_enc),
                "isOwner": bool(rec["owner"]),
            }

    def media_grant(self, sid):
        with self.cond:
            rec = self._session_locked(sid)
            if not rec:
                return {"ok": False, "error": "观看会话无效"}
            return {"ok": True, "mediaKey": rec["mediaKey"], "hasCookie": bool(self.cookie_enc)}

    def poll(self, sid, since, wait, keepalive=False):
        deadline = time.monotonic() + min(20.0, max(0.0, float(wait or 0)))
        with self.cond:
            rec = self._session_locked(sid)
            if rec:
                rec["lastSeen"] = time.monotonic()
                if keepalive:
                    return {"ok": True}
            while True:
                if not self._session_locked(sid):
                    if self.deleted:
                        error = "房间已被创建者解散"
                    elif sid in self.revoked:
                        error = "你已被移出房间"
                    else:
                        return {"ok": False, "code": "watch-session-expired", "error": "持久房间连接已过期"}
                    return {"ok": False, "error": error, "code": "watch-session-ended"}
                oldest = self.events[0]["seq"] if self.events else self.seq
                if since < oldest - 1:
                    return {
                        "ok": True,
                        "reset": True,
                        "persistent": True,
                        "roomName": self.name,
                        "hasCookie": bool(self.cookie_enc),
                        "state": advance_state(self.state),
                        "seq": self.seq,
                        "events": [],
                        **self._members_locked(sid),
                    }
                events = [copy.deepcopy(e) for e in self.events if e["seq"] > since]
                if events or time.monotonic() >= deadline:
                    return {
                        "ok": True,
                        "persistent": True,
                        "roomName": self.name,
                        "hasCookie": bool(self.cookie_enc),
                        "events": events,
                        "seq": self.seq,
                        "state": advance_state(self.state),
                        **self._members_locked(sid),
                    }
                self.cond.wait(min(1.0, max(0.01, deadline - time.monotonic())))

    def chat(self, sid, body):
        with self.cond:
            rec = self._session_locked(sid)
            if not rec:
                return {"ok": False, "error": "观看会话无效"}
            text = str(body.get("text") or "").strip()[:200]
            if not text:
                return {"ok": False, "error": "消息不能为空"}
            eid = normalize_emote_id(body.get("emoteId"))
            saved = self.store.add_chat(self.room_id, rec["name"], text, emote_id=eid)
            if not saved:
                return {"ok": False, "error": "消息不能为空"}
            self._event_locked("chat", saved)
            return {"ok": True, "message": saved}

    def chat_history(self, sid, limit=100):
        with self.cond:
            if not self._session_locked(sid):
                return {"ok": False, "error": "观看会话无效"}
            return {"ok": True, "messages": self.store.list_chat(self.room_id, limit=limit)}

    def permissions(self, sid, body):
        with self.cond:
            rec = self._session_locked(sid)
            if not rec or not rec["owner"]:
                return {"ok": False, "error": "仅房间创建者可修改房间设置"}
            cur_allowed = bool(self.state.get("allowMemberControl", True))
            cur_mode = self.media_mode()
            allowed = body.get("allowMemberControl", cur_allowed)
            if not isinstance(allowed, bool):
                return {"ok": False, "error": "操作权限无效"}
            raw_mode = body.get("mediaMode", cur_mode)
            if raw_mode is not None and str(raw_mode).strip().lower() not in ALLOWED_MEDIA_MODES:
                return {"ok": False, "error": "房间类型无效"}
            new_mode = normalize_media_mode(raw_mode)
            if allowed != cur_allowed or new_mode != cur_mode:
                self.state["controlEpoch"] = int(self.state.get("controlEpoch") or 0) + 1
                self.state["allowMemberControl"] = allowed
                self.state["mediaMode"] = new_mode
                self._persist_state_locked()
                self._event_locked("watch-permissions", {})
            return {
                "ok": True,
                "allowMemberControl": allowed,
                "mediaMode": new_mode,
                "controlEpoch": self.state.get("controlEpoch", 0),
            }

    def command(self, sid, body):
        with self.cond:
            rec = self._session_locked(sid)
            if not rec:
                return {"ok": False, "error": "观看会话无效"}
            rec["lastSeen"] = time.monotonic()
            action = body.get("action")
            if action == "rename_room":
                if not rec["owner"]:
                    return {"ok": False, "error": "仅房间创建者可修改服务器名称"}
                raw_name = body.get("name")
                if not isinstance(raw_name, str) or not 1 <= len(raw_name.strip()) <= 32:
                    return {"ok": False, "error": "请输入 1–32 个字符的服务器名称"}
                cleaned = raw_name.strip()
                if self.name != cleaned:
                    self.name = cleaned
                    self.store.rename_room(self.room_id, cleaned)
                    self._event_locked("room-updated", {"roomName": cleaned})
                return {"ok": True, "roomName": self.name}
            if action == "rename":
                name = body.get("nickname")
                if not isinstance(name, str) or not 1 <= len(name.strip()) <= 20:
                    return {"ok": False, "error": "请输入 1–20 个字符的昵称"}
                cleaned = name.strip()
                if rec["name"] != cleaned:
                    rec["name"] = cleaned
                    self.store.rename_member(self.room_id, rec["id"], cleaned)
                    self._event_locked("members-changed", {})
                return {"ok": True, **self._members_locked(sid)}
            if action == "kick":
                if not rec["owner"]:
                    return {"ok": False, "error": "仅房间创建者可移出成员"}
                target_mid = str(body.get("memberId") or "")
                if not target_mid:
                    return {"ok": False, "error": "成员参数无效"}
                online_targets = [
                    k for k, m in self.sessions.items() if not m["owner"] and m["id"] == target_mid
                ]
                reg_members = self.store.list_members(self.room_id)
                reg_hit = any(r["member_id"] == target_mid and not r["is_owner"] for r in reg_members)
                if not online_targets and not reg_hit:
                    return {"ok": False, "error": "成员不存在或无法移出"}
                if len(self.revoked) > 512:
                    self.revoked.clear()
                for k in online_targets:
                    self.sessions.pop(k, None)
                    self.revoked.add(k)
                # 移出成员同时吊销其永久免密凭证
                self.store.remove_member(self.room_id, target_mid)
                self._event_locked("members-changed", {})
                return {"ok": True, **self._members_locked(sid)}

            if not self._can_control_locked(rec):
                return {"ok": False, "error": "房间创建者已限制成员操作"}

            state = advance_state(self.state)

            if action == "select":
                song = body.get("song")
                queue_in = body.get("queue")
                if (not validate_song(song) or not isinstance(queue_in, list) or
                        len(queue_in) > MAX_SONGS or any(not validate_song(it) for it in queue_in)):
                    return {"ok": False, "error": "媒体信息无效"}
                mode = self.media_mode()
                clean_song = public_song(song)
                if not song_allowed_in_mode(clean_song, mode):
                    return {"ok": False, "error": "该持久房间仅允许点播音乐" if mode == "music" else "该持久房间仅允许点播视频"}
                clean_queue = [
                    public_song(it) for it in queue_in
                    if song_allowed_in_mode(it, mode)
                ] or [clean_song]
                idx = -1
                for i, item in enumerate(clean_queue):
                    if (item.get("source") == clean_song.get("source") and
                            str(item.get("id")) == str(clean_song.get("id")) and
                            json.dumps(item.get("extra") or {}, sort_keys=True) ==
                            json.dumps(clean_song.get("extra") or {}, sort_keys=True)):
                        idx = i
                        break
                if idx < 0:
                    clean_queue.insert(0, clean_song)
                    idx = 0
                dur = 0.0
                try:
                    d_raw = float(clean_song.get("duration") or 0)
                    if math.isfinite(d_raw) and d_raw > 0:
                        dur = d_raw
                except (TypeError, ValueError):
                    pass
                state["song"] = clean_song
                state["queue"] = clean_queue
                state["index"] = idx
                state["currentTime"] = 0.0
                state["duration"] = dur
                state["isPlaying"] = True
                state["mediaRevision"] = int(state.get("mediaRevision") or 0) + 1
                state["seekRevision"] = int(state.get("seekRevision") or 0) + 1
                state["seq"] = int(state.get("seq") or 0) + 1
                state["updatedAt"] = int(time.time() * 1000)
                self.state = state
                self._persist_state_locked()
                self._event_locked("watch-together-state", {"state": state, "reason": "media"})
                return {"ok": True, "state": copy.deepcopy(state)}

            if action in ("play", "pause"):
                if not state.get("song"):
                    return {"ok": False, "error": "当前尚未点播视频或歌曲"}
                if action == "play" and state.get("duration", 0) > 0 and state["currentTime"] >= state["duration"] - 0.3:
                    state["currentTime"] = 0.0
                    state["seekRevision"] = int(state.get("seekRevision") or 0) + 1
                state["isPlaying"] = (action == "play")
                state["seq"] = int(state.get("seq") or 0) + 1
                state["updatedAt"] = int(time.time() * 1000)
                self.state = state
                self._persist_state_locked()
                self._event_locked("watch-together-state", {"state": state, "reason": action})
                return {"ok": True, "state": copy.deepcopy(state)}

            if action == "seek":
                if not state.get("song"):
                    return {"ok": False, "error": "当前尚未点播"}
                rev = body.get("mediaRevision")
                if rev is not None and rev != state.get("mediaRevision", 0):
                    return {"ok": False, "error": "房间已切换媒体，请重试"}
                val = body.get("value")
                if isinstance(val, bool) or not isinstance(val, (int, float)) or not math.isfinite(val) or not 0 <= val <= 864000:
                    return {"ok": False, "error": "进度无效"}
                dur = float(state.get("duration") or 0)
                state["currentTime"] = min(float(val), dur) if dur > 0 else float(val)
                state["seekRevision"] = int(state.get("seekRevision") or 0) + 1
                state["seq"] = int(state.get("seq") or 0) + 1
                state["updatedAt"] = int(time.time() * 1000)
                self.state = state
                self._persist_state_locked()
                self._event_locked("watch-together-state", {"state": state, "reason": "seek"})
                return {"ok": True, "state": copy.deepcopy(state)}

            if action == "set_rate":
                val = body.get("value")
                if isinstance(val, bool) or not isinstance(val, (int, float)) or not math.isfinite(val) or not 0.25 <= val <= 4:
                    return {"ok": False, "error": "倍速无效"}
                state["playbackRate"] = float(val)
                state["seq"] = int(state.get("seq") or 0) + 1
                state["updatedAt"] = int(time.time() * 1000)
                self.state = state
                self._persist_state_locked()
                self._event_locked("watch-together-state", {"state": state, "reason": "rate"})
                return {"ok": True, "state": copy.deepcopy(state)}

            if action == "media_reload":
                if not state.get("song"):
                    return {"ok": False, "error": "当前尚未点播"}
                rev = body.get("mediaRevision")
                if rev is not None and rev != state.get("mediaRevision", 0):
                    return {"ok": False, "error": "房间已切换媒体，请重试"}
                val = body.get("value")
                if isinstance(val, bool) or not isinstance(val, (int, float)) or not 1 <= int(val) <= 127:
                    return {"ok": False, "error": "清晰度无效"}
                state["currentQn"] = int(val)
                state["mediaRevision"] = int(state.get("mediaRevision") or 0) + 1
                state["seq"] = int(state.get("seq") or 0) + 1
                state["updatedAt"] = int(time.time() * 1000)
                self.state = state
                self._persist_state_locked()
                self._event_locked("watch-together-state", {"state": state, "reason": "media"})
                return {"ok": True, "state": copy.deepcopy(state)}

            if action in ("prev", "next"):
                q = state.get("queue") or []
                if not q:
                    return {"ok": False, "error": "播放列表为空"}
                # 自动连播切下一首时携带 expectedRevision, 避免多人同时播完重复跳过多集
                expected_rev = body.get("expectedRevision")
                if expected_rev is not None and expected_rev != state.get("mediaRevision", 0):
                    return {"ok": True, "state": copy.deepcopy(state)}
                step = 1 if action == "next" else -1
                cur_idx = int(state.get("index") or 0)
                new_idx = (cur_idx + step) % len(q)
                next_song = copy.deepcopy(q[new_idx])
                dur = 0.0
                try:
                    d_raw = float(next_song.get("duration") or 0)
                    if math.isfinite(d_raw) and d_raw > 0:
                        dur = d_raw
                except (TypeError, ValueError):
                    pass
                state["song"] = next_song
                state["index"] = new_idx
                state["currentTime"] = 0.0
                state["duration"] = dur
                state["isPlaying"] = True
                state["mediaRevision"] = int(state.get("mediaRevision") or 0) + 1
                state["seekRevision"] = int(state.get("seekRevision") or 0) + 1
                state["seq"] = int(state.get("seq") or 0) + 1
                state["updatedAt"] = int(time.time() * 1000)
                self.state = state
                self._persist_state_locked()
                self._event_locked("watch-together-state", {"state": state, "reason": "media"})
                return {"ok": True, "state": copy.deepcopy(state)}

            if action == "sync_duration":
                val = body.get("value")
                rev = body.get("mediaRevision")
                if (rev == state.get("mediaRevision", 0) and
                        not isinstance(val, bool) and isinstance(val, (int, float)) and
                        math.isfinite(val) and 0 < val <= 864000 and
                        abs(float(state.get("duration") or 0) - float(val)) > 1.0):
                    state["duration"] = float(val)
                    self.state = state
                    self._persist_state_locked()
                return {"ok": True}

            return {"ok": False, "error": "不支持此播放操作"}

    def update_cookie(self, sid, body):
        with self.cond:
            rec = self._session_locked(sid)
            if not rec:
                return {"ok": False, "error": "观看会话无效"}
            if not self._can_control_locked(rec):
                return {"ok": False, "error": "当前无权限更新房间 Cookie"}
            envelope = body.get("cookieEnvelope")
            nonce = str(body.get("cookieNonce") or "").strip()
            if not envelope or not re.fullmatch(r"[A-Za-z0-9_-]{12,64}", nonce):
                return {"ok": False, "error": "加密 Cookie 信封无效"}
            try:
                incoming = sanitize_cookies(open_wire("upload|%s|%s" % (self.room_id, nonce), envelope))
                existing = self.store.decrypt_cookies(self.room_id, self.cookie_enc) if self.cookie_enc else {}
                if not isinstance(existing, dict):
                    existing = {}
                if body.get("merge") and existing:
                    merged = dict(existing)
                    for plat, inc_val in incoming.items():
                        if plat == "qq" and isinstance(existing.get("qq"), dict) and isinstance(inc_val, dict):
                            old_qq = existing["qq"]
                            old_uin = _qq_uin(old_qq).lstrip("0")
                            new_uin = _qq_uin(inc_val).lstrip("0")
                            if old_uin and new_uin and old_uin == new_uin:
                                old_ts = _qq_created_ts(old_qq)
                                new_ts = _qq_created_ts(inc_val)
                                if old_ts > 0 and new_ts <= old_ts:
                                    continue
                        merged[plat] = inc_val
                    cookies = sanitize_cookies(merged)
                    if cookies == sanitize_cookies(existing):
                        return {"ok": True, "hasCookie": bool(self.cookie_enc), "platforms": list(cookies), "unchanged": True}
                else:
                    cookies = incoming
                    if existing and isinstance(existing.get("qq"), dict) and isinstance(cookies.get("qq"), dict):
                        old_qq = existing["qq"]
                        inc_qq = cookies["qq"]
                        old_uin = _qq_uin(old_qq).lstrip("0")
                        new_uin = _qq_uin(inc_qq).lstrip("0")
                        if old_uin and new_uin and old_uin == new_uin and _qq_can_refresh(old_qq):
                            old_ts = _qq_created_ts(old_qq)
                            new_ts = _qq_created_ts(inc_qq)
                            if old_ts > 0 and new_ts > 0 and new_ts < old_ts:
                                cookies = dict(cookies)
                                cookies["qq"] = old_qq
                cookie_enc = self.store.encrypt_cookies(self.room_id, cookies)
            except ValueError as e:
                return {"ok": False, "error": "Cookie 校验失败: %s" % e}
            self.cookie_enc = cookie_enc
            self._qq_refresh_fail_at = 0.0
            self.store.save_cookie_enc(self.room_id, cookie_enc)
            self._event_locked("cookie-updated", {"hasCookie": bool(cookie_enc), "by": rec["name"]})
            return {"ok": True, "hasCookie": bool(cookie_enc), "platforms": list(cookies)}

    def maybe_refresh_qq_cookie(self, force=False):
        """在持久房服务端静默续期 QQ 音乐 Cookie(网络请求在房间锁外执行, 不阻塞聊天/同步)."""
        if not self._qq_refresh_lock.acquire(blocking=False):
            return False
        try:
            with self.cond:
                if self.deleted or not self.cookie_enc:
                    return False
                if not force and (time.monotonic() - self._qq_refresh_fail_at) < 3600.0:
                    return False
                cookies = self.store.decrypt_cookies(self.room_id, self.cookie_enc) or {}
                qq_ck = cookies.get("qq")
            if not isinstance(qq_ck, dict) or not _qq_can_refresh(qq_ck):
                return False
            if not force and not _qq_needs_refresh(qq_ck):
                return False
            old_uin = _qq_uin(qq_ck)
            old_ts = _qq_created_ts(qq_ck)
            updated_qq = _qq_refresh_cookie_dict(qq_ck, timeout=10)
            if not updated_qq:
                self._qq_refresh_fail_at = time.monotonic()
                return False
            with self.cond:
                if self.deleted:
                    return False
                latest = self.store.decrypt_cookies(self.room_id, self.cookie_enc) if self.cookie_enc else {}
                cur_qq = latest.get("qq") if isinstance(latest, dict) else None
                # 防止网络请求期间房主已手动更换成另一账号, 或客户端已同步写入更新的凭证
                if isinstance(cur_qq, dict):
                    if old_uin and _qq_uin(cur_qq) != old_uin:
                        return False
                    cur_ts = _qq_created_ts(cur_qq)
                    new_ts = _qq_created_ts(updated_qq)
                    if cur_ts > old_ts and cur_ts >= new_ts:
                        return False
                latest = dict(latest) if isinstance(latest, dict) else {}
                latest["qq"] = updated_qq
                cookie_enc = self.store.encrypt_cookies(self.room_id, sanitize_cookies(latest))
                self.cookie_enc = cookie_enc
                self._qq_refresh_fail_at = 0.0
                self.store.save_cookie_enc(self.room_id, cookie_enc)
                self._event_locked("cookie-updated", {"hasCookie": True, "by": "auto-refresh"})
            return True
        except Exception:
            self._qq_refresh_fail_at = time.monotonic()
            return False
        finally:
            self._qq_refresh_lock.release()

    def cookie_grant(self, sid, body):
        need_bg_refresh = False
        with self.cond:
            rec = self._session_locked(sid)
            if not rec:
                return {"ok": False, "error": "观看会话无效"}
            mkey = str(body.get("mediaKey") or "")
            nonce = str(body.get("nonce") or "").strip()
            if not mkey or not hmac.compare_digest(mkey, rec["mediaKey"]):
                return {"ok": False, "error": "媒体授权无效"}
            if not re.fullmatch(r"[A-Za-z0-9_-]{12,64}", nonce):
                return {"ok": False, "error": "随机数无效"}
            if not self.cookie_enc:
                return {"ok": True, "hasCookie": False, "cookieEnvelope": ""}
            cookies = self.store.decrypt_cookies(self.room_id, self.cookie_enc)
            if not cookies:
                return {"ok": True, "hasCookie": False, "cookieEnvelope": ""}
            qq_ck = cookies.get("qq")
            if isinstance(qq_ck, dict) and _qq_needs_refresh(qq_ck):
                need_bg_refresh = True
            ctx = "grant|%s|%s|%s|%s" % (self.code, sid, mkey, nonce)
            envelope = seal_wire(ctx, cookies)
        if need_bg_refresh:
            threading.Thread(target=self.maybe_refresh_qq_cookie, daemon=True).start()
        return {"ok": True, "hasCookie": True, "cookieEnvelope": envelope}

    def leave(self, sid):
        with self.cond:
            rec = self.sessions.pop(sid, None)
            if not rec:
                return {"ok": True}
            self._event_locked("viewer-left", {"name": rec["name"]})
            if not self.sessions and self.state.get("isPlaying"):
                # 房间内无人在线时自动暂停并保存进度, 但房间永久保留
                snap = advance_state(self.state)
                snap["isPlaying"] = False
                snap["seq"] = int(snap.get("seq") or 0) + 1
                self.state = snap
                self._persist_state_locked()
            return {"ok": True}

    def expire_idle(self):
        now = time.monotonic()
        with self.cond:
            if self.deleted:
                return
            expired = [sid for sid, m in self.sessions.items() if now - m["lastSeen"] >= MEMBER_OFFLINE_SECONDS]
            if not expired:
                return
            for sid in expired:
                self.sessions.pop(sid, None)
            self._event_locked("members-changed", {})
            if not self.sessions and self.state.get("isPlaying"):
                snap = advance_state(self.state)
                snap["isPlaying"] = False
                snap["seq"] = int(snap.get("seq") or 0) + 1
                self.state = snap
                self._persist_state_locked()

    def export_snapshot(self, sid, body):
        """仅房间创建者可导出持久房完整快照(含成员凭证哈希、聊天记录与信道重加密 Cookie), 用于无损切换节点."""
        with self.cond:
            rec = self._session_locked(sid)
            authorized = bool(rec and rec["owner"]) or self._is_owner_token(body.get("ownerToken", ""))
            if not authorized:
                return 403, {"ok": False, "error": "仅房间创建者可更换服务器节点"}
            self.state = advance_state(self.state)
            snap_state = copy.deepcopy(self.state)
            cookies = self.store.decrypt_cookies(self.room_id, self.cookie_enc) if self.cookie_enc else {}
            nonce = secrets.token_urlsafe(16)
            cookie_env = seal_wire("migrate|%s|%s" % (self.room_id, nonce), cookies) if cookies else ""
            out = {
                "ok": True,
                "roomId": self.room_id,
                "name": self.name,
                "memberLimit": self.member_limit,
                "passwordSalt": self.password_salt.hex(),
                "passwordHash": self.password_hash.hex(),
                "ownerTokenHash": self.owner_token_hash,
                "state": snap_state,
                "seq": self.seq,
                "members": self.store.list_members_full(self.room_id),
                "chat": self.store.list_chat(self.room_id, limit=MAX_CHAT_PER_ROOM),
                "cookieEnvelope": cookie_env,
                "cookieNonce": nonce if cookie_env else "",
            }
            return 200, out

    def notify_migrated(self, new_base, new_node_id, new_node_name):
        with self.cond:
            self._event_locked("room-migrated", {
                "roomId": self.room_id,
                "newBase": str(new_base or ""),
                "newNodeId": str(new_node_id or ""),
                "newNodeName": str(new_node_name or ""),
            })

    def mark_deleted(self):
        with self.cond:
            self.deleted = True
            self.revoked.update(self.sessions)
            self.sessions.clear()
            self.cond.notify_all()


# ---------- 即时服务器房间 (原逆向中继模式, 纯内存不持久化) ----------

# 可选出站连接工厂(由客户端 server.py 注入 common.open_http_connection 以统一走应用内代理; 独立部署服务端时为 None)
CONNECTION_FACTORY = None


def endpoint(url):
    parsed = urllib.parse.urlsplit(url)
    if (parsed.scheme not in ("http", "https") or not parsed.hostname or parsed.username is not None or
            parsed.path not in ("", "/") or parsed.query or parsed.fragment):
        raise ValueError("中继地址格式应为 http://服务器:端口 或 https://服务器")
    port = parsed.port or (443 if parsed.scheme == "https" else 80)
    scheme = parsed.scheme
    host = parsed.hostname

    def _connect():
        if CONNECTION_FACTORY is not None:
            return CONNECTION_FACTORY(scheme, host, port, timeout=32)
        constructor = http.client.HTTPSConnection if scheme == "https" else http.client.HTTPConnection
        return constructor(host, port, timeout=32)

    return parsed, _connect


class Transfer:
    def __init__(self, job):
        self.job = job
        self.response = queue.Queue(maxsize=16)
        self.closed = threading.Event()
        self.claimed = False

    def send(self, item):
        while not self.closed.is_set():
            try:
                self.response.put(item, timeout=1)
                return True
            except queue.Full:
                pass
        return False


class RelayRoom:
    def __init__(self, peer, name, room_id):
        self.agent = secrets.token_urlsafe(24)
        self.peer = peer
        self.name = name
        self.room_id = room_id
        self.pending = {}
        self.control_jobs = []
        self.media_jobs = []
        self.job_cond = threading.Condition()
        self.last_pull = time.monotonic()

    def enqueue(self, transfer, is_media):
        with self.job_cond:
            if is_media:
                self.media_jobs.append(transfer)
            else:
                self.control_jobs.append(transfer)
            self.job_cond.notify()

    def pop_job(self, timeout):
        deadline = time.monotonic() + timeout
        with self.job_cond:
            while True:
                while self.control_jobs:
                    t = self.control_jobs.pop(0)
                    if not t.closed.is_set():
                        return t
                while self.media_jobs:
                    t = self.media_jobs.pop(0)
                    if not t.closed.is_set():
                        return t
                remain = deadline - time.monotonic()
                if remain <= 0:
                    return None
                self.job_cond.wait(remain)


class RelayServer(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, address, db_path=None):
        if address and ":" in str(address[0]):
            self.address_family = socket.AF_INET6
        super().__init__(address, RelayHandler)
        self.store = KookStore(db_path or default_db_path())
        self.rooms = {}        # 即时房间: code -> RelayRoom (纯内存)
        self.kook_rooms = {}   # KOOK 持久房间: code -> PersistentRoom (SQLite 持久化)
        self.last_registration = {}
        self.lock = threading.Lock()
        self._stop = threading.Event()
        for row in self.store.load_all_rooms():
            self.kook_rooms[row["code"]] = PersistentRoom(self.store, row)
        threading.Thread(target=self._janitor_loop, daemon=True).start()
        threading.Thread(target=self._cookie_refresh_loop, daemon=True).start()

    def _cookie_refresh_loop(self):
        """定期巡检所有 KOOK 持久房间的 QQ 音乐 Cookie, 即使全员离线也保持 24/7 自动续期."""
        if self._stop.wait(30.0):
            return
        while True:
            with self.lock:
                krooms = list(self.kook_rooms.values())
            for r in krooms:
                if self._stop.is_set():
                    return
                try:
                    r.maybe_refresh_qq_cookie(force=False)
                except Exception:
                    pass
            if self._stop.wait(1800.0):
                return

    def server_bind(self):
        if self.address_family == socket.AF_INET6:
            try:
                self.socket.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 0)
            except OSError:
                pass
        super().server_bind()

    def _janitor_loop(self):
        while not self._stop.wait(5.0):
            # 同步外部 CLI (--delete-room) 对 SQLite 的删除操作, 无需重启服务即可生效
            try:
                db_ids = self.store.list_room_ids()
            except Exception:
                db_ids = None
            removed = []
            with self.lock:
                if db_ids is not None:
                    for code in list(self.kook_rooms.keys()):
                        if self.kook_rooms[code].room_id not in db_ids:
                            removed.append(self.kook_rooms.pop(code))
                krooms = list(self.kook_rooms.values())
            for r in removed:
                try:
                    r.mark_deleted()
                except Exception:
                    pass
            for r in krooms:
                try:
                    r.expire_idle()
                except Exception:
                    pass

    def server_close(self):
        self._stop.set()
        try:
            self.store.close()
        finally:
            super().server_close()

    def register(self, body, peer):
        """注册即时中继房间(纯内存, 房主离线即失效)."""
        room_id = str(body.get("roomId", ""))
        if not re.fullmatch(r"[A-Za-z0-9_-]{8,32}", room_id):
            return None
        name = str(body.get("name") or "房主")[:32]
        now = time.monotonic()
        with self.lock:
            expired = [key for key, room in self.rooms.items() if now - room.last_pull >= LEASE]
            for key in expired:
                self.rooms.pop(key, None)
            self.last_registration = {ip: stamp for ip, stamp in self.last_registration.items() if now - stamp < 2}
            if peer in self.last_registration or len(self.rooms) >= 32 or sum(room.peer == peer for room in self.rooms.values()) >= 4:
                return None
            self.last_registration[peer] = now
            code = secrets.token_urlsafe(24)
            room = self.rooms[code] = RelayRoom(peer, name, room_id)
            return {"room": code, "agent": room.agent}

    def create_kook_room(self, body, peer):
        """创建 KOOK 风格持久房间(免房主、加密保存 Cookie、聊天持久化)."""
        if not isinstance(body, dict):
            return 400, {"ok": False, "error": "请求格式无效"}
        room_code = str(body.get("roomCode") or "").strip()
        if room_code and not re.fullmatch(r"[A-Za-z0-9_-]{8,32}", room_code):
            return 400, {"ok": False, "error": "房间码须为 8–32 位字母、数字、下划线或连字符"}
        room_id = room_code or secrets.token_urlsafe(8)
        name = str(body.get("roomName") or body.get("nickname") or "持久房间").strip()[:32] or "持久房间"
        password = body.get("password", "")
        if not isinstance(password, str) or len(password) > 64:
            return 400, {"ok": False, "error": "房间密码最多 64 个字符"}
        member_limit = body.get("memberLimit", 0)
        if type(member_limit) is not int or not 0 <= member_limit <= MAX_MEMBERS:
            return 400, {"ok": False, "error": "人数上限须为 0–20 的整数"}

        # 可选: 接收客户端信道加密上传的 Cookie, 用服务器主密钥重加密后落盘
        cookie_enc = ""
        cookies = {}
        envelope = body.get("cookieEnvelope")
        cookie_nonce = str(body.get("cookieNonce") or "").strip()
        if envelope:
            if not re.fullmatch(r"[A-Za-z0-9_-]{12,64}", cookie_nonce):
                return 400, {"ok": False, "error": "Cookie 随机数无效"}
            try:
                cookies = sanitize_cookies(open_wire("create|%s" % cookie_nonce, envelope))
                cookie_enc = self.store.encrypt_cookies(room_id, cookies)
            except ValueError as e:
                return 400, {"ok": False, "error": "Cookie 解密失败: %s" % e}

        salt = secrets.token_bytes(16) if password else b""
        pw_hash = _password_hash(password, salt) if salt else b""
        req_owner_tok = str(body.get("ownerToken") or "").strip()
        if re.fullmatch(r"[A-Za-z0-9_-]{24,128}", req_owner_tok):
            owner_token = req_owner_tok
        else:
            owner_token = secrets.token_urlsafe(24)
        owner_hash = _token_hash(owner_token)
        init_state = new_state()
        init_state["mediaMode"] = normalize_media_mode(body.get("mediaMode"))

        now = time.monotonic()
        with self.lock:
            self.last_registration = {ip: stamp for ip, stamp in self.last_registration.items() if now - stamp < 2}
            if peer in self.last_registration:
                return 429, {"ok": False, "error": "创建过于频繁，请稍后再试"}
            if len(self.kook_rooms) >= MAX_KOOK_ROOMS:
                return 429, {"ok": False, "error": "服务器持久房间数量已达上限"}
            if any(r.room_id == room_id for r in self.kook_rooms.values()):
                return 409, {"ok": False, "error": "该房间码已存在，请更换其他房间码"}
            self.last_registration[peer] = now
            code = secrets.token_urlsafe(24)
            try:
                self.store.create_room(
                    room_id, code, name, member_limit,
                    salt.hex(), pw_hash.hex(), owner_hash,
                    init_state, cookie_enc,
                )
            except sqlite3.IntegrityError:
                return 409, {"ok": False, "error": "该房间码已存在"}
            row = {
                "room_id": room_id, "code": code, "name": name,
                "member_limit": member_limit,
                "password_salt": salt.hex(), "password_hash": pw_hash.hex(),
                "owner_token_hash": owner_hash,
                "state_json": json.dumps(init_state, ensure_ascii=False, separators=(",", ":")),
                "cookie_enc": cookie_enc, "seq": 0,
            }
            kroom = PersistentRoom(self.store, row)
            self.kook_rooms[code] = kroom

        joined = kroom.join({"nickname": body.get("nickname") or name}, force_owner=True)
        joined["ownerToken"] = owner_token
        joined["platforms"] = list(cookies)
        joined["mediaMode"] = kroom.media_mode()
        return 200, joined

    def import_kook_room(self, body, peer):
        """接收从另一中继节点导出的 KOOK 持久房快照, 完整重建房间并让创建者无缝接入."""
        if not isinstance(body, dict):
            return 400, {"ok": False, "error": "迁移请求格式无效"}
        room_id = str(body.get("roomId") or "").strip()
        if not re.fullmatch(r"[A-Za-z0-9_-]{8,32}", room_id):
            return 400, {"ok": False, "error": "房间码无效"}
        name = str(body.get("name") or "持久房间").strip()[:32] or "持久房间"
        member_limit = int(body.get("memberLimit") or 0)
        if not 0 <= member_limit <= MAX_MEMBERS:
            member_limit = 0
        pw_salt_hex = str(body.get("passwordSalt") or "").strip()
        pw_hash_hex = str(body.get("passwordHash") or "").strip()
        owner_hash = str(body.get("ownerTokenHash") or "").strip()
        owner_token = str(body.get("ownerToken") or "").strip()
        if owner_token and owner_hash and _token_hash(owner_token) != owner_hash:
            return 403, {"ok": False, "error": "创建者身份校验失败"}
        if not owner_hash and owner_token:
            owner_hash = _token_hash(owner_token)

        raw_state = body.get("state")
        if not isinstance(raw_state, dict) or "queue" not in raw_state:
            raw_state = new_state()
        else:
            raw_state = copy.deepcopy(raw_state)
            raw_state["hostOnline"] = True
            raw_state["hostStatus"] = "online"
            raw_state["hostBuffering"] = False
            raw_state["mediaMode"] = normalize_media_mode(raw_state.get("mediaMode") or body.get("mediaMode"))

        cookie_enc = ""
        cookies = {}
        envelope = body.get("cookieEnvelope") or ""
        cookie_nonce = str(body.get("cookieNonce") or "").strip()
        if envelope:
            if not re.fullmatch(r"[A-Za-z0-9_-]{12,64}", cookie_nonce):
                return 400, {"ok": False, "error": "Cookie 随机数无效"}
            try:
                cookies = sanitize_cookies(open_wire("migrate|%s|%s" % (room_id, cookie_nonce), envelope))
                cookie_enc = self.store.encrypt_cookies(room_id, cookies)
            except ValueError as e:
                return 400, {"ok": False, "error": "Cookie 迁移解密失败: %s" % e}

        with self.lock:
            if len(self.kook_rooms) >= MAX_KOOK_ROOMS:
                return 429, {"ok": False, "error": "目标服务器持久房间数量已达上限"}
            # 若目标节点残留同 room_id 的旧副本且创建者身份一致, 先清理再导入
            dup = next((c for c, r in self.kook_rooms.items() if r.room_id == room_id), None)
            if dup is not None:
                old_dup = self.kook_rooms[dup]
                if not (owner_token and old_dup._is_owner_token(owner_token)):
                    return 409, {"ok": False, "error": "目标服务器已存在相同房间码"}
                self.kook_rooms.pop(dup, None)
                old_dup.mark_deleted()
                self.store.delete_room(room_id)
            code = secrets.token_urlsafe(24)
            try:
                self.store.create_room(
                    room_id, code, name, member_limit,
                    pw_salt_hex, pw_hash_hex, owner_hash,
                    raw_state, cookie_enc,
                )
            except sqlite3.IntegrityError:
                return 409, {"ok": False, "error": "目标服务器已存在相同房间码"}
            self.store.import_room_extras(room_id, body.get("members"), body.get("chat"))
            row = {
                "room_id": room_id, "code": code, "name": name,
                "member_limit": member_limit,
                "password_salt": pw_salt_hex, "password_hash": pw_hash_hex,
                "owner_token_hash": owner_hash,
                "state_json": json.dumps(raw_state, ensure_ascii=False, separators=(",", ":")),
                "cookie_enc": cookie_enc, "seq": 0,
            }
            kroom = PersistentRoom(self.store, row)
            # 迁移时保留原播放态(不强制暂停正在观看的房间)
            kroom.state["isPlaying"] = bool(raw_state.get("isPlaying"))
            self.kook_rooms[code] = kroom

        joined = kroom.join(
            {"nickname": body.get("nickname") or name, "ownerToken": owner_token},
            force_owner=True,
        )
        joined["platforms"] = list(cookies)
        return 200, joined

    def finish_migrate_kook_room(self, code, sid, body):
        """通知旧节点所有在线成员迁移至新节点, 并在 2 秒后删除旧房间避免列表重复."""
        with self.lock:
            kroom = self.kook_rooms.get(code)
        if not kroom:
            return 200, {"ok": True}
        with kroom.cond:
            rec = kroom._session_locked(sid)
            authorized = bool(rec and rec["owner"]) or kroom._is_owner_token(body.get("ownerToken", ""))
            if not authorized:
                return 403, {"ok": False, "error": "仅房间创建者可完成迁移"}
        kroom.notify_migrated(body.get("newBase"), body.get("newNodeId"), body.get("newNodeName"))

        def _cleanup_later():
            time.sleep(2.0)
            with self.lock:
                cur = self.kook_rooms.get(code)
                if cur is kroom:
                    self.kook_rooms.pop(code, None)
            kroom.mark_deleted()
            self.store.delete_room(kroom.room_id)

        threading.Thread(target=_cleanup_later, daemon=True).start()
        return 200, {"ok": True}

    def delete_kook_room(self, code, sid, body):
        with self.lock:
            kroom = self.kook_rooms.get(code)
        if not kroom:
            return 410, {"ok": False, "error": "房间不存在"}
        with kroom.cond:
            rec = kroom._session_locked(sid)
            authorized = bool(rec and rec["owner"]) or kroom._is_owner_token(body.get("ownerToken", ""))
            if not authorized:
                return 403, {"ok": False, "error": "仅房间创建者可解散持久房间"}
        with self.lock:
            self.kook_rooms.pop(code, None)
        kroom.mark_deleted()
        self.store.delete_room(kroom.room_id)
        return 200, {"ok": True}

    def directory(self):
        now = time.monotonic()
        with self.lock:
            krooms = list(self.kook_rooms.values())
            instant = [
                {"code": code, "roomId": room.room_id, "name": room.name,
                 "persistent": False, "roomType": "instant"}
                for code, room in self.rooms.items() if now - room.last_pull < LEASE
            ]
        out = [r.directory_entry() for r in krooms]
        out.extend(instant)
        return out


class RelayHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *args):
        pass

    def setup(self):
        self.request.settimeout(60)
        try:
            self.request.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        except OSError:
            pass
        super().setup()

    def end_headers(self):
        if self.protocol_version == "HTTP/1.1":
            raw = b"".join(getattr(self, "_headers_buffer", ()))
            low = raw.lower()
            first = raw.split(b"\r\n", 1)[0]
            no_body = b" 204 " in first or b" 304 " in first
            if (not no_body and b"\r\ncontent-length:" not in low and
                    b"\r\ntransfer-encoding:" not in low and b"\r\nconnection:" not in low):
                self.send_header("Connection", "close")
                self.close_connection = True
        super().end_headers()

    def headers_out(self, status, headers=(), cache_control="no-store"):
        self.send_response(status)
        for key, value in headers:
            self.send_header(key, value)
        origin = self.headers.get("Origin", "")
        if re.fullmatch(r"https?://(?:127\.0\.0\.1|localhost):[0-9]+", origin):
            self.send_header("Access-Control-Allow-Origin", origin)
            self.send_header("Vary", "Origin")
        self.send_header("Cache-Control", cache_control)
        self.end_headers()

    def result(self, status, value):
        body = json.dumps(value, ensure_ascii=False).encode()
        self.headers_out(status, (("Content-Type", "application/json"), ("Content-Length", str(len(body)))))
        self.wfile.write(body)

    def read_body(self):
        count = int(self.headers.get("Content-Length", "0"))
        if not 0 <= count <= MAX_BODY:
            raise ValueError("请求过大")
        return self.rfile.read(count).decode("utf-8")

    def do_OPTIONS(self):
        if not PUBLIC_PATH.fullmatch(urllib.parse.urlsplit(self.path).path):
            return self.result(404, {"error": "地址无效"})
        self.headers_out(204, (("Access-Control-Allow-Methods", "GET, POST, OPTIONS"),
                               ("Access-Control-Allow-Headers", "Content-Type, Range"),
                               ("Access-Control-Expose-Headers", "Content-Range, Accept-Ranges")))

    def do_GET(self):
        self.dispatch()

    def do_POST(self):
        self.dispatch()

    def dispatch(self):
        try:
            path = urllib.parse.urlsplit(self.path).path
            if self.command == "GET" and path == "/ping":
                return self.result(200, {"ok": True, "ts": int(time.time() * 1000)})
            if self.command == "GET" and path == "/rooms":
                return self.result(200, {"rooms": self.server.directory()})
            if path == "/api/watch/kook/create" and self.command == "POST":
                body = json.loads(self.read_body() or "{}")
                status, out = self.server.create_kook_room(body, self.client_address[0])
                return self.result(status, out)
            if path == "/api/watch/kook/import" and self.command == "POST":
                body = json.loads(self.read_body() or "{}")
                status, out = self.server.import_kook_room(body, self.client_address[0])
                return self.result(status, out)
            if path == "/agent/register" and self.command == "POST":
                body = json.loads(self.read_body())
                room = self.server.register(body, self.client_address[0]) if isinstance(body, dict) else None
                return self.result(200 if room else 429, room or {"error": "服务器房间已满或创建过于频繁"})
            if path.startswith("/agent/") and self.command == "POST":
                return self.agent_request(path)
            match = PUBLIC_PATH.fullmatch(path)
            if match:
                code, sub = match[1], match[2]
                if sub == "/proxy":
                    return self.result(403, {"error": "中继服务器仅转发信令，不中转音视频流，请更新客户端直连播放"})
                with self.server.lock:
                    kroom = self.server.kook_rooms.get(code)
                if kroom is not None:
                    if sub in KOOK_METHODS.get(self.command, set()):
                        return self.kook_request(kroom, sub)
                    return self.result(404, {"error": "不支持的持久房间接口"})
                if sub in METHODS.get(self.command, set()):
                    return self.viewer_request(code, sub)
            if self.command == "POST":
                try:
                    self.read_body()
                except Exception:
                    pass
            return self.result(404, {"error": "此地址不是一起看接口"})
        except (ValueError, UnicodeError):
            self.result(400, {"error": "请求格式无效"})
        except sqlite3.Error as e:
            self.result(500, {"ok": False, "error": "服务器数据库异常: %s" % e})
        except (OSError, http.client.HTTPException):
            pass
        except Exception as e:
            try:
                self.result(500, {"ok": False, "error": "服务器内部错误: %s" % e})
            except Exception:
                pass

    def kook_request(self, kroom, sub):
        qs = urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query)
        g = lambda k, d="": (qs.get(k) or [d])[0]
        if self.command == "GET":
            sid = g("session")
            if sub == "/api/watch/events":
                since = int(g("since", "0") or 0)
                wait = float(g("wait", "0") or 0)
                return self.result(200, kroom.poll(sid, since, wait, keepalive=g("keepalive") == "1"))
            if sub == "/api/watch/session":
                return self.result(200, kroom.status(sid))
            if sub == "/api/watch/media-grant":
                return self.result(200, kroom.media_grant(sid))
            if sub == "/api/watch/chat-history":
                lim = int(g("limit", "100") or 100)
                out = kroom.chat_history(sid, limit=lim)
                return self.result(200 if out.get("ok") else 403, out)
            return self.result(404, {"error": "not found"})

        body = json.loads(self.read_body() or "{}")
        if not isinstance(body, dict):
            return self.result(400, {"error": "请求格式无效"})
        if sub in ("/api/watch/join", "/api/watch/resume"):
            out = kroom.join(body, resume=sub == "/api/watch/resume")
            return self.result(200 if out.get("ok") else 403, out)
        sid = str(body.get("session") or "")
        if sub == "/api/watch/chat":
            out = kroom.chat(sid, body)
            return self.result(200 if out.get("ok") else 403, out)
        if sub == "/api/watch/command":
            out = kroom.command(sid, body)
            return self.result(200 if out.get("ok") else 403, out)
        if sub == "/api/watch/permissions":
            out = kroom.permissions(sid, body)
            return self.result(200 if out.get("ok") else 403, out)
        if sub == "/api/watch/cookie":
            out = kroom.update_cookie(sid, body)
            return self.result(200 if out.get("ok") else 403, out)
        if sub == "/api/watch/cookie-grant":
            out = kroom.cookie_grant(sid, body)
            return self.result(200 if out.get("ok") else 403, out)
        if sub == "/api/watch/leave":
            return self.result(200, kroom.leave(sid))
        if sub == "/api/watch/delete":
            status, out = self.server.delete_kook_room(kroom.code, sid, body)
            return self.result(status, out)
        if sub == "/api/watch/export":
            status, out = kroom.export_snapshot(sid, body)
            return self.result(status, out)
        if sub == "/api/watch/migrate-done":
            status, out = self.server.finish_migrate_kook_room(kroom.code, sid, body)
            return self.result(status, out)
        return self.result(404, {"error": "not found"})

    def viewer_request(self, code, path):
        body = self.read_body() if self.command == "POST" else None
        params = urllib.parse.urlsplit(self.path).query
        is_media = path == "/proxy"
        job = {"id": secrets.token_urlsafe(12), "method": self.command,
               "path": path + ("?" + params if params else ""), "body": body,
               "range": self.headers.get("Range", "")}
        transfer = Transfer(job)
        with self.server.lock:
            room = self.server.rooms.get(code)
            available = room and time.monotonic() - room.last_pull < LEASE
            limit = (MAX_PENDING - RESERVED_CONTROL) if is_media else MAX_PENDING
            capacity = available and len(room.pending) < limit
            if capacity:
                room.pending[job["id"]] = transfer
        if not capacity:
            return self.result(429 if available else 410, {"error": "中继繁忙" if available else "房主的异地邀请已失效"})
        room.enqueue(transfer, is_media=is_media)
        try:
            try:
                status, headers = transfer.response.get(timeout=29)
            except queue.Empty:
                return self.result(504, {"error": "房主响应超时"})
            cache_ctrl = "private, max-age=3600" if (is_media and status in (200, 206)) else "no-store"
            if is_media:
                self.request.settimeout(120)
            self.headers_out(status, headers, cache_control=cache_ctrl)
            while True:
                try:
                    chunk = transfer.response.get(timeout=60 if is_media else 32)
                except queue.Empty:
                    self.close_connection = True
                    return
                if chunk is None:
                    return
                self.wfile.write(chunk)
        finally:
            transfer.closed.set()
            with self.server.lock:
                room.pending.pop(job["id"], None)

    def agent_request(self, path):
        parts = path.split("/")
        code = parts[2] if len(parts) > 2 else ""
        with self.server.lock:
            room = self.server.rooms.get(code)
            candidate = self.headers.get("Authorization", "")
            if not room or not candidate.isascii() or not hmac.compare_digest(candidate, "Bearer " + room.agent):
                room = None
            if room and parts[3:] == ["close"]:
                self.server.rooms.pop(code, None)
                for transfer in room.pending.values():
                    transfer.closed.set()
            if room and parts[3:] == ["pull"]:
                room.last_pull = time.monotonic()
        if room is None:
            self.close_connection = True
            return self.result(403, {"error": "房主中继会话无效"})
        if parts[3:] == ["close"]:
            self.read_body()
            self.close_connection = True
            with room.job_cond:
                room.job_cond.notify_all()
            return self.result(200, {})
        if parts[3:] == ["pull"]:
            self.read_body()
            transfer = room.pop_job(10)
            if transfer is not None:
                return self.result(200, transfer.job)
            return self.result(200, {})
        if len(parts) != 5 or parts[3] != "reply":
            self.close_connection = True
            return self.result(404, {"error": "地址无效"})
        with self.server.lock:
            transfer = room.pending.get(parts[4])
            if transfer is not None and not transfer.claimed:
                transfer.claimed = True
            else:
                transfer = None
        if not transfer:
            self.close_connection = True
            return self.result(410, {"error": "观众请求已结束"})
        self.forward_reply(transfer)

    def forward_reply(self, transfer):
        status = int(self.headers.get("X-Reply-Status", "502"))
        if not 200 <= status < 600 or self.headers.get("Transfer-Encoding", "").lower() != "chunked":
            self.close_connection = True
            return self.result(400, {"error": "转发响应无效"})
        headers = [(key, self.headers["X-Reply-" + key]) for key in RESPONSE_HEADERS
                   if "X-Reply-" + key in self.headers]
        if not transfer.send((status, headers)):
            self.close_connection = True
            return
        completed = False
        try:
            while not transfer.closed.is_set():
                size = int(self.rfile.readline(32).strip(), 16)
                if size == 0:
                    self.rfile.readline(32)
                    completed = True
                    return self.result(200, {})
                if not 0 < size <= CHUNK_SIZE:
                    return
                chunk = self.rfile.read(size)
                if len(chunk) != size or self.rfile.read(2) != b"\r\n" or not transfer.send(chunk):
                    return
        finally:
            if not completed:
                self.close_connection = True
            transfer.send(None)


class RelayAgent:
    def __init__(self, url, origin_port, room_id, name, node_id="default"):
        parsed, self.connect = endpoint(url)
        self.closed = threading.Event()
        self.origin_port = origin_port
        self.node_id = node_id if NODE_ID_RE.fullmatch(str(node_id or "")) else "default"
        auth = self.json_request("/agent/register", {"roomId": room_id, "name": name}, {}, timeout=5)
        if (not re.fullmatch(r"[A-Za-z0-9_-]{32}", auth.get("room", "")) or
                not re.fullmatch(r"[A-Za-z0-9_-]{32}", auth.get("agent", ""))):
            raise ValueError("这个地址未返回 MusicHub 中继会话")
        self.room_code = auth["room"]
        self.agent_path = "/agent/" + auth["room"]
        self.headers = {"Authorization": "Bearer " + auth["agent"]}
        self.public_url = "%s://%s/w/%s" % (parsed.scheme, parsed.netloc, auth["room"])
        self.opaque_url = "relay://%s/%s" % (self.node_id, auth["room"])
        threading.Thread(target=self.run, daemon=True).start()

    def json_request(self, path, body, headers, timeout=32):
        carrier = self.connect()
        carrier.timeout = timeout
        try:
            carrier.request("POST", path, json.dumps(body).encode(),
                            {**headers, "Content-Type": "application/json"})
            response = carrier.getresponse()
            result = json.loads(response.read(MAX_BODY))
            if response.status != 200:
                raise ValueError(result.get("error", "中继返回 HTTP %s" % response.status))
            return result
        finally:
            carrier.close()

    def run(self):
        with concurrent.futures.ThreadPoolExecutor(max_workers=MAX_PENDING) as workers:
            def _pull_loop():
                while not self.closed.is_set():
                    try:
                        job = self.json_request(self.agent_path + "/pull", {}, self.headers)
                        if job:
                            workers.submit(self.transfer, job)
                    except ValueError:
                        self.closed.set()
                    except (OSError, http.client.HTTPException):
                        self.closed.wait(2)

            pullers = [threading.Thread(target=_pull_loop, daemon=True) for _ in range(PULL_WORKERS)]
            for t in pullers:
                t.start()
            for t in pullers:
                t.join()

    def transfer(self, job):
        local = http.client.HTTPConnection("127.0.0.1", self.origin_port, timeout=30)
        carrier = self.connect()
        try:
            method, path = job["method"], job["path"]
            if (urllib.parse.urlsplit(path).path not in METHODS.get(method, set()) or
                    not re.fullmatch(r"[A-Za-z0-9_-]{16}", job["id"])):
                return
            headers = {"Content-Type": "application/json"} if method == "POST" else {}
            if method == "GET" and job["range"]:
                headers["Range"] = job["range"]
            try:
                body = job["body"].encode() if job["body"] is not None else None
                local.request(method, path, body=body, headers=headers)
                response = local.getresponse()
                if urllib.parse.urlsplit(path).path == "/proxy" and local.sock is not None:
                    local.sock.settimeout(120)
                reply_headers = {"X-Reply-" + name: response.getheader(name) for name in RESPONSE_HEADERS
                                 if response.getheader(name)}
                status = response.status
                chunks = iter(lambda: response.read1(CHUNK_SIZE), b"")
            except (OSError, http.client.HTTPException):
                status, reply_headers = 502, {"X-Reply-Content-Type": "application/json"}
                chunks = iter([json.dumps({"error": "房主播放器未响应"}).encode()])
            if urllib.parse.urlsplit(path).path == "/proxy":
                carrier.timeout = 120
            carrier.request("POST", self.agent_path + "/reply/" + job["id"], chunks,
                            {**self.headers, **reply_headers, "X-Reply-Status": str(status)},
                            encode_chunked=True)
            carrier.getresponse().close()
        except (OSError, http.client.HTTPException, ValueError):
            pass
        finally:
            local.close()
            carrier.close()

    def close(self):
        self.closed.set()
        try:
            self.json_request(self.agent_path + "/close", {}, self.headers)
        except (OSError, http.client.HTTPException, ValueError):
            pass


def main():
    parser = argparse.ArgumentParser(description="MusicHub 一起看中继与 KOOK 持久房间服务器")
    parser.add_argument("--bind", default="0.0.0.0")
    parser.add_argument("--port", type=int, default=8890)
    parser.add_argument("--db", default=default_db_path(), help="KOOK 持久房间 SQLite 数据库路径")
    parser.add_argument("--pack-relays", default="", help="将明文节点 JSON 加密签名为 relays.json")
    parser.add_argument("--out", default="", help="配合 --pack-relays 指定输出文件路径")
    parser.add_argument("--version", type=int, default=None, help="配合 --pack-relays 指定整数版本号")
    parser.add_argument("--verify-relays", default="", help="校验并查看加密 relays.json 内容")
    parser.add_argument("--list-rooms", action="store_true", help="列出数据库中的所有 KOOK 持久房间 ID 与名称")
    parser.add_argument("--delete-room", default="", help="按房间 ID(room_id) 删除指定 KOOK 持久房间(运行中服务 5 秒内自动同步)")
    args = parser.parse_args()
    if args.list_rooms:
        store = KookStore(args.db)
        try:
            rows = store.list_rooms_summary()
            if not rows:
                print("当前没有任何持久房间 (db=%s)" % args.db)
            else:
                print("共 %d 个持久房间 (db=%s):" % (len(rows), args.db))
                for r in rows:
                    ts = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(float(r.get("updated_at") or 0)))
                    print("  ID: %-20s  名称: %-16s  成员数: %d  最后更新: %s" % (
                        r["room_id"], r["name"], int(r.get("member_count") or 0), ts))
        finally:
            store.close()
        return
    if args.delete_room:
        target_id = str(args.delete_room).strip()
        store = KookStore(args.db)
        try:
            rows = store.list_rooms_summary()
            found = next((r for r in rows if r["room_id"] == target_id), None)
            if not found:
                print("未找到 ID 为 '%s' 的持久房间 (db=%s)" % (target_id, args.db))
                sys.exit(1)
            store.delete_room(target_id)
            print("已删除持久房间: ID=%s 名称=%s (运行中的 watch_relay.py 将在 5 秒内自动同步移除)" % (
                target_id, found["name"]))
        finally:
            store.close()
        return
    if args.pack_relays:
        with open(args.pack_relays, "r", encoding="utf-8") as f:
            src = json.load(f)
        nodes = src.get("nodes") if isinstance(src, dict) else src
        ver = args.version if args.version is not None else (src.get("version") if isinstance(src, dict) else None)
        packed = pack_relays_manifest(nodes, version=ver)
        out_path = args.out or "relays.json"
        with open(out_path, "w", encoding="utf-8") as f:
            json.dump(packed, f, ensure_ascii=False, indent=2)
        print("已生成加密节点配置: %s (version=%d, nodes=%d)" % (out_path, packed["version"], len(nodes)))
        return
    if args.verify_relays:
        with open(args.verify_relays, "rb") as f:
            ver, nodes = unpack_relays_manifest(f.read())
        print("校验通过: version=%d, nodes=%d" % (ver, len(nodes)))
        for n in nodes:
            print("  - [%s] %s (%s) enabled=%s -> %s" % (
                n["id"], n["name"], n.get("region") or "-", n["enabled"], n["url"]))
        return
    with RelayServer((args.bind, args.port), db_path=args.db) as server:
        print("MusicHub relay: %s:%d (db=%s)" % (server.server_address[0], server.server_address[1], args.db), flush=True)
        server.serve_forever()


if __name__ == "__main__":
    main()
