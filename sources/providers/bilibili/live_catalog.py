# -*- coding: utf-8 -*-
"""直播: 分区 / 列表 / 房间信息 / 搜索"""
from sources.core.common import http_get
import copy
import time
import urllib.request
from .account import _cookie_str
from .client import _ensure_buvid, _headers, _wbi_sign
from .constants import API, LIVE_API
from .live_common import _live_headers
from .parsers import _extract_live_room_id, _live_clean_text, _live_https, _norm_live_room


_LIVE_AREAS_CACHE = (0.0, [])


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
