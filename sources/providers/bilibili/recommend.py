# -*- coding: utf-8 -*-
"""推荐: feed / hot / short / related"""
from sources.core.common import http_get
from concurrent.futures import ThreadPoolExecutor
from .client import _ensure_buvid, _headers, _wbi_sign
from .constants import API
from .parsers import _parse_dur, _to_song


_SHORT_RIDS = (138, 21, 160, 217, 1, 3, 129, 119)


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
