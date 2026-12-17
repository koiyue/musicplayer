# -*- coding: utf-8 -*-
"""扫码登录"""
from sources.core.common import UA
from sources.core.common import http_get
import json
import time
import urllib.request
from .account import _save_cookie, status


_qr_state = None  # (qrcode_key, ts) 当前扫码会话


def new_qr():
    """生成登录二维码: 返回 (png_bytes, 网页url). 官方接口直接返回图片."""
    global _qr_state
    j = http_get("https://passport.bilibili.com/x/passport-login/web/qrcode/generate",
                 headers={"Referer": "https://www.bilibili.com/", "User-Agent": UA})
    d = j.get("data") or {}
    url, key = d.get("url"), d.get("qrcode_key")
    if not url or not key:
        raise RuntimeError("获取二维码失败: " + json.dumps(j, ensure_ascii=False))
    _qr_state = (key, time.time())
    png = None
    for tpl in ("https://quickchart.io/qr?size=240&text=%s",
                "https://api.qrserver.com/v1/create-qr-code/?size=240x240&data=%s"):
        try:
            png = http_get(tpl % urllib.parse.quote(url, safe=""), raw=True, timeout=15)
            if png and png[:4] == b"\x89PNG":
                break
            png = None
        except Exception:
            png = None
    return png, url


def poll_qr():
    """轮询扫码状态. 返回 {code, message} 或登录成功后 {logged_in, uname}."""
    if not _qr_state:
        return {"code": -1, "message": "请先生成二维码"}
    key, ts = _qr_state
    if time.time() - ts > 180:
        return {"code": 86038, "message": "二维码已过期"}
    # 必须在同一次 poll 响应中读取 JSON 状态与 Set-Cookie。
    # 二维码确认后该 poll 凭证可能立即失效；再请求一次会丢失登录 Cookie。
    url = "https://passport.bilibili.com/x/passport-login/web/qrcode/poll?qrcode_key=" + key
    req = urllib.request.Request(
        url, headers={"Referer": "https://www.bilibili.com/", "User-Agent": UA})
    try:
        with urllib.request.urlopen(req, timeout=12) as resp:
            payload = resp.read().decode("utf-8", "replace")
            j = json.loads(payload)
            set_cookies = resp.headers.get_all("Set-Cookie") or []
    except Exception as e:
        return {"code": -1, "message": str(e)}

    d = j.get("data") or {}
    code = d.get("code")
    if code == 0:
        ck = {}
        for line in set_cookies:
            seg = line.split(";", 1)[0]
            if "=" in seg:
                k, v = seg.split("=", 1)
                if k.strip() in ("SESSDATA", "bili_jct", "DedeUserID",
                                 "DedeUserID__ckMd5", "sid"):
                    ck[k.strip()] = v.strip()
        if _save_cookie(ck):
            st = status()
            return {"code": 0, "logged_in": True, "uname": st.get("uname", "")}
        return {"code": 0, "logged_in": False, "message": "登录确认成功，但响应未包含有效 Cookie"}
    return {"code": code, "message": d.get("message") or ""}
