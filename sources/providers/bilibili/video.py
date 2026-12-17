# -*- coding: utf-8 -*-
"""视频: 分P / 播放流 / 字幕 / 弹幕 / 清晰度"""
from ... import song
from sources.core.common import UA
from sources.core.common import http_get
from sources.core.common import http_post
import copy
import hashlib
import re
import time
import zlib
from .account import _cookie_fp, _cookie_str, _load_cookie
from .bangumi import _bangumi_result
from .cache import _CACHE_LOCK, _CID_CACHE, _CID_TTL, _PLAY_CACHE, _PLAY_TTL
from .client import _ensure_buvid, _headers, _wbi_sign
from .constants import API, QUALITIES
from .meta import _view_data
from .parsers import _declared_qualities, _durl_info, _norm_img, _parse_dur, _pick_stream_urls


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
