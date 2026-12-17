# -*- coding: utf-8 -*-
"""HTTP 公共层: buvid / WBI 签名 / 请求头"""
from sources.core.common import UA
from sources.core.common import http_get
import hashlib
import re
import time
import urllib.request
from .account import _cookie_str
from .constants import API, MIXIN_TAB


_buvid = None
_wbi_keys = None  # (img_key, sub_key, ts)


def _headers():
    h = {"Referer": "https://www.bilibili.com/", "User-Agent": UA}
    cookies = []
    if _buvid:
        cookies.append("buvid3=%s" % _buvid)
    ck = _cookie_str()
    if ck:
        cookies.append(ck)
    if cookies:
        h["Cookie"] = "; ".join(cookies)
    return h


def _ensure_buvid():
    global _buvid
    if _buvid:
        return
    try:
        req = urllib.request.Request("https://www.bilibili.com/",
                                     headers={"User-Agent": UA})
        with urllib.request.urlopen(req, timeout=10) as resp:
            for line in (resp.headers.get_all("Set-Cookie") or []):
                m = re.match(r"(buvid3=[^;]+)", line)
                if m:
                    _buvid = m.group(1).split("=", 1)[1]
                    return
    except Exception:
        pass
    # 兜底: 用 spi 接口取 buvid
    try:
        j = http_get(API + "/x/frontend/finger/spi", headers={"User-Agent": UA})
        _buvid = ((j.get("data") or {}).get("b_3")) or ""
    except Exception:
        _buvid = ""


def _get_wbi_keys():
    """从 nav 接口取 img_key/sub_key(缓存 10 分钟)."""
    global _wbi_keys
    now = time.time()
    if _wbi_keys and now - _wbi_keys[2] < 600:
        return _wbi_keys[0], _wbi_keys[1]
    j = http_get(API + "/x/web-interface/nav", headers=_headers())
    wbi = (j.get("data") or {}).get("wbi_img") or {}
    img = wbi.get("img_url", "").rsplit("/", 1)[-1].split(".")[0]
    sub = wbi.get("sub_url", "").rsplit("/", 1)[-1].split(".")[0]
    if not re.fullmatch(r"[0-9a-fA-F]{32}", img) or not re.fullmatch(r"[0-9a-fA-F]{32}", sub):
        raise RuntimeError("B站签名密钥获取失败，请稍后重试")
    _wbi_keys = (img, sub, time.time())
    return img, sub


def _mixin_key(img, sub):
    raw = img + sub
    return "".join(raw[i] for i in MIXIN_TAB)[:32]


def _wbi_sign(params):
    """对参数字典做 WBI 签名, 返回带 wts/w_rid 的 query 串."""
    img, sub = _get_wbi_keys()
    key = _mixin_key(img, sub)
    p = dict(params)
    p["wts"] = int(time.time())
    q = "&".join("%s=%s" % (k, urllib.parse.quote(str(p[k]), safe=""))
                 for k in sorted(p))
    w_rid = hashlib.md5((q + key).encode("utf-8")).hexdigest()
    return q + "&w_rid=" + w_rid
