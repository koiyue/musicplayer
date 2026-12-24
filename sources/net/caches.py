"""后端内存缓存维护: 一起看重试去重与过期缓存回收.

只读写 server 模块持有的缓存容器(原地修改, 不重绑定), 通过惰性代理 S 访问, 避免循环导入.
"""
import time

from sources.routes._core import S


def _new_watch_retry(stamp, key):
    """同一次播放器重载可能触发多次 Range 请求，只刷新一次播放地址。"""
    if not stamp or len(stamp) > 16 or not stamp.isdigit():
        return False
    with S._PEER_DIRECT_LOCK:
        retries = S._WATCH_RETRIES
        if (key, stamp) in retries:
            return False
        if len(retries) >= 128:
            retries.pop(next(iter(retries)))
        retries[key, stamp] = None
        return True


def _reclaim_cdn_and_peer(now_mono):
    cleared = 0
    try:
        with S._SLOW_CDN_LOCK:
            expired = [h for h, exp in S._SLOW_CDN.items() if exp <= now_mono]
            for h in expired:
                S._SLOW_CDN.pop(h, None)
            cleared += len(expired)
    except Exception:
        pass
    try:
        with S._PEER_DIRECT_LOCK:
            expired = [
                k for k, (ts, info) in S._PEER_DIRECT_CACHE.items()
                if now_mono - ts >= (S._PEER_DIRECT_FAIL_TTL if info.get("failed") else S._PEER_DIRECT_TTL)
            ]
            for k in expired:
                S._PEER_DIRECT_CACHE.pop(k, None)
            cleared += len(expired)
    except Exception:
        pass
    return cleared


def _reclaim_hot_search(now_wall, aggressive):
    cleared = 0
    try:
        cache = S.Handler._HOT_SEARCH_CACHE
        for k in list(cache.keys()):
            rec = cache.get(k)
            if not rec or aggressive or rec[0] <= now_wall:
                cache.pop(k, None)
                cleared += 1
    except Exception:
        pass
    return cleared


def _prune_by_age(cache, now_wall, max_age, force=False):
    keys = [k for k, (ts, _) in cache.items() if force or now_wall - ts >= max_age]
    for k in keys:
        cache.pop(k, None)
    return len(keys)


def _reclaim_bilibili(now_wall, aggressive):
    from sources.providers.bilibili import cache as bili
    try:
        with bili._CACHE_LOCK:
            return (_prune_by_age(bili._CID_CACHE, now_wall, 600, aggressive)
                    + _prune_by_age(bili._PLAY_CACHE, now_wall, 300))
    except Exception:
        return 0


def _reclaim_douyin(now_wall, aggressive):
    from sources.providers.douyin import provider as dy_p
    dy = dy_p.streams
    cleared = 0
    try:
        with dy.lock:
            cleared += (_prune_by_age(dy_p.feed.home_cache, now_wall, 300, aggressive)
                        + _prune_by_age(dy.stream_cache, now_wall, 300)
                        + _prune_by_age(dy.video_cache, now_wall, 300))
        feed_cache = getattr(dy_p.feed, "_feed_cache", None)
        if isinstance(feed_cache, dict):
            songs = feed_cache.get("songs") or []
            ts = float(feed_cache.get("ts") or 0.0)
            if songs and (aggressive or now_wall - ts >= 300):
                cleared += len(songs)
                feed_cache["songs"] = []
                feed_cache["ts"] = 0.0
    except Exception:
        pass
    return cleared


def _reclaim_home_caches(now_mono, aggressive):
    cleared = 0
    targets = (
        (S.SRC.get("netease"), "_home", "_lock", "_cache"),
        (S.SRC.get("qq"), "home_service", "_cache_lock", "_cache"),
    )
    for mod, service_attr, lock_attr, cache_attr in targets:
        try:
            svc = getattr(mod, service_attr, None)
            if svc is None:
                continue
            lock = getattr(svc, lock_attr, None)
            cache = getattr(svc, cache_attr, None)
            if lock is not None and isinstance(cache, dict):
                with lock:
                    for k in [k for k, (exp, _) in cache.items() if exp <= now_mono or aggressive]:
                        cache.pop(k, None)
                        cleared += 1
        except Exception:
            pass
    return cleared


def reclaim_backend_caches(aggressive=False):
    """清理后端过期内存缓存并确保一起看房间状态落盘, 不影响当前活跃播放与一起看会话."""
    now_mono = time.monotonic()
    now_wall = time.time()
    try:
        S.WATCH.flush_to_disk()
    except Exception:
        pass
    cleared = _reclaim_cdn_and_peer(now_mono)
    cleared += _reclaim_hot_search(now_wall, aggressive)
    cleared += _reclaim_bilibili(now_wall, aggressive)
    cleared += _reclaim_douyin(now_wall, aggressive)
    cleared += _reclaim_home_caches(now_mono, aggressive)
    try:
        cleared += S.MEDIA_CACHE.prune_expired()
    except Exception:
        pass
    return cleared
