# -*- coding: utf-8 -*-
"""网易云音乐音源: 移植自 dashboard.py(扫码登录+手动Cookie+歌单+播放地址), 新增搜索."""
import base64
import contextlib
import http.client
import json
import os
import random
import re
import socket
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed

from . import secure_store, song
from .common import http_get, http_post, UA, data_dir, use_direct_pool

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA_DIR = data_dir()
COOKIE_FILE = os.path.join(DATA_DIR, "netease_cookie.json")

NE_HEADERS = {
    "Referer": "https://music.163.com/",
    "Origin": "https://music.163.com",
    "Accept": "application/json, text/plain, */*",
}

_lock = threading.Lock()
_unikey = None
_session = None   # 预热 NMTID, 降低 8821 风控
# UID 缓存绑定账号标识(MUSIC_U): 换号后的迟到响应不会污染新账号的缓存
_uid_cache = {"key": None, "uid": None}


def _account_key(ck):
    for seg in (ck or "").split(";"):
        seg = seg.strip()
        if seg.startswith("MUSIC_U="):
            return seg[len("MUSIC_U="):]
    return None


def _reset_uid_cache():
    with _lock:
        _uid_cache["key"] = None
        _uid_cache["uid"] = None


_cookie_override = threading.local()


@contextlib.contextmanager
def use_cookie(ck):
    prev = getattr(_cookie_override, "value", None)
    _cookie_override.value = dict(ck) if isinstance(ck, dict) else {}
    try:
        yield
    finally:
        if prev is None:
            try:
                delattr(_cookie_override, "value")
            except AttributeError:
                pass
        else:
            _cookie_override.value = prev


def export_cookie():
    ck = secure_store.load_json(COOKIE_FILE)
    if not isinstance(ck, dict) or not ck.get("MUSIC_U"):
        return {}
    return {k: str(ck[k]) for k in ("MUSIC_U", "NMTID") if ck.get(k)}


def _cookie_str():
    if hasattr(_cookie_override, "value"):
        ck = _cookie_override.value
    else:
        ck = secure_store.load_json(COOKIE_FILE)
    if not isinstance(ck, dict):
        return None
    parts = ["%s=%s" % (k, v) for k, v in ck.items() if v]
    return "; ".join(parts) if parts else None


def _headers(cookie=None):
    h = dict(NE_HEADERS)
    if cookie:
        h["Cookie"] = cookie
    return h


def _get(url, cookie=None, timeout=12, attempts=2, budget=None):
    return http_get(url, headers=_headers(cookie), timeout=timeout,
                    attempts=attempts, budget=budget)


def _post(url, data, cookie=None, form=True):
    return http_post(url, data=data, headers=_headers(cookie), json_body=not form)


def _parse_cookie(raw):
    """兼容逗号分隔的多条 Set-Cookie 拼接; 只保留网易云登录相关键."""
    ck = {}
    for seg in (raw or "").replace(",", ";").split(";"):
        if "=" in seg:
            k, v = seg.split("=", 1)
            k = k.strip()
            if k in ("MUSIC_U", "NMTID"):
                ck[k] = v.strip()
    return ck


def _all_cookies(raw):
    """不过滤地解析一份 Cookie 串(二维码会话需要 NMTID/_ntes_nuid 等降低风控)."""
    ck = {}
    for seg in (raw or "").replace(",", ";").split(";"):
        if "=" in seg:
            k, v = seg.split("=", 1)
            k = k.strip()
            if k and v.strip():
                ck[k] = v.strip()
    return ck


def _save_cookie(ck):
    if not ck.get("MUSIC_U"):
        return False
    secure_store.save_json(COOKIE_FILE, {"MUSIC_U": ck["MUSIC_U"], "NMTID": ck.get("NMTID", "")})
    return True


# ---------- 登录 ----------

# weapi 加密常量(官方网页用的固定参数: 预设 AES key / IV / RSA 公钥指数与模数)
_WEAPI_IV = b"0102030405060708"
_WEAPI_PRESET_KEY = b"0CoJUm6Qyw8W8jud"
_WEAPI_EXP = 65537
_WEAPI_MODULUS = (
    "00e0b509f6259df8642dbc35662901477df22677ec152b5ff68ace615bb7b725152b3ab17a876aea8a5aa"
    "76d2e417629ec4ee341f56135fccf695280104e0312ecbda92557c93870114af6c9d05c4f7f0c3685b7a4"
    "6bee255932575cce10b424d813cfe4875d3e82047b97ddef52741d546b8e289dc6935b3ece0462db0a22b8e7"
)
_RCON = (0x01, 0x02, 0x04, 0x08, 0x10, 0x20, 0x40, 0x80, 0x1B, 0x36)


def _rotl8(x, n):
    return ((x << n) | (x >> (8 - n))) & 0xFF


def _build_sbox():
    """按 Rijndael 有限域生成 S 盒, 避免硬编码 256 项表."""
    sbox = [0] * 256
    p = q = 1
    while True:
        p = (p ^ ((p << 1) & 0xFF) ^ (0x1B if p & 0x80 else 0)) & 0xFF
        q ^= (q << 1) & 0xFF
        q ^= (q << 2) & 0xFF
        q ^= (q << 4) & 0xFF
        if q & 0x80:
            q ^= 0x09
        x = q ^ _rotl8(q, 1) ^ _rotl8(q, 2) ^ _rotl8(q, 3) ^ _rotl8(q, 4)
        sbox[p] = x ^ 0x63
        if p == 1:
            break
    sbox[0] = 0x63
    return sbox


_SBOX = _build_sbox()


def _xtime(b):
    return ((b << 1) ^ (0x1B if b & 0x80 else 0)) & 0xFF


def _aes_expand_key(key):
    w = [list(key[i:i + 4]) for i in range(0, 16, 4)]
    for i in range(4, 44):
        temp = list(w[i - 1])
        if i % 4 == 0:
            temp = temp[1:] + temp[:1]
            temp = [_SBOX[b] for b in temp]
            temp[0] ^= _RCON[i // 4 - 1]
        w.append([w[i - 4][j] ^ temp[j] for j in range(4)])
    return w


def _aes_add_round_key(state, rk, rnd):
    for c in range(4):
        word = rk[rnd * 4 + c]
        for r in range(4):
            state[4 * c + r] ^= word[r]


def _aes_shift_rows(state):
    out = list(state)
    for r in range(4):
        for c in range(4):
            out[4 * c + r] = state[4 * ((c + r) % 4) + r]
    return out


def _aes_mix_columns(state):
    for c in range(4):
        i = 4 * c
        a0, a1, a2, a3 = state[i], state[i + 1], state[i + 2], state[i + 3]
        state[i] = _xtime(a0) ^ (_xtime(a1) ^ a1) ^ a2 ^ a3
        state[i + 1] = a0 ^ _xtime(a1) ^ (_xtime(a2) ^ a2) ^ a3
        state[i + 2] = a0 ^ a1 ^ _xtime(a2) ^ (_xtime(a3) ^ a3)
        state[i + 3] = (_xtime(a0) ^ a0) ^ a1 ^ a2 ^ _xtime(a3)
    return state


def _aes_encrypt_block(block, rk):
    state = list(block)
    _aes_add_round_key(state, rk, 0)
    for rnd in range(1, 10):
        state = [_SBOX[b] for b in state]
        state = _aes_shift_rows(state)
        state = _aes_mix_columns(state)
        _aes_add_round_key(state, rk, rnd)
    state = [_SBOX[b] for b in state]
    state = _aes_shift_rows(state)
    _aes_add_round_key(state, rk, 10)
    return state


def _aes_cbc_encrypt(data, key, iv):
    """AES-128-CBC + PKCS#7(纯标准库实现, Android 端无 cryptography 依赖)."""
    rk = _aes_expand_key(key)
    pad = 16 - len(data) % 16
    data = bytes(data) + bytes([pad]) * pad
    out = bytearray()
    prev = list(iv)
    for off in range(0, len(data), 16):
        block = [data[off + i] ^ prev[i] for i in range(16)]
        enc = _aes_encrypt_block(block, rk)
        out.extend(enc)
        prev = enc
    return bytes(out)


def _weapi_rsa(secret):
    """encSecKey: 倒序密钥 → 大整数 → RSA(e=65537) → 256 位十六进制."""
    m = int.from_bytes(secret[::-1], "big")
    c = pow(m, _WEAPI_EXP, int(_WEAPI_MODULUS, 16))
    return "%0256x" % c


def _weapi_encrypt(payload):
    text = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    alpha = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789"
    secret = "".join(random.choice(alpha) for _ in range(16)).encode("ascii")
    first = base64.b64encode(_aes_cbc_encrypt(text, _WEAPI_PRESET_KEY, _WEAPI_IV))
    params = base64.b64encode(_aes_cbc_encrypt(first, secret, _WEAPI_IV)).decode()
    return {"params": params, "encSecKey": _weapi_rsa(secret)}


def _prewarm_session():
    """取一份 music.163.com 会话 Cookie(NMTID 等), 降低短信/登录风控."""
    global _session
    if _session:
        return _session
    try:
        req = urllib.request.Request("https://music.163.com/",
                                     headers={"User-Agent": UA})
        with urllib.request.urlopen(req, timeout=10) as resp:
            ck = {}
            for line in (resp.headers.get_all("Set-Cookie") or []):
                kv = line.split(";")[0]
                if "=" in kv:
                    k, v = kv.split("=", 1)
                    k, v = k.strip(), v.strip()
                    if k and v:
                        ck[k] = v
            if ck:
                _session = "; ".join("%s=%s" % (k, v) for k, v in ck.items())
    except Exception:
        pass
    return _session or ""


def _merge_session(ck):
    """把接口返回的 Set-Cookie 并进当前会话, 保证短信与登录用同一份会话."""
    global _session
    if not ck:
        return
    pairs = {}
    for seg in (_session or "").split(";"):
        if "=" in seg:
            k, v = seg.split("=", 1)
            k, v = k.strip(), v.strip()
            if k and v:
                pairs[k] = v
    pairs.update({k: v for k, v in ck.items() if k and v})
    _session = "; ".join("%s=%s" % (k, v) for k, v in pairs.items())


class _HTTPSv4(http.client.HTTPSConnection):
    """只走 IPv4 的 HTTPS 连接.

    校园网/运营商常把请求解析到 IPv6(CERNET 2001:da8:: 等), 网易云会判定
    「当前的网络环境存在安全风险」; 改用 IPv4 出口通常可以正常登录.
    """

    def connect(self):
        last = None
        for family, socktype, proto, _cn, sa in socket.getaddrinfo(
                self.host, self.port, socket.AF_INET, socket.SOCK_STREAM):
            sock = socket.socket(family, socktype, proto)
            sock.settimeout(self.timeout)
            try:
                sock.connect(sa)
                self.sock = sock
                break
            except OSError as e:
                last = e
                try:
                    sock.close()
                except OSError:
                    pass
        else:
            raise last or OSError("IPv4 连接失败")
        self.sock = self._context.wrap_socket(self.sock,
                                              server_hostname=self.host)


def _post_v4(path, body, headers):
    """直连模式下优先 IPv4 直连; 启用代理或失败时走全局 urllib(遵循应用内代理设置)."""
    if use_direct_pool("https"):
        try:
            conn = _HTTPSv4("music.163.com", 443, timeout=15)
            try:
                conn.request("POST", path, body=body, headers=headers)
                resp = conn.getresponse()
                return resp.read(), (resp.headers.get_all("Set-Cookie") or [])
            finally:
                conn.close()
        except Exception:
            pass
    req = urllib.request.Request("https://music.163.com" + path,
                                 data=body, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            return resp.read(), (resp.headers.get_all("Set-Cookie") or [])
    except urllib.error.HTTPError as e:
        try:
            raw = e.read()
        except Exception:
            raw = b""
        return raw, ((e.headers.get_all("Set-Cookie") or []) if e.headers else [])
    except Exception as e:
        raise e


def _weapi_post(path, payload, cookie):
    """返回 (json_dict, set_cookie_dict); 失败时 json_dict 带 error."""
    body = urllib.parse.urlencode(_weapi_encrypt(payload)).encode("utf-8")
    h = _headers(cookie)
    h.setdefault("User-Agent", UA)
    h["Content-Type"] = "application/x-www-form-urlencoded"
    try:
        raw, setck = _post_v4(path, body, h)
    except Exception as e:
        return {"error": "网络错误: %s" % e}, {}
    try:
        j = json.loads(raw.decode("utf-8", "replace"))
    except Exception:
        j = {"error": "响应解析失败: " + raw.decode("utf-8", "replace")[:120]}
    ck = {}
    for line in setck:
        kv = line.split(";")[0]
        if "=" in kv:
            k, v = kv.split("=", 1)
            k, v = k.strip(), v.strip()
            if k and v:
                ck[k] = v
    return j, ck


_SMS_ERRORS = {
    400: "手机号格式不正确",
    501: "验证码发送过于频繁，请稍后再试",
    503: "需要完成安全验证，请稍后重试",
    8821: "触发平台风控，请稍后重试或改用网页登录",
}
_LOGIN_ERRORS = {
    400: "手机号格式不正确",
    501: "验证码错误或已过期",
    502: "密码错误",
    503: "需要短信验证码",
    504: "验证码错误或已过期",
    8821: "触发平台风控，请稍后重试或改用网页登录",
}


def sms_send(phone, ctcode="86"):
    """发送短信验证码(手机号登录第一步)."""
    phone = re.sub(r"\D", "", str(phone or ""))
    if not re.fullmatch(r"1\d{10}", phone):
        return {"error": "请输入 11 位手机号"}
    cookie = _prewarm_session() or "os=pc; appver=8.9.70; channel=netease"
    j, ck = _weapi_post("/weapi/sms/captcha/sent",
                        {"cellphone": phone, "ctcode": str(ctcode or "86")}, cookie)
    _merge_session(ck)
    if j.get("code") == 200:
        return {"ok": True}
    if "code" not in j:
        return {"error": j.get("error") or "发送失败，请检查网络"}
    code = j.get("code")
    return {"error": j.get("message") or j.get("msg")
            or _SMS_ERRORS.get(code) or ("发送失败(code=%s)" % code)}


def _session_value(cookie, name):
    for seg in (cookie or "").split(";"):
        seg = seg.strip()
        if seg.startswith(name + "="):
            return seg[len(name) + 1:]
    return ""


def login_cellphone(phone, captcha, ctcode="86"):
    """手机号 + 短信验证码登录, 成功后写入 MUSIC_U."""
    phone = re.sub(r"\D", "", str(phone or ""))
    captcha = re.sub(r"\D", "", str(captcha or ""))
    if not re.fullmatch(r"1\d{10}", phone):
        return {"error": "请输入 11 位手机号"}
    if len(captcha) < 4:
        return {"error": "请输入短信验证码"}
    cookie = _prewarm_session()
    if cookie:
        cookie += "; os=pc; appver=8.9.70; channel=netease"
    else:
        cookie = "os=pc; appver=8.9.70; channel=netease"
    j, ck = _weapi_post("/weapi/login/cellphone", {
        "phone": phone,
        "countrycode": str(ctcode or "86"),
        "captcha": captcha,
        "csrf_token": _session_value(cookie, "__csrf"),
        "rememberLogin": "true",
    }, cookie)
    code = j.get("code")
    if code != 200:
        if code is None:
            return {"error": j.get("error") or "登录失败，请检查网络"}
        msg = j.get("message") or j.get("msg") or _LOGIN_ERRORS.get(code) \
            or ("登录失败(code=%s)" % code)
        if "安全风险" in msg:
            msg += "（该网络出口被网易云风控；可尝试切换手机热点，或改用「在应用内登录」）"
        return {"error": msg, "code": code}
    if not ck.get("MUSIC_U"):
        return {"error": "登录成功但未取到登录凭据(MUSIC_U)"}
    _merge_session(ck)
    _reset_uid_cache()
    if not _save_cookie(ck):
        return {"error": "登录凭据保存失败"}
    prof = j.get("profile") or {}
    return {"ok": True, "logged_in": True,
            "nickname": prof.get("nickname") or ""}


def new_qr():
    """返回 (png_bytes, link). 二维码内容=官方Web登录页规则; 图片用第三方服务渲染."""
    global _session, _unikey
    if _session is None:
        try:
            import urllib.request
            req = urllib.request.Request("https://music.163.com/",
                                         headers={"User-Agent": UA})
            with urllib.request.urlopen(req, timeout=10) as resp:
                ck = {}
                for line in (resp.headers.get_all("Set-Cookie") or []):
                    # 保留完整会话字段(NMTID/_ntes_nuid/__csrf 等), 显著降低二维码 8821 风控
                    ck.update(_all_cookies(line.split(";")[0]))
                if ck:
                    _session = "; ".join("%s=%s" % (k, v) for k, v in ck.items())
        except Exception:
            pass
    j = _post("https://music.163.com/api/login/qrcode/unikey", {"type": 1}, cookie=_session)
    key = j.get("unikey") or j.get("key")
    if not key:
        raise RuntimeError("获取 unikey 失败: " + json.dumps(j, ensure_ascii=False))
    link = "https://music.163.com/login?codekey=%s" % key
    png = None
    for tpl in ("https://quickchart.io/qr?size=240&text=%s",
                "https://api.qrserver.com/v1/create-qr-code/?size=240x240&data=%s"):
        try:
            png = http_get(tpl % urllib.parse.quote(link, safe=""), raw=True, timeout=15)
            if png and png[:4] == b"\x89PNG":
                break
            png = None
        except Exception:
            png = None
    with _lock:
        _unikey = key
    return png, link


def poll():
    """801 等待 / 802 已扫码 / 800 过期 / 803 成功 / 8821 风控."""
    with _lock:
        key = _unikey
    if not key:
        return {"code": 800}
    # 带上会话 Cookie 与扫码页 Referer, 与官方网页扫码口径一致
    h = _headers(_session)
    h["Referer"] = "https://music.163.com/login?codekey=%s" % key
    try:
        j = http_get("https://music.163.com/api/login/qrcode/client/login?key=%s&type=1" % key,
                     headers=h, timeout=12)
    except Exception as e:
        return {"code": 801, "error": "轮询失败: %s" % e}
    code = j.get("code")
    if code == 8821:
        return {"code": 8821,
                "error": "网易云风控拦截(8821 需行为验证码)，请改用网页登录"}
    if code == 803:
        ck = _parse_cookie(j.get("cookie"))
        if not ck.get("MUSIC_U"):
            try:
                j2 = _post("https://music.163.com/api/login/qrcode/client/login",
                           {"key": key, "type": 1})
                ck.update(_parse_cookie(j2.get("cookie")))
            except Exception:
                pass
        if not _save_cookie(ck):
            return {"code": 803, "error": "登录成功但未取到 cookie, 请改用网页登录"}
        _reset_uid_cache()
    return {"code": code}


def manual_cookie(raw):
    raw = (raw or "").strip()
    if not raw:
        return {"error": "cookie 为空"}
    ck = _parse_cookie(raw)
    if not ck.get("MUSIC_U"):
        if raw.startswith("MUSIC_U="):
            ck["MUSIC_U"] = raw.split("=", 1)[1].strip()
        elif "=" not in raw and len(raw) > 40:
            ck["MUSIC_U"] = raw
    if not ck.get("MUSIC_U"):
        return {"error": "未解析到 MUSIC_U, 请粘贴完整 Cookie 串(含 MUSIC_U=...)"}
    _reset_uid_cache()
    return {"ok": _save_cookie(ck), "logged_in": bool(_cookie_str())}


def status():
    return {"logged_in": bool(_cookie_str())}


def logout():
    _reset_uid_cache()
    try:
        os.remove(COOKIE_FILE)
    except OSError:
        pass
    return {"ok": True}


# ---------- 内容 ----------

def _get_uid(ck):
    key = _account_key(ck)
    if not key:
        return None
    with _lock:
        if _uid_cache["key"] == key and _uid_cache["uid"]:
            return _uid_cache["uid"]
    j = _get("https://music.163.com/api/nuser/account/get", cookie=ck)
    uid = (j.get("account") or {}).get("id")
    if uid:
        with _lock:
            # 仅当当前账号仍是发起请求时的账号才写缓存
            if _account_key(_cookie_str()) == key:
                _uid_cache["key"] = key
                _uid_cache["uid"] = uid
    return uid


def _artists(t):
    arr = t.get("ar") or t.get("artists") or []
    return "/".join((a.get("name") or "") for a in arr if a)


def _cover(t):
    al = t.get("al") or t.get("album") or {}
    return al.get("picUrl") or ""


def _dur(t):
    return (t.get("dt") or t.get("duration") or 0) // 1000


def _extra(t):
    # fee: 1=VIP, 4=付费专辑, 8=免费低音质/会员高音质。
    fee = t.get("fee") or 0
    return {"vip": fee in (1, 4, 8), "fee": fee}


def search(keyword, limit=30, page=1):
    """cloudsearch/pc 表单 POST(实测可用; api/search/pc/get 已 404)."""
    page = max(1, int(page))
    j = _post("https://music.163.com/api/cloudsearch/pc",
              {"s": keyword, "type": 1, "limit": limit, "offset": (page - 1) * limit},
              cookie=_cookie_str())
    result = (j.get("result") or {})
    out = []
    for t in result.get("songs") or []:
        out.append(song("netease", t.get("id"), t.get("name"), _artists(t),
                        (t.get("al") or {}).get("name", ""), _dur(t), _cover(t),
                        extra=_extra(t)))
    total = result.get("songCount") or result.get("total") or None
    total = int(total) if total else None
    has_more = (page * limit < total) if total else (len(out) >= limit)
    return {"songs": out, "page": page, "total": total, "page_size": limit, "has_more": has_more}


def _fmt_count(v):
    try:
        n = float(v or 0)
    except (TypeError, ValueError):
        return ""
    if n >= 100000000:
        return "%.1f亿播放" % (n / 100000000)
    if n >= 10000:
        return "%.1f万播放" % (n / 10000)
    return "%d播放" % int(n)


def _safe_get(url, cookie=None):
    try:
        j = _get(url, cookie=cookie)
        return j if isinstance(j, dict) else {}
    except Exception:
        return {}


_HOME_TTL = 300
_HOME_BUDGET = 2.0
_HOME_TOPLIST_META = [
    {"id": 19723756, "name": "飙升榜", "coverImgUrl": "https://p2.music.126.net/DrRIg6CrgDfVLEph9SNh7w==/18696095720518497.jpg", "updateFrequency": "刚刚更新", "trackCount": 100},
    {"id": 3779629, "name": "新歌榜", "coverImgUrl": "https://p2.music.126.net/N2HO5xfYEqyQ8q6oxCw8IQ==/18713687906568048.jpg", "updateFrequency": "每天更新", "trackCount": 100},
    {"id": 2884035, "name": "原创榜", "coverImgUrl": "https://p2.music.126.net/sBzD11nforcuh1jdLSgX7g==/18740076185638788.jpg", "updateFrequency": "每周四更新", "trackCount": 100},
    {"id": 3778678, "name": "热歌榜", "coverImgUrl": "https://p2.music.126.net/GhhuF6Ep5Tq9IEvLsyCN7w==/18708190348409091.jpg", "updateFrequency": "每天更新", "trackCount": 200},
    {"id": 71384707, "name": "网易云古典榜", "coverImgUrl": "https://p2.music.126.net/urByD_AmfBDBrs7fA9-O8A==/109951167976973225.jpg", "updateFrequency": "每周四更新", "trackCount": 100},
    {"id": 1978921795, "name": "网易云电音榜", "coverImgUrl": "https://p2.music.126.net/hXGObvXfsGtFjFvRhOYAkA==/109951170091888741.jpg", "updateFrequency": "每周五更新", "trackCount": 50},
]
_HOME_PRIVATE_META = [
    {"id": 0, "name": "网易独家放送", "picUrl": "https://p2.music.126.net/DrRIg6CrgDfVLEph9SNh7w==/18696095720518497.jpg", "tag": "精选内容"},
    {"id": 0, "name": "云村精选", "picUrl": "https://p2.music.126.net/N2HO5xfYEqyQ8q6oxCw8IQ==/18713687906568048.jpg", "tag": "编辑推荐"},
]
_HOME_CACHE = {}
_HOME_STALE = {}
_HOME_CACHE_LOCK = threading.Lock()


def _home_get(url, cookie=None):
    """首页专用请求: 单次尝试、短超时, 失败返回空 dict."""
    try:
        j = _get(url, cookie=cookie, timeout=1.5, attempts=1, budget=1.5)
        if isinstance(j, dict) and ("error" in j or "_nonjson" in j):
            return {}
        return j if isinstance(j, dict) else {}
    except Exception:
        return {}


def _cached_home_part(key, fn, allow_empty=False, nocache=False):
    """首页片段短缓存: 新鲜值直接返回; 请求失败时允许用过期值兜底."""
    now = time.monotonic()
    if not nocache:
        with _HOME_CACHE_LOCK:
            hit = _HOME_CACHE.get(key)
            if hit and hit[0] > now:
                return hit[1]
    try:
        val = fn()
    except Exception:
        val = None
    if val:
        with _HOME_CACHE_LOCK:
            _HOME_CACHE[key] = (now + _HOME_TTL, val)
            _HOME_STALE[key] = val
        return val
    with _HOME_CACHE_LOCK:
        return _HOME_STALE.get(key, [] if allow_empty else {})


def _home_parallel(tasks, budget=None):
    """并行执行首页片段请求; 总预算到后不再等待剩余任务, 保留输入顺序."""
    out = [None] * len(tasks)
    if not tasks:
        return out
    deadline = time.monotonic() + (budget if budget is not None else _HOME_BUDGET)
    pool = ThreadPoolExecutor(max_workers=len(tasks))
    try:
        futures = {pool.submit(fn): i for i, fn in enumerate(tasks)}
        for f in as_completed(futures, timeout=max(0.1, deadline - time.monotonic())):
            try:
                out[futures[f]] = f.result()
            except Exception:
                pass
    except TimeoutError:
        pass
    finally:
        pool.shutdown(wait=False, cancel_futures=True)
    return out


def recommend(limit=30, mode=None, topid=None, albumid=None):
    """首页/推荐数据: daily=每日推荐, fm=私人漫游, toplist=榜单,
    personalized/newsong=个性化新歌(默认)."""
    try:
        limit = int(limit)
    except (TypeError, ValueError):
        limit = 30
    limit = max(1, min(300, limit))
    ck = _cookie_str()
    if mode == "daily":
        j = _safe_get("https://music.163.com/api/v3/discovery/recommend/songs", ck)
        rows = ((j.get("data") or {}).get("dailySongs") or [])
    elif mode == "fm":
        j = _safe_get("https://music.163.com/api/v1/radio/get", ck)
        rows = j.get("data") or []
    elif mode == "toplist" and topid:
        j = _safe_get(
            "https://music.163.com/api/v3/playlist/detail?id=%s&n=1000&s=0" %
            urllib.parse.quote(str(topid)), ck)
        pl = j.get("playlist") or j.get("result") or {}
        rows = pl.get("tracks") or []
    else:
        # limit=1/2 偶尔会被接口风控返回404，因此请求至少10条，再按调用方要求截断。
        request_limit = max(10, limit)
        j = _safe_get(
            "https://music.163.com/api/personalized/newsong?limit=%d" %
            request_limit, ck)
        rows = j.get("result") or []
    out = []
    for item in rows:
        t = item.get("song") or item
        if not t.get("id"):
            continue
        out.append(song("netease", t.get("id"), t.get("name"), _artists(t),
                        (t.get("al") or t.get("album") or {}).get("name", ""),
                        _dur(t), _cover(t) or item.get("picUrl", ""),
                        extra=_extra(t)))
        if len(out) >= limit:
            break
    return {"songs": out, "has_more": False}


def home(limit=30, nocache=False):
    """网易云首页: 并行抓取各区块, 单次请求短超时且有总预算."""
    ck = _cookie_str()
    cache_key = _account_key(ck) or "anon"
    urls = {
        "daily": "https://music.163.com/api/v3/discovery/recommend/songs",
        "resource": "https://music.163.com/api/v1/discovery/recommend/resource",
        "playlists": "https://music.163.com/api/personalized/playlist?limit=12",
        "private": "https://music.163.com/api/personalized/privatecontent?limit=4",
        "toplist": "https://music.163.com/api/toplist/detail",
    }
    keys = list(urls)
    results = _home_parallel([
        lambda k=k: _cached_home_part(cache_key + ":" + k,
                                      lambda: _home_get(urls[k], ck),
                                      nocache=nocache)
        for k in keys
    ])
    data = dict(zip(keys, results))
    daily_rows = ((data.get("daily") or {}).get("data") or {}).get("dailySongs") or []
    resource = (data.get("resource") or {}).get("recommend") or []
    pls = (data.get("playlists") or {}).get("result") or []
    tops = (data.get("toplist") or {}).get("list") or _HOME_TOPLIST_META
    private = (data.get("private") or {}).get("result") or _HOME_PRIVATE_META

    def cover(i, arr, key="picUrl", fallback=""):
        try:
            return arr[i].get(key) or fallback
        except (IndexError, AttributeError, TypeError):
            return fallback

    daily_cover = _cover(daily_rows[0]) if daily_rows else cover(0, resource)
    quick = [
        {"title": "每日推荐", "sub": "根据你的口味生成", "cover": daily_cover,
         "action": "songs", "mode": "daily", "tag": "每日更新"},
        {"title": "私人雷达", "sub": "发现更多相似好歌",
         "cover": cover(0, resource), "ref": (resource[0] or {}).get("id") if resource else "3136952023",
         "action": "playlist", "tag": "个性化"},
        {"title": "私人漫游", "sub": "随机漫游你的音乐口味", "cover": cover(1, resource, fallback=cover(0, pls)),
         "action": "songs", "mode": "fm", "tag": "FM"},
        {"title": "经典专区", "sub": "古典与精选榜单", "cover": cover(4, tops, "coverImgUrl", cover(2, pls)),
         "action": "toplist", "topid": "71384707", "tag": "榜单"},
        {"title": "相似歌曲", "sub": "从常听风格延伸", "cover": cover(0, pls, fallback=cover(2, resource)),
         "action": "songs", "mode": "personalized", "tag": "发现"},
        {"title": "听·G.E.M.邓紫棋", "sub": "艺人歌曲精选", "cover": cover(3, pls, fallback=cover(4, resource)),
         "action": "search", "keyword": "G.E.M.邓紫棋", "tag": "艺人"},
    ]
    playlists = [{
        "id": p.get("id"), "ref": p.get("id"), "title": p.get("name") or "推荐歌单",
        "cover": p.get("picUrl") or "", "sub": _fmt_count(p.get("playCount")),
        "tag": p.get("copywriter") or "推荐歌单", "action": "playlist",
    } for p in pls[:12] if p.get("id")]
    charts = [{
        "id": t.get("id"), "topid": t.get("id"), "title": t.get("name") or "排行榜",
        "cover": t.get("coverImgUrl") or "", "sub": t.get("updateFrequency") or "排行榜",
        "tag": "%s首" % (t.get("trackCount") or 0), "action": "toplist",
    } for t in tops[:6] if t.get("id")]
    activities = [{
        "id": p.get("id"), "title": p.get("name") or "独家放送",
        "cover": p.get("picUrl") or p.get("sPicUrl") or "",
        "sub": p.get("tag") or "精选内容", "action": "none",
    } for p in private[:4]]
    return {"quick": quick, "playlists": playlists, "charts": charts,
            "activities": activities, "source": "netease"}


def list_my_playlists():
    ck = _cookie_str()
    if not ck:
        return {"error": "未登录"}
    uid = _get_uid(ck)
    if not uid:
        return {"error": "获取账号信息失败, cookie 可能已失效, 请重新登录"}
    j = _get("https://music.163.com/api/user/playlist?uid=%s&limit=1000&offset=0" % uid,
             cookie=ck)
    if j.get("code") not in (200, 201) and not j.get("playlist"):
        return {"error": "获取歌单失败: " + str(j.get("msg") or j.get("code"))}
    out = []
    for p in j.get("playlist") or []:
        creator_uid = str((p.get("creator") or {}).get("userId") or "")
        subscribed = bool(p.get("subscribed")) or (bool(creator_uid) and creator_uid != str(uid))
        special_type = int(p.get("specialType") or 0)
        out.append({
            "id": p.get("id"),
            "name": p.get("name"),
            "cover": p.get("coverImgUrl"),
            "count": p.get("trackCount"),
            "editable": not subscribed,
            "subscribed": subscribed,
            "isLike": special_type == 5,
            "specialType": special_type,
        })
    return {"playlists": out}


def _weapi_authed(path, payload):
    ck = _cookie_str()
    if not ck:
        return {"error": "请先登录网易云音乐"}
    if "os=" not in ck:
        ck = ck + "; os=pc"
    if "appver=" not in ck:
        ck = ck + "; appver=2.9.7"
    csrf = _session_value(ck, "__csrf")
    body = dict(payload or {})
    if csrf:
        body["csrf_token"] = csrf
    full_path = path + ("?csrf_token=" + urllib.parse.quote(csrf) if csrf and "?" not in path else "")
    j, _ = _weapi_post(full_path, body, ck)
    return j if isinstance(j, dict) else {"error": "响应格式异常"}


def create_playlist(name, privacy=0):
    name = str(name or "").strip()[:40]
    if not name:
        return {"error": "歌单名称不能为空"}
    j = _weapi_authed("/weapi/playlist/create", {
        "name": name,
        "privacy": "10" if privacy else "0",
        "type": "NORMAL",
    })
    if j.get("error"):
        return j
    if j.get("code") not in (200, 201):
        return {"error": str(j.get("message") or j.get("msg") or ("创建歌单失败: %s" % j.get("code")))}
    pl = j.get("playlist") or {}
    return {"ok": True, "id": pl.get("id") or j.get("id"), "name": pl.get("name") or name}


def rename_playlist(pid, name):
    pid = str(pid or "").strip()
    name = str(name or "").strip()[:40]
    if not pid or not name:
        return {"error": "歌单 ID 或名称不能为空"}
    j = _weapi_authed("/weapi/playlist/update/name", {"id": pid, "name": name})
    if j.get("error"):
        return j
    if j.get("code") not in (200, 201):
        return {"error": str(j.get("message") or j.get("msg") or ("重命名失败: %s" % j.get("code")))}
    return {"ok": True, "id": pid, "name": name}


def delete_playlist(pid, subscribed=False):
    pid = str(pid or "").strip()
    if not pid:
        return {"error": "歌单 ID 无效"}
    if subscribed:
        j = _weapi_authed("/weapi/playlist/unsubscribe", {"id": pid})
    else:
        j = _weapi_authed("/weapi/playlist/remove", {"ids": "[%s]" % pid})
    if j.get("error"):
        return j
    if j.get("code") not in (200, 201):
        return {"error": str(j.get("message") or j.get("msg") or ("删除歌单失败: %s" % j.get("code")))}
    return {"ok": True}


def add_to_playlist(pid, song_id):
    pid = str(pid or "").strip()
    sid = str(song_id or "").strip()
    if not pid or not sid:
        return {"error": "参数不完整"}
    j = _weapi_authed("/weapi/playlist/manipulate/tracks", {
        "op": "add",
        "pid": pid,
        "trackIds": json.dumps([sid]),
        "imme": "true",
    })
    if j.get("error"):
        return j
    code = j.get("code")
    if code == 502:
        return {"ok": True, "existed": True}
    if code not in (200, 201):
        return {"error": str(j.get("message") or j.get("msg") or ("添加歌曲失败: %s" % code))}
    return {"ok": True, "existed": False}


def remove_from_playlist(pid, song_id):
    pid = str(pid or "").strip()
    sid = str(song_id or "").strip()
    if not pid or not sid:
        return {"error": "参数不完整"}
    j = _weapi_authed("/weapi/playlist/manipulate/tracks", {
        "op": "del",
        "pid": pid,
        "trackIds": json.dumps([sid]),
        "imme": "true",
    })
    if j.get("error"):
        return j
    if j.get("code") not in (200, 201):
        return {"error": str(j.get("message") or j.get("msg") or ("移除歌曲失败: %s" % j.get("code")))}
    return {"ok": True}


def get_playlist(ref):
    ck = _cookie_str()
    j = _get("https://music.163.com/api/v3/playlist/detail?id=%s&n=1000&s=0" % ref,
             cookie=ck)
    pl = j.get("playlist") or {}
    songs = []
    tracks = pl.get("tracks")
    if not tracks:
        ids = [ti.get("id") for ti in (pl.get("trackIds") or []) if ti.get("id")]
        if ids:
            sj = _post("https://music.163.com/api/song/detail",
                       {"ids": ids, "c": "[]"}, cookie=ck)
            tracks = sj.get("songs") or []
    for t in tracks or []:
        songs.append(song("netease", t.get("id"), t.get("name"), _artists(t),
                          (t.get("al") or {}).get("name", ""), _dur(t), _cover(t),
                        extra=_extra(t)))
    return {"songs": songs}


_QUALITY_CHAIN = {
    "standard": ("standard",),
    "higher": ("higher", "standard"),
    "exhigh": ("exhigh", "higher", "standard"),
    "lossless": ("lossless", "exhigh", "standard"),
    "hires": ("hires", "lossless", "exhigh", "standard"),
}
_QUALITY_BR = {
    "standard": 128000,
    "higher": 192000,
    "exhigh": 320000,
    "lossless": 999000,
    "hires": 999000,
}


def get_stream(s, quality="exhigh"):
    q = str(quality or "exhigh").strip().lower()
    if q not in _QUALITY_CHAIN:
        q = "exhigh"
    ck = _cookie_str()
    sid = s["id"]
    # 优先使用 v1 音质等级接口(支持 standard / higher / exhigh / lossless / hires 并自动向下兼容)
    for lvl in _QUALITY_CHAIN[q]:
        try:
            j = _get(
                "https://music.163.com/api/song/enhance/player/url/v1?ids=[%s]&level=%s&encodeType=flac"
                % (sid, lvl),
                cookie=ck,
            )
            data = j.get("data") or []
            item = data[0] if data and isinstance(data[0], dict) else {}
            url = item.get("url")
            if url:
                return {
                    "url": url,
                    "headers": {"Referer": "https://music.163.com/", "User-Agent": UA},
                    "quality": item.get("level") or lvl,
                    "br": item.get("br") or 0,
                }
        except Exception:
            continue
    # 兜底经典 br 接口
    br = _QUALITY_BR.get(q, 320000)
    j = _get("https://music.163.com/api/song/enhance/player/url?ids=[%s]&br=%d"
             % (sid, br), cookie=ck)
    data = j.get("data") or []
    url = data[0].get("url") if data else None
    if not url:
        return {"error": "无版权或需要VIP"}
    return {"url": url, "headers": {"Referer": "https://music.163.com/",
                                    "User-Agent": UA}, "quality": q}


def get_lyrics(s):
    """返回 {"lyric": LRC文本, "tlyric": 翻译LRC(可选), "romalrc": 音译LRC(可选)}. 经典歌词接口, 无需登录."""
    try:
        j = _get("https://music.163.com/api/song/lyric?id=%s&lv=-1&kv=-1&tv=-1&rv=-1" % s["id"],
                 cookie=_cookie_str())
        ly = (j.get("lrc") or {}).get("lyric") or ""
        if not ly or "暂无歌词" in ly:
            return {"error": "暂无歌词"}
        out = {"lyric": ly}
        tl = (j.get("tlyric") or {}).get("lyric") or ""
        if tl.strip():
            out["tlyric"] = tl
        rl = (j.get("romalrc") or {}).get("lyric") or ""
        if rl.strip():
            out["romalrc"] = rl
        return out
    except Exception as e:
        return {"error": "获取歌词失败: %s" % e}
