# -*- coding: utf-8 -*-
"""视频元信息与互动: 统计 / 分享 / 点赞 / 投币 / 历史上报"""
from sources.core.common import UA
from sources.core.common import http_get
from sources.core.common import http_post
import re
import time
import urllib.request
from .account import _cookie_str, _load_cookie
from .cache import _CACHE_LOCK
from .client import _ensure_buvid, _headers
from .constants import API
from .parsers import _norm_img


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
