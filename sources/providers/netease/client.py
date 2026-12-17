# -*- coding: utf-8 -*-
"""网易云 HTTP 访问层: 请求、weapi 加密提交与匿名会话维护."""
import http.client
import json
import socket
import urllib.error
import urllib.parse
import urllib.request

from sources.core.common import UA, http_get, http_post, use_direct_pool
from .account import CookieParser
from .constants import BASE_URL, NE_HEADERS
from .crypto import WeapiCipher


class HTTPSv4Connection(http.client.HTTPSConnection):
    """只走 IPv4 的 HTTPS 连接.

    校园网/运营商常把请求解析到 IPv6(CERNET 2001:da8:: 等), 网易云会判定
    「当前的网络环境存在安全风险」; 改用 IPv4 出口通常可以正常登录.
    """

    def connect(self):
        last = None
        for family, socktype, proto, _cn, sa in socket.getaddrinfo(
                self.host, self.port, socket.AF_INET, socket.SOCK_STREAM):
            sock = socket.socket(family, socktype, proto)
            sock.settimeout(self.timeout)
            try:
                sock.connect(sa)
                self.sock = sock
                break
            except OSError as e:
                last = e
                try:
                    sock.close()
                except OSError:
                    pass
        else:
            raise last or OSError("IPv4 连接失败")
        self.sock = self._context.wrap_socket(self.sock, server_hostname=self.host)


class NeteaseClient:
    """网易云请求客户端; 持有预热得到的匿名会话 Cookie(降低 8821 风控)."""

    def __init__(self):
        self._session = None

    @property
    def session(self):
        return self._session

    # ---- 基础请求 ----
    @staticmethod
    def headers(cookie=None):
        h = dict(NE_HEADERS)
        if cookie:
            h["Cookie"] = cookie
        return h

    def get(self, url, cookie=None, timeout=12, attempts=2, budget=None):
        return http_get(url, headers=self.headers(cookie), timeout=timeout,
                        attempts=attempts, budget=budget)

    def post(self, url, data, cookie=None, form=True):
        return http_post(url, data=data, headers=self.headers(cookie), json_body=not form)

    def safe_get(self, url, cookie=None):
        try:
            j = self.get(url, cookie=cookie)
            return j if isinstance(j, dict) else {}
        except Exception:
            return {}

    # ---- weapi ----
    @staticmethod
    def _post_v4(path, body, headers):
        """直连模式下优先 IPv4 直连; 启用代理或失败时走全局 urllib(遵循应用内代理设置)."""
        if use_direct_pool("https"):
            try:
                conn = HTTPSv4Connection("music.163.com", 443, timeout=15)
                try:
                    conn.request("POST", path, body=body, headers=headers)
                    resp = conn.getresponse()
                    return resp.read(), (resp.headers.get_all("Set-Cookie") or [])
                finally:
                    conn.close()
            except Exception:
                pass
        req = urllib.request.Request(BASE_URL + path, data=body, headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=15) as resp:
                return resp.read(), (resp.headers.get_all("Set-Cookie") or [])
        except urllib.error.HTTPError as e:
            try:
                raw = e.read()
            except Exception:
                raw = b""
            return raw, ((e.headers.get_all("Set-Cookie") or []) if e.headers else [])

    def weapi_post(self, path, payload, cookie):
        """返回 (json_dict, set_cookie_dict); 失败时 json_dict 带 error."""
        body = urllib.parse.urlencode(WeapiCipher.encrypt(payload)).encode("utf-8")
        h = self.headers(cookie)
        h.setdefault("User-Agent", UA)
        h["Content-Type"] = "application/x-www-form-urlencoded"
        try:
            raw, setck = self._post_v4(path, body, h)
        except Exception as e:
            return {"error": "网络错误: %s" % e}, {}
        try:
            j = json.loads(raw.decode("utf-8", "replace"))
        except Exception:
            j = {"error": "响应解析失败: " + raw.decode("utf-8", "replace")[:120]}
        return j, self._set_cookie_dict(setck)

    @staticmethod
    def _set_cookie_dict(set_cookie_lines):
        ck = {}
        for line in set_cookie_lines:
            kv = line.split(";")[0]
            if "=" in kv:
                k, v = kv.split("=", 1)
                k, v = k.strip(), v.strip()
                if k and v:
                    ck[k] = v
        return ck

    # ---- 匿名会话 ----
    @staticmethod
    def _fetch_home_set_cookies():
        req = urllib.request.Request(BASE_URL + "/", headers={"User-Agent": UA})
        with urllib.request.urlopen(req, timeout=10) as resp:
            return resp.headers.get_all("Set-Cookie") or []

    def prewarm_session(self):
        """取一份 music.163.com 会话 Cookie(NMTID 等), 降低短信/登录风控."""
        if self._session:
            return self._session
        try:
            ck = self._set_cookie_dict(self._fetch_home_set_cookies())
            if ck:
                self._session = "; ".join("%s=%s" % (k, v) for k, v in ck.items())
        except Exception:
            pass
        return self._session or ""

    def ensure_full_session(self):
        """二维码登录用: 保留完整会话字段(NMTID/_ntes_nuid/__csrf 等), 显著降低 8821 风控."""
        if self._session is not None:
            return
        try:
            ck = {}
            for line in self._fetch_home_set_cookies():
                ck.update(CookieParser.parse_all(line.split(";")[0]))
            if ck:
                self._session = "; ".join("%s=%s" % (k, v) for k, v in ck.items())
        except Exception:
            pass

    def merge_session(self, ck):
        """把接口返回的 Set-Cookie 并进当前会话, 保证短信与登录用同一份会话."""
        if not ck:
            return
        pairs = {}
        for seg in (self._session or "").split(";"):
            if "=" in seg:
                k, v = seg.split("=", 1)
                k, v = k.strip(), v.strip()
                if k and v:
                    pairs[k] = v
        pairs.update({k: v for k, v in ck.items() if k and v})
        self._session = "; ".join("%s=%s" % (k, v) for k, v in pairs.items())
