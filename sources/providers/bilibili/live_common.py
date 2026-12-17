# -*- coding: utf-8 -*-
"""直播公共: 锁 / 缓存 / 请求头"""
from sources.core.common import UA
import threading
from .client import _headers


_LIVE_LOCK = threading.Lock()
_LIVE_STREAM_CACHE = {}   # (room_id, qn, ck_fp) -> (ts, stream_info)
_LIVE_SEG_TOKENS = {}     # token -> (ts, url, is_init)
_LIVE_INIT_CACHE = {}     # url -> (ts, data_bytes, mime)


def _live_headers(with_cookie=True):
    h = {"User-Agent": UA, "Referer": "https://live.bilibili.com/", "Origin": "https://live.bilibili.com"}
    if with_cookie:
        base = _headers()
        if base.get("Cookie"):
            h["Cookie"] = base["Cookie"]
    return h
