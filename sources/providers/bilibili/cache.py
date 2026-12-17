# -*- coding: utf-8 -*-
"""视频流 / 分P 缓存及失效"""
import threading


_CACHE_LOCK = threading.Lock()
_CID_TTL = 1800
_CID_CACHE = {}       # bvid -> (ts, pages)
_PLAY_TTL = 300
_PLAY_CACHE = {}      # key -> (ts, data)


def invalidate_stream_cache(bvid=None):
    """清理 playurl 流地址缓存; 上游 CDN 403/410 或切换账号时调用."""
    with _CACHE_LOCK:
        if bvid is None:
            _PLAY_CACHE.clear()
        else:
            target = str(bvid)
            for k in [k for k in _PLAY_CACHE if k[1] == target]:
                _PLAY_CACHE.pop(k, None)
