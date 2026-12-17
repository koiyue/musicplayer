# -*- coding: utf-8 -*-
"""Android 启动入口: 在应用进程内启动 MusicHub 本地服务, 返回监听端口.

必须先从 Kotlin 传入可写数据目录, 再 import sources.server——server 模块在
导入时就会根据 MUSICHUB_DATA_DIR 固定 DATA_DIR.
"""
import gc
import os
import threading
import time

_lock = threading.Lock()
_port = 0
_httpd = None
_reclaimer_started = False


def reclaim_memory(aggressive=False):
    """回收移动端 Python 后端过期缓存并触发 GC, 不影响当前播放与一起听会话."""
    cleared = 0
    try:
        from sources import server
        cleared = server.reclaim_backend_caches(aggressive=bool(aggressive))
    except Exception:
        pass
    try:
        gc.collect()
    except Exception:
        pass
    return int(cleared or 0)


def _start_mobile_reclaimer(interval=120):
    global _reclaimer_started
    if _reclaimer_started:
        return
    _reclaimer_started = True

    def _loop():
        while True:
            time.sleep(interval)
            try:
                reclaim_memory(False)
            except Exception:
                pass

    threading.Thread(target=_loop, daemon=True, name="mh-mobile-reclaim").start()


def start(data_dir, device_id=""):
    """启动本地 HTTP 服务(幂等), 返回端口号."""
    global _port, _httpd
    with _lock:
        if _port:
            return _port
        data_dir = os.path.abspath(data_dir)
        os.makedirs(data_dir, exist_ok=True)
        os.environ["MUSICHUB_DATA_DIR"] = data_dir
        # 根路径返回 web-android/ 独立界面
        os.environ["MUSICHUB_CLIENT"] = "android"
        if device_id:
            os.environ["MUSICHUB_DEVICE_ID"] = str(device_id).strip()

        from sources import server  # noqa: E402  (必须在设置环境变量之后导入)

        # 端口被占用会自动顺延, 拿到实际端口再交给 WebView
        _httpd, port = server.serve_auto(8787)
        _port = port
        _start_mobile_reclaimer()
        return port


def entry_url():
    """返回包含当次启动随机入口码的本地首页地址."""
    from sources import server
    return server.entry_url(_port or 8787)


def save_cookie(source, cookie):
    """保存原生 WebView 网页登录得到的 Cookie.

    返回 True 表示已写入且登录态有效. 供 Kotlin 在网页登录完成后调用.
    """
    cookie = (cookie or "").strip()
    if not cookie:
        return False
    from sources.providers.bilibili.account import manual_cookie as bili_manual
    from sources.providers.registry import registry
    import sources.server  # noqa: F401  (确保各音源已注册)

    prov = registry.get(source)
    if source == "bilibili":
        fn = bili_manual
    elif source in ("netease", "qq"):
        fn = prov.auth.manual_cookie if prov else None
    elif source in ("douyin", "douyu"):
        fn = prov.account.manual_cookie if prov else None
    else:
        fn = None
    if fn is None:
        return False
    try:
        r = fn(cookie)
    except Exception:
        return False
    return bool(isinstance(r, dict) and (r.get("logged_in") or r.get("ok")))
