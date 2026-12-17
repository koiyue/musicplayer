# -*- coding: utf-8 -*-
"""网易云首页: 并行抓取各区块, 单次请求短超时且有总预算."""
import threading
import time
from concurrent.futures import ThreadPoolExecutor, TimeoutError, as_completed

from .account import CookieParser
from .constants import (HOME_BUDGET, HOME_PRIVATE_META, HOME_TOPLIST_META,
                        HOME_TTL)
from .parser import NeteaseParser

_URLS = {
    "daily": "https://music.163.com/api/v3/discovery/recommend/songs",
    "resource": "https://music.163.com/api/v1/discovery/recommend/resource",
    "playlists": "https://music.163.com/api/personalized/playlist?limit=12",
    "private": "https://music.163.com/api/personalized/privatecontent?limit=4",
    "toplist": "https://music.163.com/api/toplist/detail",
}


class NeteaseHomeService:
    def __init__(self, account, client):
        self._account = account
        self._client = client
        self._cache = {}
        self._stale = {}
        self._lock = threading.Lock()

    def _get(self, url, cookie=None):
        """首页专用请求: 单次尝试、短超时, 失败返回空 dict."""
        try:
            j = self._client.get(url, cookie=cookie, timeout=1.5, attempts=1, budget=1.5)
            if isinstance(j, dict) and ("error" in j or "_nonjson" in j):
                return {}
            return j if isinstance(j, dict) else {}
        except Exception:
            return {}

    def _cached_part(self, key, fn, allow_empty=False, nocache=False):
        """首页片段短缓存: 新鲜值直接返回; 请求失败时允许用过期值兜底."""
        now = time.monotonic()
        if not nocache:
            with self._lock:
                hit = self._cache.get(key)
                if hit and hit[0] > now:
                    return hit[1]
        try:
            val = fn()
        except Exception:
            val = None
        if val:
            with self._lock:
                self._cache[key] = (now + HOME_TTL, val)
                self._stale[key] = val
            return val
        with self._lock:
            return self._stale.get(key, [] if allow_empty else {})

    @staticmethod
    def _parallel(tasks, budget=None):
        """并行执行首页片段请求; 总预算到后不再等待剩余任务, 保留输入顺序."""
        out = [None] * len(tasks)
        if not tasks:
            return out
        deadline = time.monotonic() + (budget if budget is not None else HOME_BUDGET)
        pool = ThreadPoolExecutor(max_workers=len(tasks))
        try:
            futures = {pool.submit(fn): i for i, fn in enumerate(tasks)}
            for f in as_completed(futures, timeout=max(0.1, deadline - time.monotonic())):
                try:
                    out[futures[f]] = f.result()
                except Exception:
                    pass
        except TimeoutError:
            pass
        finally:
            pool.shutdown(wait=False, cancel_futures=True)
        return out

    @staticmethod
    def _cover_at(i, arr, key="picUrl", fallback=""):
        try:
            return arr[i].get(key) or fallback
        except (IndexError, AttributeError, TypeError):
            return fallback

    def build(self, nocache=False):
        ck = self._account.cookie_str()
        cache_key = CookieParser.account_key(ck) or "anon"
        keys = list(_URLS)
        results = self._parallel([
            (lambda k=k: self._cached_part(cache_key + ":" + k,
                                           lambda: self._get(_URLS[k], ck), nocache=nocache))
            for k in keys
        ])
        data = dict(zip(keys, results))
        daily_rows = ((data.get("daily") or {}).get("data") or {}).get("dailySongs") or []
        resource = (data.get("resource") or {}).get("recommend") or []
        pls = (data.get("playlists") or {}).get("result") or []
        tops = (data.get("toplist") or {}).get("list") or HOME_TOPLIST_META
        private = (data.get("private") or {}).get("result") or HOME_PRIVATE_META
        cover = self._cover_at

        daily_cover = NeteaseParser.cover(daily_rows[0]) if daily_rows else cover(0, resource)
        quick = [
            {"title": "每日推荐", "sub": "根据你的口味生成", "cover": daily_cover,
             "action": "songs", "mode": "daily", "tag": "每日更新"},
            {"title": "私人雷达", "sub": "发现更多相似好歌",
             "cover": cover(0, resource), "ref": (resource[0] or {}).get("id") if resource else "3136952023",
             "action": "playlist", "tag": "个性化"},
            {"title": "私人漫游", "sub": "随机漫游你的音乐口味", "cover": cover(1, resource, fallback=cover(0, pls)),
             "action": "songs", "mode": "fm", "tag": "FM"},
            {"title": "经典专区", "sub": "古典与精选榜单", "cover": cover(4, tops, "coverImgUrl", cover(2, pls)),
             "action": "toplist", "topid": "71384707", "tag": "榜单"},
            {"title": "相似歌曲", "sub": "从常听风格延伸", "cover": cover(0, pls, fallback=cover(2, resource)),
             "action": "songs", "mode": "personalized", "tag": "发现"},
            {"title": "听·G.E.M.邓紫棋", "sub": "艺人歌曲精选", "cover": cover(3, pls, fallback=cover(4, resource)),
             "action": "search", "keyword": "G.E.M.邓紫棋", "tag": "艺人"},
        ]
        playlists = [{
            "id": p.get("id"), "ref": p.get("id"), "title": p.get("name") or "推荐歌单",
            "cover": p.get("picUrl") or "", "sub": NeteaseParser.fmt_count(p.get("playCount")),
            "tag": p.get("copywriter") or "推荐歌单", "action": "playlist",
        } for p in pls[:12] if p.get("id")]
        charts = [{
            "id": t.get("id"), "topid": t.get("id"), "title": t.get("name") or "排行榜",
            "cover": t.get("coverImgUrl") or "", "sub": t.get("updateFrequency") or "排行榜",
            "tag": "%s首" % (t.get("trackCount") or 0), "action": "toplist",
        } for t in tops[:6] if t.get("id")]
        activities = [{
            "id": p.get("id"), "title": p.get("name") or "独家放送",
            "cover": p.get("picUrl") or p.get("sPicUrl") or "",
            "sub": p.get("tag") or "精选内容", "action": "none",
        } for p in private[:4]]
        return {"quick": quick, "playlists": playlists, "charts": charts,
                "activities": activities, "source": "netease"}
