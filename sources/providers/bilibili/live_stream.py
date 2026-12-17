# -*- coding: utf-8 -*-
"""直播: fMP4 HLS 清单与分片代理"""
from sources.core.common import http_get
import copy
import secrets
import time
import urllib.request
from .account import _cookie_fp
from .client import _ensure_buvid
from .constants import LIVE_API
from .live_common import _LIVE_INIT_CACHE, _LIVE_LOCK, _LIVE_SEG_TOKENS, _LIVE_STREAM_CACHE, _live_headers
from .parsers import _cdn_rank, _extract_live_room_id, _parse_fmp4_m3u8, _sniff_fmp4_mime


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


def _live_collect_candidates(streams):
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
    return candidates


def _live_cache_stream(key, now, info):
    with _LIVE_LOCK:
        if len(_LIVE_STREAM_CACHE) > 64:
            oldest = min(_LIVE_STREAM_CACHE.items(), key=lambda kv: kv[1][0])[0]
            _LIVE_STREAM_CACHE.pop(oldest, None)
        _LIVE_STREAM_CACHE[key] = (now, copy.deepcopy(info))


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
    candidates = _live_collect_candidates(streams)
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
    _live_cache_stream(key, now, info)
    return info


def _live_init_token(init_abs, hdr, codec):
    mime = _sniff_fmp4_mime(b"", codec)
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
                mime = _sniff_fmp4_mime(ib, codec)
                with _LIVE_LOCK:
                    if len(_LIVE_INIT_CACHE) > 48:
                        oldest = min(_LIVE_INIT_CACHE.items(), key=lambda kv: kv[1][0])[0]
                        _LIVE_INIT_CACHE.pop(oldest, None)
                    _LIVE_INIT_CACHE[init_abs] = (now, ib, mime)
            except Exception:
                pass
        init_tok = _register_live_seg(init_abs, is_init=True)
    return init_tok, mime


def _live_register_segments(parsed):
    segs_out = []
    for seg in parsed.get("segments") or []:
        tok = _register_live_seg(seg["abs_url"], is_init=False)
        segs_out.append({
            "seq": seg["seq"],
            "duration": seg["duration"],
            "keyframe": seg["keyframe"],
            "token": tok,
        })
    return segs_out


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
    init_tok, mime = _live_init_token(init_abs, hdr, info.get("codec") or "avc")

    segs_out = _live_register_segments(parsed)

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
