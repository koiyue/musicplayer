# -*- coding: utf-8 -*-
"""评论"""
from sources.core.common import http_get
from sources.core.common import http_post
import urllib.request
from .account import _load_cookie
from .client import _ensure_buvid, _headers
from .constants import API
from .meta import _view_info
from .parsers import _fmt_comment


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
