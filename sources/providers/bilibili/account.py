# -*- coding: utf-8 -*-
"""哔哩哔哩账号: Cookie 读写 / 状态 / 手动登录"""
from sources.core import secure_store
from sources.core.common import UA
from sources.core.common import http_get
import contextlib
import hashlib
import os
import threading
from .cache import invalidate_stream_cache
from .constants import API, COOKIE_FILE


def _cookie_fp():
    ck = _cookie_str() or ""
    return hashlib.md5(ck.encode("utf-8")).hexdigest()[:8] if ck else ""


_cookie_override = threading.local()


@contextlib.contextmanager
def use_cookie(ck):
    """临时以线程局部 Cookie 覆盖本机磁盘 Cookie(仅存内存, 用于 KOOK 共享房间)."""
    prev = getattr(_cookie_override, "value", None)
    _cookie_override.value = dict(ck) if isinstance(ck, dict) else {}
    try:
        yield
    finally:
        if prev is None:
            try:
                delattr(_cookie_override, "value")
            except AttributeError:
                pass
        else:
            _cookie_override.value = prev


def export_cookie():
    """读取本机磁盘保存的 B 站登录 Cookie 字典(用于加密上传至 KOOK 持久房间)."""
    d = secure_store.load_json(COOKIE_FILE)
    if not isinstance(d, dict) or not d.get("SESSDATA"):
        return {}
    return {k: str(d[k]) for k in ("SESSDATA", "bili_jct", "DedeUserID", "DedeUserID__ckMd5", "sid") if d.get(k)}


def _load_cookie():
    """读取登录 Cookie 字典(SESSDATA/bili_jct/DedeUserID 等), 无则返回 {}."""
    if hasattr(_cookie_override, "value"):
        return dict(_cookie_override.value)
    d = secure_store.load_json(COOKIE_FILE)
    return d if isinstance(d, dict) else {}


def _cookie_str():
    ck = _load_cookie()
    parts = ["%s=%s" % (k, v) for k, v in ck.items() if v]
    return "; ".join(parts) if parts else None


def _save_cookie(ck):
    if not ck.get("SESSDATA"):
        return False
    keep = {k: ck[k] for k in ("SESSDATA", "bili_jct", "DedeUserID",
                               "DedeUserID__ckMd5", "sid") if ck.get(k)}
    secure_store.save_json(COOKIE_FILE, keep)
    invalidate_stream_cache()
    return True


def logout():
    try:
        if os.path.exists(COOKIE_FILE):
            os.remove(COOKIE_FILE)
        invalidate_stream_cache()
        return {"ok": True}
    except Exception as e:
        return {"error": str(e)}


def manual_cookie(raw):
    """手动粘贴 Cookie 登录(备用方案)."""
    ck = {}
    for seg in (raw or "").replace(",", ";").split(";"):
        if "=" in seg:
            k, v = seg.split("=", 1)
            k = k.strip()
            if k in ("SESSDATA", "bili_jct", "DedeUserID", "DedeUserID__ckMd5", "sid"):
                ck[k] = v.strip()
    if not ck.get("SESSDATA"):
        return {"ok": False, "error": "Cookie 中未找到 SESSDATA"}
    if not _save_cookie(ck):
        return {"ok": False, "error": "保存失败"}
    st = status()
    if not st.get("logged_in"):
        return {"ok": False, "error": "Cookie 可能无效或已过期"}
    return {"ok": True, "logged_in": True, "uname": st.get("uname", "")}


def status():
    """返回登录状态: {logged_in, uname, vip}. 未登录时 uname 为空."""
    ck = _cookie_str()
    if not ck:
        return {"logged_in": False}
    try:
        j = http_get(API + "/x/web-interface/nav",
                     headers={"Referer": "https://www.bilibili.com/",
                              "User-Agent": UA, "Cookie": ck})
        d = j.get("data") or {}
        if not d.get("isLogin"):
            return {"logged_in": False}
        vip = (d.get("vipStatus") == 1)
        return {"logged_in": True, "uname": d.get("uname", ""),
                "vip": vip, "mid": d.get("mid"), "money": d.get("money")}
    except Exception as e:
        return {"logged_in": False, "error": str(e)}
