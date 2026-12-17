# -*- coding: utf-8 -*-
"""网易云登录: 短信验证码、二维码、手动 Cookie."""
import json
import re
import threading
import urllib.parse

from sources.core.common import http_get
from .account import CookieParser
from .constants import DEFAULT_WEB_COOKIE, LOGIN_ERRORS, SMS_ERRORS

_PHONE_RE = re.compile(r"1\d{10}")


class NeteaseAuth:
    def __init__(self, account, client):
        self._account = account
        self._client = client
        self._lock = threading.Lock()
        self._unikey = None

    # ---- 短信登录 ----
    def sms_send(self, phone, ctcode="86"):
        """发送短信验证码(手机号登录第一步)."""
        phone = re.sub(r"\D", "", str(phone or ""))
        if not _PHONE_RE.fullmatch(phone):
            return {"error": "请输入 11 位手机号"}
        cookie = self._client.prewarm_session() or DEFAULT_WEB_COOKIE
        j, ck = self._client.weapi_post("/weapi/sms/captcha/sent",
                                        {"cellphone": phone, "ctcode": str(ctcode or "86")}, cookie)
        self._client.merge_session(ck)
        if j.get("code") == 200:
            return {"ok": True}
        if "code" not in j:
            return {"error": j.get("error") or "发送失败，请检查网络"}
        code = j.get("code")
        return {"error": j.get("message") or j.get("msg")
                or SMS_ERRORS.get(code) or ("发送失败(code=%s)" % code)}

    def login_cellphone(self, phone, captcha, ctcode="86"):
        """手机号 + 短信验证码登录, 成功后写入 MUSIC_U."""
        phone = re.sub(r"\D", "", str(phone or ""))
        captcha = re.sub(r"\D", "", str(captcha or ""))
        if not _PHONE_RE.fullmatch(phone):
            return {"error": "请输入 11 位手机号"}
        if len(captcha) < 4:
            return {"error": "请输入短信验证码"}
        cookie = self._client.prewarm_session()
        cookie = (cookie + "; os=pc; appver=8.9.70; channel=netease") if cookie else DEFAULT_WEB_COOKIE
        j, ck = self._client.weapi_post("/weapi/login/cellphone", {
            "phone": phone,
            "countrycode": str(ctcode or "86"),
            "captcha": captcha,
            "csrf_token": CookieParser.session_value(cookie, "__csrf"),
            "rememberLogin": "true",
        }, cookie)
        code = j.get("code")
        if code != 200:
            if code is None:
                return {"error": j.get("error") or "登录失败，请检查网络"}
            msg = j.get("message") or j.get("msg") or LOGIN_ERRORS.get(code) \
                or ("登录失败(code=%s)" % code)
            if "安全风险" in msg:
                msg += "（该网络出口被网易云风控；可尝试切换手机热点，或改用「在应用内登录」）"
            return {"error": msg, "code": code}
        if not ck.get("MUSIC_U"):
            return {"error": "登录成功但未取到登录凭据(MUSIC_U)"}
        self._client.merge_session(ck)
        self._account.reset_uid_cache()
        if not self._account.save_cookie(ck):
            return {"error": "登录凭据保存失败"}
        prof = j.get("profile") or {}
        return {"ok": True, "logged_in": True, "nickname": prof.get("nickname") or ""}

    # ---- 二维码登录 ----
    def new_qr(self):
        """返回 (png_bytes, link). 二维码内容=官方Web登录页规则; 图片用第三方服务渲染."""
        self._client.ensure_full_session()
        j = self._client.post("https://music.163.com/api/login/qrcode/unikey", {"type": 1},
                              cookie=self._client.session)
        key = j.get("unikey") or j.get("key")
        if not key:
            raise RuntimeError("获取 unikey 失败: " + json.dumps(j, ensure_ascii=False))
        link = "https://music.163.com/login?codekey=%s" % key
        png = None
        for tpl in ("https://quickchart.io/qr?size=240&text=%s",
                    "https://api.qrserver.com/v1/create-qr-code/?size=240x240&data=%s"):
            try:
                png = http_get(tpl % urllib.parse.quote(link, safe=""), raw=True, timeout=15)
                if png and png[:4] == b"\x89PNG":
                    break
                png = None
            except Exception:
                png = None
        with self._lock:
            self._unikey = key
        return png, link

    def poll(self):
        """801 等待 / 802 已扫码 / 800 过期 / 803 成功 / 8821 风控."""
        with self._lock:
            key = self._unikey
        if not key:
            return {"code": 800}
        # 带上会话 Cookie 与扫码页 Referer, 与官方网页扫码口径一致
        h = self._client.headers(self._client.session)
        h["Referer"] = "https://music.163.com/login?codekey=%s" % key
        try:
            j = http_get("https://music.163.com/api/login/qrcode/client/login?key=%s&type=1" % key,
                         headers=h, timeout=12)
        except Exception as e:
            return {"code": 801, "error": "轮询失败: %s" % e}
        code = j.get("code")
        if code == 8821:
            return {"code": 8821, "error": "网易云风控拦截(8821 需行为验证码)，请改用网页登录"}
        if code == 803:
            ck = CookieParser.parse_login(j.get("cookie"))
            if not ck.get("MUSIC_U"):
                try:
                    j2 = self._client.post("https://music.163.com/api/login/qrcode/client/login",
                                           {"key": key, "type": 1})
                    ck.update(CookieParser.parse_login(j2.get("cookie")))
                except Exception:
                    pass
            if not self._account.save_cookie(ck):
                return {"code": 803, "error": "登录成功但未取到 cookie, 请改用网页登录"}
            self._account.reset_uid_cache()
        return {"code": code}

    # ---- 手动 Cookie / 状态 ----
    def manual_cookie(self, raw):
        raw = (raw or "").strip()
        if not raw:
            return {"error": "cookie 为空"}
        ck = CookieParser.parse_login(raw)
        if not ck.get("MUSIC_U"):
            if raw.startswith("MUSIC_U="):
                ck["MUSIC_U"] = raw.split("=", 1)[1].strip()
            elif "=" not in raw and len(raw) > 40:
                ck["MUSIC_U"] = raw
        if not ck.get("MUSIC_U"):
            return {"error": "未解析到 MUSIC_U, 请粘贴完整 Cookie 串(含 MUSIC_U=...)"}
        self._account.reset_uid_cache()
        return {"ok": self._account.save_cookie(ck), "logged_in": self._account.is_logged_in()}

    def status(self):
        return {"logged_in": self._account.is_logged_in()}

    def logout(self):
        self._account.reset_uid_cache()
        self._account.clear_cookie()
        return {"ok": True}
