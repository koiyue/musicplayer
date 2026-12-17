# -*- coding: utf-8 -*-
"""综合搜索"""
from ... import song
from sources.core.common import http_get
from concurrent.futures import ThreadPoolExecutor
import re
from .bangumi import search_bangumi
from .client import _ensure_buvid, _headers, _wbi_sign
from .constants import API
from .live_catalog import live_search
from .parsers import _parse_dur


def search(keyword, limit=30, page=1):
    page = max(1, int(page))
    _ensure_buvid()
    params = {"search_type": "video", "keyword": keyword, "page": page,
              "page_size": min(limit, 32)}

    def _fetch_videos():
        url = API + "/x/web-interface/wbi/search/type?" + _wbi_sign(params)
        return http_get(url, headers=_headers())

    def _fetch_bangumi():
        try:
            return search_bangumi(keyword, page=1)
        except Exception:
            return {"seasons": [], "pages": 0}

    def _fetch_live():
        try:
            return live_search(keyword, page=1)
        except Exception:
            return {"rooms": []}

    # 第 1 页并发聚合普通视频、番剧与直播搜索, 零额外串行耗时
    if page == 1 and str(keyword or "").strip():
        with ThreadPoolExecutor(max_workers=3) as pool:
            f_vid = pool.submit(_fetch_videos)
            f_bg = pool.submit(_fetch_bangumi)
            f_live = pool.submit(_fetch_live)
            j = f_vid.result()
            bg = f_bg.result()
            lv = f_live.result()
    else:
        j = _fetch_videos()
        bg = {"seasons": [], "pages": 0}
        lv = {"rooms": []}

    data = j.get("data") or {}
    out = []
    for r in data.get("result") or []:
        bvid = r.get("bvid")
        if not bvid:
            continue
        title = re.sub(r"<[^>]+>", "", r.get("title") or "")
        duration = _parse_dur(r.get("duration"))
        # duration 可能是 "03:45" 形式
        if isinstance(r.get("duration"), str) and ":" in r.get("duration"):
            parts = r["duration"].split(":")
            duration = sum(int(x) * (60 ** (len(parts) - 1 - i))
                           for i, x in enumerate(parts) if x.isdigit())
        out.append(song("bilibili", bvid, title, r.get("author", ""),
                        "", duration,
                        "https:" + r.get("pic", "") if r.get("pic", "").startswith("//")
                        else r.get("pic", ""),
                        extra={"aid": r.get("aid")}))
    total = data.get("totalcount") or data.get("numResults") or None
    total = int(total) if total else None
    ps = min(limit, 32)
    has_more = (page * ps < total) if total else (len(out) >= ps)
    return {
        "songs": out,
        "seasons": bg.get("seasons") or [],
        "bangumi_pages": int(bg.get("pages") or 0),
        "live_rooms": (lv.get("rooms") or [])[:8],
        "page": page,
        "total": total,
        "page_size": ps,
        "has_more": has_more,
    }
