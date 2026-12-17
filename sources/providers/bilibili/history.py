# -*- coding: utf-8 -*-
"""观看历史"""
from ... import song
from sources.core.common import http_get
from sources.core.common import http_post
import urllib.request
from .account import _cookie_str, _load_cookie
from .client import _ensure_buvid, _headers
from .constants import API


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
