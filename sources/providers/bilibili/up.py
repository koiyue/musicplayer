# -*- coding: utf-8 -*-
"""UP 主"""
from ... import song
from sources.core.common import http_get
from sources.core.common import http_post
import urllib.request
from .account import _cookie_str, _load_cookie
from .client import _ensure_buvid, _headers, _wbi_sign
from .constants import API
from .parsers import _norm_img, _parse_dur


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
