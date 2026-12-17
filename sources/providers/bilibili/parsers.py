# -*- coding: utf-8 -*-
"""纯函数解析器: 无网络, 无状态"""
from ... import song
from sources.core.common import UA
import html
import os
import re
import urllib.request
from .constants import _LIVE_URL_RE, _QUALITY_DESC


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


def _parse_dur(sec):
    return int(sec) if isinstance(sec, (int, float)) else 0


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


# ---------------- 点赞 / 投币 / 评论区 ----------------
def _norm_img(url):
    u = str(url or "").strip()
    if u.startswith("//"):
        return "https:" + u
    if u.startswith("http://"):
        return "https://" + u[7:]
    return u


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
