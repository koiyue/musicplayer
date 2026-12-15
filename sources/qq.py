# -*- coding: utf-8 -*-
"""QQ音乐音源: 免登录搜索/歌单; 播放地址用 vkey.GetVkeyServer.CgiGetVkey(返回 purl).
VIP/付费曲 purl 为空 -> 前端灰显.
登录: 官方扫码接口(ptlogin2)已风控 403, 采用手动粘贴 Cookie(uin+qm36+music_key/skey)."""
from base64 import b64encode
import contextlib
import contextvars
import gzip
import hashlib
import html
import json
import os
import random
import re
import threading
import time
import urllib.parse
import urllib.request
import zlib
from concurrent.futures import ThreadPoolExecutor, as_completed

from . import secure_store, song
from .common import http_get, http_post, UA, data_dir

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA_DIR = data_dir()
GUID_FILE = os.path.join(DATA_DIR, "qq_guid.txt")
COOKIE_FILE = os.path.join(DATA_DIR, "qq_cookie.json")

QQ_HEADERS = {"Referer": "https://y.qq.com/", "Origin": "https://y.qq.com"}
# 登录后可携带的 cookie 键(含取流凭证 + 微信/QQ 自动续期凭证)
_CK_KEYS = (
    # 账号标识
    "uin", "p_uin", "luin", "wxuin", "euin", "str_musicid",
    # 核心取流/鉴权密钥
    "qm_keyst", "qqmusic_key", "music_key", "skey", "qm36",
    # 微信登录自动续期字段(y.qq.com 登录后写入)
    "wxopenid", "wxrefresh_token", "wxunionid",
    # QQ 登录自动续期字段
    "psrf_qqopenid", "psrf_qqunionid", "psrf_qqaccess_token",
    "psrf_qqrefresh_token", "psrf_access_token_expiresAt",
    "psrf_musickey_createtime",
    # LoginServer.Login 返回的续期凭据与过期元数据
    "openid", "unionid", "access_token", "refresh_token",
    "refresh_key", "expired_at", "musickeyCreateTime", "keyExpiresIn",
    # 其他会话字段
    "RKD", "RK", "music_ignore_pskey", "ptcz",
    "login_type", "tmeLoginType",
)
# 一起看房间共享导出键: 含自动续期凭证(全程走 seal_wire 信道加密与服务端加密落盘),
# 使持久房间与一起看成员端在房主离线时也能自动续期 QQ 音乐登录态
_SHARE_CK_KEYS = _CK_KEYS
# 仅用于本地续期逻辑、不拼入 HTTP Cookie 头的内部/响应字段
_NON_HEADER_KEYS = frozenset((
    "refresh_key", "musickeyCreateTime", "keyExpiresIn", "expired_at",
    "str_musicid", "openid", "unionid", "access_token", "refresh_token",
))
# 微信登录只写 wxuin/p_uin/luin, 需要回退成 uin
_UIN_ALIASES = ("p_uin", "luin", "wxuin")
# 取流必需的密钥键(任一即可)
_KEY_KEYS = ("qqmusic_key", "qm_keyst", "music_key", "skey", "qm36")
_AUTH_EXPIRED_CODES = (1000, 100001, 104400, 104401)
_ZZC_PART1 = (23, 14, 6, 36, 16, 7, 19)
_ZZC_PART2 = (16, 1, 32, 12, 19, 27, 8, 5)
_ZZC_SCRAMBLE = (89, 39, 179, 150, 218, 82, 58, 252, 177, 52, 186, 123, 120, 64, 242, 133, 143, 161, 121, 179)

_REFRESH_LOCK = threading.Lock()
_CHECK_LOCK = threading.Lock()
_CHECK_CACHE = {"fp": "", "ts": 0.0, "expired": None}
_CHECK_TTL = 300.0
_REFRESH_FAIL = {"fp": "", "ts": 0.0}
_OVERRIDE_FAIL = {}  # fp -> monotonic ts (防止一起看房间失效凭证反复请求)
_REFRESH_FAIL_COOLDOWN = 600.0
_AUTO_REFRESH_STARTED = False
_AUTO_REFRESH_START_LOCK = threading.Lock()
_LOCAL_REFRESH_HOOKS = []


_cookie_override = threading.local()


def register_refresh_hook(fn):
    """注册本地 QQ Cookie 续期成功后的回调(如同步更新一起看持久房)."""
    if callable(fn) and fn not in _LOCAL_REFRESH_HOOKS:
        _LOCAL_REFRESH_HOOKS.append(fn)


@contextlib.contextmanager
def use_cookie(ck, on_update=None):
    prev = getattr(_cookie_override, "value", None)
    prev_cb = getattr(_cookie_override, "on_update", None)
    _cookie_override.value = dict(ck) if isinstance(ck, dict) else {}
    _cookie_override.on_update = on_update if callable(on_update) else None
    try:
        yield
    finally:
        if prev is None:
            try:
                delattr(_cookie_override, "value")
            except AttributeError:
                pass
            try:
                delattr(_cookie_override, "on_update")
            except AttributeError:
                pass
        else:
            _cookie_override.value = prev
            _cookie_override.on_update = prev_cb


def local_cookie_snapshot():
    """读取本机磁盘上的 QQ Cookie 快照(纯读, 不受 use_cookie 覆盖影响, 不触发自动续期)."""
    ck = secure_store.load_json(COOKIE_FILE)
    if not isinstance(ck, dict) or not (ck.get("uin") or any(ck.get(k) for k in _UIN_ALIASES)):
        return {}
    ck = _with_uin(ck)
    return {k: str(v) for k, v in ck.items() if k in _SHARE_CK_KEYS and v}


def export_cookie():
    if not hasattr(_cookie_override, "value"):
        try:
            maybe_auto_refresh(force=False)
        except Exception:
            pass
    return local_cookie_snapshot()


def _load_cookie():
    if hasattr(_cookie_override, "value"):
        return dict(_cookie_override.value)
    ck = secure_store.load_json(COOKIE_FILE)
    return ck if isinstance(ck, dict) else {}


def _cookie_str():
    parts = [
        "%s=%s" % (k, v)
        for k, v in _load_cookie().items()
        if v and not str(k).startswith("_") and k not in _NON_HEADER_KEYS
    ]
    return "; ".join(parts) if parts else None


def _cookie_fp(ck=None):
    c = ck if isinstance(ck, dict) else _load_cookie()
    u = str(c.get("uin") or c.get("wxuin") or "")
    k = str(c.get("qqmusic_key") or c.get("qm_keyst") or c.get("music_key") or c.get("skey") or "")
    return "%s|%s" % (u, k) if (u and k) else ""


def _reset_auth_cache():
    with _CHECK_LOCK:
        _CHECK_CACHE.update({"fp": "", "ts": 0.0, "expired": None})
        _REFRESH_FAIL.update({"fp": "", "ts": 0.0})


def _zzc_sign(payload_bytes):
    """QQ 音乐 musics.fcg 请求 zzc 签名(纯标准库实现)."""
    if isinstance(payload_bytes, str):
        payload_bytes = payload_bytes.encode("utf-8")
    h = hashlib.sha1(payload_bytes).hexdigest().upper()
    p1 = "".join(h[i] for i in _ZZC_PART1)
    p2 = "".join(h[i] for i in _ZZC_PART2)
    p3 = bytes(v ^ int(h[i * 2:i * 2 + 2], 16) for i, v in enumerate(_ZZC_SCRAMBLE))
    b64 = re.sub(rb"[\\/+=]", b"", b64encode(p3)).decode("utf-8")
    return ("zzc%s%s%s" % (p1, b64, p2)).lower()


def _tme_login_type(ck):
    """推断 TME LoginServer 所需登录类型: 1=微信(W_X_), 2=QQ(Q_H_L_)."""
    key = str(ck.get("qqmusic_key") or ck.get("qm_keyst") or ck.get("music_key") or "")
    if key.startswith("W_X"):
        return 1
    if key.startswith("Q_H_L"):
        return 2
    if ck.get("wxrefresh_token") or ck.get("wxopenid") or ck.get("wxuin"):
        return 1
    if ck.get("psrf_qqrefresh_token") or ck.get("psrf_qqopenid"):
        return 2
    tme = str(ck.get("tmeLoginType") or "").strip()
    if tme in ("1", "2"):
        return int(tme)
    # y.qq.com Cookie 的 login_type 与 tmeLoginType 相反: 2=微信, 1=QQ
    lt = str(ck.get("login_type") or "").strip()
    if lt == "2":
        return 1
    if lt == "1":
        return 2
    return 2


def can_refresh(ck=None):
    """当前本地 Cookie 是否带有可用于自动续期的 refresh_token / refresh_key."""
    c = ck if isinstance(ck, dict) else _load_cookie()
    if not c or not any(c.get(k) for k in _KEY_KEYS):
        return False
    return bool(
        c.get("refresh_key")
        or c.get("wxrefresh_token")
        or c.get("psrf_qqrefresh_token")
        or c.get("refresh_token")
    )


def _headers(cookie=None):
    h = dict(QQ_HEADERS)
    if cookie:
        h["Cookie"] = cookie
    return h


def _uin():
    """登录 uin(去掉 uin 前缀 u/o 与补位 0); 未登录返回 '0'.

    微信登录的 uin 若缺失, 依次回退 p_uin/luin/wxuin。
    """
    ck = _load_cookie()
    u = str(ck.get("uin") or "")
    if not u:
        for k in _UIN_ALIASES:
            if ck.get(k):
                u = str(ck[k])
                break
    m = re.match(r"^[ouOU]0*(\d+)$", u.strip())
    u = m.group(1) if m else u.strip()
    return u or "0"


def _with_uin(ck):
    """补齐 uin: 微信登录态可能只有 wxuin/p_uin/luin."""
    ck = dict(ck or {})
    if not ck.get("uin"):
        for k in _UIN_ALIASES:
            if ck.get(k):
                ck["uin"] = ck[k]
                break
    return ck


def _gtk_from(skey):
    """QQ 标准 g_tk: hash=5381; 逐字符 hash*33+ord; 末尾 &0x7fffffff."""
    h = 5381
    for ch in skey or "":
        h = (h + ((h << 5) & 0xFFFFFFFF) + ord(ch)) & 0xFFFFFFFF
    return h & 0x7fffffff


def _gtk_login():
    """登录态 g_tk 由取流密钥派生(qqmusic_key/qm_keyst/music_key/skey/qm36); 无登录回退匿名值."""
    ck = _load_cookie()
    for k in _KEY_KEYS:
        if ck.get(k):
            return _gtk_from(ck[k])
    return _gtk()


# ---------- 登录 ----------

def _parse_cookie(raw):
    """从粘贴的 Cookie 串中挑出登录相关键."""
    ck = {}
    for seg in (raw or "").replace("\n", ";").replace(",", ";").split(";"):
        if "=" in seg:
            k, v = seg.split("=", 1)
            k = k.strip()
            if k in _CK_KEYS:
                ck[k] = v.strip()
    return ck


def _save_cookie(ck):
    ck = _with_uin(ck)
    if not (ck.get("uin") and any(ck.get(k) for k in _KEY_KEYS)):
        return False
    now_ts = int(time.time())
    ck.setdefault("_saved_at", now_ts)
    if not ck.get("psrf_musickey_createtime") and not ck.get("musickeyCreateTime"):
        ck["psrf_musickey_createtime"] = str(now_ts)
    secure_store.save_json(COOKIE_FILE, ck)
    _reset_auth_cache()
    return True


def cookie_created_ts(ck):
    """提取 Cookie 字典内记录的签发/刷新时间戳(不回退文件 mtime, 用于跨端新旧对比)."""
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


def _key_create_time(ck):
    ts = cookie_created_ts(ck)
    if ts > 0:
        return ts
    if not hasattr(_cookie_override, "value"):
        try:
            return int(os.path.getmtime(COOKIE_FILE))
        except OSError:
            return 0
    return 0


def _needs_proactive_refresh(ck):
    """距离上次签发超过 60% 有效期(或未知有效期满 12 小时)时提前续期."""
    if not can_refresh(ck):
        return False
    created = _key_create_time(ck)
    if created <= 0:
        return True
    age = time.time() - created
    try:
        exp_in = int(ck.get("keyExpiresIn") or 0)
    except (TypeError, ValueError):
        exp_in = 0
    if exp_in > 0:
        # 至少提前 6 小时续期, 且不少于 1 小时冷却
        threshold = max(3600, min(exp_in - 6 * 3600, int(exp_in * 0.6)))
        return age >= threshold
    return age >= 12 * 3600


def check_expired(force=False):
    """真实校验 QQ 音乐 Cookie 是否已过期.

    返回 True=已过期, False=有效, None=网络异常无法判断(不误报过期).
    """
    ck_str = _cookie_str()
    if not ck_str:
        return True
    ck = _load_cookie()
    fp = _cookie_fp(ck)
    now = time.monotonic()
    is_override = hasattr(_cookie_override, "value")
    if not force and not is_override and fp:
        with _CHECK_LOCK:
            if _CHECK_CACHE["fp"] == fp and (now - _CHECK_CACHE["ts"]) < _CHECK_TTL:
                return _CHECK_CACHE["expired"]
    uin = _uin()
    gk = _gtk_login()
    url = ("https://c6.y.qq.com/rsc/fcgi-bin/fcg_get_profile_homepage.fcg"
           "?g_tk=%d&format=json&inCharset=utf-8&outCharset=utf-8&notice=0"
           "&cid=205360838&needNewCode=0&loginUin=%s&hostUin=0&userid=%s&reqfrom=1"
           % (gk, uin, uin))
    expired = None
    try:
        j = http_get(url, headers=_headers(ck_str), timeout=6, attempts=1)
        if isinstance(j, dict) and "code" in j:
            code = j.get("code")
            if code == 0:
                expired = False
            elif code in _AUTH_EXPIRED_CODES:
                expired = True
    except Exception:
        expired = None
    if not is_override and fp and expired is not None:
        with _CHECK_LOCK:
            _CHECK_CACHE.update({"fp": fp, "ts": now, "expired": expired})
    return expired


def _uin_of(ck):
    u = str((ck or {}).get("uin") or "")
    if not u:
        for k in _UIN_ALIASES:
            if (ck or {}).get(k):
                u = str(ck[k])
                break
    m = re.match(r"^[ouOU]0*(\d+)$", u.strip())
    u = m.group(1) if m else u.strip()
    return u or "0"


def _cookie_str_of(ck):
    parts = [
        "%s=%s" % (k, v)
        for k, v in (ck or {}).items()
        if v and not str(k).startswith("_") and k not in _NON_HEADER_KEYS
    ]
    return "; ".join(parts) if parts else None


def _gtk_of(ck):
    for k in _KEY_KEYS:
        if (ck or {}).get(k):
            return _gtk_from(ck[k])
    return _gtk()


def refresh_cookie_dict(ck, timeout=12):
    """对任意一份 QQ 音乐 Cookie 字典执行 LoginServer.Login 续期(纯函数, 不修改本地文件).

    返回 (ok, updated_ck_or_None, result_dict).
    """
    if not isinstance(ck, dict) or not any(ck.get(k) for k in _KEY_KEYS):
        return False, None, {"ok": False, "error": "未登录 QQ 音乐"}
    if not can_refresh(ck):
        return False, None, {"ok": False, "can_refresh": False,
                            "error": "当前 Cookie 缺少续期凭证，请重新登录后即可开启自动续期"}
    uin = _uin_of(ck)
    gk = _gtk_of(ck)
    tme_type = _tme_login_type(ck)
    key = str(ck.get("qqmusic_key") or ck.get("qm_keyst") or ck.get("music_key") or "")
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
            "ct": "24",
            "cv": "4747474",
            "platform": "yqq.json",
            "chid": "0",
            "uin": str(uin),
            "authst": key,
            "g_tk": str(gk),
            "g_tk_new_20200303": str(gk),
            "format": "json",
            "inCharset": "utf-8",
            "outCharset": "utf-8",
            "notice": "0",
            "need_new_code": "1",
            "tmeLoginType": str(tme_type),
        },
        "req_0": {
            "module": "music.login.LoginServer",
            "method": "Login",
            "param": param,
        },
    }
    raw = json.dumps(payload, separators=(",", ":")).encode("utf-8")
    url = ("https://u.y.qq.com/cgi-bin/musics.fcg?_=%d&sign=%s"
           % (int(time.time() * 1000), _zzc_sign(raw)))
    h = _headers(_cookie_str_of(ck))
    h["User-Agent"] = UA
    h["Content-Type"] = "application/json; charset=UTF-8"
    req = urllib.request.Request(url, data=raw, headers=h, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            j = json.loads(resp.read(256 * 1024).decode("utf-8", "replace"))
    except Exception as e:
        return False, None, {"ok": False, "error": "续期网络请求失败: %s" % e}

    req0 = j.get("req_0") if isinstance(j, dict) else None
    if not isinstance(req0, dict):
        return False, None, {"ok": False, "error": "续期响应异常"}
    code = req0.get("code")
    data = req0.get("data") if isinstance(req0.get("data"), dict) else {}
    new_key = str(data.get("musickey") or "").strip()
    if code == 0 and new_key:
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
        updated["_last_refresh_at"] = now_ts
        updated["_saved_at"] = now_ts
        return True, updated, {
            "ok": True,
            "refreshed": True,
            "uin": _uin_of(updated),
            "key_expires_in": int(data.get("keyExpiresIn") or 0),
            "last_refresh_at": now_ts,
        }

    if code in _AUTH_EXPIRED_CODES:
        return False, None, {"ok": False, "expired": True, "code": code,
                            "error": "续期凭证已失效，请重新登录 QQ 音乐"}
    msg = str(data.get("errMsg") or data.get("errtip") or ("续期失败(code=%s)" % code))
    return False, None, {"ok": False, "code": code, "error": msg}


def refresh_cookie(force=False):
    """通过 QQ 音乐官方 music.login.LoginServer.Login 自动续期 musickey.

    - 普通场景: 刷新本机 qq_cookie.json 并通知已注册的同步钩子(如一起看房间).
    - 一起看借用场景(use_cookie): 仅刷新内存借用副本并触发 on_update 回调, 绝不改动本机账号.
    """
    is_override = hasattr(_cookie_override, "value")
    if is_override:
        ck = _load_cookie()
        if not ck or not can_refresh(ck):
            return {"ok": False, "can_refresh": False, "error": "房间 QQ Cookie 缺少续期凭证"}
        fp = _cookie_fp(ck)
        now = time.monotonic()
        with _CHECK_LOCK:
            last_fail = _OVERRIDE_FAIL.get(fp, 0.0) if fp else 0.0
        if not force and fp and (now - last_fail) < _REFRESH_FAIL_COOLDOWN:
            return {"ok": False, "cooldown": True, "error": "房间 QQ Cookie 续期冷却中"}
        ok, updated, res = refresh_cookie_dict(ck, timeout=10)
        if ok and updated:
            clean = {k: str(v) for k, v in updated.items() if k in _SHARE_CK_KEYS and v}
            _cookie_override.value = dict(clean)
            with _CHECK_LOCK:
                _OVERRIDE_FAIL.pop(fp, None)
            cb = getattr(_cookie_override, "on_update", None)
            if callable(cb):
                try:
                    cb(dict(clean))
                except Exception:
                    pass
            return res
        with _CHECK_LOCK:
            if fp:
                _OVERRIDE_FAIL[fp] = now
                if len(_OVERRIDE_FAIL) > 32:
                    for old_k in list(_OVERRIDE_FAIL.keys())[:-32]:
                        _OVERRIDE_FAIL.pop(old_k, None)
        return res

    hooks_arg = None
    with _REFRESH_LOCK:
        ck = _load_cookie()
        if not ck or not any(ck.get(k) for k in _KEY_KEYS):
            return {"ok": False, "error": "未登录 QQ 音乐"}
        if not can_refresh(ck):
            return {"ok": False, "can_refresh": False,
                    "error": "当前 Cookie 缺少续期凭证，请重新登录后即可开启自动续期"}
        fp = _cookie_fp(ck)
        now = time.monotonic()
        if not force and fp and _REFRESH_FAIL["fp"] == fp and (now - _REFRESH_FAIL["ts"]) < _REFRESH_FAIL_COOLDOWN:
            return {"ok": False, "cooldown": True, "error": "续期暂不可用，稍后再试或重新登录"}

        ok, updated, res = refresh_cookie_dict(ck, timeout=12)
        if ok and updated:
            secure_store.save_json(COOKIE_FILE, updated)
            new_fp = _cookie_fp(updated)
            with _CHECK_LOCK:
                _CHECK_CACHE.update({"fp": new_fp, "ts": time.monotonic(), "expired": False})
                _REFRESH_FAIL.update({"fp": "", "ts": 0.0})
            hooks_arg = {k: str(v) for k, v in updated.items() if k in _SHARE_CK_KEYS and v}
        else:
            with _CHECK_LOCK:
                _REFRESH_FAIL.update({"fp": fp, "ts": now})
                if res.get("expired"):
                    _CHECK_CACHE.update({"fp": fp, "ts": now, "expired": True})
            return res

    if hooks_arg:
        for fn in list(_LOCAL_REFRESH_HOOKS):
            try:
                fn(dict(hooks_arg))
            except Exception:
                pass
    return res


def sync_if_newer(incoming_qq):
    """当一起看房间内同账号 QQ Cookie 拥有更新的签发时间戳时, 同步回写本机 qq_cookie.json.

    严格校验 uin 一致且 incoming 时间戳严格更大, 避免串号或旧凭证反向覆盖, 也不回呼钩子防止循环推送.
    """
    if not isinstance(incoming_qq, dict) or not any(incoming_qq.get(k) for k in _KEY_KEYS):
        return False
    inc_uin = _uin_of(incoming_qq).lstrip("0")
    inc_ts = cookie_created_ts(incoming_qq)
    if not inc_uin or inc_ts <= 0:
        return False
    with _REFRESH_LOCK:
        local_ck = secure_store.load_json(COOKIE_FILE)
        if not isinstance(local_ck, dict) or not local_ck:
            return False
        loc_uin = _uin_of(local_ck).lstrip("0")
        if not loc_uin or loc_uin != inc_uin:
            return False
        loc_ts = cookie_created_ts(local_ck)
        if inc_ts <= loc_ts:
            return False
        merged = dict(local_ck)
        for k in _SHARE_CK_KEYS:
            v = incoming_qq.get(k)
            if v:
                merged[k] = str(v)
        k_val = str(merged.get("qqmusic_key") or merged.get("qm_keyst") or "")
        if k_val:
            merged["qqmusic_key"] = k_val
            merged["qm_keyst"] = k_val
        now_ts = int(time.time())
        merged["_last_refresh_at"] = now_ts
        merged["_saved_at"] = now_ts
        secure_store.save_json(COOKIE_FILE, merged)
        new_fp = _cookie_fp(merged)
        with _CHECK_LOCK:
            _CHECK_CACHE.update({"fp": new_fp, "ts": time.monotonic(), "expired": False})
            _REFRESH_FAIL.update({"fp": "", "ts": 0.0})
    return True


def maybe_auto_refresh(force=False):
    """按需自动续期: 临期、已过期或强制触发时静默刷新 Cookie(同时支持本机与一起看借用 Cookie)."""
    ck = _load_cookie()
    if not ck or not can_refresh(ck):
        return False
    if not force and not _needs_proactive_refresh(ck):
        return False
    r = refresh_cookie(force=force)
    return bool(r.get("ok"))


def start_auto_refresh_loop():
    """启动后台自动续期守护线程(启动后 15s 首次检查, 之后每 2 小时巡检)."""
    global _AUTO_REFRESH_STARTED
    with _AUTO_REFRESH_START_LOCK:
        if _AUTO_REFRESH_STARTED:
            return
        _AUTO_REFRESH_STARTED = True

    def _loop():
        time.sleep(15)
        while True:
            try:
                ck = _load_cookie()
                if ck and any(ck.get(k) for k in _KEY_KEYS):
                    if _needs_proactive_refresh(ck):
                        refresh_cookie(force=False)
                    else:
                        exp = check_expired(force=False)
                        if exp is True and can_refresh(ck):
                            refresh_cookie(force=False)
            except Exception:
                pass
            time.sleep(7200)

    threading.Thread(target=_loop, name="qq-cookie-refresh", daemon=True).start()


def status(verify=True):
    ck = _load_cookie()
    ck_str = _cookie_str()
    has_cookie = bool(ck_str)
    if not has_cookie:
        return {"logged_in": False, "has_cookie": False, "expired": False,
                "can_refresh": False, "uin": ""}
    refreshable = can_refresh(ck)
    expired = False
    if verify:
        if refreshable and _needs_proactive_refresh(ck):
            maybe_auto_refresh(force=False)
            ck = _load_cookie()
            refreshable = can_refresh(ck)
        exp = check_expired(force=False)
        if exp is True and refreshable:
            if refresh_cookie(force=False).get("ok"):
                ck = _load_cookie()
                exp = False
        expired = bool(exp is True)
    try:
        last_rf = int(ck.get("_last_refresh_at") or 0)
    except (TypeError, ValueError):
        last_rf = 0
    try:
        exp_in = int(ck.get("keyExpiresIn") or 0)
    except (TypeError, ValueError):
        exp_in = 0
    return {
        "logged_in": has_cookie and not expired,
        "has_cookie": has_cookie,
        "expired": expired,
        "can_refresh": refreshable,
        "uin": _uin(),
        "last_refresh_at": last_rf,
        "key_expires_in": exp_in,
    }


def manual_cookie(raw):
    raw = (raw or "").strip()
    if not raw:
        return {"error": "cookie 为空"}
    ck = _with_uin(_parse_cookie(raw))
    if not ck.get("uin"):
        return {"error": "未解析到 uin/wxuin, 请粘贴完整 Cookie(含 uin= 与 qqmusic_key=/qm_keyst=)"}
    if not any(ck.get(k) for k in _KEY_KEYS):
        return {"error": "未解析到 qqmusic_key/qm_keyst 等取流密钥, 登录信息不完整"}
    ck["_saved_at"] = int(time.time())
    ok = _save_cookie(ck)
    return {"ok": ok, "logged_in": bool(_cookie_str()), "can_refresh": can_refresh(ck)}


def logout():
    try:
        os.remove(COOKIE_FILE)
    except OSError:
        pass
    _reset_auth_cache()
    return {"ok": True}


def list_my_playlists():
    """登录歌单: fcg_user_created_diss 需复刻网页精确参数
    (needNewCode=1 + g_tk_new_20200303 + cv/ct + hostuin=自身uin), 否则 disslist 恒空."""
    maybe_auto_refresh(force=False)
    ck = _cookie_str()
    if not ck:
        return {"error": "未登录"}
    uin = _uin()
    gk = _gtk_login()
    import time as _t
    ts = int(_t.time() * 1000)
    url = ("https://c.y.qq.com/rsc/fcgi-bin/fcg_user_created_diss"
           "?r=%d&_=%d&cv=4747474&ct=24&format=json&inCharset=utf-8&outCharset=utf-8"
           "&notice=0&platform=yqq.json&needNewCode=1&uin=%s"
           "&g_tk_new_20200303=%d&g_tk=%d&hostuin=%s&sin=0&size=50"
           % (ts, ts, uin, gk, gk, uin))
    h = dict(QQ_HEADERS)
    h["Cookie"] = ck
    h["Referer"] = "https://y.qq.com/n/ryqq_v2/profile/create"
    try:
        j = http_get(url, headers=h)
        folders = (j.get("data") or {}).get("disslist") or []
        out = []
        for f in folders:
            tid = f.get("tid")
            if not tid:  # tid=0 为特殊文件夹(QZone背景音乐/本地上传), 无法按 dissid 取内容
                continue
            cover = f.get("diss_cover") or ""
            if cover.startswith("http") is False:
                cover = ""
            dirid = f.get("dirid")
            out.append({"id": tid,
                        "dirid": dirid,
                        "name": f.get("diss_name"),
                        "cover": cover,
                        "count": f.get("song_cnt"),
                        "editable": dirid is not None,
                        "subscribed": False,
                        "isLike": str(dirid) == "201"})
        return {"playlists": out}
    except Exception as e:
        return {"error": "获取歌单失败: %s" % e}


def _qq_post_form(url, form_data, ck, referer="https://y.qq.com/n/ryqq/profile/create"):
    h = dict(QQ_HEADERS)
    h["User-Agent"] = UA
    h["Cookie"] = ck
    h["Referer"] = referer
    h["Origin"] = "https://y.qq.com"
    h["Content-Type"] = "application/x-www-form-urlencoded; charset=UTF-8"
    body = urllib.parse.urlencode(form_data).encode("utf-8")
    req = urllib.request.Request(url, data=body, headers=h, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=12) as resp:
            text = resp.read(256 * 1024).decode("utf-8", "replace")
    except Exception as e:
        return {"error": "网络请求失败: %s" % e}
    try:
        j = json.loads(text)
        if isinstance(j, dict):
            return j
    except Exception:
        pass
    # QQ 音乐 splcloud 接口在 formsender=4 下可能返回 <script>...callback({...})</script> 或 JSONP
    s, e = text.find("{"), text.rfind("}")
    if s >= 0 and e > s:
        try:
            j = json.loads(text[s:e + 1])
            if isinstance(j, dict):
                return j
        except Exception:
            pass
    return {"error": "QQ 音乐返回格式异常: " + text.strip()[:120]}


def _qq_resolve_songid(song_mid, ck):
    mid = str(song_mid or "").strip()
    if not mid:
        return ""
    if mid.isdigit():
        return mid
    uin = _uin()
    gk = _gtk_login()
    data = {
        "songinfo": {
            "module": "music.pf_song_detail_svr",
            "method": "get_song_detail_yqq",
            "param": {"song_mid": mid},
        },
        "comm": {"uin": uin, "format": "json", "ct": 24, "cv": 0},
    }
    url = ("https://u.y.qq.com/cgi-bin/musicu.fcg?format=json&g_tk=%d&loginUin=%s"
           "&hostUin=0&inCharset=utf8&outCharset=utf-8&notice=0&platform=yqq.json"
           "&needNewCode=0&data=%s" % (gk, uin, urllib.parse.quote(json.dumps(data))))
    try:
        j = http_get(url, headers=_headers(ck), timeout=8)
        ti = ((j.get("songinfo") or {}).get("data") or {}).get("track_info") or {}
        sid = ti.get("id")
        return str(sid) if sid else ""
    except Exception:
        return ""


def _qq_post_auth(url_tpl, extra_fields, referer="https://y.qq.com/n/ryqq/profile/create"):
    """带自动续期重试的 QQ 音乐写接口 POST."""
    maybe_auto_refresh(force=False)
    for attempt in range(2):
        ck = _cookie_str()
        if not ck:
            return {"error": "请先登录 QQ 音乐"}
        uin = _uin()
        gk = _gtk_login()
        form = {
            "loginUin": uin,
            "hostUin": "0",
            "format": "json",
            "inCharset": "utf8",
            "outCharset": "utf-8",
            "notice": "0",
            "platform": "yqq",
            "needNewCode": "0",
            "g_tk": str(gk),
            "g_tk_new_20200303": str(gk),
            "utf8": "1",
            "formsender": "4",
        }
        form.update(extra_fields)
        j = _qq_post_form(url_tpl % gk, form, ck, referer=referer)
        if isinstance(j, dict) and j.get("code") in _AUTH_EXPIRED_CODES:
            if attempt == 0 and refresh_cookie(force=True).get("ok"):
                continue
            return {"error": "QQ 音乐 Cookie 已过期，请重新登录", "expired": True}
        return j
    return {"error": "QQ 音乐 Cookie 已过期，请重新登录", "expired": True}


def _qq_musics_rpc(module, method, param, timeout=12):
    """带自动续期重试的 QQ 音乐 u.y.qq.com/cgi-bin/musics.fcg 签名 RPC."""
    maybe_auto_refresh(force=False)
    for attempt in range(2):
        ck_dict = _load_cookie()
        ck_str = _cookie_str()
        if not ck_str:
            return {"error": "请先登录 QQ 音乐"}
        uin = _uin()
        gk = _gtk_login()
        key = str(ck_dict.get("qqmusic_key") or ck_dict.get("qm_keyst") or ck_dict.get("music_key") or "")
        tme_type = _tme_login_type(ck_dict)
        payload = {
            "comm": {
                "ct": 24,
                "cv": 4747474,
                "format": "json",
                "inCharset": "utf-8",
                "outCharset": "utf-8",
                "notice": 0,
                "platform": "yqq.json",
                "needNewCode": 1,
                "uin": uin,
                "g_tk_new_20200303": gk,
                "g_tk": gk,
                "authst": key,
                "tmeLoginType": tme_type,
            },
            "req": {
                "module": module,
                "method": method,
                "param": param,
            },
        }
        raw = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        url = ("https://u.y.qq.com/cgi-bin/musics.fcg?_=%d&sign=%s"
               % (int(time.time() * 1000), _zzc_sign(raw)))
        h = _headers(ck_str)
        h["User-Agent"] = UA
        h["Content-Type"] = "application/json; charset=UTF-8"
        req = urllib.request.Request(url, data=raw, headers=h, method="POST")
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                j = json.loads(resp.read(256 * 1024).decode("utf-8", "replace"))
        except Exception as e:
            return {"error": "网络请求失败: %s" % e}
        if not isinstance(j, dict):
            return {"error": "QQ 音乐返回格式异常"}
        code = j.get("code")
        req_obj = j.get("req") if isinstance(j.get("req"), dict) else {}
        req_code = req_obj.get("code")
        if code in _AUTH_EXPIRED_CODES or req_code in _AUTH_EXPIRED_CODES:
            if attempt == 0 and refresh_cookie(force=True).get("ok"):
                continue
            return {"error": "QQ 音乐 Cookie 已过期，请重新登录", "expired": True}
        if code not in (0, None):
            return {"error": str(j.get("msg") or ("QQ 音乐请求失败(code=%s)" % code))}
        return req_obj
    return {"error": "QQ 音乐 Cookie 已过期，请重新登录", "expired": True}


def _resolve_dir_and_song(dirid, song_id="", song_mid=""):
    did_s = str(dirid or "").strip()
    if not did_s:
        return None, None, "歌单参数不完整"
    try:
        did_int = int(did_s)
    except (TypeError, ValueError):
        return None, None, "歌单 ID 无效"
    ck = _cookie_str()
    if not ck:
        return None, None, "请先登录 QQ 音乐"
    sid = str(song_id or "").strip()
    if not sid or not sid.isdigit():
        sid = _qq_resolve_songid(song_mid or sid, ck)
    if not sid or not sid.isdigit():
        return None, None, "无法定位该歌曲的 QQ 音乐 ID"
    return did_int, int(sid), None


def create_playlist(name):
    if not _cookie_str():
        return {"error": "请先登录 QQ 音乐"}
    name = str(name or "").strip()[:40]
    if not name:
        return {"error": "歌单名称不能为空"}
    req_obj = _qq_musics_rpc("music.musicasset.PlaylistBaseWrite", "AddPlaylist", {"dirName": name})
    if not isinstance(req_obj, dict) or req_obj.get("error"):
        return {"error": str((req_obj or {}).get("error") or "创建歌单失败")}
    code = req_obj.get("code")
    data = req_obj.get("data") or {}
    if code not in (0, None):
        return {"error": str(data.get("msg") or ("创建歌单失败(code=%s)" % code))}
    res = data.get("result") or {}
    return {
        "ok": True,
        "id": res.get("tid") or "",
        "dirid": res.get("dirId"),
        "name": res.get("dirName") or name,
    }


def rename_playlist(dirid, name):
    if not _cookie_str():
        return {"error": "请先登录 QQ 音乐"}
    did = str(dirid or "").strip()
    name = str(name or "").strip()[:40]
    if not did or not name:
        return {"error": "歌单参数不完整"}
    try:
        did_int = int(did)
    except (TypeError, ValueError):
        return {"error": "歌单 ID 无效"}
    req_obj = _qq_musics_rpc(
        "music.musicasset.PlaylistBaseWrite",
        "EditPlaylist",
        {"dirId": did_int, "dirNewName": name, "mask": 1},
    )
    if not isinstance(req_obj, dict) or req_obj.get("error"):
        return {"error": str((req_obj or {}).get("error") or "重命名失败")}
    code = req_obj.get("code")
    data = req_obj.get("data") or {}
    if code not in (0, None):
        return {"error": str(data.get("msg") or ("重命名失败(code=%s)" % code))}
    return {"ok": True, "dirid": did_int, "name": name}


def delete_playlist(dirid):
    if not _cookie_str():
        return {"error": "请先登录 QQ 音乐"}
    did = str(dirid or "").strip()
    if not did:
        return {"error": "歌单 ID 无效"}
    if did == "201":
        return {"error": "无法删除「我喜欢」默认歌单"}
    try:
        did_int = int(did)
    except (TypeError, ValueError):
        return {"error": "歌单 ID 无效"}
    req_obj = _qq_musics_rpc("music.musicasset.PlaylistBaseWrite", "DelPlaylist", {"dirId": did_int})
    if not isinstance(req_obj, dict) or req_obj.get("error"):
        return {"error": str((req_obj or {}).get("error") or "删除歌单失败")}
    code = req_obj.get("code")
    data = req_obj.get("data") or {}
    if code not in (0, None):
        return {"error": str(data.get("msg") or ("删除歌单失败(code=%s)" % code))}
    return {"ok": True}


def add_to_playlist(dirid, song_mid, song_id=""):
    did_int, sid_int, err = _resolve_dir_and_song(dirid, song_id=song_id, song_mid=song_mid)
    if err:
        return {"error": err}
    req_obj = _qq_musics_rpc(
        "music.musicasset.PlaylistDetailWrite",
        "AddSonglist",
        {"dirId": did_int, "v_songInfo": [{"songType": 0, "songId": sid_int}]},
    )
    if not isinstance(req_obj, dict) or req_obj.get("error"):
        return {"error": str((req_obj or {}).get("error") or "添加歌曲失败")}
    code = req_obj.get("code")
    if code == 21:
        return {"ok": True, "existed": True}
    data = req_obj.get("data") or {}
    if code not in (0, None):
        return {"error": str(data.get("msg") or ("添加歌曲失败(code=%s)" % code))}
    songlist = (data.get("result") or {}).get("songlist") or []
    existed = bool(songlist and isinstance(songlist[0], dict) and songlist[0].get("existed"))
    return {"ok": True, "existed": existed}


def remove_from_playlist(dirid, song_id="", song_mid=""):
    did_int, sid_int, err = _resolve_dir_and_song(dirid, song_id=song_id, song_mid=song_mid)
    if err:
        return {"error": err}
    req_obj = _qq_musics_rpc(
        "music.musicasset.PlaylistDetailWrite",
        "DelSonglist",
        {"dirId": did_int, "v_songInfo": [{"songType": 0, "songId": sid_int}]},
    )
    if not isinstance(req_obj, dict) or req_obj.get("error"):
        return {"error": str((req_obj or {}).get("error") or "移除歌曲失败")}
    code = req_obj.get("code")
    data = req_obj.get("data") or {}
    if code not in (0, None):
        return {"error": str(data.get("msg") or ("移除歌曲失败(code=%s)" % code))}
    return {"ok": True}


def _guid():
    try:
        with open(GUID_FILE, "r", encoding="utf-8") as f:
            g = f.read().strip()
            if g:
                return g
    except Exception:
        pass
    g = str(random.randint(10 ** 9, 10 ** 10 - 1))
    try:
        os.makedirs(DATA_DIR, exist_ok=True)
        with open(GUID_FILE, "w", encoding="utf-8") as f:
            f.write(g)
    except Exception:
        pass
    return g


def _gtk(seed=5381):
    import hashlib
    m = hashlib.md5()
    m.update((str(seed) + "6726303674571591091").encode("utf-8"))
    return int(m.hexdigest(), 16)


def _cover(albummid):
    return ("https://y.gtimg.cn/music/photo_new/T002R300x300M000%s.jpg" % albummid
            if albummid else "")


def search(keyword, limit=30, page=1):
    page = max(1, int(page))
    url = ("https://c.y.qq.com/soso/fcgi-bin/client_search_cp?format=json&p=%d&n=%d&w=%s"
           "&g_tk=%d&loginUin=0&hostUin=0&inCharset=utf8&outCharset=utf-8&notice=0"
           "&platform=yqq.json&needNewCode=0"
           % (page, limit, urllib.parse.quote(keyword), _gtk()))
    j = http_get(url, headers=QQ_HEADERS)
    song_data = (j.get("data") or {}).get("song") or {}
    lst = song_data.get("list") or []
    out = []
    for t in lst:
        singers = "/".join((s.get("name") or "") for s in t.get("singer") or [])
        pay = t.get("pay") or {}
        vip = bool(pay.get("payplay") or pay.get("payfull") or pay.get("note") not in (0, None))
        out.append(song("qq", t.get("songmid") or t.get("id"), t.get("songname"),
                        singers, t.get("albumname", ""), t.get("interval", 0),
                        _cover(t.get("albummid")),
                        extra={"vip": vip, "media_mid": t.get("strMediaMid") or t.get("media_mid") or "",
                               "songid": t.get("songid") or t.get("id") or ""}))
    total = song_data.get("totalnum") or song_data.get("totalcount") or song_data.get("sum") or None
    total = int(total) if total else None
    has_more = (page * limit < total) if total else (len(out) >= limit)
    return {"songs": out, "page": page, "total": total, "page_size": limit, "has_more": has_more}


_HOME_TTL = 300
_HOME_BUDGET = 2.0
_HOME_CACHE = {}
_HOME_CACHE_LOCK = threading.Lock()
_HOME_DEADLINE = contextvars.ContextVar("qq_home_deadline", default=None)


def _home_timeout():
    default = 1.5
    try:
        deadline = _HOME_DEADLINE.get()
        if deadline is None:
            return default
        left = float(deadline) - time.monotonic()
        return max(0.4, min(default, left))
    except Exception:
        return default


def _home_get(url, headers=None, raw=False):
    """首页专用网络请求: 单次尝试、短超时, 失败直接返回空结果."""
    timeout = _home_timeout()
    args = {"headers": headers, "timeout": timeout, "attempts": 1,
            "budget": timeout}
    if raw:
        args["raw"] = True
    j = http_get(url, **args)
    if isinstance(j, dict) and ("error" in j or "_nonjson" in j):
        return {} if not raw else b""
    return j


def _cached_home_part(key, fn, allow_empty=True, nocache=False):
    """首页片段短缓存: 避免切音源/刷新时重复请求; 空结果可下次重试."""
    now = time.monotonic()
    if not nocache:
        with _HOME_CACHE_LOCK:
            hit = _HOME_CACHE.get(key)
            if hit and hit[0] > now:
                return hit[1]
    val = fn()
    if allow_empty or val:
        with _HOME_CACHE_LOCK:
            _HOME_CACHE[key] = (now + _HOME_TTL, val)
    return val


def _parallel_map(fn, items, limit=8):
    """并行执行首页片段请求; 总截止时间到后不再等待剩余任务, 保留输入顺序."""
    out = [None] * len(items)
    if not items:
        return out
    ctx = contextvars.copy_context()
    pool = ThreadPoolExecutor(max_workers=min(limit, len(items)))
    try:
        futures = {ctx.run(pool.submit, fn, item): i for i, item in enumerate(items)}
        deadline = _HOME_DEADLINE.get()
        try:
            for f in as_completed(futures, timeout=(
                    max(0.1, deadline - time.monotonic()) if deadline else None)):
                try:
                    out[futures[f]] = f.result()
                except Exception:
                    pass
        except TimeoutError:
            pass
    finally:
        pool.shutdown(wait=False, cancel_futures=True)
    return out


def _home_public_playlists(limit=12):
    """公共歌单: 一次请求 fcg_get_diss_by_tag, 附带静态兜底."""
    fallback = [
        {"id": "7707261125", "ref": "7707261125", "title": "甜度爆表 | 旋律说唱狙击少女心",
         "cover": "http://qpic.y.qq.com/music_cover/s4SoBc0IrDEDpHKlDkDflKbCgbic5ldSQrdsEafqvxULdib5CvKhaibww/300?n=1",
         "sub": "855.8万次播放", "tag": "热门歌单", "action": "playlist"},
        {"id": "7729596131", "ref": "7729596131", "title": "耳机里的秘密 | 宝藏女声集合站",
         "cover": "http://qpic.y.qq.com/music_cover/qhuJFHlwiayRp1rhWoJk9HaAkric2uNwiaX5vwuDF1mb4LgEId9z2eExg/300?n=1",
         "sub": "5550.4万次播放", "tag": "热门歌单", "action": "playlist"},
        {"id": "7614366897", "ref": "7614366897", "title": "侠气古风 : 腰间两把刀！断和了",
         "cover": "http://qpic.y.qq.com/music_cover/nKLrO3Sp1ctkpqK9rmuze9wmyUcyQV38GpUdnwYNkAyEUicTQ2dCBoA/300?n=1",
         "sub": "4082.7万次播放", "tag": "热门歌单", "action": "playlist"},
        {"id": "7426529126", "ref": "7426529126", "title": "「片段」你与星河皆不可及",
         "cover": "http://qpic.y.qq.com/music_cover/LQ4zic8aEyNEreHko5rQ2a6S0JjhXjvoxzTWXvqiaZDDvJWlibGcCWa4g/300?n=1",
         "sub": "3944.7万次播放", "tag": "热门歌单", "action": "playlist"},
    ]
    url = ("https://c.y.qq.com/splcloud/fcgi-bin/fcg_get_diss_by_tag.fcg"
           "?format=json&inCharset=utf8&outCharset=utf-8&notice=0&platform=yqq.json"
           "&needNewCode=0&picmid=1&categoryId=10000000&sortId=3&sin=0&ein=%d"
           "&g_tk=%d" % (max(1, limit - 1), _gtk()))
    j = _home_get(url, headers=QQ_HEADERS)
    rows = ((j.get("data") or {}).get("list") or [])
    out = []
    for p in rows[:limit]:
        ref = p.get("dissid")
        if not ref:
            continue
        out.append({
            "id": ref, "ref": ref, "title": p.get("dissname") or "推荐歌单",
            "cover": p.get("imgurl") or "", "sub": _fmt_count(p.get("listennum")),
            "tag": "热门歌单", "action": "playlist",
        })
    return out[:limit] if out else fallback[:limit]


def _home_page_html():
    """读取 QQ 音乐馆推荐页 HTML(服务端 gzip/deflate 压缩)."""
    if time.monotonic() >= (_HOME_DEADLINE.get() or float("inf")):
        return ""
    payload = _home_get("https://c.y.qq.com/node/musicmac/v6/index.html",
                        headers=_headers(_cookie_str()), raw=True)
    if not isinstance(payload, (bytes, bytearray)):
        return ""
    payload = bytes(payload)
    try:
        text = gzip.decompress(payload).decode("utf-8", "replace")
    except Exception:
        try:
            text = zlib.decompress(payload, -zlib.MAX_WBITS).decode("utf-8", "replace")
        except Exception:
            text = payload.decode("utf-8", "replace")
    return html.unescape(text)


def _home_banners(limit=5):
    """音乐馆推荐页运营 Banner: data-type=10002 为专辑, 点击进入专辑歌曲列表."""
    s = _home_page_html()
    pat = (r'<p class="focus__pic[^>]*>\s*<a[^>]*data-rid="(\d+)"'
           r'[^>]*data-type="(\d+)"[^>]*>\s*<picture>\s*<img[^>]*src="([^"]+)')

    def banner_card(m):
        ref, typ, cover = m.group(1), m.group(2), m.group(3)
        if typ != "10002":
            return None
        return {"id": ref, "ref": ref, "albumid": ref,
                "title": "QQ音乐精选专辑", "cover": cover,
                "sub": "QQ音乐 · 精选活动", "tag": "精选活动", "action": "album"}

    cards = _parallel_map(banner_card, list(re.finditer(pat, s)), limit=5)
    out, seen = [], set()
    for c in cards:
        if not c or c["ref"] in seen:
            continue
        seen.add(c["ref"])
        out.append(c)
        if len(out) >= limit:
            break
    return out


_HOME_TOPLIST_META = {
    26: ("巅峰榜·热歌", "https://y.gtimg.cn/music/common/upload/iphone_order_channel/20150820174743.jpg"),
    27: ("巅峰榜·新歌", "https://y.gtimg.cn/music/common/upload/iphone_order_channel/20150820174831.jpg"),
    4:  ("巅峰榜·流行指数", "https://y.gtimg.cn/music/common/upload/test_order_channel_hitlist_con/1847681.png"),
    3:  ("巅峰榜·欧美", "https://y.gtimg.cn/music/common/upload/iphone_order_channel/20150122151215.jpg"),
    5:  ("巅峰榜·内地", "https://y.gtimg.cn/music/common/upload/iphone_order_channel/20150122151407.jpg"),
    62: ("飙升榜", "https://y.gtimg.cn/music/common/upload/t_order_channel_hitlist_conf/1743216.png"),
    64: ("综艺新歌榜", "https://y.gtimg.cn/music/common/upload/test_order_channel_hitlist_con/1743522.png"),
    65: ("国风热歌榜", "https://y.gtimg.cn/music/common/upload/test_order_channel_hitlist_con/1743517.png"),
    17: ("巅峰榜·日本", "https://y.gtimg.cn/music/common/upload/iphone_order_channel/20150122151730.jpg"),
    52: ("腾讯音乐人原创榜", "https://y.gtimg.cn/music/common/upload/t_order_channel_hitlist_conf/141029.png"),
}


def _home_toplist_info(topid):
    """巅峰榜卡片: 静态元数据, 点击时再请求真实榜单内容."""
    title, cover = _HOME_TOPLIST_META.get(int(topid), ("巅峰榜", ""))
    return {"title": title, "cover": cover, "sub": "QQ音乐 · 巅峰榜",
            "topid": int(topid), "action": "toplist"}


def _fmt_count(v):
    try:
        n = int(v or 0)
    except (TypeError, ValueError):
        return ""
    return "%.1f万次播放" % (n / 10000.0) if n >= 10000 else "%d次播放" % n


def _home_song(t):
    """首页/榜单里的 QQ 歌曲条目 -> 统一 song 结构."""
    singers = "/".join((s.get("name") or "") for s in (t.get("singer") or []))
    pay = t.get("pay") or {}
    vip = bool(pay.get("pay_play") or pay.get("payplay") or
               pay.get("pay_status") or pay.get("paystatus") or
               pay.get("pay_month") or pay.get("paymonth"))
    return song("qq", t.get("songmid") or t.get("mid") or t.get("songid"),
                t.get("songname") or t.get("name") or t.get("title") or "",
                singers, t.get("albumname") or "", t.get("interval") or 0,
                _cover(t.get("albummid")),
                extra={"vip": vip, "media_mid": t.get("strMediaMid") or ""})


def _home_new_songs(limit=30):
    """首页快捷入口用的新歌, 与 recommend 共享解析但使用首页短超时."""
    data = {
        "comm": {"ct": 24, "cv": 4747474},
        "new_song": {
            "module": "QQMusic.MusichallServer",
            "method": "GetNewSong",
            "param": {"type": 0},
        },
    }
    url = ("https://u.y.qq.com/cgi-bin/musicu.fcg?format=json&data=" +
           urllib.parse.quote(json.dumps(data, separators=(",", ":"))))
    j = _home_get(url, headers=QQ_HEADERS)
    payload = (j.get("new_song") or {}).get("data") or {}
    rows = payload.get("song_list") or []
    out = []
    for t in rows[:limit]:
        singers = "/".join((s.get("name") or "") for s in t.get("singer") or [])
        album = t.get("album") or {}
        pay = t.get("pay") or {}
        vip = bool(pay.get("pay_play") or pay.get("payplay") or
                   pay.get("pay_status") or pay.get("paystatus") or
                   pay.get("pay_month") or pay.get("paymonth") or
                   pay.get("note") not in (0, None))
        media = ((t.get("file") or {}).get("media_mid") or t.get("media_mid") or "")
        mid = t.get("mid") or t.get("songmid") or t.get("id")
        if not mid:
            continue
        out.append(song("qq", mid, t.get("name") or t.get("title") or "",
                        singers, album.get("name", ""), t.get("interval", 0),
                        _cover(album.get("mid")),
                        extra={"vip": vip, "media_mid": media}))
    return out


def home(limit=30, nocache=False):
    """QQ 首页: 各区块并行抓取, 单次请求短超时且总预算内返回."""
    token = _HOME_DEADLINE.set(time.monotonic() + _HOME_BUDGET)
    try:
        def task_playlists():
            return _cached_home_part("playlists", lambda: _home_public_playlists(limit=12),
                                     allow_empty=False, nocache=nocache)

        def task_charts():
            return _cached_home_part("charts", lambda: [
                _home_toplist_info(tid) for tid in _HOME_TOPLIST_META],
                                     allow_empty=False, nocache=nocache)

        def task_activities():
            def load():
                cards = _home_banners(limit=4)
                return cards if cards else [
                    {"id": "67421058", "ref": "67421058", "albumid": "67421058",
                     "title": "QQ音乐精选专辑",
                     "cover": "https://y.qq.com/music/common/upload/MUSIC_FOCUS/7032830.png?max_age=2592000",
                     "sub": "QQ音乐 · 精选活动", "tag": "精选活动", "action": "album"},
                    {"id": "67445700", "ref": "67445700", "albumid": "67445700",
                     "title": "QQ音乐新碟",
                     "cover": "https://y.qq.com/music/common/upload/ocs/a784ddef0b4632a2c9fa822a16f5a6a6.jpg?max_age=2592000",
                     "sub": "QQ音乐 · 精选活动", "tag": "精选活动", "action": "album"},
                ]
            return _cached_home_part("activities", load, allow_empty=False, nocache=nocache)

        tasks = [task_playlists, task_charts, task_activities]
        results = _parallel_map(lambda fn: fn(), tasks, limit=3)
        new_songs = []
        playlists = (results[0] or [])[:12]
        charts = results[1] or []
        activities = results[2] or []
        def pl_cover(i):
            """快捷卡片借用推荐歌单封面, 避免空 cover 渲染成空白块."""
            if not playlists:
                return ""
            return playlists[i % len(playlists)].get("cover") or ""

        quick = [
            {"title": "每日推荐", "sub": "QQ音乐新歌速递", "cover": pl_cover(0), "tag": "每日更新",
             "action": "songs", "mode": "new"},
            {"title": "新歌速递", "sub": "最新上架歌曲", "cover": pl_cover(1), "tag": "新歌",
             "action": "songs", "mode": "new"},
            {"title": "巅峰榜·热歌", "sub": "站内播放热度",
             "cover": _HOME_TOPLIST_META[26][1], "tag": "榜单",
             "action": "toplist", "topid": 26},
            {"title": "私人推荐", "sub": "根据常听风格推荐",
             "cover": pl_cover(0), "tag": "个性化",
             "action": "playlist", "ref": playlists[0].get("ref") if playlists else ""},
            {"title": "经典专区", "sub": "热门怀旧金曲", "cover": pl_cover(2), "tag": "精选",
             "action": "search", "keyword": "经典老歌"},
            {"title": "听·周杰伦", "sub": "艺人歌曲精选", "cover": pl_cover(3), "tag": "艺人",
             "action": "search", "keyword": "周杰伦"},
        ]
        return {"quick": quick, "playlists": playlists, "charts": charts,
                "activities": activities, "songs": new_songs, "source": "qq"}
    finally:
        _HOME_DEADLINE.reset(token)


def recommend(limit=30, mode=None, topid=None, albumid=None):
    """QQ 推荐: 默认新歌; topid 指定巅峰榜, albumid 指定精选专辑."""
    if albumid:
        try:
            j = http_get("https://c.y.qq.com/v8/fcg-bin/fcg_v8_album_info_cp.fcg"
                         "?albumid=%s&format=json" % urllib.parse.quote(str(albumid)),
                         headers=_headers(_cookie_str()))
        except Exception as e:
            return {"songs": [], "error": str(e)}
        rows = (j.get("data") or {}).get("list") or []
        out = []
        for t in rows[:limit]:
            if not (t.get("songmid") or t.get("songid")):
                continue
            singers = "/".join((s.get("name") or "") for s in (t.get("singer") or []))
            pay = t.get("pay") or {}
            out.append(song("qq", t.get("songmid") or t.get("songid"),
                            t.get("songname") or t.get("songorig") or "",
                            singers, t.get("albumname") or "", t.get("interval") or 0,
                            _cover(t.get("albummid") or t.get("strMediaMid")),
                            extra={"vip": bool(pay.get("payplay") or pay.get("payalbum")),
                                   "media_mid": t.get("strMediaMid") or ""}))
        return {"songs": out, "has_more": False}
    if topid:
        try:
            j = http_get("https://c.y.qq.com/v8/fcg-bin/fcg_v8_toplist_cp.fcg"
                         "?topid=%s&format=json" % urllib.parse.quote(str(topid)),
                         headers=_headers(_cookie_str()))
        except Exception as e:
            return {"songs": [], "error": str(e)}
        rows = []
        for r in (j.get("songlist") or [])[:limit]:
            t = r.get("data") or {}
            if t.get("songmid"):
                rows.append(_home_song(t))
        return {"songs": rows, "has_more": False}
    try:
        limit = int(limit)
    except (TypeError, ValueError):
        limit = 30
    limit = max(1, min(300, limit))
    return {"songs": _home_new_songs(limit), "has_more": False}


def get_playlist(ref, quick=False):
    """歌单内容: 经典端点 fcg_ucc_getcdinfo_byids_cp (cdlist[0].songlist),
    登录 Cookie 下可完整读取"我喜欢"等私有歌单. quick=True 供首页可用性探测,
    使用短超时且不重试, 避免阻塞首页加载."""
    ref = ("%s" % ref).strip()
    if not quick:
        maybe_auto_refresh(force=False)

    def _fetch():
        ck = _cookie_str()
        uin = _uin()
        gk = _gtk_login() if ck else _gtk()
        url = ("https://c.y.qq.com/qzone/fcg-bin/fcg_ucc_getcdinfo_byids_cp.fcg"
               "?type=1&json=1&utf8=1&onlysong=0&disstid=%s&g_tk=%d&loginUin=%s"
               "&hostUin=0&format=json&inCharset=utf8&outCharset=utf-8&notice=0"
               "&platform=yqq&needNewCode=0" % (urllib.parse.quote(ref), gk, uin if ck else "0"))
        if quick:
            return ck, _home_get(url, headers=_headers(ck) if ck else QQ_HEADERS)
        return ck, http_get(url, headers=_headers(ck) if ck else QQ_HEADERS)

    try:
        ck, j = _fetch()
        cds = j.get("cdlist") or []
        if not cds and not quick and ck:
            if (j.get("code") in _AUTH_EXPIRED_CODES or check_expired(force=False) is True):
                if refresh_cookie(force=True).get("ok"):
                    ck, j = _fetch()
                    cds = j.get("cdlist") or []
    except Exception as e:
        return {"error": "获取歌单失败: %s" % e}
    if not cds:
        if not quick and ck and check_expired(force=False) is True:
            return {"error": "QQ 音乐 Cookie 已过期，请重新登录"}
        return {"error": "歌单为空或无权限"}
    vec = cds[0].get("songlist") or []
    out = []
    for t in vec:
        singers = "/".join((s.get("name") or "") for s in t.get("singer") or [])
        pay = t.get("pay") or {}
        vip = bool(pay.get("payplay") or pay.get("payfull") or pay.get("note") not in (0, None))
        out.append(song("qq", t.get("songmid") or t.get("id"), t.get("songname"),
                        singers, t.get("albumname", ""), t.get("interval", 0),
                        _cover(t.get("albummid")),
                        extra={"vip": vip, "media_mid": t.get("strMediaMid") or t.get("media_mid") or "",
                               "songid": t.get("songid") or t.get("id") or ""}))
    return {"songs": out}


_SONG_FILE_CACHE = {}
_SONG_FILE_LOCK = threading.Lock()
_SONG_FILE_TTL = 3600
_QQ_SIZE_KEYS = {
    "RS01": ("size_hires",),
    "F000": ("size_flac",),
    "M800": ("size_320mp3",),
    "M500": ("size_128mp3",),
    "C400": ("size_96aac", "size_48aac", "size_192aac"),
}

_QQ_QUALITY_PLAN = {
    "standard": (("C400", "m4a", "standard"), ("M500", "mp3", "higher")),
    "higher": (("M500", "mp3", "higher"), ("C400", "m4a", "standard")),
    "exhigh": (("M800", "mp3", "exhigh"), ("M500", "mp3", "higher"), ("C400", "m4a", "standard")),
    "lossless": (("F000", "flac", "lossless"), ("M800", "mp3", "exhigh"), ("M500", "mp3", "higher"), ("C400", "m4a", "standard")),
    "hires": (("RS01", "flac", "hires"), ("F000", "flac", "lossless"), ("M800", "mp3", "exhigh"), ("M500", "mp3", "higher"), ("C400", "m4a", "standard")),
}


def _song_file_info(mid, ck_s="", uin_s="0", gk_i=None):
    """查询 track_info.file 的真实 media_mid 与各档位文件大小 (带内存缓存).

    QQ 歌单/搜索接口常缺失 strMediaMid 或与 media_mid 不一致, 且 CgiGetVkey 对
    size_flac=0 的曲目仍可能签出返回 404 的链接, 故在此做精确档位解析与过滤.
    """
    key = str(mid or "").strip()
    if not key:
        return {}
    now = time.monotonic()
    with _SONG_FILE_LOCK:
        hit = _SONG_FILE_CACHE.get(key)
        if hit and now - hit[0] < _SONG_FILE_TTL:
            return hit[1]
    if gk_i is None:
        gk_i = _gtk_login() if ck_s else _gtk()
    data = {
        "songinfo": {
            "module": "music.pf_song_detail_svr",
            "method": "get_song_detail_yqq",
            "param": {"song_mid": key},
        },
        "comm": {"uin": uin_s or "0", "format": "json", "ct": 24, "cv": 0},
    }
    url = ("https://u.y.qq.com/cgi-bin/musicu.fcg?format=json&g_tk=%d&loginUin=%s"
           "&hostUin=0&inCharset=utf8&outCharset=utf-8&notice=0&platform=yqq.json"
           "&needNewCode=0&data=%s" % (gk_i, uin_s or "0", urllib.parse.quote(json.dumps(data))))
    info = {}
    try:
        j = http_get(url, headers=_headers(ck_s) if ck_s else QQ_HEADERS, timeout=6, attempts=1)
        track = ((j.get("songinfo") or {}).get("data") or {}).get("track_info") or {}
        f = track.get("file") or {}
        if isinstance(f, dict) and f:
            sizes = {}
            for k in ("size_hires", "size_flac", "size_320mp3", "size_128mp3", "size_96aac", "size_48aac", "size_192aac"):
                if k in f and f[k] is not None:
                    try:
                        sizes[k] = int(f[k])
                    except (TypeError, ValueError):
                        pass
            info = {
                "media_mid": str(f.get("media_mid") or track.get("mid") or "").strip(),
                "sizes": sizes,
            }
    except Exception:
        info = {}
    if info:
        with _SONG_FILE_LOCK:
            if len(_SONG_FILE_CACHE) >= 1024:
                oldest = sorted(_SONG_FILE_CACHE.items(), key=lambda kv: kv[1][0])[:256]
                for old_k, _ in oldest:
                    _SONG_FILE_CACHE.pop(old_k, None)
            _SONG_FILE_CACHE[key] = (now, info)
    return info


def _filter_plan_by_sizes(plan, sizes):
    if not sizes:
        return plan
    kept = []
    for item in plan:
        pre = item[0]
        keys = _QQ_SIZE_KEYS.get(pre) or ()
        if not keys:
            kept.append(item)
            continue
        has_known = any(k in sizes for k in keys)
        if not has_known:
            if pre == "C400":
                kept.append(item)
            continue
        if any(sizes.get(k, 0) > 0 for k in keys):
            kept.append(item)
    return tuple(kept) if kept else plan


def get_stream(s, quality="exhigh"):
    """CgiGetVkey: 先解析真实 media_mid 与有效档位, 再按目标音质一次请求多档位 filename."""
    mid = str(s["id"])
    extra = s.get("extra") or {}
    mmid = str(extra.get("media_mid") or mid)
    q = str(quality or "exhigh").strip().lower()
    plan = _QQ_QUALITY_PLAN.get(q) or _QQ_QUALITY_PLAN["exhigh"]
    guid = _guid()
    h_out = {"Referer": "https://y.qq.com/", "User-Agent": UA}
    maybe_auto_refresh(force=False)

    def _query_vkey(filenames, ck_s, uin_s, gk_i):
        if filenames:
            param = {"guid": guid, "songmid": [mid] * len(filenames), "songtype": [0] * len(filenames),
                     "filename": filenames, "uin": uin_s, "loginflag": 1, "platform": "20"}
        else:
            param = {"guid": guid, "songmid": [mid], "songtype": [0],
                     "uin": uin_s, "loginflag": 1, "platform": "20"}
        data = {"req_0": {"module": "vkey.GetVkeyServer", "method": "CgiGetVkey", "param": param},
                "comm": {"uin": uin_s, "format": "json", "ct": 24, "cv": 0}}
        url = ("https://u.y.qq.com/cgi-bin/musicu.fcg?format=json&g_tk=%d&loginUin=%s"
               "&hostUin=0&inCharset=utf8&outCharset=utf-8&notice=0&platform=yqq.json"
               "&needNewCode=0&data=%s" % (gk_i, uin_s, urllib.parse.quote(json.dumps(data))))
        return http_get(url, headers=_headers(ck_s))

    def _try_once():
        ck_s = _cookie_str()
        uin_s = _uin()
        gk_i = _gtk_login() if ck_s else _gtk()
        finfo = _song_file_info(mid, ck_s, uin_s, gk_i)
        real_mmid = str(finfo.get("media_mid") or mmid or mid)
        active_plan = _filter_plan_by_sizes(plan, finfo.get("sizes") or {})
        fns = ["%s%s.%s" % (pre, real_mmid, ext) for pre, ext, _ in active_plan]
        j = _query_vkey(fns, ck_s, uin_s, gk_i)
        d = (j.get("req_0") or {}).get("data") or {}
        items = d.get("midurlinfo") or []
        sip = [b for b in (d.get("sip") or []) if b]
        base = sip[0] if sip else "http://dl.stream.qqmusic.qq.com/"
        for idx, it in enumerate(items):
            purl = (it or {}).get("purl") or ""
            if purl:
                got_q = active_plan[idx][2] if idx < len(active_plan) else q
                res_obj = {"url": base + purl, "headers": h_out, "quality": got_q}
                backups = [b + purl for b in sip[1:] if b != base]
                if backups:
                    res_obj["backup_urls"] = backups
                return res_obj, ck_s, d
        j2 = _query_vkey(None, ck_s, uin_s, gk_i)
        d2 = (j2.get("req_0") or {}).get("data") or {}
        items2 = d2.get("midurlinfo") or []
        purl2 = items2[0].get("purl") if items2 else ""
        if purl2:
            sip2 = [b for b in (d2.get("sip") or []) if b]
            base2 = sip2[0] if sip2 else "http://dl.stream.qqmusic.qq.com/"
            res_obj2 = {"url": base2 + purl2, "headers": h_out, "quality": "standard"}
            backups2 = [b + purl2 for b in sip2[1:] if b != base2]
            if backups2:
                res_obj2["backup_urls"] = backups2
            return res_obj2, ck_s, d2
        return None, ck_s, d

    try:
        res, ck, d = _try_once()
        if res:
            return res
        if ck and not d.get("login_key"):
            if refresh_cookie(force=True).get("ok"):
                res2, ck, d = _try_once()
                if res2:
                    return res2
        if ck and check_expired(force=False) is True:
            return {"error": "QQ 音乐 Cookie 已过期，请重新登录"}
        return {"error": "该曲目需要VIP或付费" + ("(Cookie 可能失效)" if ck and not d.get("login_key") else "")}
    except Exception as e:
        return {"error": "获取播放地址失败: %s" % e}


def hq_purl(songmid, quality="M800"):
    """只取指定音质的播放地址(不下载、不播放), 用于判定账号会员权益.

    匿名通常取不到 320k/无损的 purl; 登录且有会员时才有值.
    """
    mid = str(songmid or "")
    if not mid:
        return ""
    guid = _guid()
    ck = _cookie_str()
    uin = _uin()
    gk = _gtk_login() if ck else _gtk()
    finfo = _song_file_info(mid, ck, uin, gk)
    mmid = str(finfo.get("media_mid") or mid)
    name = "%s%s.%s" % (quality, mmid, "flac" if quality.startswith("F") else "mp3")
    data = {"req_0": {"module": "vkey.GetVkeyServer", "method": "CgiGetVkey",
                      "param": {"guid": guid, "songmid": [mid], "songtype": [0],
                                "filename": [name], "uin": uin,
                                "loginflag": 1, "platform": "20"}},
            "comm": {"uin": uin, "format": "json", "ct": 24, "cv": 0}}
    url = ("https://u.y.qq.com/cgi-bin/musicu.fcg?format=json&g_tk=%d&loginUin=%s"
           "&hostUin=0&inCharset=utf8&outCharset=utf-8&notice=0&platform=yqq.json"
           "&needNewCode=0&data=%s" % (gk, uin, urllib.parse.quote(json.dumps(data))))
    try:
        j = http_get(url, headers=_headers(ck), timeout=6, attempts=1)
        d = (j.get("req_0") or {}).get("data") or {}
        items = d.get("midurlinfo") or []
        return str(items[0].get("purl") or "") if items else ""
    except Exception:
        return ""


def get_lyrics(s):
    """经典歌词端点 fcg_query_lyric_new, 返回 base64 编码的 LRC, 需解码."""
    import base64
    mid = s["id"]
    gk = _gtk_login()
    url = ("https://c.y.qq.com/lyric/fcgi-bin/fcg_query_lyric_new.fcg"
           "?songmid=%s&g_tk=%d&loginUin=%s&hostUin=0&format=json&inCharset=utf8"
           "&outCharset=utf-8&notice=0&platform=yqq.json&needNewCode=0"
           % (urllib.parse.quote(str(mid)), gk, _uin()))
    h = dict(QQ_HEADERS)
    h["Referer"] = "https://y.qq.com/portal/player.html"
    try:
        j = http_get(url, headers=h)
        raw = j.get("lyric") or ""
        if not raw:
            return {"error": "暂无歌词"}
        try:
            ly = base64.b64decode(raw).decode("utf-8", "replace")
        except Exception:
            ly = raw
        if not ly.strip():
            return {"error": "暂无歌词"}
        out = {"lyric": ly}
        # trans 为翻译歌词(同样 base64), 有则一并返回供卡拉OK"翻译"开关使用
        raw_t = j.get("trans") or ""
        if raw_t:
            try:
                tr = base64.b64decode(raw_t).decode("utf-8", "replace")
            except Exception:
                tr = raw_t
            if tr.strip():
                out["tlyric"] = tr
        return out
    except Exception as e:
        return {"error": "获取歌词失败: %s" % e}
