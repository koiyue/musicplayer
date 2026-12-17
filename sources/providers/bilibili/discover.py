# -*- coding: utf-8 -*-
"""热搜 / 搜索发现"""
from sources.core.common import http_get
import time
from .cache import _CACHE_LOCK
from .client import _ensure_buvid, _headers, _wbi_sign
from .constants import API


_HOT_SEARCH_CACHE = (0.0, [])
_DISCOVER_CACHE = (0.0, [])


def hot_search(limit=20, force=False):
    """获取 B站热搜词列表(5 分钟缓存, force=True 强制刷新)."""
    global _HOT_SEARCH_CACHE
    limit = max(1, min(int(limit or 20), 30))
    now = time.monotonic()
    if not force:
        with _CACHE_LOCK:
            exp, cached = _HOT_SEARCH_CACHE
        if now < exp and cached:
            return {"items": cached[:limit]}
    _ensure_buvid()
    raw = []
    try:
        j = http_get(API + "/x/web-interface/wbi/search/square?" + _wbi_sign({"limit": 20}),
                     headers=_headers(), timeout=6, attempts=1)
        raw = ((j.get("data") or {}).get("trending") or {}).get("list") or []
    except Exception:
        raw = []
    if not raw:
        try:
            j = http_get("https://s.search.bilibili.com/main/hotword",
                         headers=_headers(), timeout=6, attempts=1)
            raw = j.get("list") or []
        except Exception:
            raw = []
    items, seen = [], set()
    for it in raw:
        if not isinstance(it, dict):
            continue
        kw = str(it.get("keyword") or it.get("show_name") or "").strip()
        if not kw or kw in seen:
            continue
        seen.add(kw)
        show = str(it.get("show_name") or kw).strip()
        wt = int(it.get("word_type") or 0) if str(it.get("word_type") or "").isdigit() else 0
        tag = "热" if wt == 4 else ("新" if wt == 5 else "")
        items.append({"keyword": kw, "show_name": show, "tag": tag})
    if items:
        with _CACHE_LOCK:
            _HOT_SEARCH_CACHE = (now + 300.0, items)
    return {"items": items[:limit]}


def search_discover(limit=12, force=False):
    """获取 B站「搜索发现」(猜你想搜, 3 分钟缓存, force=True 换一批)."""
    global _DISCOVER_CACHE
    limit = max(1, min(int(limit or 12), 20))
    now = time.monotonic()
    if not force:
        with _CACHE_LOCK:
            exp, cached = _DISCOVER_CACHE
        if now < exp and cached:
            return {"items": cached[:limit]}
    _ensure_buvid()
    raw = []
    try:
        j = http_get(
            "https://app.bilibili.com/x/v2/search/square"
            "?build=7800300&mobi_app=android&platform=android&limit=20",
            headers=_headers(), timeout=6, attempts=1)
        for blk in (j.get("data") or []):
            if isinstance(blk, dict) and blk.get("type") == "recommend":
                raw = (blk.get("data") or {}).get("list") or []
                break
    except Exception:
        raw = []
    items, seen = [], set()
    for it in raw:
        if not isinstance(it, dict):
            continue
        kw = str(it.get("keyword") or it.get("show_name") or it.get("title") or "").strip()
        if not kw or kw in seen:
            continue
        seen.add(kw)
        show = str(it.get("show_name") or it.get("title") or kw).strip()
        items.append({"keyword": kw, "show_name": show})
    if items:
        with _CACHE_LOCK:
            _DISCOVER_CACHE = (now + 180.0, items)
    return {"items": items[:limit]}
