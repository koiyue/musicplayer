# -*- coding: utf-8 -*-
"""哔哩哔哩音源: 搜索取视频, 播放取音频流(dash.audio). 需 WBI 签名 + buvid cookie.
纯标准库实现; 视频可含分P, 加入播放列表时按分P展开为多首."""
import base64
import contextlib
import copy
import hashlib
import html
import json
import os
import re
import secrets
import socket
import ssl
import struct
import threading
import time
import urllib.parse
import urllib.request
import zlib
from concurrent.futures import ThreadPoolExecutor

from . import secure_store, song
from .common import http_get, http_post, UA, data_dir, open_tcp

API = "https://api.bilibili.com"
EMOTE_IMAGE = re.compile(r"https://i[0-9]+\.hdslb\.com/bfs/(?:emote|garb)/[A-Za-z0-9._/-]+")
_emote_cache = (0, [])


def emote_image_url(value):
    if not isinstance(value, str) or len(value) > 300:
        return ""
    if value.startswith("//"):
        value = "https:" + value
    elif value.startswith("http://"):
        value = "https://" + value[7:]
    if not EMOTE_IMAGE.fullmatch(value) or set(urllib.parse.urlsplit(value).path.split("/")) & {".", ".."}:
        return ""
    return value


EMOTE_ID_RE = re.compile(r"^bili:([0-9]{1,12})(?::([0-9]{1,12}))?$")
_emote_by_id = {}       # emote_id -> {"id": ..., "text": ..., "image": ...}
_emote_pkg_fetched = set()


def normalize_emote_id(value):
    raw = str(value or "").strip()
    if not raw or len(raw) > 40:
        return ""
    return raw if EMOTE_ID_RE.fullmatch(raw) else ""


def _register_emote_packages(packages):
    result = []
    for package in packages or []:
        pkg_id = int(package.get("id") or 0)
        items = []
        for item in package.get("emote") or []:
            image = emote_image_url(item.get("url"))
            if not image:
                continue
            em_id = int(item.get("id") or 0)
            p_id = int(item.get("package_id") or pkg_id or 0)
            eid = ("bili:%d:%d" % (p_id, em_id)) if (p_id > 0 and em_id > 0) else (("bili:%d" % em_id) if em_id > 0 else "")
            entry = {"text": str(item.get("text") or "表情")[:80], "image": image}
            if eid:
                entry["id"] = eid
                _emote_by_id[eid] = entry
                if em_id > 0:
                    _emote_by_id.setdefault("bili:%d" % em_id, entry)
            items.append(entry)
        if items:
            result.append({"id": pkg_id, "name": str(package.get("text") or "表情包")[:40], "items": items})
    return result


def emote_packages():
    global _emote_cache
    expires, cached = _emote_cache
    if time.monotonic() < expires:
        return {"packages": cached}
    headers = _headers()
    panel = http_get(API + "/x/emote/user/panel?business=reply", headers=headers, timeout=5, attempts=1)
    packages = (panel.get("data") or {}).get("packages") if isinstance(panel, dict) else None
    if not packages:
        public = http_get(API + "/x/emote/package?business=reply&ids=1,2,3,5,6,7,8,9,10,11,12",
                          headers={"User-Agent": UA, "Referer": "https://www.bilibili.com/"},
                          timeout=5, attempts=1)
        packages = (public.get("data") or {}).get("packages") if isinstance(public, dict) else None
    if not packages:
        return {"error": "暂时无法读取哔哩哔哩表情包"}
    result = _register_emote_packages(packages)
    if not result:
        return {"error": "哔哩哔哩没有返回可用的图片表情"}
    _emote_cache = (time.monotonic() + 900, result)
    return {"packages": result}


def resolve_emotes(ids):
    """按资源 ID 列表(bili:<pkg_id>:<emote_id>)解析对应的表情图片地址(带缓存与按需回源)."""
    clean = []
    seen = set()
    for raw in (ids or []):
        eid = normalize_emote_id(raw)
        if eid and eid not in seen:
            seen.add(eid)
            clean.append(eid)
        if len(clean) >= 100:
            break
    if not clean:
        return {"emotes": {}}
    if not _emote_by_id:
        try:
            emote_packages()
        except Exception:
            pass
    missing_pkgs = []
    for eid in clean:
        if eid in _emote_by_id:
            continue
        m = EMOTE_ID_RE.fullmatch(eid)
        if m and m.group(2):
            pkg_id = m.group(1)
            if pkg_id not in _emote_pkg_fetched and pkg_id not in missing_pkgs:
                missing_pkgs.append(pkg_id)
    if missing_pkgs:
        batch = missing_pkgs[:20]
        for pid in batch:
            _emote_pkg_fetched.add(pid)
        try:
            j = http_get(
                API + "/x/emote/package?business=reply&ids=" + ",".join(batch),
                headers={"User-Agent": UA, "Referer": "https://www.bilibili.com/"},
                timeout=5, attempts=1,
            )
            pkgs = (j.get("data") or {}).get("packages") if isinstance(j, dict) else None
            if pkgs:
                _register_emote_packages(pkgs)
        except Exception:
            pass
    out = {}
    for eid in clean:
        hit = _emote_by_id.get(eid)
        if hit:
            out[eid] = hit
    return {"emotes": out}

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA_DIR = data_dir()
COOKIE_FILE = os.path.join(DATA_DIR, "bilibili_cookie.json")
MIXIN_TAB = [46, 47, 18, 2, 53, 8, 23, 32, 15, 50, 10, 31, 58, 3, 45, 35, 27, 43, 5,
             49, 33, 9, 42, 19, 29, 28, 14, 39, 12, 38, 41, 13, 37, 48, 7, 16, 24, 55,
             40, 61, 26, 17, 0, 1, 60, 51, 30, 4, 22, 25, 54, 21, 56, 59, 6, 63, 57,
             62, 11, 36, 20, 34, 44, 52]

_buvid = None
_wbi_keys = None  # (img_key, sub_key, ts)
_qr_state = None  # (qrcode_key, ts) 当前扫码会话
_CACHE_LOCK = threading.Lock()
_CID_TTL = 1800
_CID_CACHE = {}       # bvid -> (ts, pages)
_PLAY_TTL = 300
_PLAY_CACHE = {}      # key -> (ts, data)


def _cookie_fp():
    ck = _cookie_str() or ""
    return hashlib.md5(ck.encode("utf-8")).hexdigest()[:8] if ck else ""


def invalidate_stream_cache(bvid=None):
    """清理 playurl 流地址缓存; 上游 CDN 403/410 或切换账号时调用."""
    with _CACHE_LOCK:
        if bvid is None:
            _PLAY_CACHE.clear()
        else:
            target = str(bvid)
            for k in [k for k in _PLAY_CACHE if k[1] == target]:
                _PLAY_CACHE.pop(k, None)


def _cdn_rank(url):
    """给 B站 CDN 节点打分: 优先官方 upos 镜像, 避开不稳定的 mcdn/pcdn."""
    if not url:
        return -1
    host = (urllib.parse.urlsplit(url).hostname or "").lower()
    if not host:
        return -1
    if "mcdn." in host or "pcdn" in host or host.endswith(".szbdyd.com") or ".szbdyd." in host:
        return 0
    if "upos-" in host:
        return 2
    return 1


def _pick_stream_urls(item):
    """从 DASH 轨提取去重后的候选 URL, 按 CDN 稳定性排序返回 (主地址, 备用列表)."""
    raw = []
    for k in ("baseUrl", "base_url", "url"):
        v = item.get(k)
        if isinstance(v, str) and v.startswith(("http://", "https://")):
            raw.append(v)
    for k in ("backupUrl", "backup_url"):
        vals = item.get(k)
        if isinstance(vals, list):
            for v in vals:
                if isinstance(v, str) and v.startswith(("http://", "https://")):
                    raw.append(v)
    seen, uniq = set(), []
    for u in raw:
        if u not in seen:
            seen.add(u)
            uniq.append(u)
    if not uniq:
        return "", []
    ranked = sorted(enumerate(uniq), key=lambda pair: (-_cdn_rank(pair[1]), pair[0]))
    ordered = [u for _, u in ranked]
    return ordered[0], ordered[1:]


_cookie_override = threading.local()


@contextlib.contextmanager
def use_cookie(ck):
    """临时以线程局部 Cookie 覆盖本机磁盘 Cookie(仅存内存, 用于 KOOK 共享房间)."""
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
    """读取本机磁盘保存的 B 站登录 Cookie 字典(用于加密上传至 KOOK 持久房间)."""
    d = secure_store.load_json(COOKIE_FILE)
    if not isinstance(d, dict) or not d.get("SESSDATA"):
        return {}
    return {k: str(d[k]) for k in ("SESSDATA", "bili_jct", "DedeUserID", "DedeUserID__ckMd5", "sid") if d.get(k)}


def _load_cookie():
    """读取登录 Cookie 字典(SESSDATA/bili_jct/DedeUserID 等), 无则返回 {}."""
    if hasattr(_cookie_override, "value"):
        return dict(_cookie_override.value)
    d = secure_store.load_json(COOKIE_FILE)
    return d if isinstance(d, dict) else {}


def _cookie_str():
    ck = _load_cookie()
    parts = ["%s=%s" % (k, v) for k, v in ck.items() if v]
    return "; ".join(parts) if parts else None


def _save_cookie(ck):
    if not ck.get("SESSDATA"):
        return False
    keep = {k: ck[k] for k in ("SESSDATA", "bili_jct", "DedeUserID",
                               "DedeUserID__ckMd5", "sid") if ck.get(k)}
    secure_store.save_json(COOKIE_FILE, keep)
    invalidate_stream_cache()
    return True


def logout():
    try:
        if os.path.exists(COOKIE_FILE):
            os.remove(COOKIE_FILE)
        invalidate_stream_cache()
        return {"ok": True}
    except Exception as e:
        return {"error": str(e)}


def manual_cookie(raw):
    """手动粘贴 Cookie 登录(备用方案)."""
    ck = {}
    for seg in (raw or "").replace(",", ";").split(";"):
        if "=" in seg:
            k, v = seg.split("=", 1)
            k = k.strip()
            if k in ("SESSDATA", "bili_jct", "DedeUserID", "DedeUserID__ckMd5", "sid"):
                ck[k] = v.strip()
    if not ck.get("SESSDATA"):
        return {"ok": False, "error": "Cookie 中未找到 SESSDATA"}
    if not _save_cookie(ck):
        return {"ok": False, "error": "保存失败"}
    st = status()
    if not st.get("logged_in"):
        return {"ok": False, "error": "Cookie 可能无效或已过期"}
    return {"ok": True, "logged_in": True, "uname": st.get("uname", "")}


def status():
    """返回登录状态: {logged_in, uname, vip}. 未登录时 uname 为空."""
    ck = _cookie_str()
    if not ck:
        return {"logged_in": False}
    try:
        j = http_get(API + "/x/web-interface/nav",
                     headers={"Referer": "https://www.bilibili.com/",
                              "User-Agent": UA, "Cookie": ck})
        d = j.get("data") or {}
        if not d.get("isLogin"):
            return {"logged_in": False}
        vip = (d.get("vipStatus") == 1)
        return {"logged_in": True, "uname": d.get("uname", ""),
                "vip": vip, "mid": d.get("mid"), "money": d.get("money")}
    except Exception as e:
        return {"logged_in": False, "error": str(e)}


def history(limit=30, max_id=0, view_at=0, business=""):
    """观看历史(需登录): 支持游标分页(max/view_at/business), 映射为可直接播放的 song."""
    ck = _cookie_str()
    if not ck:
        return {"songs": [], "has_more": False, "cursor": {}, "error": "未登录哔哩哔哩"}
    _ensure_buvid()
    ps = min(max(1, int(limit or 30)), 30)
    params = {"ps": ps, "type": "archive"}
    try:
        max_v = int(max_id or 0)
        view_v = int(view_at or 0)
    except (TypeError, ValueError):
        max_v, view_v = 0, 0
    if max_v > 0:
        params["max"] = max_v
    if view_v > 0:
        params["view_at"] = view_v
    if business:
        params["business"] = str(business)
    try:
        j = http_get(API + "/x/web-interface/history/cursor?" + urllib.parse.urlencode(params),
                     headers=_headers())
    except Exception as e:
        return {"songs": [], "has_more": False, "cursor": {}, "error": "获取观看历史失败: %s" % e}
    data = j.get("data") or {}
    items = data.get("list") or []
    cur = data.get("cursor") or {}
    out, seen = [], set()
    for it in items:
        h = it.get("history") or {}
        bvid = h.get("bvid") or it.get("bvid") or ""
        if not bvid or bvid in seen:
            continue
        seen.add(bvid)
        cover = it.get("cover") or ""
        if not cover and it.get("covers"):
            cover = it["covers"][0]
        if cover.startswith("//"):
            cover = "https:" + cover
        biz = str(h.get("business") or "archive")
        oid = h.get("oid") or it.get("aid")
        extra = {
            "aid": oid,
            "cid": h.get("cid"),
            "page": h.get("page") or 1,
            "hist_business": biz,
            "hist_kid": ("%s_%s" % (biz, oid)) if oid else "",
            "view_at": int(it.get("view_at") or 0),
        }
        if h.get("epid"):
            extra["ep_id"] = h.get("epid")
            extra["is_bangumi"] = True
        out.append(song("bilibili", bvid, it.get("title") or "",
                        it.get("author_name") or "", "",
                        int(it.get("duration") or 0), cover, extra=extra))
    next_cursor = {
        "max": int(cur.get("max") or 0),
        "view_at": int(cur.get("view_at") or 0),
        "business": str(cur.get("business") or ""),
    }
    has_more = bool(items and next_cursor["max"] > 0 and next_cursor["view_at"] > 0)
    empty_msg = "没有更多观看历史" if (max_v > 0 or view_v > 0) else "暂无观看历史"
    return {"songs": out, "cursor": next_cursor, "has_more": has_more,
            "error": "" if out else empty_msg}


def history_shadow_status():
    """查询哔哩哔哩观看历史是否处于暂停状态(需登录)."""
    ck = _load_cookie()
    if not ck.get("SESSDATA"):
        return {"ok": False, "paused": False, "error": "请先登录哔哩哔哩"}
    _ensure_buvid()
    try:
        j = http_get(API + "/x/v2/history/shadow", headers=_headers(), timeout=8)
    except Exception as e:
        return {"ok": False, "paused": False, "error": str(e)}
    if j.get("code") != 0:
        return {"ok": False, "paused": False, "error": j.get("message") or ("查询失败(code=%s)" % j.get("code"))}
    return {"ok": True, "paused": bool(j.get("data"))}


def set_history_shadow(paused):
    """暂停或恢复哔哩哔哩观看历史记录(需登录: SESSDATA + bili_jct)."""
    ck = _load_cookie()
    if not ck.get("SESSDATA") or not ck.get("bili_jct"):
        return {"ok": False, "error": "请先登录哔哩哔哩"}
    _ensure_buvid()
    want = bool(paused)
    h = _headers()
    h["Origin"] = "https://www.bilibili.com"
    h["Referer"] = "https://www.bilibili.com/account/history"
    try:
        j = http_post(API + "/x/v2/history/shadow/set", data={
            "switch": "true" if want else "false",
            "csrf": ck["bili_jct"],
        }, headers=h)
    except Exception as e:
        return {"ok": False, "error": str(e)}
    if j.get("code") != 0:
        return {"ok": False, "error": j.get("message") or ("设置失败(code=%s)" % j.get("code"))}
    return {"ok": True, "paused": want}


def delete_history(kid="", aid=0, bvid="", business="archive"):
    """删除单条哔哩哔哩观看历史(需登录: SESSDATA + bili_jct)."""
    ck = _load_cookie()
    if not ck.get("SESSDATA") or not ck.get("bili_jct"):
        return {"ok": False, "error": "请先登录哔哩哔哩"}
    _ensure_buvid()
    k = str(kid or "").strip()
    if not k:
        oid = str(aid or "").strip()
        if not oid and bvid:
            try:
                vj = http_get(API + "/x/web-interface/view?bvid=" + urllib.parse.quote(str(bvid)),
                              headers=_headers(), timeout=6)
                oid = str(((vj.get("data") or {}).get("aid")) or "")
            except Exception:
                oid = ""
        if oid:
            k = "%s_%s" % (str(business or "archive").strip() or "archive", oid)
    if not k:
        return {"ok": False, "error": "无法识别该历史记录项"}
    h = _headers()
    h["Origin"] = "https://www.bilibili.com"
    h["Referer"] = "https://www.bilibili.com/account/history"
    try:
        j = http_post(API + "/x/v2/history/delete", data={
            "kid": k,
            "csrf": ck["bili_jct"],
        }, headers=h)
    except Exception as e:
        return {"ok": False, "error": str(e)}
    if j.get("code") != 0:
        return {"ok": False, "error": j.get("message") or ("删除失败(code=%s)" % j.get("code"))}
    return {"ok": True, "kid": k}


def clear_history():
    """清空全部哔哩哔哩观看历史(需登录: SESSDATA + bili_jct)."""
    ck = _load_cookie()
    if not ck.get("SESSDATA") or not ck.get("bili_jct"):
        return {"ok": False, "error": "请先登录哔哩哔哩"}
    _ensure_buvid()
    h = _headers()
    h["Origin"] = "https://www.bilibili.com"
    h["Referer"] = "https://www.bilibili.com/account/history"
    try:
        j = http_post(API + "/x/v2/history/clear", data={
            "csrf": ck["bili_jct"],
        }, headers=h)
    except Exception as e:
        return {"ok": False, "error": str(e)}
    if j.get("code") != 0:
        return {"ok": False, "error": j.get("message") or ("清空失败(code=%s)" % j.get("code"))}
    return {"ok": True}


def new_qr():
    """生成登录二维码: 返回 (png_bytes, 网页url). 官方接口直接返回图片."""
    global _qr_state
    j = http_get("https://passport.bilibili.com/x/passport-login/web/qrcode/generate",
                 headers={"Referer": "https://www.bilibili.com/", "User-Agent": UA})
    d = j.get("data") or {}
    url, key = d.get("url"), d.get("qrcode_key")
    if not url or not key:
        raise RuntimeError("获取二维码失败: " + json.dumps(j, ensure_ascii=False))
    _qr_state = (key, time.time())
    png = None
    for tpl in ("https://quickchart.io/qr?size=240&text=%s",
                "https://api.qrserver.com/v1/create-qr-code/?size=240x240&data=%s"):
        try:
            png = http_get(tpl % urllib.parse.quote(url, safe=""), raw=True, timeout=15)
            if png and png[:4] == b"\x89PNG":
                break
            png = None
        except Exception:
            png = None
    return png, url


def poll_qr():
    """轮询扫码状态. 返回 {code, message} 或登录成功后 {logged_in, uname}."""
    if not _qr_state:
        return {"code": -1, "message": "请先生成二维码"}
    key, ts = _qr_state
    if time.time() - ts > 180:
        return {"code": 86038, "message": "二维码已过期"}
    # 必须在同一次 poll 响应中读取 JSON 状态与 Set-Cookie。
    # 二维码确认后该 poll 凭证可能立即失效；再请求一次会丢失登录 Cookie。
    url = "https://passport.bilibili.com/x/passport-login/web/qrcode/poll?qrcode_key=" + key
    req = urllib.request.Request(
        url, headers={"Referer": "https://www.bilibili.com/", "User-Agent": UA})
    try:
        with urllib.request.urlopen(req, timeout=12) as resp:
            payload = resp.read().decode("utf-8", "replace")
            j = json.loads(payload)
            set_cookies = resp.headers.get_all("Set-Cookie") or []
    except Exception as e:
        return {"code": -1, "message": str(e)}

    d = j.get("data") or {}
    code = d.get("code")
    if code == 0:
        ck = {}
        for line in set_cookies:
            seg = line.split(";", 1)[0]
            if "=" in seg:
                k, v = seg.split("=", 1)
                if k.strip() in ("SESSDATA", "bili_jct", "DedeUserID",
                                 "DedeUserID__ckMd5", "sid"):
                    ck[k.strip()] = v.strip()
        if _save_cookie(ck):
            st = status()
            return {"code": 0, "logged_in": True, "uname": st.get("uname", "")}
        return {"code": 0, "logged_in": False, "message": "登录确认成功，但响应未包含有效 Cookie"}
    return {"code": code, "message": d.get("message") or ""}


def _headers():
    h = {"Referer": "https://www.bilibili.com/", "User-Agent": UA}
    cookies = []
    if _buvid:
        cookies.append("buvid3=%s" % _buvid)
    ck = _cookie_str()
    if ck:
        cookies.append(ck)
    if cookies:
        h["Cookie"] = "; ".join(cookies)
    return h


def _ensure_buvid():
    global _buvid
    if _buvid:
        return
    try:
        req = urllib.request.Request("https://www.bilibili.com/",
                                     headers={"User-Agent": UA})
        with urllib.request.urlopen(req, timeout=10) as resp:
            for line in (resp.headers.get_all("Set-Cookie") or []):
                m = re.match(r"(buvid3=[^;]+)", line)
                if m:
                    _buvid = m.group(1).split("=", 1)[1]
                    return
    except Exception:
        pass
    # 兜底: 用 spi 接口取 buvid
    try:
        j = http_get(API + "/x/frontend/finger/spi", headers={"User-Agent": UA})
        _buvid = ((j.get("data") or {}).get("b_3")) or ""
    except Exception:
        _buvid = ""


def _get_wbi_keys():
    """从 nav 接口取 img_key/sub_key(缓存 10 分钟)."""
    global _wbi_keys
    now = time.time()
    if _wbi_keys and now - _wbi_keys[2] < 600:
        return _wbi_keys[0], _wbi_keys[1]
    j = http_get(API + "/x/web-interface/nav", headers=_headers())
    wbi = (j.get("data") or {}).get("wbi_img") or {}
    img = wbi.get("img_url", "").rsplit("/", 1)[-1].split(".")[0]
    sub = wbi.get("sub_url", "").rsplit("/", 1)[-1].split(".")[0]
    if not re.fullmatch(r"[0-9a-fA-F]{32}", img) or not re.fullmatch(r"[0-9a-fA-F]{32}", sub):
        raise RuntimeError("B站签名密钥获取失败，请稍后重试")
    _wbi_keys = (img, sub, time.time())
    return img, sub


def _mixin_key(img, sub):
    raw = img + sub
    return "".join(raw[i] for i in MIXIN_TAB)[:32]


def _wbi_sign(params):
    """对参数字典做 WBI 签名, 返回带 wts/w_rid 的 query 串."""
    img, sub = _get_wbi_keys()
    key = _mixin_key(img, sub)
    p = dict(params)
    p["wts"] = int(time.time())
    q = "&".join("%s=%s" % (k, urllib.parse.quote(str(p[k]), safe=""))
                 for k in sorted(p))
    w_rid = hashlib.md5((q + key).encode("utf-8")).hexdigest()
    return q + "&w_rid=" + w_rid


def _parse_dur(sec):
    return int(sec) if isinstance(sec, (int, float)) else 0


def search(keyword, limit=30, page=1):
    page = max(1, int(page))
    _ensure_buvid()
    params = {"search_type": "video", "keyword": keyword, "page": page,
              "page_size": min(limit, 32)}

    def _fetch_videos():
        url = API + "/x/web-interface/wbi/search/type?" + _wbi_sign(params)
        return http_get(url, headers=_headers())

    def _fetch_bangumi():
        try:
            return search_bangumi(keyword, page=1)
        except Exception:
            return {"seasons": [], "pages": 0}

    def _fetch_live():
        try:
            return live_search(keyword, page=1)
        except Exception:
            return {"rooms": []}

    # 第 1 页并发聚合普通视频、番剧与直播搜索, 零额外串行耗时
    if page == 1 and str(keyword or "").strip():
        with ThreadPoolExecutor(max_workers=3) as pool:
            f_vid = pool.submit(_fetch_videos)
            f_bg = pool.submit(_fetch_bangumi)
            f_live = pool.submit(_fetch_live)
            j = f_vid.result()
            bg = f_bg.result()
            lv = f_live.result()
    else:
        j = _fetch_videos()
        bg = {"seasons": [], "pages": 0}
        lv = {"rooms": []}

    data = j.get("data") or {}
    out = []
    for r in data.get("result") or []:
        bvid = r.get("bvid")
        if not bvid:
            continue
        title = re.sub(r"<[^>]+>", "", r.get("title") or "")
        duration = _parse_dur(r.get("duration"))
        # duration 可能是 "03:45" 形式
        if isinstance(r.get("duration"), str) and ":" in r.get("duration"):
            parts = r["duration"].split(":")
            duration = sum(int(x) * (60 ** (len(parts) - 1 - i))
                           for i, x in enumerate(parts) if x.isdigit())
        out.append(song("bilibili", bvid, title, r.get("author", ""),
                        "", duration,
                        "https:" + r.get("pic", "") if r.get("pic", "").startswith("//")
                        else r.get("pic", ""),
                        extra={"aid": r.get("aid")}))
    total = data.get("totalcount") or data.get("numResults") or None
    total = int(total) if total else None
    ps = min(limit, 32)
    has_more = (page * ps < total) if total else (len(out) >= ps)
    return {
        "songs": out,
        "seasons": bg.get("seasons") or [],
        "bangumi_pages": int(bg.get("pages") or 0),
        "live_rooms": (lv.get("rooms") or [])[:8],
        "page": page,
        "total": total,
        "page_size": ps,
        "has_more": has_more,
    }


def _cid(bvid):
    key = str(bvid or "")
    now = time.monotonic()
    with _CACHE_LOCK:
        rec = _CID_CACHE.get(key)
        if rec and now - rec[0] < _CID_TTL:
            return copy.deepcopy(rec[1])
    j = http_get(API + "/x/player/pagelist?bvid=%s" % bvid, headers=_headers())
    pages = j.get("data") or []
    if pages and key:
        with _CACHE_LOCK:
            if len(_CID_CACHE) >= 256:
                oldest = min(_CID_CACHE.items(), key=lambda kv: kv[1][0])[0]
                _CID_CACHE.pop(oldest, None)
            _CID_CACHE[key] = (now, copy.deepcopy(pages))
    return pages


def _bangumi_result(path, params, signed=False):
    query = _wbi_sign(params) if signed else urllib.parse.urlencode(params)
    response = http_get(API + path + "?" + query, headers=_headers())
    if response.get("code") != 0:
        raise ValueError(response.get("message") or response.get("error") or "B站番剧接口暂时不可用")
    return response.get("result") or response.get("data") or {}


def bangumi_list(page=1, pagesize=20):
    """热门番剧索引列表(按追番/热度排序, 支持分页)."""
    _ensure_buvid()
    page = max(1, min(int(page or 1), 100))
    ps = max(1, min(int(pagesize or 20), 30))
    params = {
        "st": 1, "order": 3, "season_version": -1, "spoken_language_type": -1,
        "area": -1, "is_finish": -1, "copyright": -1, "season_status": -1,
        "season_month": -1, "year": -1, "style_id": -1, "sort": 0,
        "page": page, "season_type": 1, "pagesize": ps, "type": 1,
    }
    data = _bangumi_result("/pgc/season/index/result", params)
    seasons = []
    for item in data.get("list") or []:
        season_id = item.get("season_id")
        if not season_id:
            continue
        cover = _norm_img(item.get("cover"))
        seasons.append({
            "id": season_id,
            "title": html.unescape(str(item.get("title") or "番剧")),
            "cover": cover,
            "progress": item.get("index_show") or item.get("order") or "",
            "badge": item.get("badge") or "",
        })
    total = int(data.get("total") or 0)
    pages = max(1, (total + ps - 1) // ps) if total else (page + (1 if data.get("has_next") else 0))
    return {"seasons": seasons, "page": page, "pages": pages, "has_more": bool(data.get("has_next"))}


def search_bangumi(keyword, page=1):
    keyword = keyword.strip()[:100]
    if not keyword:
        return {"seasons": [], "pages": 0}
    _ensure_buvid()
    data = _bangumi_result("/x/web-interface/wbi/search/type", {
        "search_type": "media_bangumi", "keyword": keyword, "page": page}, signed=True)
    seasons = []
    for item in data.get("result") or []:
        season_id = item.get("season_id")
        if not season_id:
            continue
        seasons.append({"id": season_id, "title": html.unescape(re.sub(r"<[^>]+>", "", item.get("title") or "")),
                        "cover": _norm_img(item.get("cover")), "progress": item.get("index_show") or ""})
    return {"seasons": seasons, "pages": int(data.get("numPages") or 0)}


def bangumi_episodes(season_id=None, ep_id=None):
    params = {}
    if season_id:
        params["season_id"] = int(season_id)
    elif ep_id:
        params["ep_id"] = int(ep_id)
    else:
        raise ValueError("番剧编号无效")
    season = _bangumi_result("/pgc/view/web/season", params)
    sid = int(season.get("season_id") or season_id or 0)
    name = season.get("title") or season.get("season_title") or "番剧"
    cover = _norm_img(season.get("cover"))
    rating = season.get("rating") or {}
    stat = season.get("stat") or {}
    new_ep = season.get("new_ep") or {}
    publish = season.get("publish") or {}
    user_prog = ((season.get("user_status") or {}).get("progress") or {})
    areas = [str(a.get("name") or "").strip() for a in (season.get("areas") or [])
             if isinstance(a, dict) and a.get("name")]
    styles = [str(x).strip() for x in (season.get("styles") or []) if str(x).strip()]
    episodes = []
    for episode in season.get("episodes") or []:
        episode_id, cid = episode.get("id"), episode.get("cid")
        if not episode_id or not cid:
            continue
        label = str(episode.get("title") or "").strip()
        if label.isdigit():
            label = "第%s话" % label
        long_title = str(episode.get("long_title") or "").strip()
        title = " · ".join(filter(None, (label, long_title))) or name
        badge = str(episode.get("badge") or "").strip()
        ep_cover = _norm_img(episode.get("cover") or cover)
        episodes.append(song("bilibili", episode.get("bvid") or "ep%s" % episode_id, title,
                             name, "", _parse_dur(episode.get("duration")) // 1000,
                             ep_cover,
                             extra={
                                 "cid": cid,
                                 "aid": episode.get("aid"),
                                 "ep_id": episode_id,
                                 "season_id": sid,
                                 "is_bangumi": True,
                                 "ep_label": label or title,
                                 "ep_long_title": long_title,
                                 "badge": badge,
                                 "season_title": name,
                                 "season_cover": cover,
                             }))
    season_info = {
        "season_id": sid,
        "title": name,
        "cover": cover,
        "evaluate": str(season.get("evaluate") or "").strip(),
        "score": rating.get("score"),
        "score_count": int(rating.get("count") or 0),
        "status": str(new_ep.get("desc") or "").strip(),
        "pub_time": str(publish.get("pub_time_show") or "").strip(),
        "styles": styles,
        "areas": areas,
        "actors": str(season.get("actors") or "").strip(),
        "staff": str(season.get("staff") or "").strip(),
        "views": int(stat.get("views") or 0),
        "favorites": int(stat.get("favorites") or 0),
        "coins": int(stat.get("coins") or 0),
        "danmakus": int(stat.get("danmakus") or 0),
        "last_ep_id": int(user_prog.get("last_ep_id") or 0),
        "last_time": int(user_prog.get("last_time") or 0),
        "total": len(episodes),
    }
    return {"title": name, "season": season_info, "songs": episodes}


def _play_data(params, extra):
    ep_id = str((extra or {}).get("ep_id") or "")
    cache_key = (
        _cookie_fp(),
        str(params.get("bvid") or ""),
        str(params.get("cid") or ""),
        ep_id,
        str(params.get("qn") or ""),
        str(params.get("fnval") or ""),
        str(params.get("fourk") or ""),
        str(params.get("platform") or ""),
    )
    now = time.monotonic()
    with _CACHE_LOCK:
        rec = _PLAY_CACHE.get(cache_key)
        if rec and now - rec[0] < _PLAY_TTL:
            return rec[1]
    if ep_id:
        data = _bangumi_result("/pgc/player/web/playurl", dict(params, ep_id=extra["ep_id"]))
    else:
        result = http_get(API + "/x/player/wbi/playurl?" + _wbi_sign(params), headers=_headers())
        data = result.get("data") or {}
    if isinstance(data, dict) and (data.get("dash") or data.get("durl")):
        with _CACHE_LOCK:
            if len(_PLAY_CACHE) >= 128:
                oldest = min(_PLAY_CACHE.items(), key=lambda kv: kv[1][0])[0]
                _PLAY_CACHE.pop(oldest, None)
            _PLAY_CACHE[cache_key] = (now, data)
    return data


def get_subtitles(bvid, cid=None):
    """视频字幕: player/wbi/v2 的 subtitle.subtitles(含 AI 字幕), 优先 ai-* 轨.
    返回 {lines:[{t,text}], ai} 或 {error}. 时间单位秒, 与 audio.currentTime 对齐."""
    if not bvid:
        return {"error": "缺少视频参数"}
    if not cid:
        try:
            pages = _cid(bvid)
            cid = (pages[0] or {}).get("cid") if pages else None
        except Exception as e:
            return {"error": "获取分P信息失败: %s" % e}
    if not cid:
        return {"error": "该视频无法解析 cid"}
    try:
        url = API + "/x/player/wbi/v2?" + _wbi_sign({"bvid": bvid, "cid": cid})
        j = http_get(url, headers=_headers())
    except Exception as e:
        return {"error": "获取字幕列表失败: %s" % e}
    subs = ((j.get("data") or {}).get("subtitle") or {}).get("subtitles") or []
    if not subs:
        return {"lines": [], "ai": False}
    pick = None
    for s in subs:
        if (s.get("lan") or "").lower().startswith("ai"):
            pick = s
            break
    pick = pick or subs[0]
    u = pick.get("subtitle_url") or ""
    if not u:
        return {"lines": [], "ai": False}
    if u.startswith("//"):
        u = "https:" + u
    try:
        body = http_get(u, headers=_headers())
    except Exception as e:
        return {"error": "下载字幕内容失败: %s" % e}
    if isinstance(body, dict):
        # AI 字幕格式: {font_size..., body: [{content, from, to}]}
        body = body.get("body") or []
    if not isinstance(body, list):
        return {"error": "下载字幕内容失败: 响应格式异常"}
    lines = []
    for b in body or []:
        text = str(b.get("content") or "").strip()
        if text:
            try:
                t = float(b.get("from") or 0)
            except Exception:
                t = 0.0
            lines.append({"t": t, "text": text})
    return {"lines": lines, "ai": (pick.get("lan") or "").lower().startswith("ai")}


def _to_song(r):
    """将推荐/热门/相关推荐/短视频接口的条目转为 song (extra 带播放/弹幕/点赞/UP头像/发布时间/cid)."""
    if not isinstance(r, dict):
        return None
    bvid = r.get("bvid")
    if not bvid:
        return None
    title = re.sub(r"<[^>]+>", "", r.get("title") or "")
    owner = r.get("owner") or {}
    stat = r.get("stat") or {}
    cover = r.get("pic") or ""
    if cover.startswith("//"):
        cover = "https:" + cover
    extra = {
        "aid": r.get("aid") or r.get("id") or stat.get("aid"),
        "view": int(stat.get("view") or 0),
        "danmaku": int(stat.get("danmaku") or 0),
        "like": int(stat.get("like") or 0),
    }
    if owner.get("mid"):
        extra["mid"] = owner.get("mid")
    face = _norm_img(owner.get("face"))
    if face:
        extra["up_face"] = face
    pubdate = int(r.get("pubdate") or 0)
    if pubdate > 0:
        extra["pubdate"] = pubdate
    if r.get("cid"):
        extra["cid"] = r.get("cid")
    return song("bilibili", bvid, title, owner.get("name", ""),
                "", _parse_dur(r.get("duration")), cover, extra=extra)


_SHORT_RIDS = (138, 21, 160, 217, 1, 3, 129, 119)
_HOT_SEARCH_CACHE = (0.0, [])
_DISCOVER_CACHE = (0.0, [])


def hot_search(limit=20, force=False):
    """获取 B站热搜词列表(5 分钟缓存, force=True 强制刷新)."""
    global _HOT_SEARCH_CACHE
    limit = max(1, min(int(limit or 20), 30))
    now = time.monotonic()
    if not force:
        with _CACHE_LOCK:
            exp, cached = _HOT_SEARCH_CACHE
        if now < exp and cached:
            return {"items": cached[:limit]}
    _ensure_buvid()
    raw = []
    try:
        j = http_get(API + "/x/web-interface/wbi/search/square?" + _wbi_sign({"limit": 20}),
                     headers=_headers(), timeout=6, attempts=1)
        raw = ((j.get("data") or {}).get("trending") or {}).get("list") or []
    except Exception:
        raw = []
    if not raw:
        try:
            j = http_get("https://s.search.bilibili.com/main/hotword",
                         headers=_headers(), timeout=6, attempts=1)
            raw = j.get("list") or []
        except Exception:
            raw = []
    items, seen = [], set()
    for it in raw:
        if not isinstance(it, dict):
            continue
        kw = str(it.get("keyword") or it.get("show_name") or "").strip()
        if not kw or kw in seen:
            continue
        seen.add(kw)
        show = str(it.get("show_name") or kw).strip()
        wt = int(it.get("word_type") or 0) if str(it.get("word_type") or "").isdigit() else 0
        tag = "热" if wt == 4 else ("新" if wt == 5 else "")
        items.append({"keyword": kw, "show_name": show, "tag": tag})
    if items:
        with _CACHE_LOCK:
            _HOT_SEARCH_CACHE = (now + 300.0, items)
    return {"items": items[:limit]}


def search_discover(limit=12, force=False):
    """获取 B站「搜索发现」(猜你想搜, 3 分钟缓存, force=True 换一批)."""
    global _DISCOVER_CACHE
    limit = max(1, min(int(limit or 12), 20))
    now = time.monotonic()
    if not force:
        with _CACHE_LOCK:
            exp, cached = _DISCOVER_CACHE
        if now < exp and cached:
            return {"items": cached[:limit]}
    _ensure_buvid()
    raw = []
    try:
        j = http_get(
            "https://app.bilibili.com/x/v2/search/square"
            "?build=7800300&mobi_app=android&platform=android&limit=20",
            headers=_headers(), timeout=6, attempts=1)
        for blk in (j.get("data") or []):
            if isinstance(blk, dict) and blk.get("type") == "recommend":
                raw = (blk.get("data") or {}).get("list") or []
                break
    except Exception:
        raw = []
    items, seen = [], set()
    for it in raw:
        if not isinstance(it, dict):
            continue
        kw = str(it.get("keyword") or it.get("show_name") or it.get("title") or "").strip()
        if not kw or kw in seen:
            continue
        seen.add(kw)
        show = str(it.get("show_name") or it.get("title") or kw).strip()
        items.append({"keyword": kw, "show_name": show})
    if items:
        with _CACHE_LOCK:
            _DISCOVER_CACHE = (now + 180.0, items)
    return {"items": items[:limit]}


def _fetch_personalized_items(ps=20, fresh_idx=1, timeout=6):
    """拉取 B站真正的首页个性推荐流 (WBI 签名, 带登录态 Cookie 时按账号偏好推荐)."""
    idx = max(1, int(fresh_idx))
    size = min(max(12, int(ps)), 30)
    params = {
        "y_num": 4,
        "fresh_type": 4,
        "feed_version": "V8",
        "fresh_idx_1h": idx,
        "fetch_row": 1 + (idx - 1) * 4,
        "fresh_idx": idx,
        "brush": idx,
        "homepage_ver": 1,
        "ps": size,
        "web_location": 1430650,
    }
    items = []
    try:
        j = http_get(API + "/x/web-interface/wbi/index/top/feed/rcmd?" + _wbi_sign(params),
                     headers=_headers(), timeout=timeout, attempts=1)
        items = (j.get("data") or {}).get("item") or []
    except Exception:
        items = []
    if not items:
        try:
            j = http_get(API + "/x/web-interface/index/top/rcmd?fresh_type=3&version=1&ps=%d&fresh_idx=%d"
                         % (size, idx), headers=_headers(), timeout=timeout, attempts=1)
            items = (j.get("data") or {}).get("item") or []
        except Exception:
            items = []
    out = []
    for r in items:
        if not isinstance(r, dict) or not r.get("bvid"):
            continue
        goto = r.get("goto")
        if goto and goto not in ("av", "video"):
            continue
        out.append(r)
    return out


def _fetch_short_items(limit=20, pn=1):
    """并发拉取 B站短视频流(严格限定 < 120s): 1 轮并发(个性推荐 + 2 个短片高产分区), 显著降低加载耗时."""
    pn = max(1, int(pn))
    out, seen = [], set()

    def _collect(raw_items):
        for r in raw_items:
            bvid = r.get("bvid") if isinstance(r, dict) else None
            if not bvid or bvid in seen:
                continue
            dur = _parse_dur(r.get("duration"))
            # 严格限定小于 120 秒
            if dur <= 0 or dur >= 120:
                continue
            s = _to_song(r)
            if s:
                seen.add(bvid)
                out.append(s)
                if len(out) >= limit:
                    return True
        return False

    def _region_batch(rid, reg_pn):
        try:
            j = http_get(API + "/x/web-interface/dynamic/region?rid=%d&ps=50&pn=%d"
                         % (rid, reg_pn), headers=_headers(), timeout=6, attempts=1)
            return (j.get("data") or {}).get("archives") or []
        except Exception:
            return []

    rid1 = _SHORT_RIDS[((pn - 1) * 2) % len(_SHORT_RIDS)]
    rid2 = _SHORT_RIDS[((pn - 1) * 2 + 1) % len(_SHORT_RIDS)]
    reg_pn = ((pn - 1) * 2 // len(_SHORT_RIDS)) + 1

    # 三路并发拉取, 单轮 RTT 内同时拿到个性化短片与两路高产分区短片
    with ThreadPoolExecutor(max_workers=3) as pool:
        f_rcmd = pool.submit(_fetch_personalized_items, 30, pn, 6)
        f_r1 = pool.submit(_region_batch, rid1, reg_pn)
        f_r2 = pool.submit(_region_batch, rid2, reg_pn)
        batches = []
        for fut in (f_rcmd, f_r1, f_r2):
            try:
                batches.append(fut.result())
            except Exception:
                batches.append([])

    for batch in batches:
        if _collect(batch):
            return out

    # 极少情况(< 8 条)才兜底补拉一页热门短片
    if len(out) < min(limit, 8):
        try:
            j = http_get(API + "/x/web-interface/popular?ps=50&pn=%d" % pn,
                         headers=_headers(), timeout=6, attempts=1)
            _collect((j.get("data") or {}).get("list") or [])
        except Exception:
            pass
    return out


def recommend(bvid=None, limit=30, pn=1, mode=None, topid=None, albumid=None):
    """bvid 非空 -> 相关推荐; 否则按 mode 返回:
    - feed(默认)/rcmd: B站首页个性推荐
    - hot: 热门视频(pn 分页)
    - short: 短视频流(严格 <120s, 三路并发加速)
    """
    _ensure_buvid()
    pn = max(1, int(pn or 1))
    limit = max(1, min(int(limit or 20), 50))
    out = []
    nm = False
    mode_norm = (mode or "feed").strip().lower()
    try:
        if bvid:
            j = http_get(API + "/x/web-interface/archive/related?bvid=%s" % bvid,
                         headers=_headers())
            for r in (j.get("data") or []):
                s = _to_song(r)
                if s:
                    out.append(s)
                if len(out) >= limit:
                    break
            return {"songs": out, "no_more": False}

        if mode_norm == "hot":
            j = http_get(API + "/x/web-interface/popular?ps=%d&pn=%d"
                         % (min(limit, 20), pn), headers=_headers())
            d = j.get("data") or {}
            for r in (d.get("list") or []):
                s = _to_song(r)
                if s:
                    out.append(s)
                if len(out) >= limit:
                    break
            nm = bool(d.get("no_more")) if isinstance(d, dict) else False
            return {"songs": out, "no_more": nm, "mode": "hot"}

        if mode_norm == "short":
            out = _fetch_short_items(limit=limit, pn=pn)
            return {"songs": out, "no_more": False, "mode": "short"}

        # 默认: 个性推荐 (feed)
        seen = set()
        for step in range(2):
            raw = _fetch_personalized_items(ps=min(max(limit, 16), 30),
                                            fresh_idx=(pn - 1) * 2 + step + 1)
            for r in raw:
                b = r.get("bvid")
                if not b or b in seen:
                    continue
                s = _to_song(r)
                if s:
                    seen.add(b)
                    out.append(s)
                if len(out) >= limit:
                    break
            if len(out) >= min(limit, 14):
                break
        return {"songs": out, "no_more": False, "mode": "feed"}
    except Exception as e:
        return {"songs": [], "error": str(e), "mode": mode_norm}


def get_playlist(ref):
    """ref = bvid, 返回该视频的分P列表; 若为单P但属于视频合集(ugc_season), 返回合集选集."""
    _ensure_buvid()
    pages = _cid(ref)
    out = []
    for i, p in enumerate(pages):
        out.append(song("bilibili", ref, p.get("part") or ("P%d" % (i + 1)),
                        "", "", _parse_dur(p.get("duration")), "",
                        extra={"cid": p.get("cid"), "aid": p.get("aid"), "page": i + 1}))
    if len(out) > 1:
        return {"kind": "parts", "title": "分P选集", "songs": out}
    # 单P视频检查是否属于合集(ugc_season)
    try:
        d = _view_data({"id": ref})
        ugc = d.get("ugc_season") if isinstance(d, dict) else None
        if isinstance(ugc, dict):
            owner_name = str(((d.get("owner") or {}).get("name")) or "")
            up_mid = str(((d.get("owner") or {}).get("mid")) or "")
            season_title = str(ugc.get("title") or "合集").strip()
            ep_out = []
            seen_bv = set()
            for sec in (ugc.get("sections") or []):
                for ep in (sec.get("episodes") or []):
                    bv = str(ep.get("bvid") or "").strip()
                    if not bv or bv in seen_bv:
                        continue
                    seen_bv.add(bv)
                    arc = ep.get("arc") or {}
                    ep_title = str(ep.get("title") or arc.get("title") or bv).strip()
                    ep_cover = _norm_img(arc.get("pic") or ugc.get("cover"))
                    ep_dur = int(arc.get("duration") or (ep.get("page") or {}).get("duration") or 0)
                    ep_extra = {
                        "cid": ep.get("cid") or (ep.get("page") or {}).get("cid"),
                        "aid": ep.get("aid") or arc.get("aid"),
                        "ugc_season": True,
                        "season_title": season_title,
                    }
                    if up_mid:
                        ep_extra["mid"] = up_mid
                    ep_out.append(song("bilibili", bv, ep_title, owner_name,
                                       "", ep_dur, ep_cover, extra=ep_extra))
            if len(ep_out) > 1:
                return {"kind": "ugc_season", "title": season_title, "songs": ep_out}
    except Exception:
        pass
    return {"kind": "parts", "title": "分P选集", "songs": out}


def _durl_info(durl, with_sizes=False, with_meta=False, codec="avc"):
    """把 playurl 的旧版 durl 分片整理成统一取流结构; 无可用地址返回 None."""
    parts = [d for d in (durl or []) if isinstance(d, dict) and d.get("url")]
    if not parts:
        return None
    urls = []
    first_backups = []
    for idx, d in enumerate(parts):
        u, backups = _pick_stream_urls(d)
        urls.append(u or d["url"])
        if idx == 0:
            first_backups = backups
    sizes = []
    for d in parts:
        try:
            sizes.append(int(d.get("size") or 0))
        except (TypeError, ValueError):
            sizes.append(0)
    out = {"url": urls[0], "segments": urls, "backup_urls": first_backups,
           "headers": {"Referer": "https://www.bilibili.com/", "User-Agent": UA}}
    if with_sizes:
        out["segment_sizes"] = sizes
    if with_meta:
        ext = os.path.splitext(urllib.parse.urlparse(urls[0]).path)[1].lower()
        out["codec"] = codec
        out["container"] = "flv" if ext == ".flv" else "mp4"
    return out


def get_stream(s):
    _ensure_buvid()
    bvid = s["id"]
    extra = s.get("extra") or {}
    cid = extra.get("cid")
    if not cid:
        pages = _cid(bvid)
        if not pages:
            return {"error": "无法解析视频分P"}
        cid = pages[0].get("cid")
        extra["cid"] = cid
    params = {"bvid": bvid, "cid": cid, "fnval": 16, "fourk": 1}
    data = _play_data(params, extra)
    dash = data.get("dash") or {}
    audios = dash.get("audio") or []
    if not audios:
        info = _durl_info(data.get("durl"), with_sizes=True)
        if info:
            return info
        return {"error": "无可用音频流(可能大会员专属)"}
    # 选码率最高的音频, 并优先稳定非 mcdn 节点
    best = max(audios, key=lambda a: a.get("bandwidth", 0))
    u, backups = _pick_stream_urls(best)
    return {"url": u or best.get("baseUrl") or best.get("base_url"),
            "backup_urls": backups,
            "headers": {"Referer": "https://www.bilibili.com/", "User-Agent": UA}}


def get_danmaku(s):
    """拉取视频弹幕(XML), 解析为 [{time, mode, color, size, text}]. 无需登录."""
    _ensure_buvid()
    bvid = s["id"]
    extra = s.get("extra") or {}
    cid = extra.get("cid")
    if not cid:
        pages = _cid(bvid)
        if not pages:
            return {"danmaku": []}
        cid = pages[0].get("cid")
    try:
        raw = http_get("https://comment.bilibili.com/%s.xml" % cid,
                       headers=_headers(), raw=True, timeout=15)
    except Exception:
        return {"danmaku": []}
    if not raw:
        return {"danmaku": []}
    # comment.bilibili.com 常返回 deflate/gzip 压缩
    if raw[:1] != b"<":
        import zlib
        for wb in (zlib.MAX_WBITS | 16, -zlib.MAX_WBITS, zlib.MAX_WBITS):
            try:
                raw = zlib.decompress(raw, wb)
                break
            except Exception:
                continue
    try:
        if isinstance(raw, bytes):
            raw = raw.decode("utf-8", "ignore")
    except Exception:
        return {"danmaku": []}
    out = []
    for m in re.finditer(r'<d p="([^"]*)">((?:(?!</d>).)*)</d>', raw):
        parts = (m.group(1) or "").split(",")
        try:
            t = float(parts[0])
            mode = int(parts[1]) if len(parts) > 1 else 1
            size = int(parts[2]) if len(parts) > 2 else 25
            color = int(parts[3]) if len(parts) > 3 else 16777215
        except Exception:
            continue
        text = (m.group(2) or "").replace("&amp;", "&").replace("&lt;", "<").replace("&gt;", ">")
        if text:
            out.append({"time": round(t, 2), "mode": mode, "size": size,
                        "color": color, "text": text})
    out.sort(key=lambda d: d["time"])
    return {"danmaku": out}


def send_danmaku(s, text, mode=1, color=16777215, fontsize=25, progress=0.0, length=0):
    """发送弹幕(需登录: SESSDATA + bili_jct). progress 为视频时间点(秒)."""
    ck = _load_cookie()
    if not ck.get("SESSDATA") or not ck.get("bili_jct"):
        return {"ok": False, "error": "请先登录B站账号"}
    text = (text or "").strip()[:100]
    if not text:
        return {"ok": False, "error": "弹幕内容不能为空"}
    _ensure_buvid()
    bvid = s["id"]
    extra = s.get("extra") or {}
    cid = extra.get("cid")
    if not cid:
        pages = _cid(bvid)
        if not pages:
            return {"ok": False, "error": "无法解析视频分P"}
        cid = pages[0].get("cid")
    sig = hashlib.md5(("1c11824d06a718b9b2203f0ff6da4a1d" + text).encode("utf-8")).hexdigest()
    data = {
        "oid": cid, "bvid": bvid, "msg": text,
        "progress": int(float(progress or 0) * 1000),
        "mode": int(mode), "fontsize": int(fontsize), "color": int(color),
        "bottom": "", "top": "", "pool": 0, "type": 1,
        "length": int(float(length or 0)),
        "signature": sig, "csrf": ck["bili_jct"],
    }
    try:
        j = http_post(API + "/x/v2/dm/post", data=data, headers={
            "Referer": "https://www.bilibili.com/", "User-Agent": UA,
            "Cookie": _cookie_str()})
    except Exception as e:
        return {"ok": False, "error": str(e)}
    if j.get("code") == 0:
        return {"ok": True}
    return {"ok": False, "error": j.get("message") or ("code=" + str(j.get("code")))}


# ---------------- 点赞 / 投币 / 评论区 ----------------
def _norm_img(url):
    u = str(url or "").strip()
    if u.startswith("//"):
        return "https:" + u
    if u.startswith("http://"):
        return "https://" + u[7:]
    return u


def _view_data(s):
    """获取视频完整 view data 字典."""
    _ensure_buvid()
    bvid = str((s or {}).get("id") or "").strip()
    if not bvid:
        return {}
    try:
        j = http_get(API + "/x/web-interface/view?bvid=" + urllib.parse.quote(bvid), headers=_headers())
    except Exception:
        return {}
    return j.get("data") or {}


def _view_info(s):
    """获取视频基本信息: 返回 (aid, cid, stat) 或 (None, None, None)."""
    d = _view_data(s)
    if not d:
        return None, None, None
    aid = d.get("aid")
    cid = d.get("cid")
    if not cid:
        cid = (s.get("extra") or {}).get("cid")
    stat = d.get("stat") or {}
    return aid, cid, stat


def get_stats(s):
    """视频统计(播放/点赞/投币/收藏/评论) + UP主信息 + 当前用户已执行动作. 无需登录."""
    d = _view_data(s)
    aid = d.get("aid")
    if not aid:
        return {"error": "无法获取视频信息"}
    stat = d.get("stat") or {}
    owner = d.get("owner") or {}
    up_mid = str(owner.get("mid") or "").strip()
    ck = _load_cookie()
    my_mid = str(ck.get("DedeUserID") or "").strip()
    out = {
        "aid": aid,
        "bvid": str(d.get("bvid") or s.get("id") or ""),
        "view": stat.get("view", 0),
        "danmaku": stat.get("danmaku", 0),
        "like": stat.get("like", 0),
        "coin": stat.get("coin", 0),
        "favorite": stat.get("favorite", 0),
        "reply": stat.get("reply", 0),
        "desc": str(d.get("desc") or "").strip(),
        "pubdate": int(d.get("pubdate") or 0),
        "tname": str(d.get("tname") or "").strip(),
        "liked": False,
        "coined": 0,
        "up_mid": up_mid,
        "up_name": str(owner.get("name") or ""),
        "up_face": _norm_img(owner.get("face")),
        "up_fans": None,
        "up_videos": None,
        "following": False,
        "is_self": bool(my_mid and up_mid and my_mid == up_mid),
    }
    # 查询 UP 主粉丝数 / 投稿数 / 关注状态(未登录也可获取粉丝数)
    got_follow = False
    if up_mid and up_mid.isdigit():
        try:
            ch = _headers()
            ch["Referer"] = "https://space.bilibili.com/" + up_mid
            cj = http_get(API + "/x/web-interface/card?mid=" + up_mid,
                          headers=ch, timeout=6, attempts=1)
            cdata = cj.get("data") or {}
            card = cdata.get("card") or {}
            fans = cdata.get("follower") if cdata.get("follower") is not None else card.get("fans")
            if fans is not None:
                out["up_fans"] = int(fans)
            if cdata.get("archive_count") is not None:
                out["up_videos"] = int(cdata.get("archive_count") or 0)
            if "following" in cdata:
                out["following"] = bool(cdata.get("following"))
                got_follow = True
        except Exception:
            pass
    # 登录态下查询用户动作: has/like(近期点赞), archive/coins(投币枚数), relation 兜底
    if _cookie_str():
        try:
            j = http_get(API + "/x/web-interface/archive/has/like?bvid=" + urllib.parse.quote(str(s["id"])),
                         headers=_headers())
            out["liked"] = (j.get("data") == 1)
        except Exception:
            pass
        try:
            j = http_get(API + "/x/web-interface/archive/coins?bvid=" + urllib.parse.quote(str(s["id"])),
                         headers=_headers())
            out["coined"] = int((j.get("data") or {}).get("multiply") or 0)
        except Exception:
            pass
        if not got_follow and up_mid and up_mid.isdigit() and not out["is_self"]:
            try:
                rj = http_get(API + "/x/relation?fid=" + up_mid, headers=_headers(), timeout=6, attempts=1)
                attr = int((rj.get("data") or {}).get("attribute") or 0)
                out["following"] = attr in (2, 6)
            except Exception:
                pass
    return out


_SHARE_CACHE = {}


def share_url(s):
    """生成 B站官方 b23.tv 短链(支持普通视频、分P与番剧剧集, 不附带隐私追踪参数)."""
    extra = (s or {}).get("extra") or {}
    ep_id = extra.get("ep_id")
    bvid = str((s or {}).get("id") or "").strip()
    page = 1
    try:
        page = max(1, int(extra.get("page") or 1))
    except (TypeError, ValueError):
        page = 1
    if ep_id:
        canonical = "https://www.bilibili.com/bangumi/play/ep%s" % ep_id
        fallback = "https://b23.tv/ep%s" % ep_id
    elif bvid:
        if re.match(r"^BV", bvid, re.I):
            base = "https://www.bilibili.com/video/" + bvid
            fb_base = "https://b23.tv/" + bvid
        elif re.match(r"^ep\d+$", bvid, re.I):
            base = "https://www.bilibili.com/bangumi/play/" + bvid.lower()
            fb_base = "https://b23.tv/" + bvid.lower()
        else:
            aid_s = bvid[2:] if re.match(r"^av\d+$", bvid, re.I) else bvid
            base = "https://www.bilibili.com/video/av" + aid_s
            fb_base = "https://b23.tv/av" + aid_s
        canonical = base + (("?p=%d" % page) if page > 1 else "")
        fallback = fb_base + (("?p=%d" % page) if page > 1 else "")
    else:
        return {"ok": False, "error": "无法生成分享链接"}

    with _CACHE_LOCK:
        cached = _SHARE_CACHE.get(canonical)
    if cached:
        return {"ok": True, "url": cached, "canonical": canonical}

    short = ""
    try:
        j = http_post(API + "/x/share/click", data={
            "build": "6700300",
            "buvid": "0",
            "oid": canonical,
            "platform": "android",
            "share_channel": "COPY",
            "share_id": "public.webview.0.0.pv",
            "share_mode": "3",
        }, headers={"User-Agent": UA}, timeout=5)
        content = str(((j.get("data") or {}).get("content")) or "").strip()
        if j.get("code") == 0 and re.match(r"^https?://b23\.tv/[A-Za-z0-9]+", content):
            short = content.split("?", 1)[0]
    except Exception:
        short = ""

    final_url = short or fallback
    if short:
        with _CACHE_LOCK:
            if len(_SHARE_CACHE) >= 256:
                _SHARE_CACHE.clear()
            _SHARE_CACHE[canonical] = short
    return {"ok": True, "url": final_url, "canonical": canonical}


def like_video(s, like=1):
    """点赞/取消点赞视频(需登录). like=1 点赞, 0 或 2 取消点赞."""
    ck = _load_cookie()
    if not ck.get("SESSDATA") or not ck.get("bili_jct"):
        return {"ok": False, "error": "请先登录B站账号"}
    aid, cid, _ = _view_info(s)
    if not aid:
        return {"ok": False, "error": "无法获取视频信息"}
    want = False if str(like).strip().lower() in ("0", "2", "false", "no") else bool(like)
    action = 1 if want else 2
    try:
        j = http_post(API + "/x/web-interface/archive/like", data={
            "bvid": s["id"], "like": action, "csrf": ck["bili_jct"]}, headers={
            "Referer": "https://www.bilibili.com/", "User-Agent": UA,
            "Cookie": _cookie_str()})
    except Exception as e:
        return {"ok": False, "error": str(e)}
    if j.get("code") == 0:
        msg = (j.get("data") or {}).get("message") if isinstance(j.get("data"), dict) else ""
        return {"ok": True, "liked": want, "message": msg or ("点赞成功" if want else "已取消点赞")}
    return {"ok": False, "error": j.get("message") or ("code=" + str(j.get("code")))}


def coin_video(s, multiply=1, select_like=0):
    """投币(需登录), multiply=1 或 2 枚, 可选同时点赞. 投币风控要求 buvid3 + 视频页 Referer."""
    ck = _load_cookie()
    if not ck.get("SESSDATA") or not ck.get("bili_jct"):
        return {"ok": False, "error": "请先登录B站账号"}
    _ensure_buvid()
    aid, cid, _ = _view_info(s)
    if not aid:
        return {"ok": False, "error": "无法获取视频信息"}
    h = _headers()  # 含 buvid3 + 登录 Cookie
    h["Referer"] = "https://www.bilibili.com/video/" + s["id"] + "/"
    h["Origin"] = "https://www.bilibili.com"
    try:
        j = http_post(API + "/x/web-interface/coin/add", data={
            "aid": aid, "bvid": s["id"], "multiply": int(multiply),
            "select_like": 1 if select_like else 0, "csrf": ck["bili_jct"]}, headers=h)
    except Exception as e:
        return {"ok": False, "error": str(e)}
    if j.get("code") == 0:
        return {"ok": True, "like": bool((j.get("data") or {}).get("like"))}
    return {"ok": False, "error": j.get("message") or ("code=" + str(j.get("code")))}


def _fmt_comment(r, root_id=0):
    c = r.get("content") or {}
    m = r.get("member") or {}
    rpid = r.get("rpid")
    root = int(r.get("root") or root_id or 0)
    parent = int(r.get("parent") or 0)
    liked = (r.get("action") == 1) or bool((m.get("action") or 0) & 4)
    return {
        "rpid": rpid,
        "root": root,
        "parent": parent,
        "name": m.get("uname", ""),
        "face": m.get("avatar", ""),
        "mid": str(m.get("mid", "")),
        "msg": c.get("message", ""),
        "like": r.get("like", 0),
        "liked": liked,
        "reply": r.get("rcount", 0),
        "time": r.get("ctime", 0),
    }


def get_comments(s, page=1, size=20, sort=2, next_cursor=None):
    """拉取评论区一级评论(含预载二级回复). sort: 0=最新(按时间) 2=最热(按点赞). 无需登录."""
    _ensure_buvid()
    aid, cid, _ = _view_info(s)
    if not aid:
        return {"comments": [], "error": "无法获取视频信息"}
    pn = max(1, int(page or 1))
    if next_cursor is not None and str(next_cursor).strip() != "":
        try:
            nxt = max(0, int(next_cursor))
        except (TypeError, ValueError):
            nxt = 0
    else:
        nxt = 0 if pn <= 1 else pn
    base = {"type": 1, "oid": aid, "next": nxt, "ps": int(size),
            "three_version": "1", "spmid": "333.1007.0.0"}
    # /x/v2/reply/main 使用游标 next 分页(传 pn 会被忽略导致始终返回第一页)
    # 实测: 最新用 mode=2(时间倒序), 最热用 mode=3 / sort=2
    if int(sort) == 0:
        base["mode"] = 2
    else:
        base["mode"] = 3
        base["sort"] = 2
    params = urllib.parse.urlencode(base)
    try:
        j = http_get(API + "/x/v2/reply/main?" + params, headers=_headers())
    except Exception as e:
        return {"comments": [], "error": str(e)}
    d = j.get("data") or {}
    cur = d.get("cursor") or {}
    out = []
    my_mid = str((_load_cookie().get("DedeUserID") or ""))
    for r in (d.get("replies") or []):
        item = _fmt_comment(r)
        subs = [_fmt_comment(sr, root_id=item["rpid"]) for sr in (r.get("replies") or []) if isinstance(sr, dict)]
        item["sub_replies"] = subs
        out.append(item)
    next_val = int(cur.get("next") or 0)
    is_end = bool(cur.get("is_end", True)) or (not out) or (nxt > 0 and next_val == nxt)
    return {"comments": out, "aid": aid, "my_mid": my_mid,
            "next": next_val, "is_end": is_end, "cursor": is_end}


def get_comment_replies(s, root, page=1, size=10):
    """拉取指定一级评论(root)下的楼中楼回复列表(分页). 无需登录."""
    _ensure_buvid()
    aid, cid, _ = _view_info(s)
    if not aid or not root:
        return {"replies": [], "total": 0, "has_more": False, "error": "无法获取评论信息"}
    pn = max(1, int(page or 1))
    ps = max(1, min(int(size or 10), 20))
    params = urllib.parse.urlencode({
        "type": 1, "oid": aid, "root": int(root), "pn": pn, "ps": ps,
    })
    try:
        j = http_get(API + "/x/v2/reply/reply?" + params, headers=_headers())
    except Exception as e:
        return {"replies": [], "total": 0, "has_more": False, "error": str(e)}
    d = j.get("data") or {}
    pg = d.get("page") or {}
    total = int(pg.get("count") or 0)
    raw = d.get("replies") or []
    my_mid = str((_load_cookie().get("DedeUserID") or ""))
    out = [_fmt_comment(sr, root_id=int(root)) for sr in raw if isinstance(sr, dict)]
    has_more = (pn * ps < total) if total else (len(out) >= ps)
    return {"replies": out, "total": total, "has_more": has_more, "aid": aid, "my_mid": my_mid}


def delete_comment(s, rpid):
    """删除自己的评论(需登录). 仅能删除本人发布的评论."""
    ck = _load_cookie()
    if not ck.get("SESSDATA") or not ck.get("bili_jct"):
        return {"ok": False, "error": "请先登录B站账号"}
    _ensure_buvid()
    aid, cid, _ = _view_info(s)
    if not aid:
        return {"ok": False, "error": "无法获取视频信息"}
    h = _headers()
    h["Referer"] = "https://www.bilibili.com/video/" + s["id"] + "/"
    h["Origin"] = "https://www.bilibili.com"
    try:
        j = http_post(API + "/x/v2/reply/del", data={
            "oid": aid, "type": 1, "rpid": rpid,
            "csrf": ck["bili_jct"]}, headers=h)
    except Exception as e:
        return {"ok": False, "error": str(e)}
    if j.get("code") == 0:
        return {"ok": True}
    return {"ok": False, "error": j.get("message") or ("code=" + str(j.get("code")))}


def like_comment(s, rpid, like=1):
    """点赞/取消点赞评论(需登录). like=1 赞, 0 取消."""
    ck = _load_cookie()
    if not ck.get("SESSDATA") or not ck.get("bili_jct"):
        return {"ok": False, "error": "请先登录B站账号"}
    _ensure_buvid()
    aid, cid, _ = _view_info(s)
    if not aid:
        return {"ok": False, "error": "无法获取视频信息"}
    h = _headers()  # 含 buvid3 + 登录 Cookie
    h["Referer"] = "https://www.bilibili.com/video/" + s["id"] + "/"
    h["Origin"] = "https://www.bilibili.com"
    try:
        j = http_post(API + "/x/v2/reply/action", data={
            "type": 1, "oid": aid, "rpid": rpid,
            "action": 1 if like else 0, "csrf": ck["bili_jct"]}, headers=h)
    except Exception as e:
        return {"ok": False, "error": str(e)}
    if j.get("code") == 0:
        return {"ok": True}
    return {"ok": False, "error": j.get("message") or ("code=" + str(j.get("code")))}


def post_comment(s, text, root=0, parent=0):
    """发表评论/回复评论(需登录). root=parent=0 为直接评论, 否则为回复."""
    ck = _load_cookie()
    if not ck.get("SESSDATA") or not ck.get("bili_jct"):
        return {"ok": False, "error": "请先登录B站账号"}
    text = (text or "").strip()
    if not text:
        return {"ok": False, "error": "评论内容不能为空"}
    _ensure_buvid()
    aid, cid, _ = _view_info(s)
    if not aid:
        return {"ok": False, "error": "无法获取视频信息"}
    h = _headers()
    h["Referer"] = "https://www.bilibili.com/video/" + s["id"] + "/"
    h["Origin"] = "https://www.bilibili.com"
    try:
        j = http_post(API + "/x/v2/reply/add", data={
            "oid": aid, "type": 1, "message": text,
            "root": int(root or 0), "parent": int(parent or 0),
            "plat": 1, "csrf": ck["bili_jct"]}, headers=h)
    except Exception as e:
        return {"ok": False, "error": str(e)}
    if j.get("code") == 0:
        d = j.get("data") or {}
        return {"ok": True, "rpid": d.get("rpid") or d.get("comment_id")}
    return {"ok": False, "error": j.get("message") or ("code=" + str(j.get("code")))}


def report_history(s, progress=0, finished=False, started=False):
    """上报 B站观看进度并计入账号历史记录(需登录; 匿名模式由调用方与服务端跳过).

    同时上报网页端心跳(/x/click-interface/web/heartbeat)与通用进度接口(/x/v2/history/report),
    确保开播即记入历史记录、进度实时同步且同时兼容普通视频与番剧。
    """
    ck = _load_cookie()
    if not ck.get("SESSDATA") or not ck.get("bili_jct"):
        return {"ok": False, "skipped": True}
    _ensure_buvid()
    extra = s.get("extra") or {}
    aid = extra.get("aid")
    cid = extra.get("cid")
    if not aid or not cid:
        v_aid, v_cid, _ = _view_info(s)
        aid = aid or v_aid
        cid = cid or v_cid
    if not aid or not cid:
        return {"ok": False, "error": "无法获取视频信息"}
    try:
        raw_sec = max(0, int(float(progress or 0)))
    except (TypeError, ValueError):
        raw_sec = 0
    # B站部分接口会忽略 progress=0 的上报，已开播但进度不足 1 秒时按 1 秒计入
    sec = max(1, raw_sec) if (started or raw_sec > 0) else 0
    bvid = str(s.get("id") or "")
    h = _headers()
    h["Referer"] = ("https://www.bilibili.com/video/" + bvid + "/") if bvid else "https://www.bilibili.com/"
    h["Origin"] = "https://www.bilibili.com"
    ep_id = extra.get("ep_id")
    ok = False
    last_err = ""
    # 1) 网页端播放心跳: 普通视频(type=3)与番剧(type=4)均会可靠写入历史记录
    try:
        hb_data = {
            "aid": aid, "cid": cid, "bvid": bvid,
            "mid": ck.get("DedeUserID", ""),
            "csrf": ck["bili_jct"],
            "played_time": -1 if finished else sec,
            "real_played_time": sec,
            "realtime": sec,
            "start_ts": int(time.time()),
            "type": 4 if ep_id else 3,
            "dt": 2,
            "play_type": 4 if finished else (1 if started else 0),
        }
        if ep_id:
            hb_data["epid"] = ep_id
            hb_data["sub_type"] = 1
            if extra.get("season_id"):
                hb_data["sid"] = extra["season_id"]
        j_hb = http_post(API + "/x/click-interface/web/heartbeat", data=hb_data, headers=h)
        if j_hb.get("code") == 0:
            ok = True
        else:
            last_err = j_hb.get("message") or ("code=" + str(j_hb.get("code")))
    except Exception as e:
        last_err = str(e)
    # 2) 同步上报通用历史进度接口(非番剧或心跳失败时兜底)
    if not ep_id or not ok:
        try:
            j = http_post(API + "/x/v2/history/report", data={
                "aid": aid, "cid": cid,
                "progress": sec,
                "platform": "web",
                "csrf": ck["bili_jct"],
            }, headers=h)
            if j.get("code") == 0:
                ok = True
            elif not last_err:
                last_err = j.get("message") or ("code=" + str(j.get("code")))
        except Exception as e:
            if not last_err:
                last_err = str(e)
    return {"ok": True} if ok else {"ok": False, "error": last_err or "上报失败"}


def _resolve_up_mid(bvid=None, mid=None):
    """根据 mid 或视频 bvid 解析 UP 主 mid/name/face."""
    up_mid = str(mid or "").strip()
    up_name = ""
    up_face = ""
    if bvid and (not up_mid or not up_mid.isdigit()):
        vj = http_get(API + "/x/web-interface/view?bvid=" + urllib.parse.quote(str(bvid)),
                      headers=_headers(), timeout=8, attempts=1)
        owner = (vj.get("data") or {}).get("owner") or {}
        if owner.get("mid"):
            up_mid = str(owner["mid"])
        up_name = str(owner.get("name") or "")
        up_face = _norm_img(owner.get("face"))
    return up_mid, up_name, up_face


def up_profile(bvid=None, mid=None):
    """获取指定 UP 主的个人主页资料(头像/昵称/简介/粉丝/关注/获赞/投稿数/关注状态)."""
    _ensure_buvid()
    try:
        up_mid, up_name, up_face = _resolve_up_mid(bvid=bvid, mid=mid)
    except Exception as e:
        return {"error": "获取 UP 主信息失败: " + str(e)}
    if not up_mid or not up_mid.isdigit():
        return {"error": "无法识别 UP 主"}
    h = _headers()
    h["Referer"] = "https://space.bilibili.com/" + up_mid
    h["Origin"] = "https://space.bilibili.com"
    try:
        j = http_get(API + "/x/web-interface/card?mid=" + up_mid + "&photo=true",
                     headers=h, timeout=8, attempts=1)
    except Exception as e:
        return {"mid": up_mid, "name": up_name or "UP主", "face": up_face,
                "error": "加载 UP 主资料失败: " + str(e)}
    if j.get("code") != 0:
        return {"mid": up_mid, "name": up_name or "UP主", "face": up_face,
                "error": j.get("message") or ("获取 UP 主资料失败(code=" + str(j.get("code")) + ")")}
    data = j.get("data") or {}
    card = data.get("card") or {}
    level = int((card.get("level_info") or {}).get("current_level") or 0)
    official = str((card.get("Official") or {}).get("title") or (card.get("official_verify") or {}).get("desc") or "").strip()
    vip_label = str(((card.get("vip") or {}).get("label") or {}).get("text") or "").strip()
    ck = _load_cookie()
    my_mid = str(ck.get("DedeUserID") or "").strip()
    is_self = bool(my_mid and my_mid == up_mid)
    following = bool(data.get("following"))
    if _cookie_str() and not is_self and "following" not in data:
        try:
            rj = http_get(API + "/x/relation?fid=" + up_mid, headers=h, timeout=6, attempts=1)
            attr = int((rj.get("data") or {}).get("attribute") or 0)
            following = attr in (2, 6)
        except Exception:
            pass
    return {
        "mid": up_mid,
        "name": str(card.get("name") or up_name or "UP主"),
        "face": _norm_img(card.get("face") or up_face),
        "sign": str(card.get("sign") or "").strip(),
        "level": level,
        "official": official,
        "vip_label": vip_label,
        "fans": int(data.get("follower") if data.get("follower") is not None else (card.get("fans") or 0)),
        "attention": int(card.get("attention") or card.get("friend") or 0),
        "archive_count": int(data.get("archive_count") or 0),
        "like_num": int(data.get("like_num") or 0),
        "following": following,
        "is_self": is_self,
        "space_url": "https://space.bilibili.com/" + up_mid,
    }


def follow_up(mid=None, bvid=None, follow=1):
    """关注或取消关注指定 UP 主(需登录)."""
    ck = _load_cookie()
    if not ck.get("SESSDATA") or not ck.get("bili_jct"):
        return {"ok": False, "error": "请先登录B站账号"}
    _ensure_buvid()
    try:
        up_mid, _, _ = _resolve_up_mid(bvid=bvid, mid=mid)
    except Exception as e:
        return {"ok": False, "error": "获取 UP 主信息失败: " + str(e)}
    if not up_mid or not up_mid.isdigit():
        return {"ok": False, "error": "无法识别 UP 主"}
    my_mid = str(ck.get("DedeUserID") or "").strip()
    if my_mid and my_mid == up_mid:
        return {"ok": False, "error": "不能关注自己"}
    want = False if str(follow).strip().lower() in ("0", "2", "false", "no") else bool(follow)
    act = 1 if want else 2
    h = _headers()
    h["Referer"] = "https://space.bilibili.com/" + up_mid
    h["Origin"] = "https://space.bilibili.com"
    try:
        j = http_post(API + "/x/relation/modify", data={
            "fid": up_mid,
            "act": act,
            "re_src": 11,
            "csrf": ck["bili_jct"],
        }, headers=h)
    except Exception as e:
        return {"ok": False, "error": str(e)}
    code = j.get("code")
    if code == 0:
        return {"ok": True, "mid": up_mid, "following": want,
                "message": "已关注" if want else "已取消关注"}
    if code == 22014 and want:
        return {"ok": True, "mid": up_mid, "following": True, "message": "已关注"}
    return {"ok": False, "error": j.get("message") or ("操作失败(code=" + str(code) + ")")}


def up_videos(bvid=None, mid=None, page=1, size=20, order="pubdate"):
    """获取指定 UP主(可传 mid 或视频 bvid)的投稿视频列表(分页)."""
    _ensure_buvid()
    try:
        up_mid, up_name, up_face = _resolve_up_mid(bvid=bvid, mid=mid)
    except Exception as e:
        return {"songs": [], "error": "获取 UP 主信息失败: " + str(e)}
    if not up_mid or not up_mid.isdigit():
        return {"songs": [], "error": "无法识别当前视频的 UP 主"}
    pn = max(1, int(page or 1))
    ps = max(1, min(int(size or 20), 30))
    ord_key = str(order or "pubdate").strip().lower()
    if ord_key not in ("pubdate", "click", "stow"):
        ord_key = "pubdate"
    h = _headers()
    h["Referer"] = "https://space.bilibili.com/" + up_mid + "/video"
    h["Origin"] = "https://space.bilibili.com"
    try:
        q = _wbi_sign({"mid": up_mid, "ps": ps, "pn": pn, "order": ord_key, "platform": "web"})
        j = http_get(API + "/x/space/wbi/arc/search?" + q, headers=h, timeout=8, attempts=1)
    except Exception as e:
        return {"songs": [], "mid": up_mid, "name": up_name, "error": "加载 UP 主投稿失败: " + str(e)}
    if j.get("code") != 0:
        return {"songs": [], "mid": up_mid, "name": up_name,
                "error": j.get("message") or ("获取投稿失败(code=" + str(j.get("code")) + ")")}
    data = j.get("data") or {}
    vlist = ((data.get("list") or {}).get("vlist") or [])
    pg = data.get("page") or {}
    total = int(pg.get("count") or 0)
    out = []
    for it in vlist:
        if not isinstance(it, dict):
            continue
        bv = str(it.get("bvid") or "").strip()
        if not bv:
            continue
        author = str(it.get("author") or up_name or "")
        if not up_name and author:
            up_name = author
        cover = _norm_img(it.get("pic"))
        extra = {"mid": up_mid}
        if it.get("aid"):
            extra["aid"] = it["aid"]
        if it.get("play") is not None:
            extra["view"] = it["play"]
        if it.get("created") is not None:
            extra["pubdate"] = it["created"]
        out.append(song("bilibili", bv, str(it.get("title") or bv), author,
                        "", _parse_dur(it.get("length")), cover, extra=extra))
    has_more = (pn * ps < total) if total else (len(out) >= ps)
    return {
        "songs": out,
        "mid": up_mid,
        "name": up_name or "UP主",
        "face": up_face,
        "order": ord_key,
        "total": total,
        "page": pn,
        "has_more": has_more,
    }


# 分辨率档位: qn -> 名称(与B站官方一致)
QUALITIES = [(127, "8K"), (126, "杜比视界"), (125, "HDR"), (120, "4K"),
             (116, "1080P 60帧"), (112, "1080P 高码率"), (80, "1080P"),
             (74, "720P 60帧"), (64, "720P"), (32, "480P"),
             (16, "360P")]
_QUALITY_DESC = dict(QUALITIES)


def _declared_qualities(data):
    """从 playurl 返回中解析可用清晰度档位.

    部分视频(长视频/合集等)只返回 durl 渐进流, 没有 dash.video; 此时必须用
    support_formats / accept_quality 里服务端声明的档位, 否则前端列表为空。
    """
    out, seen = [], set()
    for f in data.get("support_formats") or []:
        if not isinstance(f, dict):
            continue
        try:
            q = int(f.get("quality"))
        except (TypeError, ValueError):
            continue
        desc = (f.get("new_description") or f.get("display_desc")
                or _QUALITY_DESC.get(q) or "")
        if q > 0 and desc and q not in seen:
            seen.add(q)
            out.append({"qn": q, "desc": desc})
    if out:
        return out
    ds = data.get("accept_description") or []
    for i, q in enumerate(data.get("accept_quality") or []):
        try:
            q = int(q)
        except (TypeError, ValueError):
            continue
        desc = ds[i] if i < len(ds) else _QUALITY_DESC.get(q, "")
        if q > 0 and desc and q not in seen:
            seen.add(q)
            out.append({"qn": q, "desc": desc})
    return out


def get_video(s, qn=None, room=False):
    """返回视频流地址(用于歌词页显示画面); 与音频分离, 前端静音播放并跟随音频进度.
    qn: 指定分辨率档位(如 80=1080P), 取不超过该档位的最高可用流;
    未指定时取最高可用流. room=True 优先旧版 durl/AVC 渐进流, 清晰度不超过 480P."""
    _ensure_buvid()
    bvid = s["id"]
    extra = s.get("extra") or {}
    cid = extra.get("cid")
    if not cid:
        pages = _cid(bvid)
        if not pages:
            return {"error": "无法解析视频分P"}
        cid = pages[0].get("cid")

    def _vid_qn(v):
        try:
            return int(v.get("id") or 0)
        except (TypeError, ValueError):
            return 0

    def _playurl(params):
        return _play_data(params, extra)

    def _dash_result(data, room_cap):
        vids = (data.get("dash") or {}).get("video") or []
        ids = {_vid_qn(v) for v in vids}
        support = _declared_qualities(data) or [
            {"qn": q, "desc": d} for q, d in QUALITIES if q in ids]
        if room:
            if vids:
                def _avc(v):
                    return 1 if "avc" in (v.get("codecs") or "").lower() else 0
                cands = [v for v in vids if _vid_qn(v) <= room_cap] or [min(vids, key=_vid_qn)]
                pick = max(cands, key=lambda v: (_avc(v), _vid_qn(v), v.get("bandwidth") or 0))
                u, backups = _pick_stream_urls(pick)
                u = u or pick.get("baseUrl") or pick.get("base_url")
                mime = (pick.get("mimeType") or pick.get("mime_type") or "").lower()
                return {"url": u, "segments": [u], "segment_sizes": [0], "backup_urls": backups,
                        "qualities": support, "picked": pick.get("id"), "room": True,
                        "codec": (pick.get("codecs") or "avc").split(".")[0],
                        "container": mime.split("/")[-1].split(";")[0] or "mp4",
                        "headers": {"Referer": "https://www.bilibili.com/", "User-Agent": UA}}
            return {"error": "无可用视频流", "qualities": support}
        if not vids:
            durl = data.get("durl") or []
            if durl:
                info = _durl_info(durl)
                if not info:
                    return {"error": "无可用视频流", "qualities": support}
                info.update({"qualities": support, "picked": data.get("quality")})
                return info
            return {"error": "无可用视频流", "qualities": support}
        # qn 是用户的目标清晰度: 选不超过目标的最高档位; 同清晰度优先 H.264/AVC 降低解码占用
        cap = int(qn) if qn is not None else max(_vid_qn(v) for v in vids)
        cands = [v for v in vids if _vid_qn(v) <= cap]
        if not cands:
            cands = [min(vids, key=_vid_qn)]
        def _is_avc(v):
            return 1 if "avc" in (v.get("codecs") or "").lower() else 0
        pick = max(cands, key=lambda v: (_vid_qn(v), _is_avc(v), v.get("bandwidth") or 0))
        u, backups = _pick_stream_urls(pick)
        return {"url": u or pick.get("baseUrl") or pick.get("base_url"),
                "backup_urls": backups,
                "qualities": support, "picked": pick.get("id"),
                "headers": {"Referer": "https://www.bilibili.com/", "User-Agent": UA}}

    if room:
        try:
            cap = min(max(1, int(qn)), 32) if qn is not None else 32
        except (TypeError, ValueError):
            cap = 32
        try:
            data = _playurl({"bvid": bvid, "cid": cid, "fnval": 0, "fourk": 0,
                             "qn": cap, "fnver": 0, "otype": "json", "platform": "html5"})
        except Exception:
            data = {}
        info = _durl_info(data.get("durl"), with_sizes=True, with_meta=True)
        if info:
            info.update({"qualities": [], "picked": data.get("quality") or cap,
                         "room": True})
            return info
        try:
            data = _playurl({"bvid": bvid, "cid": cid, "fnval": 16, "fourk": 1, "qn": cap})
        except Exception as e:
            return {"error": str(e), "qualities": []}
        info = _durl_info(data.get("durl"), with_sizes=True, with_meta=True)
        if info:
            info.update({"qualities": [], "picked": data.get("quality") or cap,
                         "room": True})
            return info
        return _dash_result(data, cap)
    params = {"bvid": bvid, "cid": cid, "fnval": 16, "fourk": 1}
    if qn:
        params["qn"] = int(qn)
    return _dash_result(_playurl(params), None)


# ==============================================================================
# 哔哩哔哩直播: 分区列表 / 关注与推荐 / 搜索与房间号直达 / fMP4 HLS 代理 / 实时弹幕
# ==============================================================================

LIVE_API = "https://api.live.bilibili.com"
_LIVE_AREAS_CACHE = (0.0, [])
_LIVE_LOCK = threading.Lock()
_LIVE_STREAM_CACHE = {}   # (room_id, qn, ck_fp) -> (ts, stream_info)
_LIVE_SEG_TOKENS = {}     # token -> (ts, url, is_init)
_LIVE_INIT_CACHE = {}     # url -> (ts, data_bytes, mime)
_LIVE_URL_RE = re.compile(r"live\.bilibili\.com/(?:h5/|blanc/)?(\d{1,12})", re.I)


def _live_headers(with_cookie=True):
    h = {"User-Agent": UA, "Referer": "https://live.bilibili.com/", "Origin": "https://live.bilibili.com"}
    if with_cookie:
        base = _headers()
        if base.get("Cookie"):
            h["Cookie"] = base["Cookie"]
    return h


def _live_https(url):
    u = str(url or "").strip()
    if not u:
        return ""
    if u.startswith("//"):
        return "https:" + u
    if u.startswith("http://"):
        return "https://" + u[7:]
    return u


def _live_clean_text(text):
    if not text:
        return ""
    return html.unescape(re.sub(r"<[^>]+>", "", str(text))).strip()


def _extract_live_room_id(keyword):
    s = str(keyword or "").strip()
    if not s:
        return 0
    if re.fullmatch(r"\d{1,12}", s):
        return int(s)
    m = _LIVE_URL_RE.search(s)
    if m:
        return int(m.group(1))
    return 0


def _norm_live_room(it, kind="area"):
    if not isinstance(it, dict):
        return None
    rid = int(it.get("roomid") or it.get("room_id") or 0)
    if rid <= 0:
        return None
    if kind == "feed":
        cover = _live_https(it.get("pic") or it.get("user_cover") or it.get("system_cover") or it.get("cover"))
        face = _live_https(it.get("face") or it.get("cover"))
    else:
        cover = _live_https(it.get("user_cover") or it.get("cover") or it.get("system_cover") or it.get("keyframe"))
        face = _live_https(it.get("face") or it.get("uface"))
    watched = it.get("watched_show")
    watched_text = ""
    if isinstance(watched, dict):
        watched_text = str(watched.get("text_small") or watched.get("text_large") or "").strip()
    online = int(it.get("online") or 0)
    return {
        "room_id": rid,
        "uid": int(it.get("uid") or 0),
        "title": _live_clean_text(it.get("title") or ("直播间 %d" % rid)),
        "uname": _live_clean_text(it.get("uname") or it.get("anchor_name") or ""),
        "face": face,
        "cover": cover,
        "online": online,
        "watched_text": watched_text,
        "area_name": _live_clean_text(it.get("area_name") or it.get("area_v2_name") or it.get("cate_name") or it.get("area_name_v2") or ""),
        "parent_area": _live_clean_text(it.get("parent_name") or it.get("area_v2_parent_name") or it.get("parent_area_name") or ""),
        "live_status": int(it.get("live_status") if it.get("live_status") is not None else 1),
    }


def live_areas():
    global _LIVE_AREAS_CACHE
    now = time.monotonic()
    exp, cached = _LIVE_AREAS_CACHE
    if cached and now < exp:
        return {"areas": copy.deepcopy(cached)}
    base = [
        {"id": 0, "name": "全部"},
        {"id": -1, "name": "关注"},
        {"id": -2, "name": "推荐"},
    ]
    try:
        j = http_get(LIVE_API + "/xlive/web-interface/v1/index/getWebAreaList?source_id=2",
                     headers=_live_headers(with_cookie=False), timeout=8, attempts=1)
        data = (j.get("data") or {}).get("data") or []
        for a in data:
            aid = int(a.get("id") or 0)
            name = str(a.get("name") or "").strip()
            if aid > 0 and name:
                base.append({"id": aid, "name": name})
    except Exception:
        pass
    _LIVE_AREAS_CACHE = (now + 1800, base)
    return {"areas": copy.deepcopy(base)}


def live_list(area_id=0, page=1, page_size=24):
    area_id = int(area_id or 0)
    page = max(1, min(int(page or 1), 100))
    page_size = max(1, min(int(page_size or 24), 40))
    _ensure_buvid()
    hdr = _live_headers(with_cookie=True)

    if area_id == -1:
        if not _cookie_str():
            return {"rooms": [], "page": page, "has_more": False, "need_login": True,
                    "error": "登录哔哩哔哩账号后可查看关注的正在直播"}
        j = http_get(LIVE_API + "/xlive/web-ucenter/v1/xfetter/FeedList?page=%d&pagesize=%d" % (page, page_size),
                     headers=hdr, timeout=8, attempts=1)
        if j.get("code") != 0:
            return {"rooms": [], "page": page, "has_more": False,
                    "error": j.get("message") or "获取关注直播失败"}
        data = j.get("data") or {}
        raw = data.get("list") or []
        rooms = [r for r in (_norm_live_room(it, "feed") for it in raw) if r]
        total = int(data.get("results") or 0)
        has_more = (page * page_size < total) if total else (len(rooms) >= page_size)
        return {"rooms": rooms, "page": page, "has_more": has_more, "total": total}

    if area_id == -2:
        j = http_get(LIVE_API + "/xlive/web-interface/v1/webMain/getMoreRecList?platform=web&page=%d" % page,
                     headers=hdr, timeout=8, attempts=1)
        if j.get("code") != 0:
            return {"rooms": [], "page": page, "has_more": False,
                    "error": j.get("message") or "获取推荐直播失败"}
        raw = (j.get("data") or {}).get("recommend_room_list") or []
        rooms = [r for r in (_norm_live_room(it, "rec") for it in raw) if r]
        return {"rooms": rooms, "page": page, "has_more": len(rooms) >= 6}

    params = urllib.parse.urlencode({
        "platform": "web",
        "parent_area_id": max(0, area_id),
        "cate_id": 0,
        "area_id": 0,
        "sort_type": "online",
        "page": page,
        "page_size": page_size,
        "tag_version": 1,
    })
    j = http_get(LIVE_API + "/room/v3/area/getRoomList?" + params, headers=hdr, timeout=8, attempts=1)
    if j.get("code") != 0:
        return {"rooms": [], "page": page, "has_more": False,
                "error": j.get("message") or "获取直播列表失败"}
    data = j.get("data") or {}
    raw = data.get("list") or []
    rooms = [r for r in (_norm_live_room(it, "area") for it in raw) if r]
    total = int(data.get("count") or 0)
    has_more = (page * page_size < total) if total else (len(rooms) >= page_size)
    return {"rooms": rooms, "page": page, "has_more": has_more, "total": total}


def live_room_info(room_id):
    rid = _extract_live_room_id(room_id)
    if rid <= 0:
        return {"ok": False, "error": "直播间号无效"}
    _ensure_buvid()
    hdr = _live_headers(with_cookie=True)
    j = http_get(LIVE_API + "/xlive/web-room/v1/index/getInfoByRoom?room_id=%d" % rid,
                 headers=hdr, timeout=8, attempts=1)
    if j.get("code") != 0 or not isinstance(j.get("data"), dict):
        return {"ok": False, "error": j.get("message") or "未找到该直播间"}
    d = j["data"]
    ri = d.get("room_info") or {}
    ai = d.get("anchor_info") or {}
    base_info = ai.get("base_info") or {}
    rel_info = ai.get("relation_info") or {}
    real_id = int(ri.get("room_id") or rid)
    uid = int(ri.get("uid") or 0)
    followed = False
    if uid > 0 and _cookie_str():
        try:
            rj = http_get(API + "/x/relation?fid=%d" % uid, headers=_headers(), timeout=5, attempts=1)
            attr = int((rj.get("data") or {}).get("attribute") or 0)
            followed = attr in (2, 6)
        except Exception:
            followed = False
    watched = d.get("watched_show") or {}
    return {
        "ok": True,
        "room_id": real_id,
        "short_id": int(ri.get("short_id") or 0),
        "uid": uid,
        "title": _live_clean_text(ri.get("title") or ("直播间 %d" % real_id)),
        "uname": _live_clean_text(base_info.get("uname") or ""),
        "face": _live_https(base_info.get("face")),
        "cover": _live_https(ri.get("cover") or ri.get("keyframe")),
        "keyframe": _live_https(ri.get("keyframe")),
        "online": int(ri.get("online") or 0),
        "watched_text": str(watched.get("text_large") or watched.get("text_small") or "").strip(),
        "fans": int(rel_info.get("attention") or 0),
        "area_name": _live_clean_text(ri.get("area_name") or ""),
        "parent_area": _live_clean_text(ri.get("parent_area_name") or ""),
        "description": _live_clean_text(ri.get("description") or ""),
        "live_status": int(ri.get("live_status") or 0),
        "live_start_time": int(ri.get("live_start_time") or 0),
        "followed": followed,
        "url": "https://live.bilibili.com/%d" % real_id,
    }


def live_search(keyword, page=1):
    kw = str(keyword or "").strip()
    page = max(1, min(int(page or 1), 50))
    if not kw:
        return {"rooms": [], "page": page, "has_more": False}
    _ensure_buvid()
    rooms = []
    seen = set()
    if page == 1:
        direct_id = _extract_live_room_id(kw)
        if direct_id > 0:
            try:
                info = live_room_info(direct_id)
                if info.get("ok") and info.get("room_id"):
                    rooms.append({
                        "room_id": info["room_id"],
                        "uid": info["uid"],
                        "title": info["title"],
                        "uname": info["uname"],
                        "face": info["face"],
                        "cover": info["cover"],
                        "online": info["online"],
                        "watched_text": info.get("watched_text", ""),
                        "area_name": info["area_name"],
                        "parent_area": info["parent_area"],
                        "live_status": info["live_status"],
                    })
                    seen.add(info["room_id"])
            except Exception:
                pass
    try:
        url = API + "/x/web-interface/wbi/search/type?" + _wbi_sign({
            "search_type": "live_room",
            "keyword": kw,
            "page": page,
        })
        j = http_get(url, headers=_headers(), timeout=8, attempts=1)
        data = j.get("data") or {}
        for it in data.get("result") or []:
            r = _norm_live_room(it, "search")
            if r and r["room_id"] not in seen:
                seen.add(r["room_id"])
                rooms.append(r)
        num_pages = int(data.get("numPages") or 0)
        has_more = page < num_pages if num_pages else (len(data.get("result") or []) >= 20)
    except Exception:
        has_more = False
    return {"rooms": rooms, "page": page, "has_more": has_more}


def _sniff_fmp4_mime(init_bytes, codec_name="avc"):
    """从 fMP4 init.m4s 解析精确的 MSE codecs 字符串, 避免 Profile/Level 不匹配."""
    vcodec = ""
    if codec_name == "hevc":
        vcodec = "hvc1.1.6.L120.B0"
    else:
        idx = init_bytes.find(b"avcC") if init_bytes else -1
        if idx >= 0 and idx + 8 <= len(init_bytes):
            prof, compat, level = init_bytes[idx + 5], init_bytes[idx + 6], init_bytes[idx + 7]
            vcodec = "avc1.%02x%02x%02x" % (prof, compat, level)
        else:
            vcodec = "avc1.640028"
    has_audio = bool(init_bytes and b"mp4a" in init_bytes)
    codecs = (vcodec + ",mp4a.40.2") if has_audio else vcodec
    return 'video/mp4; codecs="%s"' % codecs


def _register_live_seg(url, is_init=False):
    now = time.monotonic()
    with _LIVE_LOCK:
        # 按 URL 复用短期内已有 token 避免字典膨胀
        if len(_LIVE_SEG_TOKENS) > 900:
            cutoff = now - 120.0
            for k in [k for k, v in _LIVE_SEG_TOKENS.items() if v[0] < cutoff]:
                _LIVE_SEG_TOKENS.pop(k, None)
            if len(_LIVE_SEG_TOKENS) > 1000:
                oldest = sorted(_LIVE_SEG_TOKENS.items(), key=lambda kv: kv[1][0])[:300]
                for k, _ in oldest:
                    _LIVE_SEG_TOKENS.pop(k, None)
        tok = secrets.token_urlsafe(14)
        _LIVE_SEG_TOKENS[tok] = (now, url, bool(is_init))
        return tok


def _live_get_stream_info(room_id, qn=10000, force_refresh=False):
    rid = int(room_id)
    qn_i = int(qn or 10000)
    fp = _cookie_fp()
    key = (rid, qn_i, fp)
    now = time.monotonic()
    if not force_refresh:
        with _LIVE_LOCK:
            rec = _LIVE_STREAM_CACHE.get(key)
            if rec and now - rec[0] < 240.0:
                return copy.deepcopy(rec[1])
    _ensure_buvid()
    hdr = _live_headers(with_cookie=True)
    params = urllib.parse.urlencode({
        "room_id": rid,
        "protocol": "0,1",
        "format": "0,1,2",
        "codec": "0,1",
        "qn": qn_i,
        "platform": "web",
        "ptype": 8,
        "dolby": 5,
        "panorama": 1,
    })
    j = http_get(LIVE_API + "/xlive/web-room/v2/index/getRoomPlayInfo?" + params,
                 headers=hdr, timeout=8, attempts=1)
    if j.get("code") != 0 or not isinstance(j.get("data"), dict):
        return {"ok": False, "error": j.get("message") or "获取直播流失败"}
    d = j["data"]
    real_id = int(d.get("room_id") or rid)
    live_status = int(d.get("live_status") or 0)
    if live_status != 1:
        msg = "主播当前未开播" if live_status == 0 else "直播间正在轮播"
        return {"ok": False, "room_id": real_id, "live_status": live_status, "error": msg}

    pu = (d.get("playurl_info") or {}).get("playurl") or {}
    qn_map = {int(q["qn"]): str(q.get("desc") or q["qn"]) for q in (pu.get("g_qn_desc") or []) if q.get("qn")}
    streams = pu.get("stream") or []

    # 优先挑选 http_hls -> fmp4 -> avc (零依赖 MSE 原生播放), 其次 fmp4 -> hevc
    candidates = []
    for st in streams:
        if st.get("protocol_name") != "http_hls":
            continue
        for fm in st.get("format") or []:
            fname = fm.get("format_name") or ""
            if fname != "fmp4":
                continue
            for cd in fm.get("codec") or []:
                cname = cd.get("codec_name") or ""
                base_url = cd.get("base_url") or ""
                url_infos = cd.get("url_info") or []
                if not base_url or not url_infos:
                    continue
                urls = []
                for ui in url_infos:
                    host = ui.get("host") or ""
                    extra = ui.get("extra") or ""
                    if host:
                        urls.append(host + base_url + extra)
                if not urls:
                    continue
                # 优先非 pcdn/mcdn 稳定节点
                urls.sort(key=lambda u: -_cdn_rank(u))
                pref = 2 if cname == "avc" else 1
                candidates.append((pref, fname, cname, cd, urls))
    if not candidates:
        return {"ok": False, "room_id": real_id, "live_status": live_status,
                "error": "该直播间暂无可用的 fMP4 直播流"}
    candidates.sort(key=lambda x: -x[0])
    _, fname, cname, cd, urls = candidates[0]
    accept_qn = [int(x) for x in (cd.get("accept_qn") or []) if x]
    cur_qn = int(cd.get("current_qn") or qn_i)
    qualities = [{"qn": q, "desc": qn_map.get(q, str(q))} for q in accept_qn]
    info = {
        "ok": True,
        "room_id": real_id,
        "live_status": live_status,
        "format": fname,
        "codec": cname,
        "current_qn": cur_qn,
        "qualities": qualities,
        "urls": urls,
    }
    with _LIVE_LOCK:
        if len(_LIVE_STREAM_CACHE) > 64:
            oldest = min(_LIVE_STREAM_CACHE.items(), key=lambda kv: kv[1][0])[0]
            _LIVE_STREAM_CACHE.pop(oldest, None)
        _LIVE_STREAM_CACHE[key] = (now, copy.deepcopy(info))
    return info


def _parse_fmp4_m3u8(m3u8_url, text):
    init_url = ""
    media_seq = 0
    target_dur = 1.0
    segments = []
    cur_dur = 1.0
    cur_key = False
    seq_idx = 0
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        if line.startswith("#EXT-X-MEDIA-SEQUENCE:"):
            try:
                media_seq = int(line.split(":", 1)[1].strip())
            except ValueError:
                pass
        elif line.startswith("#EXT-X-TARGETDURATION:"):
            try:
                target_dur = float(line.split(":", 1)[1].strip())
            except ValueError:
                pass
        elif line.startswith("#EXT-X-MAP:"):
            m = re.search(r'URI="([^"]+)"', line)
            if m:
                init_url = urllib.parse.urljoin(m3u8_url, m.group(1))
        elif line.startswith("#EXT-BILI-AUX:"):
            parts = line.split(":", 1)[1].split("|")
            cur_key = (len(parts) >= 2 and parts[1].strip().upper() == "K")
        elif line.startswith("#EXTINF:"):
            val = line.split(":", 1)[1].split(",", 1)[0].strip()
            try:
                cur_dur = float(val)
            except ValueError:
                cur_dur = 1.0
        elif not line.startswith("#"):
            seg_abs = urllib.parse.urljoin(m3u8_url, line)
            segments.append({
                "seq": media_seq + seq_idx,
                "duration": cur_dur,
                "keyframe": cur_key,
                "abs_url": seg_abs,
            })
            seq_idx += 1
            cur_dur = 1.0
            cur_key = False
    return {
        "init_abs": init_url,
        "media_sequence": media_seq,
        "target_duration": target_dur,
        "segments": segments,
    }


def live_play_manifest(room_id, qn=10000, line=0, force_refresh=False):
    rid = _extract_live_room_id(room_id)
    if rid <= 0:
        return {"ok": False, "error": "直播间号无效"}
    qn_i = int(qn or 10000)
    line_i = max(0, int(line or 0))
    info = _live_get_stream_info(rid, qn=qn_i, force_refresh=force_refresh)
    if not info.get("ok"):
        return info

    urls = info.get("urls") or []
    if not urls:
        return {"ok": False, "error": "暂无可用直播线路"}
    if line_i >= len(urls):
        line_i = 0

    hdr = _live_headers(with_cookie=False)
    order = [line_i] + [i for i in range(len(urls)) if i != line_i]
    m3u8_txt = None
    used_url = ""
    used_line = line_i
    last_err = None

    for attempt_refresh in range(2):
        for idx in order:
            u = urls[idx]
            try:
                raw = http_get(u, headers=hdr, timeout=6, attempts=1, raw=True)
                txt = raw.decode("utf-8", "replace")
                if "#EXTM3U" in txt:
                    m3u8_txt = txt
                    used_url = u
                    used_line = idx
                    break
            except Exception as e:
                last_err = e
        if m3u8_txt is not None:
            break
        if attempt_refresh == 0 and not force_refresh:
            info = _live_get_stream_info(rid, qn=qn_i, force_refresh=True)
            if not info.get("ok"):
                return info
            urls = info.get("urls") or []
            if not urls:
                break
            order = list(range(len(urls)))
        else:
            break

    if m3u8_txt is None:
        return {"ok": False, "error": "拉取直播流失败: %s" % (last_err or "线路无响应")}

    parsed = _parse_fmp4_m3u8(used_url, m3u8_txt)
    init_abs = parsed.get("init_abs") or ""
    mime = _sniff_fmp4_mime(b"", info.get("codec") or "avc")
    init_tok = ""
    if init_abs:
        now = time.monotonic()
        with _LIVE_LOCK:
            cached_init = _LIVE_INIT_CACHE.get(init_abs)
        if cached_init and now - cached_init[0] < 120.0:
            mime = cached_init[2]
        else:
            try:
                ib = http_get(init_abs, headers=hdr, timeout=6, attempts=1, raw=True)
                mime = _sniff_fmp4_mime(ib, info.get("codec") or "avc")
                with _LIVE_LOCK:
                    if len(_LIVE_INIT_CACHE) > 48:
                        oldest = min(_LIVE_INIT_CACHE.items(), key=lambda kv: kv[1][0])[0]
                        _LIVE_INIT_CACHE.pop(oldest, None)
                    _LIVE_INIT_CACHE[init_abs] = (now, ib, mime)
            except Exception:
                pass
        init_tok = _register_live_seg(init_abs, is_init=True)

    segs_out = []
    for seg in parsed.get("segments") or []:
        tok = _register_live_seg(seg["abs_url"], is_init=False)
        segs_out.append({
            "seq": seg["seq"],
            "duration": seg["duration"],
            "keyframe": seg["keyframe"],
            "token": tok,
        })

    return {
        "ok": True,
        "room_id": info["room_id"],
        "live_status": info["live_status"],
        "format": info["format"],
        "codec": info["codec"],
        "mime": mime,
        "current_qn": info["current_qn"],
        "qualities": info["qualities"],
        "line": used_line,
        "lines_count": len(urls),
        "target_duration": parsed["target_duration"],
        "media_sequence": parsed["media_sequence"],
        "init_token": init_tok,
        "segments": segs_out,
    }


def live_fetch_segment(token):
    tok = str(token or "").strip()
    if not tok:
        return None, "missing token"
    now = time.monotonic()
    with _LIVE_LOCK:
        rec = _LIVE_SEG_TOKENS.get(tok)
    if not rec or now - rec[0] > 180.0:
        return None, "segment expired"
    _, url, is_init = rec
    if is_init:
        with _LIVE_LOCK:
            ci = _LIVE_INIT_CACHE.get(url)
        if ci and now - ci[0] < 120.0:
            return ci[1], None
    try:
        data = http_get(url, headers=_live_headers(with_cookie=False), timeout=8, attempts=1, raw=True)
        return data, None
    except Exception as e:
        return None, str(e)


def live_send_danmaku(room_id, msg, color=16777215):
    rid = _extract_live_room_id(room_id)
    text = str(msg or "").strip()
    if rid <= 0:
        return {"ok": False, "error": "直播间号无效"}
    if not text:
        return {"ok": False, "error": "弹幕内容不能为空"}
    ck = _load_cookie()
    csrf = ck.get("bili_jct") or ""
    if not ck.get("SESSDATA") or not csrf:
        return {"ok": False, "error": "请先登录哔哩哔哩账号后再发送直播弹幕"}
    form = {
        "bubble": 0,
        "msg": text[:30],
        "color": int(color or 16777215),
        "mode": 1,
        "room_type": 0,
        "jumpfrom": 0,
        "reply_mid": 0,
        "fontsize": 25,
        "rnd": int(time.time()),
        "roomid": rid,
        "csrf": csrf,
        "csrf_token": csrf,
    }
    try:
        j = http_post(LIVE_API + "/msg/send", data=form, headers=_live_headers(with_cookie=True), timeout=8)
        if j.get("code") == 0 and not j.get("msg"):
            return {"ok": True}
        return {"ok": False, "error": j.get("message") or j.get("msg") or ("发送失败(%s)" % j.get("code"))}
    except Exception as e:
        return {"ok": False, "error": "发送弹幕失败: %s" % e}


class _LiveDanmakuRoom:
    """单个直播间的纯标准库 RFC6455 WebSocket 弹幕接收器 (无订阅 45s 自动关闭)."""

    def __init__(self, room_id):
        self.room_id = int(room_id)
        self.lock = threading.Lock()
        self.last_poll = time.monotonic()
        self.seq = 0
        self.items = []
        self.seen_hist = set()
        self.online = 0
        self.watched_text = ""
        self.connected = False
        self.ever_connected = False
        self.live_ended = False
        self.stop_ev = threading.Event()
        self.sock = None
        # 本机登录账号 uid: 用于给"自己发的弹幕"打标记
        try:
            self.uid = int((_load_cookie() or {}).get("DedeUserID") or 0)
        except (TypeError, ValueError):
            self.uid = 0
        self.thread = threading.Thread(target=self._run, name="bili-live-dm-%d" % self.room_id, daemon=True)
        self.thread.start()

    def _push(self, item):
        with self.lock:
            self.seq += 1
            entry = dict(item, seq=self.seq)
            self.items.append(entry)
            if len(self.items) > 220:
                self.items = self.items[-180:]

    def _load_history(self):
        try:
            j = http_get(LIVE_API + "/xlive/web-room/v1/dM/gethistory?roomid=%d" % self.room_id,
                         headers=_live_headers(with_cookie=True), timeout=6, attempts=1)
            for m in ((j.get("data") or {}).get("room") or [])[-12:]:
                text = str(m.get("text") or "").strip()
                user = str(m.get("nickname") or "").strip()
                tl = str(m.get("timeline") or "")
                sig = (tl, user, text)
                if not text or sig in self.seen_hist:
                    continue
                self.seen_hist.add(sig)
                self._push({
                    "type": "dm",
                    "text": text,
                    "user": user,
                    "color": "#ffffff",
                    "ts": time.time(),
                    "history": True,
                })
        except Exception:
            pass

    @staticmethod
    def _pack_bili(op, body):
        return struct.pack(">IHHII", 16 + len(body), 16, 1, op, 1) + body

    @staticmethod
    def _ws_send(sock, opcode, payload):
        mask = os.urandom(4)
        n = len(payload)
        head = bytearray([0x80 | (opcode & 0x0F)])
        if n < 126:
            head.append(0x80 | n)
        elif n < 65536:
            head.append(0x80 | 126)
            head.extend(struct.pack(">H", n))
        else:
            head.append(0x80 | 127)
            head.extend(struct.pack(">Q", n))
        head.extend(mask)
        masked = bytes(b ^ mask[i & 3] for i, b in enumerate(payload))
        sock.sendall(bytes(head) + masked)

    def _unpack_bili(self, data):
        pos = 0
        out = []
        n = len(data)
        while pos + 16 <= n:
            plen, hlen, ver, op, _ = struct.unpack(">IHHII", data[pos:pos + 16])
            if plen < 16 or hlen < 16 or pos + plen > n:
                break
            body = data[pos + hlen:pos + plen]
            pos += plen
            if ver == 2:
                try:
                    out.extend(self._unpack_bili(zlib.decompress(body)))
                except Exception:
                    pass
            elif op == 3 and len(body) >= 4:
                pop = struct.unpack(">I", body[:4])[0]
                out.append({"cmd": "_POP", "val": pop})
            elif op == 5:
                try:
                    out.append(json.loads(body.decode("utf-8", "replace")))
                except Exception:
                    pass
            elif op == 8:
                out.append({"cmd": "_AUTH_OK"})
        return out

    def _handle_msg(self, m):
        cmd = str(m.get("cmd") or "")
        if cmd == "_AUTH_OK":
            self.connected = True
            self.ever_connected = True
            return
        if cmd == "_POP":
            val = int(m.get("val") or 0)
            if val > 0:
                with self.lock:
                    if not self.online:
                        self.online = val
            return
        if cmd.startswith("DANMU_MSG"):
            info = m.get("info") or []
            text = str(info[1]).strip() if len(info) > 1 else ""
            if not text:
                return
            user = ""
            if len(info) > 2 and isinstance(info[2], list) and len(info[2]) > 1:
                user = str(info[2][1] or "").strip()
            color_int = 16777215
            if len(info) > 0 and isinstance(info[0], list) and len(info[0]) > 3:
                try:
                    color_int = int(info[0][3] or 16777215)
                except (TypeError, ValueError):
                    color_int = 16777215
            color_hex = "#%06x" % (color_int & 0xFFFFFF)
            uid = 0
            if len(info) > 2 and isinstance(info[2], list) and info[2]:
                try:
                    uid = int(info[2][0] or 0)
                except (TypeError, ValueError):
                    uid = 0
            self._push({"type": "dm", "text": text, "user": user, "color": color_hex,
                        "ts": time.time(), "self": bool(self.uid and uid == self.uid)})
            return
        if cmd == "SUPER_CHAT_MESSAGE":
            d = m.get("data") or {}
            text = str(d.get("message") or "").strip()
            user = str((d.get("user_info") or {}).get("uname") or "").strip()
            price = int(d.get("price") or 0)
            if text:
                self._push({
                    "type": "sc",
                    "text": text,
                    "user": user,
                    "price": price,
                    "color": str(d.get("background_bottom_color") or "#e85d75"),
                    "ts": time.time(),
                })
            return
        if cmd == "WATCHED_CHANGE":
            d = m.get("data") or {}
            txt = str(d.get("text_large") or d.get("text_small") or "").strip()
            num = int(d.get("num") or 0)
            with self.lock:
                if txt:
                    self.watched_text = txt
                if num > 0:
                    self.online = num
            return
        if cmd == "ONLINE_RANK_COUNT":
            num = int((m.get("data") or {}).get("count") or 0)
            if num > 0:
                with self.lock:
                    self.online = num
            return
        if cmd == "PREPARING":
            self.live_ended = True
        elif cmd == "LIVE":
            self.live_ended = False

    def _connect_once(self):
        _ensure_buvid()
        hdr = _live_headers(with_cookie=True)
        dm = http_get(LIVE_API + "/xlive/web-room/v1/index/getDanmuInfo?" + _wbi_sign({"id": self.room_id, "type": 0}),
                      headers=hdr, timeout=8, attempts=1)
        data = dm.get("data") or {}
        token = str(data.get("token") or "")
        hosts = data.get("host_list") or [{"host": "broadcastlv.chat.bilibili.com", "wss_port": 443}]
        hinfo = hosts[0]
        host = str(hinfo.get("host") or "broadcastlv.chat.bilibili.com")
        port = int(hinfo.get("wss_port") or 443)

        raw = open_tcp(host, port, timeout=8, scheme="https")
        ctx = ssl.create_default_context()
        sock = ctx.wrap_socket(raw, server_hostname=host)
        self.sock = sock
        try:
            ws_key = base64.b64encode(os.urandom(16)).decode("ascii")
            req = (
                "GET /sub HTTP/1.1\r\n"
                "Host: %s:%d\r\n"
                "Upgrade: websocket\r\n"
                "Connection: Upgrade\r\n"
                "Sec-WebSocket-Key: %s\r\n"
                "Sec-WebSocket-Version: 13\r\n"
                "Origin: https://live.bilibili.com\r\n"
                "User-Agent: %s\r\n\r\n" % (host, port, ws_key, UA)
            ).encode("utf-8")
            sock.sendall(req)
            rbuf = b""
            while b"\r\n\r\n" not in rbuf:
                chunk = sock.recv(4096)
                if not chunk:
                    raise EOFError("handshake closed")
                rbuf += chunk
                if len(rbuf) > 65536:
                    raise ValueError("handshake overflow")
            head, rbuf = rbuf.split(b"\r\n\r\n", 1)
            if b"101" not in head.split(b"\r\n", 1)[0]:
                raise ValueError("ws upgrade rejected")

            ck = _load_cookie()
            try:
                uid = int(ck.get("DedeUserID") or 0)
            except (TypeError, ValueError):
                uid = 0
            buvid = str(ck.get("buvid3") or _buvid or "")
            auth = json.dumps({
                "uid": uid,
                "roomid": self.room_id,
                "protover": 2,
                "buvid": buvid,
                "platform": "web",
                "type": 2,
                "key": token,
            }, separators=(",", ":")).encode("utf-8")
            self._ws_send(sock, 0x2, self._pack_bili(7, auth))
            last_hb = time.monotonic()
            sock.settimeout(2.0)

            def recv_exact(cnt):
                nonlocal rbuf
                while len(rbuf) < cnt:
                    c = sock.recv(16384)
                    if not c:
                        raise EOFError("ws eof")
                    rbuf += c
                out_b, rbuf = rbuf[:cnt], rbuf[cnt:]
                return out_b

            while not self.stop_ev.is_set():
                now = time.monotonic()
                if now - self.last_poll > 45.0:
                    self.stop_ev.set()
                    break
                if now - last_hb >= 28.0:
                    self._ws_send(sock, 0x2, self._pack_bili(2, b"[object Object]"))
                    last_hb = now
                try:
                    b1, b2 = recv_exact(2)
                except socket.timeout:
                    continue
                op = b1 & 0x0F
                ln = b2 & 0x7F
                if ln == 126:
                    ln = struct.unpack(">H", recv_exact(2))[0]
                elif ln == 127:
                    ln = struct.unpack(">Q", recv_exact(8))[0]
                mask = recv_exact(4) if (b2 & 0x80) else None
                payload = recv_exact(ln) if ln else b""
                if mask:
                    payload = bytes(b ^ mask[i & 3] for i, b in enumerate(payload))
                if op == 0x8:
                    break
                if op == 0x9:
                    self._ws_send(sock, 0xA, payload)
                    continue
                if op in (0x1, 0x2) and payload:
                    for m in self._unpack_bili(payload):
                        self._handle_msg(m)
        finally:
            self.connected = False
            try:
                sock.close()
            except Exception:
                pass
            self.sock = None

    def _run(self):
        threading.Thread(target=self._load_history, daemon=True).start()
        backoff = 1.5
        while not self.stop_ev.is_set():
            if time.monotonic() - self.last_poll > 45.0:
                break
            try:
                self._connect_once()
                backoff = 1.5
            except Exception:
                pass
            if self.stop_ev.wait(backoff):
                break
            backoff = min(backoff * 1.8, 10.0)
        with _LIVE_DM_LOCK:
            if _LIVE_DM_HUB.get(self.room_id) is self:
                _LIVE_DM_HUB.pop(self.room_id, None)

    def poll(self, since=0):
        self.last_poll = time.monotonic()
        since_i = int(since or 0)
        with self.lock:
            items = [it for it in self.items if it["seq"] > since_i]
            return {
                "ok": True,
                "room_id": self.room_id,
                "seq": self.seq,
                "items": items[-80:],
                "online": self.online,
                "watched_text": self.watched_text,
                "connected": self.connected,
                "state": "connected" if self.connected else ("reconnecting" if self.ever_connected else "connecting"),
                "live_ended": self.live_ended,
            }

    def close(self):
        self.stop_ev.set()
        s = self.sock
        if s is not None:
            try:
                s.close()
            except Exception:
                pass


_LIVE_DM_LOCK = threading.Lock()
_LIVE_DM_HUB = {}  # room_id -> _LiveDanmakuRoom


def live_danmaku_poll(room_id, since=0):
    rid = _extract_live_room_id(room_id)
    if rid <= 0:
        return {"ok": False, "items": [], "seq": 0, "error": "直播间号无效"}
    with _LIVE_DM_LOCK:
        # 清理超时的房间连接, 同时最多保持 4 个活跃直播弹幕连接
        now = time.monotonic()
        for k, r in list(_LIVE_DM_HUB.items()):
            if now - r.last_poll > 50.0:
                _LIVE_DM_HUB.pop(k, None)
                r.close()
        room = _LIVE_DM_HUB.get(rid)
        if room is None or room.stop_ev.is_set():
            if len(_LIVE_DM_HUB) >= 4:
                oldest_k = min(_LIVE_DM_HUB.items(), key=lambda kv: kv[1].last_poll)[0]
                old_r = _LIVE_DM_HUB.pop(oldest_k, None)
                if old_r:
                    old_r.close()
            room = _LiveDanmakuRoom(rid)
            _LIVE_DM_HUB[rid] = room
    return room.poll(since)


def live_danmaku_close(room_id):
    rid = _extract_live_room_id(room_id)
    if rid <= 0:
        return {"ok": True}
    with _LIVE_DM_LOCK:
        room = _LIVE_DM_HUB.pop(rid, None)
    if room:
        room.close()
    return {"ok": True}
