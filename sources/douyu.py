# -*- coding: utf-8 -*-
"""斗鱼直播音源: 热门/分区/关注直播、搜索与房间号直达、登录 Cookie 管理、
纯 Python getEncryption+getH5PlayV1 取流、以及纯标准库 WSS 实时弹幕。"""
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

from . import secure_store
from .common import http_get, http_post, UA, data_dir, open_tcp

DATA_DIR = data_dir()
COOKIE_FILE = os.path.join(DATA_DIR, "douyu_cookie.json")
HISTORY_FILE = os.path.join(DATA_DIR, "douyu_history.json")
_HISTORY_LOCK = threading.Lock()
_HISTORY_LIMIT = 100
DEFAULT_DID = "10000000000000000000000000001501"

_COOKIE_KEYS = (
    # 账号与鉴权: 取流接口会校验设备标识(acf_did)与 JWT, 缺任一项都会 403
    "acf_uid", "acf_auth", "acf_ltkid", "acf_biz", "acf_stk", "acf_did",
    "acf_username", "acf_nickname", "acf_avatar", "acf_ccn", "acf_ct",
    "acf_dmjwt_token", "acf_groupid", "acf_jwt_token", "acf_phonestatus",
    "acf_ssid", "acf_web_id",
    # 设备与主站 token
    "dy_did", "dy_auth", "dy_csrf_token", "dy_accounts_main",
    "PHPSESSID", "LTP0", "last_login_way",
)
_ROOM_URL_RE = re.compile(r"douyu\.com/(?:topic/[^?\s/]+\?rid=|beta/)?(\d{1,12})", re.I)

_LOCK = threading.Lock()
_AREAS_CACHE = (0.0, [])
_ENC_CACHE = {}       # did -> (expire_ts, data_dict)
_FLV_TOKENS = {}      # token -> (ts, url, headers)
_cookie_override = threading.local()

_DOUYU_COLORS = {
    "1": "#ff2d2d",
    "2": "#1e87f0",
    "3": "#7ac84b",
    "4": "#ff7f00",
    "5": "#9b39f4",
    "6": "#ff69b4",
}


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
    """读取本机磁盘保存的斗鱼登录 Cookie 字典(用于加密上传至 KOOK 持久房间)."""
    d = secure_store.load_json(COOKIE_FILE)
    if not isinstance(d, dict) or not d.get("acf_uid"):
        return {}
    return {k: str(d[k]) for k in _COOKIE_KEYS if d.get(k)}


def _load_cookie():
    if hasattr(_cookie_override, "value"):
        return dict(_cookie_override.value)
    d = secure_store.load_json(COOKIE_FILE)
    return d if isinstance(d, dict) else {}


def _cookie_str():
    ck = _load_cookie()
    parts = ["%s=%s" % (k, v) for k, v in ck.items() if v]
    return "; ".join(parts) if parts else ""


def _did():
    ck = _load_cookie()
    return str(ck.get("dy_did") or ck.get("acf_did") or DEFAULT_DID)


def _headers(with_cookie=True):
    h = {
        "User-Agent": UA,
        "Referer": "https://www.douyu.com/",
        "Origin": "https://www.douyu.com",
    }
    if with_cookie:
        ck = _cookie_str()
        if ck:
            h["Cookie"] = ck
    return h


def _save_cookie(ck):
    if not ck.get("acf_uid"):
        return False
    keep = {k: str(ck[k]) for k in _COOKIE_KEYS if ck.get(k)}
    secure_store.save_json(COOKIE_FILE, keep)
    return True


def logout():
    try:
        if os.path.exists(COOKIE_FILE):
            os.remove(COOKIE_FILE)
        return {"ok": True}
    except Exception as e:
        return {"error": str(e)}


def _decode_name(raw):
    if not raw:
        return ""
    try:
        return urllib.parse.unquote(str(raw)).strip()
    except Exception:
        return str(raw).strip()


def status():
    """返回斗鱼登录状态: {logged_in, uname, uid}."""
    ck = _load_cookie()
    uid = str(ck.get("acf_uid") or "").strip()
    has_auth = bool(ck.get("acf_auth") or ck.get("acf_ltkid") or ck.get("acf_stk"))
    if not uid or not has_auth:
        return {"logged_in": False}
    uname = _decode_name(ck.get("acf_nickname") or ck.get("acf_username") or ("斗鱼用户" + uid))
    try:
        j = http_get(
            "https://www.douyu.com/wgapi/livenc/liveweb/follow/list?page=1&limit=1",
            headers=_headers(with_cookie=True),
            timeout=6,
            attempts=1,
        )
        err = j.get("error") if "error" in j else j.get("code")
        if err == 0:
            return {"logged_in": True, "uname": uname, "uid": uid}
        return {"logged_in": False, "error": j.get("msg") or "登录态已过期"}
    except Exception:
        return {"logged_in": True, "uname": uname, "uid": uid}


def manual_cookie(raw):
    """解析并保存斗鱼 Cookie."""
    ck = {}
    for seg in (raw or "").replace("\n", ";").split(";"):
        if "=" in seg:
            k, v = seg.split("=", 1)
            k = k.strip()
            if k in _COOKIE_KEYS:
                ck[k] = v.strip()
    if not ck.get("acf_uid") or not (ck.get("acf_auth") or ck.get("acf_ltkid") or ck.get("acf_stk")):
        return {"ok": False, "error": "Cookie 中未找到有效的斗鱼登录凭据（需包含 acf_uid 与 acf_auth/acf_ltkid）"}
    if not _save_cookie(ck):
        return {"ok": False, "error": "保存失败"}
    st = status()
    if not st.get("logged_in"):
        return {"ok": False, "error": st.get("error") or "斗鱼 Cookie 无效或已过期"}
    return {"ok": True, "logged_in": True, "uname": st.get("uname", ""), "uid": st.get("uid", "")}


def _https(url):
    u = str(url or "").strip()
    if not u:
        return ""
    if u.startswith("//"):
        return "https:" + u
    if u.startswith("http://"):
        return "https://" + u[7:]
    return u


def _clean_text(text):
    if not text:
        return ""
    return html.unescape(re.sub(r"<[^>]+>", "", str(text))).strip()


def _extract_room_id(keyword):
    s = str(keyword or "").strip()
    if not s:
        return 0
    if re.fullmatch(r"\d{1,12}", s):
        return int(s)
    m = _ROOM_URL_RE.search(s)
    if m:
        return int(m.group(1))
    return 0


def _avatar_url(av):
    u = str(av or "").strip()
    if not u:
        return ""
    if u.startswith(("http://", "https://", "//")):
        return _https(u)
    return "https://apic.douyucdn.cn/upload/%s_middle.jpg" % u.lstrip("/")


def _parse_hot(val):
    if isinstance(val, (int, float)):
        return int(val)
    s = str(val or "").strip()
    if not s:
        return 0
    try:
        if s.endswith("亿"):
            return int(float(s[:-1]) * 100000000)
        if s.endswith("万"):
            return int(float(s[:-1]) * 10000)
        return int(float(s))
    except ValueError:
        return 0


def _norm_room(it, kind="mix"):
    if not isinstance(it, dict):
        return None
    rid = int(it.get("rid") or it.get("room_id") or 0)
    if rid <= 0:
        return None
    if kind == "search":
        title = _clean_text(it.get("roomName") or ("斗鱼直播间 %d" % rid))
        uname = _clean_text(it.get("nickName") or "")
        cover = _https(it.get("roomSrc") or it.get("room_src"))
        face = _avatar_url(it.get("avatar"))
        online = _parse_hot(it.get("hot"))
        area = _clean_text(it.get("cateName") or "")
        live_status = 1 if int(it.get("isLive") if it.get("isLive") is not None else 1) == 1 else 0
    elif kind == "follow":
        title = _clean_text(it.get("room_name") or it.get("rn") or ("斗鱼直播间 %d" % rid))
        uname = _clean_text(it.get("nickname") or it.get("nn") or "")
        cover = _https(it.get("room_src") or it.get("rs16") or it.get("room_pic"))
        face = _avatar_url(it.get("avatar_small") or it.get("avatar") or it.get("av"))
        online = _parse_hot(it.get("online") or it.get("ol"))
        area = _clean_text(it.get("game_name") or it.get("c2name") or "")
        show_st = int(it.get("show_status") if it.get("show_status") is not None else 1)
        loop = int(it.get("videoLoop") or 0)
        live_status = 1 if (show_st == 1 and loop != 1) else (2 if loop == 1 else 0)
    else:
        title = _clean_text(it.get("rn") or it.get("room_name") or ("斗鱼直播间 %d" % rid))
        uname = _clean_text(it.get("nn") or it.get("nickname") or "")
        cover = _https(it.get("rs16") or it.get("rs1") or it.get("room_src"))
        face = _avatar_url(it.get("av"))
        online = _parse_hot(it.get("ol"))
        area = _clean_text(it.get("c2name") or "")
        live_status = 1
    return {
        "platform": "douyu",
        "room_id": rid,
        "uid": int(it.get("uid") or it.get("owner_uid") or 0),
        "title": title,
        "uname": uname,
        "face": face,
        "cover": cover,
        "online": online,
        "watched_text": "",
        "area_name": area,
        "parent_area": "",
        "live_status": live_status,
    }


def live_history():
    rooms = secure_store.load_json(HISTORY_FILE)
    return rooms if isinstance(rooms, list) else []


def watch_history():
    """本机最近播放在前，补充登录账号的观看历史。历史与弹幕均不借用一起看房间的账号。"""
    rooms = live_history()
    out = {"rooms": rooms, "local_count": len(rooms)}
    ck = export_cookie()
    if not ck:
        return out
    seen = {r["room_id"] for r in rooms}
    try:
        with use_cookie(ck):
            res = http_get("https://www.douyu.com/japi/watchHistory/apinc/getHistoryList?filterLive=0&view=0",
                           headers=_headers(), timeout=5, attempts=1)
        if str(res.get("error")) != "0" or not isinstance(res.get("data"), list):
            out["warning"] = res.get("msg") or "暂时无法读取斗鱼账号历史"
            return out
        for raw in res["data"]:
            try:
                item = json.loads(raw) if isinstance(raw, str) else raw
                room = _norm_room(item, "search")
            except (ValueError, TypeError):
                continue
            if room and room["room_id"] not in seen:
                seen.add(room["room_id"])
                rooms.append(room)
    except (OSError, ValueError, TypeError):
        out["warning"] = "暂时无法读取斗鱼账号历史"
    return out


def update_live_history(body):
    """只保留本机实际播放过的房间及展示信息，不保存鉴权、流地址或过时的开播状态。"""
    with _HISTORY_LOCK:
        if body.get("clear") is True:
            rooms = []
        else:
            rid = _extract_room_id(body.get("room_id"))
            if rid <= 0:
                return {"ok": False, "error": "斗鱼直播间号无效"}
            item = {"platform": "douyu", "room_id": rid, "watched_at": int(time.time())}
            for key in ("title", "uname", "area_name", "cover"):
                item[key] = str(body.get(key) or "")[:1024 if key == "cover" else 128]
            rooms = [item] + [r for r in live_history() if r.get("room_id") != rid]
        secure_store.save_json(HISTORY_FILE, rooms[:_HISTORY_LIMIT])
    return {"ok": True}


def live_areas():
    global _AREAS_CACHE
    now = time.monotonic()
    exp, cached = _AREAS_CACHE
    if cached and now < exp:
        return {"areas": copy.deepcopy(cached)}
    base = [
        {"id": 0, "name": "全部"},
        {"id": -1, "name": "关注"},
    ]
    try:
        j = http_get("https://m.douyu.com/api/cate/list", headers=_headers(with_cookie=False), timeout=8, attempts=1)
        c1 = (j.get("data") or {}).get("cate1Info") or []
        for a in c1:
            aid = int(a.get("cate1Id") or 0)
            name = str(a.get("cate1Name") or "").strip()
            if aid > 0 and name:
                base.append({"id": aid, "name": name})
    except Exception:
        pass
    _AREAS_CACHE = (now + 1800, base)
    return {"areas": copy.deepcopy(base)}


def live_list(area_id=0, page=1, page_size=24):
    area_id = int(area_id or 0)
    page = max(1, min(int(page or 1), 100))
    page_size = max(1, min(int(page_size or 24), 60))

    if area_id == -1:
        if not _cookie_str():
            return {"rooms": [], "page": page, "has_more": False, "need_login": True,
                    "error": "登录斗鱼账号后可查看关注的正在直播"}
        j = http_get(
            "https://www.douyu.com/wgapi/livenc/liveweb/follow/list?page=%d&limit=%d" % (page, page_size),
            headers=_headers(with_cookie=True),
            timeout=8,
            attempts=1,
        )
        err = j.get("error") if "error" in j else j.get("code")
        if err != 0:
            return {"rooms": [], "page": page, "has_more": False,
                    "error": j.get("msg") or "获取斗鱼关注直播失败"}
        data = j.get("data") or {}
        raw = data.get("list") or []
        rooms = [r for r in (_norm_room(it, "follow") for it in raw) if r]
        # 关注列表把正在直播的排在最前面
        rooms.sort(key=lambda x: (0 if x["live_status"] == 1 else 1, -x["online"]))
        total = int(data.get("total") or 0)
        has_more = (page * page_size < total) if total else (len(rooms) >= page_size)
        return {"rooms": rooms, "page": page, "has_more": has_more, "total": total}

    # mixList 每页 120 条, 按 page_size 逻辑切片以保持流畅翻页
    api_page = ((page - 1) * page_size) // 120 + 1
    offset = ((page - 1) * page_size) % 120
    path = "0_0/%d" % api_page if area_id <= 0 else "1_%d/%d" % (area_id, api_page)
    j = http_get("https://www.douyu.com/gapi/rkc/directory/mixList/" + path,
                 headers=_headers(with_cookie=False), timeout=8, attempts=1)
    if j.get("code") != 0:
        return {"rooms": [], "page": page, "has_more": False, "error": "获取斗鱼直播列表失败"}
    data = j.get("data") or {}
    raw = data.get("rl") or []
    sliced = raw[offset:offset + page_size]
    rooms = [r for r in (_norm_room(it, "mix") for it in sliced) if r]
    pgcnt = int(data.get("pgcnt") or 1)
    has_more = (offset + page_size < len(raw)) or (api_page < pgcnt)
    return {"rooms": rooms, "page": page, "has_more": has_more}


def live_room_info(room_id):
    rid = _extract_room_id(room_id)
    if rid <= 0:
        return {"ok": False, "error": "斗鱼直播间号无效"}
    j = http_get("https://www.douyu.com/betard/%d" % rid, headers=_headers(with_cookie=True), timeout=8, attempts=1)
    rm = j.get("room") if isinstance(j, dict) else None
    if not isinstance(rm, dict) or not rm.get("room_id"):
        return {"ok": False, "error": "未找到该斗鱼直播间"}
    real_id = int(rm.get("room_id") or rid)
    show_st = int(rm.get("show_status") or 0)
    loop = int(rm.get("videoLoop") or 0)
    live_status = 1 if (show_st == 1 and loop != 1) else (2 if loop == 1 else 0)
    return {
        "ok": True,
        "platform": "douyu",
        "room_id": real_id,
        "uid": int(rm.get("owner_uid") or 0),
        "title": _clean_text(rm.get("room_name") or ("斗鱼直播间 %d" % real_id)),
        "uname": _clean_text(rm.get("nickname") or ""),
        "face": _avatar_url(rm.get("owner_avatar")),
        "cover": _https(rm.get("room_pic")),
        "online": _parse_hot((rm.get("room_biz_all") or {}).get("hot") or rm.get("online")),
        "watched_text": "",
        "fans": int(rm.get("fans_num") or 0),
        "area_name": _clean_text(rm.get("second_lvl_name") or ""),
        "parent_area": "",
        "description": _clean_text(rm.get("show_details") or ""),
        "live_status": live_status,
        "followed": False,
        "url": "https://www.douyu.com/%d" % real_id,
    }


def live_search(keyword, page=1):
    kw = str(keyword or "").strip()
    page = max(1, min(int(page or 1), 50))
    if not kw:
        return {"rooms": [], "page": page, "has_more": False}
    rooms = []
    seen = set()
    if page == 1:
        direct_id = _extract_room_id(kw)
        if direct_id > 0:
            try:
                info = live_room_info(direct_id)
                if info.get("ok") and info.get("room_id"):
                    rooms.append({
                        "platform": "douyu",
                        "room_id": info["room_id"],
                        "uid": info["uid"],
                        "title": info["title"],
                        "uname": info["uname"],
                        "face": info["face"],
                        "cover": info["cover"],
                        "online": info["online"],
                        "watched_text": "",
                        "area_name": info["area_name"],
                        "parent_area": "",
                        "live_status": info["live_status"],
                    })
                    seen.add(info["room_id"])
            except Exception:
                pass
    try:
        url = "https://www.douyu.com/japi/search/api/searchShow?" + urllib.parse.urlencode({
            "kw": kw,
            "page": page,
            "pageSize": 20,
        })
        j = http_get(url, headers=_headers(with_cookie=False), timeout=8, attempts=1)
        data = j.get("data") or {}
        raw = data.get("relateShow") or []
        for it in raw:
            r = _norm_room(it, "search")
            if r and r["room_id"] not in seen:
                seen.add(r["room_id"])
                rooms.append(r)
        total = int(data.get("total") or 0)
        has_more = (page * 20 < total) if total else (len(raw) >= 20)
    except Exception:
        has_more = False
    return {"rooms": rooms, "page": page, "has_more": has_more}


def search(keyword, limit=30, page=1):
    """兼容 MusicHub 统一搜索入口."""
    res = live_search(keyword, page=page)
    return {
        "songs": [],
        "live_rooms": res.get("rooms") or [],
        "platform": "douyu",
        "page": res.get("page", 1),
        "has_more": bool(res.get("has_more")),
    }


def _get_encryption(did, headers, force=False):
    now = time.time()
    # 取流参数与请求身份绑定，同设备切换房间账号后不能复用旧参数。
    cache_key = (did, hashlib.sha256(headers.get("Cookie", "").encode()).digest())
    if not force:
        with _LOCK:
            rec = _ENC_CACHE.get(cache_key)
            if rec and now < rec[0] - 30:
                return copy.deepcopy(rec[1])
    j = http_get(
        "https://www.douyu.com/wgapi/livenc/liveweb/websec/getEncryption?did=" + urllib.parse.quote(did),
        headers=headers,
        timeout=8,
        attempts=1,
    )
    if str(j.get("error")) != "0" or not isinstance(j.get("data"), dict):
        raise ValueError("%s（%s）" % (j.get("msg") or "获取斗鱼取流参数失败", j.get("error")))
    d = j["data"]
    exp = float(d.get("expire_at") or (now + 300))
    with _LOCK:
        if len(_ENC_CACHE) >= 32:
            _ENC_CACHE.pop(next(iter(_ENC_CACHE)))
        _ENC_CACHE[cache_key] = (exp, copy.deepcopy(d))
    return d


def _register_flv_token(url, headers):
    now = time.monotonic()
    with _LOCK:
        if len(_FLV_TOKENS) > 120:
            cutoff = now - 600.0
            for k in [k for k, v in _FLV_TOKENS.items() if v[0] < cutoff]:
                _FLV_TOKENS.pop(k, None)
        tok = secrets.token_urlsafe(16)
        _FLV_TOKENS[tok] = (now, url, dict(headers))
        return tok


def live_resolve_flv(token):
    tok = str(token or "").strip()
    if not tok:
        return None, None, "missing token"
    now = time.monotonic()
    with _LOCK:
        rec = _FLV_TOKENS.get(tok)
    if not rec or now - rec[0] > 900.0:
        return None, None, "stream expired"
    return rec[1], rec[2], None


def live_stream_info(room_id, rate=0, cdn=""):
    """通过斗鱼官方 getEncryption + getH5PlayV1 获取 HTTP-FLV 直播流与画质/线路列表."""
    rid = _extract_room_id(room_id)
    if rid <= 0:
        return {"ok": False, "error": "斗鱼直播间号无效"}
    ck = _load_cookie()
    # 保持同一次取流使用同一份登录态。只发到斗鱼官方接口，绝不转发给 FLV CDN。
    with use_cookie(ck):
        headers = _headers()
        did = _did()
    source = "房间账号" if getattr(_cookie_override, "value", None) else "本机账号"
    if not headers.get("Cookie"):
        source = "游客"
    requested = rate_i = int(rate or 0)
    cdn_s = str(cdn or "").strip()
    notices = []

    last_err = None
    data = None
    for attempt in range(3):
        try:
            enc = _get_encryption(did, headers, force=(attempt > 0))
            rand_str = str(enc.get("rand_str") or "")
            enc_time = int(enc.get("enc_time") or 1)
            key = str(enc.get("key") or "")
            enc_data = str(enc.get("enc_data") or "")
            is_special = int(enc.get("is_special") or 0)
            ts = int(time.time())
            u = rand_str
            for _ in range(enc_time):
                u = hashlib.md5((u + key).encode("utf-8")).hexdigest()
            salt = "" if is_special else ("%d%d" % (rid, ts))
            auth = hashlib.md5((u + key + salt).encode("utf-8")).hexdigest()
            form = {
                "enc_data": enc_data,
                "tt": str(ts),
                "did": did,
                "auth": auth,
                "cdn": cdn_s,
                "rate": str(rate_i),
                "hevc": "0",
                "fa": "0",
                "ive": "0",
            }
            j = http_post(
                "https://www.douyu.com/lapi/live/getH5PlayV1/%d" % rid,
                data=form,
                headers=headers,
                timeout=8,
                attempts=1,
            )
            result = j.get("data") or {}
            err_code = str(j.get("error"))
            if err_code == "0" and isinstance(result, dict) and result.get("rtmp_url") and result.get("rtmp_live"):
                data = result
                break
            if err_code == "-5":
                return {"ok": False, "room_id": rid, "live_status": 0, "error": j.get("msg") or "主播当前未开播"}
            last_err = "未返回可播放的直播流" if err_code == "0" else str(j.get("msg") or err_code)
        except Exception as e:
            err_code = ""
            last_err = str(e)
        if headers.get("Cookie") and (err_code in ("401", "403", "-403") or
                                      re.search(r"401|403|未登录|登录失效|登录已过期", last_err)):
            notices.append(source + "未通过斗鱼验证，已切换到游客画质，请检查登录状态并重新同步账号")
            source, did, headers = "游客", DEFAULT_DID, _headers(with_cookie=False)
        elif cdn_s:
            # 某条线路不提供所选画质时，先保留画质，让平台重新分配线路。
            cdn_s = ""
            notices.append("所选线路不可用，已自动选线")
        elif rate_i and err_code and (attempt or err_code not in ("-9", "-15")):
            rate_i = 0
        elif attempt:
            break
    if not data:
        return {"ok": False, "room_id": rid, "error": "获取斗鱼直播流失败: %s" % (last_err or "未知错误")}

    rtmp_url = str(data.get("rtmp_url") or "").rstrip("/")
    rtmp_live = str(data.get("rtmp_live") or "").lstrip("/")
    flv_url = rtmp_url + "/" + rtmp_live
    tok = _register_flv_token(flv_url, {"User-Agent": UA, "Referer": "https://www.douyu.com/"})

    qualities = []
    for m in data.get("multirates") or []:
        if not isinstance(m, dict) or not str(m.get("rate")).isdigit():
            continue
        rval = int(m["rate"])
        name = str(m.get("name") or ("画质%d" % rval))
        qualities.append({"qn": rval, "desc": name})
    cdns = []
    for c in data.get("cdnsWithName") or []:
        if not isinstance(c, dict) or not c.get("cdn"):
            continue
        cdns.append({"cdn": str(c["cdn"]), "name": str(c.get("name") or c["cdn"])})

    actual = int(data["rate"]) if str(data.get("rate")).isdigit() else None
    labels = {q["qn"]: q["desc"] for q in qualities}
    if actual is not None and actual != requested:
        want = labels.get(requested, "原画" if requested == 0 else "所选画质")
        got = labels.get(actual, "原画" if actual == 0 else "其他画质")
        notices.append("斗鱼未提供%s，实际播放%s" % (want, got))
    return {
        "ok": True,
        "platform": "douyu",
        "room_id": int(data.get("room_id") or rid),
        "live_status": 1,
        "format": "flv",
        "stream_token": tok,
        "current_qn": actual,
        "account_source": source,
        "quality_notice": "。".join(notices),
        "qualities": qualities,
        "current_cdn": str(data.get("rtmp_cdn") or cdn_s),
        "cdns": cdns,
    }


def _stt_unescape(val):
    return str(val or "").replace("@S", "/").replace("@A", "@")


class _DouyuDanmakuRoom:
    """斗鱼实时弹幕纯标准库 WSS 接收器 (无前端轮询 45s 自动断开)."""

    PORTS = (8506, 8505, 8504, 8503, 8502, 8501)

    def __init__(self, room_id):
        self.room_id = int(room_id)
        self.lock = threading.Lock()
        self.last_poll = time.monotonic()
        self.seq = 0
        self.items = []
        self.notice = ""
        self.connected = False
        self.ever_connected = False
        self.live_uid = str(_load_cookie().get("acf_uid") or "").strip()
        self.echo_seen = {}  # 本地已回显的弹幕文本 -> 时间, 用于丢弃服务端回传的同一条
        self.stop_ev = threading.Event()
        self.sock = None
        self.thread = threading.Thread(target=self._run, name="douyu-dm-%d" % self.room_id, daemon=True)
        self.thread.start()

    def _push(self, item):
        with self.lock:
            self.seq += 1
            entry = dict(item, seq=self.seq)
            self.items.append(entry)
            if len(self.items) > 220:
                self.items = self.items[-180:]

    @staticmethod
    def _pack_stt(msg):
        b = msg.encode("utf-8") + b"\x00"
        ln = len(b) + 8
        return struct.pack("<IIHH", ln, ln, 689, 0) + b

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
        sock.sendall(bytes(head) + bytes(b ^ mask[i & 3] for i, b in enumerate(payload)))

    def _parse_packets(self, data):
        pos = 0
        n = len(data)
        while pos + 12 <= n:
            plen = struct.unpack("<I", data[pos:pos + 4])[0]
            if plen < 8 or pos + plen + 4 > n:
                break
            body = data[pos + 12:pos + plen + 4].decode("utf-8", "replace")
            pos += plen + 4
            if "type@=loginres/" in body:
                self.connected = True
                self.ever_connected = True
                self.notice = ""
                continue
            if "type@=error/" in body or "type@=chatres/" in body:
                reply = _danmaku_reply(body)
                if reply and not reply["ok"]:
                    self.notice = reply["error"]
                continue
            if "type@=chatmsg/" in body:
                m_txt = re.search(r"(?:^|/)txt@=([^/]+)", body)
                if not m_txt:
                    continue
                text = _stt_unescape(m_txt.group(1)).strip()
                if not text:
                    continue
                m_nn = re.search(r"(?:^|/)nn@=([^/]+)", body)
                m_col = re.search(r"(?:^|/)col@=([^/]+)", body)
                user = _stt_unescape(m_nn.group(1)).strip() if m_nn else "斗鱼观众"
                color = _DOUYU_COLORS.get(m_col.group(1), "#ffffff") if m_col else "#ffffff"
                m_uid = re.search(r"(?:^|/)uid@=([^/]+)", body)
                send_uid = (m_uid.group(1) or "").strip() if m_uid else ""
                is_self = bool(self.live_uid and send_uid == self.live_uid)
                if is_self:
                    # 自己发的弹幕本地已经回显过, 服务端回传同一条时不再重复插入
                    with self.lock:
                        seen_at = self.echo_seen.pop(text, None)
                    if seen_at and time.monotonic() - seen_at < 20.0:
                        continue
                self._push({"type": "dm", "text": text, "user": user, "color": color,
                            "ts": time.time(), "self": is_self})

    def _connect_once(self, port):
        host = "danmuproxy.douyu.com"
        raw = open_tcp(host, port, timeout=7, scheme="https")
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE
        try:
            ctx.set_ciphers("DEFAULT:@SECLEVEL=0")
        except Exception:
            pass
        sock = ctx.wrap_socket(raw, server_hostname=host)
        self.sock = sock
        try:
            ws_key = base64.b64encode(os.urandom(16)).decode("ascii")
            req = (
                "GET / HTTP/1.1\r\n"
                "Host: %s:%d\r\n"
                "Upgrade: websocket\r\n"
                "Connection: Upgrade\r\n"
                "Sec-WebSocket-Key: %s\r\n"
                "Sec-WebSocket-Version: 13\r\n"
                "Origin: https://www.douyu.com\r\n"
                "User-Agent: %s\r\n\r\n" % (host, port, ws_key, UA)
            ).encode("utf-8")
            sock.sendall(req)
            rbuf = b""
            while b"\r\n\r\n" not in rbuf:
                c = sock.recv(4096)
                if not c:
                    raise EOFError("handshake closed")
                rbuf += c
                if len(rbuf) > 65536:
                    raise ValueError("handshake overflow")
            head, rbuf = rbuf.split(b"\r\n\r\n", 1)
            if b"101" not in head.split(b"\r\n", 1)[0]:
                raise ValueError("ws upgrade rejected")

            self._ws_send(sock, 0x2, self._pack_stt("type@=loginreq/roomid@=%d/" % self.room_id))
            self._ws_send(sock, 0x2, self._pack_stt("type@=joingroup/rid@=%d/gid@=-9999/" % self.room_id))
            self.connected = True
            self.ever_connected = True
            last_hb = time.monotonic()
            sock.settimeout(2.0)

            def recv_exact(cnt):
                nonlocal rbuf
                while len(rbuf) < cnt:
                    chunk = sock.recv(16384)
                    if not chunk:
                        raise EOFError("ws eof")
                    rbuf += chunk
                out_b, rbuf = rbuf[:cnt], rbuf[cnt:]
                return out_b

            while not self.stop_ev.is_set():
                now = time.monotonic()
                if now - self.last_poll > 45.0:
                    self.stop_ev.set()
                    break
                if now - last_hb >= 40.0:
                    self._ws_send(sock, 0x2, self._pack_stt("type@=mrkl/"))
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
                    self._parse_packets(payload)
        finally:
            self.connected = False
            try:
                sock.close()
            except Exception:
                pass
            self.sock = None

    def _run(self):
        idx = 0
        backoff = 1.5
        while not self.stop_ev.is_set():
            if time.monotonic() - self.last_poll > 45.0:
                break
            port = self.PORTS[idx % len(self.PORTS)]
            idx += 1
            try:
                self._connect_once(port)
                backoff = 1.5
            except Exception:
                pass
            if self.stop_ev.wait(backoff):
                break
            backoff = min(backoff * 1.6, 8.0)
        with _DM_LOCK:
            if _DM_HUB.get(self.room_id) is self:
                _DM_HUB.pop(self.room_id, None)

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
                "notice": self.notice,
                "connected": self.connected,
                "state": "connected" if self.connected else ("reconnecting" if self.ever_connected else "connecting"),
            }

    def close(self):
        self.stop_ev.set()
        s = self.sock
        if s is not None:
            try:
                s.close()
            except Exception:
                pass


_DM_LOCK = threading.Lock()
_DM_HUB = {}
# 自己发出的弹幕在本地立即回显(弹幕不是必须等服务端回传)
_DM_PENDING = {}
_DM_PENDING_LOCK = threading.Lock()


def queue_local_danmaku(room_id, text, user="我", color=0):
    """把刚发出的弹幕排入本地回显队列, 下一次轮询就显示出来."""
    rid = _extract_room_id(room_id)
    text = str(text or "").strip()
    if rid <= 0 or not text:
        return False
    item = {"type": "dm", "text": text, "user": str(user or "我"),
            "color": int(color or 0), "ts": time.time(), "self": True}
    with _DM_PENDING_LOCK:
        _DM_PENDING.setdefault(rid, []).append(item)
        if len(_DM_PENDING[rid]) > 20:
            _DM_PENDING[rid] = _DM_PENDING[rid][-20:]
    return True


def live_danmaku_poll(room_id, since=0):
    rid = _extract_room_id(room_id)
    if rid <= 0:
        return {"ok": False, "items": [], "seq": 0, "error": "斗鱼直播间号无效"}
    with _DM_LOCK:
        now = time.monotonic()
        for k, r in list(_DM_HUB.items()):
            if now - r.last_poll > 50.0:
                _DM_HUB.pop(k, None)
                r.close()
        room = _DM_HUB.get(rid)
        if room is None or room.stop_ev.is_set():
            if len(_DM_HUB) >= 4:
                oldest_k = min(_DM_HUB.items(), key=lambda kv: kv[1].last_poll)[0]
                old_r = _DM_HUB.pop(oldest_k, None)
                if old_r:
                    old_r.close()
            room = _DouyuDanmakuRoom(rid)
            _DM_HUB[rid] = room
    # 每次轮询都补一次本地回显(自己刚发的弹幕), 已存在的连接同样要显示
    with _DM_PENDING_LOCK:
        pending = _DM_PENDING.pop(rid, [])
    for it in pending:
        room._push(it)
        with room.lock:
            room.echo_seen[str(it.get("text") or "")] = time.monotonic()
    return room.poll(since)


def live_danmaku_close(room_id):
    rid = _extract_room_id(room_id)
    if rid <= 0:
        return {"ok": True}
    with _DM_LOCK:
        room = _DM_HUB.pop(rid, None)
    if room:
        room.close()
    with _SENDER_LOCK:
        sender = _SENDER_HUB.pop(rid, None)
    if sender:
        sender.close()
    return {"ok": True}


# ==============================================================================
# 斗鱼直播发送弹幕 (wsproxy.douyu.com 认证 WSS 会话, 纯标准库实现)
# ==============================================================================

_DOUYU_VK_SALT = "r5*^5;}2#${XF[h+;'./.Q'1;,-]f'p["
_DOUYU_SEND_ERR = {
    2: "你已被该直播间禁言",
    5: "斗鱼账号已被全站禁言",
    6: "主播设置了仅粉丝可发言",
    51: "斗鱼登录状态已失效，请重新登录",
    56: "斗鱼账号需要绑定手机后才能发送弹幕",
    59: "弹幕内容不能为空或过长",
    63: "该房间已开启发言限制",
    288: "账号在另一台设备登录了，弹幕小窗被挤掉——不是你的问题，我自动重连一下",
    289: "请勿重复发送相同弹幕",
    290: "发言过快，请稍后再试",
    310: "你已被该直播间禁言",
    311: "发言过于频繁，请稍后再试",
    313: "该直播间限制了粉丝牌或等级发言",
    353: "弹幕包含敏感内容，未能发送",
    354: "未满足该直播间发言条件",
    362: "请勿重复刷屏发言",
    381: "斗鱼未接受这条弹幕，请在官方直播间查看发言提示",
    391: "该直播间不允许当前账号发言（等级、信用分或粉丝牌限制），请到斗鱼网页端查看具体提示",
}
# 288 是会话被其它端挤掉, 不是用户操作失误: 语气放软, 但仍要说清这条没发出去
_DOUYU_KICKED_TIP = "连着被挤掉两次了，这条弹幕暂时没送出去。先退出别处的斗鱼登录，再发一次就好，我在这儿等着"


def _danmaku_reply(body):
    """只解析服务端的弹幕回执和错误包，普通聊天内容不能触发限制提示。"""
    fields = dict(part.split("@=", 1) for part in body.rstrip("\x00").split("/") if "@=" in part)
    kind = fields.get("type")
    if kind not in ("chatres", "error"):
        return None
    codes = [int(fields[k]) for k in ("res", "code", "errcode")
             if re.fullmatch(r"-?\d{1,10}", fields.get(k, ""))]
    code = next((n for n in codes if n), 0)
    cooldown = fields.get("cd", "")
    wait = int(cooldown) if re.fullmatch(r"\d{1,4}", cooldown) else 0
    if kind == "chatres" and codes and code == 0:
        return {"ok": True, "cooldown": wait}
    message = next((_stt_unescape(fields[k]).strip() for k in ("msg", "errmsg", "reason", "message", "tips", "resmsg")
                    if fields.get(k)), "")[:160]
    if kind == "chatres" and not code and not message:
        return None
    reason = message or _DOUYU_SEND_ERR.get(code) or "斗鱼弹幕服务拒绝了请求"
    # 288 是"被其它端挤掉", 自动重连就能恢复, 不按受限处理(前端不要加"受限"前缀)
    restricted = code in (2, 5, 6, 56, 63, 289, 290, 310, 311, 313, 353, 354, 362, 391) or bool(
        re.search(r"禁言|受限|限制|频繁|敏感|禁止发言|发言条件|刷屏", reason))
    if code and code != 288:
        reason += "（错误码 %d）" % code
    return {"ok": False, "error": reason, "restricted": restricted, "code": code, "cooldown": wait}


def _stt_escape(val):
    return str(val or "").replace("@", "@A").replace("/", "@S")


class _DouyuKicked(Exception):
    """弹幕会话被其它端抢占(288 / kickoff), 需要断开重连后重试."""


class _DouyuDanmakuSender:
    """单房间复用已认证的斗鱼 wsproxy 长连接发送弹幕, 空闲 90s 自动断开."""

    PORTS = (6671, 6672, 6673, 6674, 6675)

    def __init__(self, room_id, ck_fp):
        self.room_id = int(room_id)
        self.ck_fp = ck_fp
        self.lock = threading.Lock()
        self.sock = None
        self.rbuf = b""
        self.authed = False
        self.last_used = time.monotonic()
        self.last_hb = 0.0

    def close(self):
        s = self.sock
        self.sock = None
        self.rbuf = b""
        self.authed = False
        if s is not None:
            try:
                s.close()
            except Exception:
                pass

    def _recv_exact(self, cnt):
        while len(self.rbuf) < cnt:
            c = self.sock.recv(16384)
            if not c:
                raise EOFError("wsproxy eof")
            self.rbuf += c
        out, self.rbuf = self.rbuf[:cnt], self.rbuf[cnt:]
        return out

    def _recv_frame(self):
        b1, b2 = self._recv_exact(2)
        op = b1 & 0x0F
        ln = b2 & 0x7F
        if ln == 126:
            ln = struct.unpack(">H", self._recv_exact(2))[0]
        elif ln == 127:
            ln = struct.unpack(">Q", self._recv_exact(8))[0]
        mask = self._recv_exact(4) if (b2 & 0x80) else None
        payload = self._recv_exact(ln) if ln else b""
        if mask:
            payload = bytes(b ^ mask[i & 3] for i, b in enumerate(payload))
        return op, payload

    @staticmethod
    def _iter_stt(payload):
        pos = 0
        n = len(payload)
        while pos + 12 <= n:
            plen = struct.unpack("<I", payload[pos:pos + 4])[0]
            if plen < 8 or pos + plen + 4 > n:
                break
            yield payload[pos + 12:pos + plen + 4].decode("utf-8", "replace")
            pos += plen + 4

    def _ensure_connected(self, ck):
        now = time.monotonic()
        if self.sock is not None and self.authed and (now - self.last_used) < 85.0:
            if now - self.last_hb >= 35.0:
                try:
                    _DouyuDanmakuRoom._ws_send(
                        self.sock, 0x2,
                        _DouyuDanmakuRoom._pack_stt("type@=keeplive/tick@=%d/" % int(time.time())),
                    )
                    self.last_hb = now
                    return True, ""
                except Exception:
                    self.close()
            else:
                return True, ""

        self.close()
        uid = str(ck.get("acf_uid") or "").strip()
        uname = str(ck.get("acf_username") or uid).strip()
        ltkid = str(ck.get("acf_ltkid") or "").strip()
        stk = str(ck.get("acf_stk") or "").strip()
        biz = str(ck.get("acf_biz") or "1").strip()
        did = str(ck.get("dy_did") or ck.get("acf_did") or DEFAULT_DID).strip()
        if not uid or not ltkid or not stk:
            return False, "请先登录斗鱼账号后再发送弹幕（需包含 acf_uid / acf_ltkid / acf_stk）"

        last_err = "连接斗鱼弹幕发送服务失败"
        for port in self.PORTS[:3]:
            try:
                raw = open_tcp("wsproxy.douyu.com", port, timeout=6, scheme="https")
                ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
                ctx.check_hostname = False
                ctx.verify_mode = ssl.CERT_NONE
                try:
                    ctx.set_ciphers("DEFAULT:@SECLEVEL=0")
                except Exception:
                    pass
                sock = ctx.wrap_socket(raw, server_hostname="wsproxy.douyu.com")
                self.sock = sock
                self.rbuf = b""

                ws_key = base64.b64encode(os.urandom(16)).decode("ascii")
                req = (
                    "GET / HTTP/1.1\r\n"
                    "Host: wsproxy.douyu.com:%d\r\n"
                    "Upgrade: websocket\r\n"
                    "Connection: Upgrade\r\n"
                    "Sec-WebSocket-Key: %s\r\n"
                    "Sec-WebSocket-Version: 13\r\n"
                    "Origin: https://www.douyu.com\r\n"
                    "User-Agent: %s\r\n\r\n" % (port, ws_key, UA)
                ).encode("utf-8")
                sock.sendall(req)
                buf = b""
                while b"\r\n\r\n" not in buf:
                    c = sock.recv(4096)
                    if not c:
                        raise EOFError("handshake closed")
                    buf += c
                    if len(buf) > 65536:
                        raise ValueError("handshake overflow")
                head, self.rbuf = buf.split(b"\r\n\r\n", 1)
                if b"101" not in head.split(b"\r\n", 1)[0]:
                    raise ValueError("ws upgrade rejected")

                rt = str(int(time.time()))
                vk = hashlib.md5((rt + _DOUYU_VK_SALT + did).encode("utf-8")).hexdigest()
                login_msg = (
                    "type@=loginreq/roomid@=%d/dfl@=/username@=%s/uid@=%s/"
                    "ver@=20220825/aver@=218101901/ct@=0/"
                    "ltkid@=%s/biz@=%s/stk@=%s/devid@=%s/rt@=%s/vk@=%s/"
                    % (self.room_id, _stt_escape(uname), _stt_escape(uid),
                       _stt_escape(ltkid), _stt_escape(biz), _stt_escape(stk),
                       _stt_escape(did), rt, vk)
                )
                _DouyuDanmakuRoom._ws_send(sock, 0x2, _DouyuDanmakuRoom._pack_stt(login_msg))

                sock.settimeout(4.0)
                deadline = time.monotonic() + 4.5
                while time.monotonic() < deadline:
                    op, payload = self._recv_frame()
                    if op == 0x8:
                        raise EOFError("ws closed")
                    if op == 0x9:
                        _DouyuDanmakuRoom._ws_send(sock, 0xA, payload)
                        continue
                    if op not in (0x1, 0x2) or not payload:
                        continue
                    for body in self._iter_stt(payload):
                        if "type@=kickoff" in body:
                            self.close()
                            return False, "账号在另一地点登录，弹幕连接已断开，请先退出其他设备后再试"
                        if "type@=loginres/" in body:
                            m_uid = re.search(r"(?:^|/)userid@=([^/]+)", body)
                            if m_uid and m_uid.group(1) not in ("", "0"):
                                self.authed = True
                                self.last_used = time.monotonic()
                                self.last_hb = self.last_used
                                return True, ""
                            self.close()
                            return False, "斗鱼登录态无效或已过期，请重新登录斗鱼账号"
                        if "type@=error/" in body:
                            reply = _danmaku_reply(body)
                            self.close()
                            return False, reply["error"] if reply else "斗鱼认证失败"
                self.close()
                last_err = "斗鱼弹幕登录超时"
            except Exception as e:
                self.close()
                last_err = "连接斗鱼弹幕服务器失败: %s" % e
        return False, last_err

    def send(self, ck, text, color=0):
        with self.lock:
            for attempt in range(3):
                ok, err = self._ensure_connected(ck)
                if not ok:
                    # 登录阶段就被踢: 断开后重连再试(网页的"重新连接弹幕"等价行为)
                    if ("另一地点" in (err or "") or "288" in (err or "")):
                        if attempt < 2:
                            time.sleep(0.8 + attempt * 0.6)
                            continue
                        return {"ok": False, "code": 288,
                                "error": _DOUYU_KICKED_TIP}
                    return {"ok": False, "error": err}
                sent = False
                try:
                    # 先非阻塞排空旧缓冲帧, 避免误读历史 chatres
                    self.sock.settimeout(0.05)
                    try:
                        while True:
                            op, pl = self._recv_frame()
                            if op == 0x9:
                                _DouyuDanmakuRoom._ws_send(self.sock, 0xA, pl)
                            elif op == 0x8:
                                raise EOFError("closed")
                    except socket.timeout:
                        pass

                    cst = int(time.time() * 1000)
                    col = int(color or 0)
                    uid_s = str(ck.get("acf_uid") or "").strip()
                    did_s = str(ck.get("dy_did") or ck.get("acf_did") or DEFAULT_DID).strip()
                    # 字段名与官方网页逐字节一致: 接收方字段是 pe(不是 receiver),
                    # 且必须带 sender(uid) 与 dy(设备id), 否则服务端按会话异常拒绝(res=288)
                    msg = (
                        "pe@=0/content@=%s/col@=%d/type@=chatmessage/dy@=%s/"
                        "sender@=%s/ifs@=0/nc@=0/dat@=0/rev@=0/tts@=0/admzq@=0/cst@=%d/"
                        % (_stt_escape(text), col, did_s, uid_s, cst)
                    )
                    sent = True
                    _DouyuDanmakuRoom._ws_send(self.sock, 0x2, _DouyuDanmakuRoom._pack_stt(msg))
                    self.last_used = time.monotonic()

                    self.sock.settimeout(3.5)
                    deadline = time.monotonic() + 3.8
                    while time.monotonic() < deadline:
                        op, payload = self._recv_frame()
                        if op == 0x8:
                            raise EOFError("closed")
                        if op == 0x9:
                            _DouyuDanmakuRoom._ws_send(self.sock, 0xA, payload)
                            continue
                        if op not in (0x1, 0x2) or not payload:
                            continue
                        confirmed = None
                        for body in self._iter_stt(payload):
                            if "type@=kickoff" in body:
                                raise _DouyuKicked()
                            reply = _danmaku_reply(body)
                            if reply is None:
                                continue
                            if not reply["ok"]:
                                # 51/52/288: 会话失效或被其它端抢占, 断开重连后重发
                                if reply.get("code") in (51, 52, 288):
                                    raise _DouyuKicked()
                                return reply
                            confirmed = reply
                        if confirmed:
                            return confirmed
                    raise TimeoutError("chatres")
                except _DouyuKicked:
                    self.close()
                    # 288 表示这条弹幕没有发出, 重连后重发不会产生重复
                    if attempt < 2:
                        time.sleep(0.8 + attempt * 0.6)
                        continue
                    return {"ok": False, "code": 288, "cooldown": 0,
                            "error": _DOUYU_KICKED_TIP}
                except Exception as e:
                    self.close()
                    # 写出后丢失回执时不能自动重发，否则会发送重复弹幕并触发限频。
                    if sent:
                        return {"ok": False, "unconfirmed": True, "error": "斗鱼未确认弹幕是否送达，请勿重复发送"}
                    if attempt == 0:
                        continue
                    return {"ok": False, "error": "发送斗鱼弹幕失败: %s" % e}
            return {"ok": False, "error": "发送斗鱼弹幕失败"}


_SENDER_LOCK = threading.Lock()
_SENDER_HUB = {}  # room_id -> _DouyuDanmakuSender


def live_send_danmaku(room_id, msg, color=0):
    rid = _extract_room_id(room_id)
    text = str(msg or "").strip()
    if rid <= 0:
        return {"ok": False, "error": "斗鱼直播间号无效"}
    if not text:
        return {"ok": False, "error": "弹幕内容不能为空"}
    ck = export_cookie()
    if not ck.get("acf_uid"):
        return {"ok": False, "error": "请先登录斗鱼账号后再发送弹幕"}
    if not ck.get("acf_ltkid") or not ck.get("acf_stk"):
        return {"ok": False, "error": "本机斗鱼登录信息不完整，请重新登录斗鱼后再发弹幕"}
    ck_fp = hashlib.md5(("%s|%s|%s" % (ck.get("acf_uid"), ck.get("acf_ltkid"), ck.get("acf_stk"))).encode("utf-8")).hexdigest()[:12]
    with _SENDER_LOCK:
        now = time.monotonic()
        for k, s in list(_SENDER_HUB.items()):
            if now - s.last_used > 95.0:
                _SENDER_HUB.pop(k, None)
                s.close()
        sender = _SENDER_HUB.get(rid)
        if sender is None or sender.ck_fp != ck_fp:
            if sender is not None:
                sender.close()
            if len(_SENDER_HUB) >= 3:
                oldest_k = min(_SENDER_HUB.items(), key=lambda kv: kv[1].last_used)[0]
                old_s = _SENDER_HUB.pop(oldest_k, None)
                if old_s:
                    old_s.close()
            sender = _DouyuDanmakuSender(rid, ck_fp)
            _SENDER_HUB[rid] = sender
    return sender.send(ck, text[:50], color=color)
