# -*- coding: utf-8 -*-
"""网易云账号: Cookie 解析、持久化、线程级覆盖与 UID 缓存."""
import contextlib
import os
import threading

from sources.core import secure_store
from sources.core.common import data_dir

COOKIE_FILE = os.path.join(data_dir(), "netease_cookie.json")


class CookieParser:
    """Cookie 字符串解析(纯函数)."""

    @staticmethod
    def account_key(ck):
        for seg in (ck or "").split(";"):
            seg = seg.strip()
            if seg.startswith("MUSIC_U="):
                return seg[len("MUSIC_U="):]
        return None

    @staticmethod
    def parse_login(raw):
        """兼容逗号分隔的多条 Set-Cookie 拼接; 只保留网易云登录相关键."""
        ck = {}
        for seg in (raw or "").replace(",", ";").split(";"):
            if "=" in seg:
                k, v = seg.split("=", 1)
                k = k.strip()
                if k in ("MUSIC_U", "NMTID"):
                    ck[k] = v.strip()
        return ck

    @staticmethod
    def parse_all(raw):
        """不过滤地解析一份 Cookie 串(二维码会话需要 NMTID/_ntes_nuid 等降低风控)."""
        ck = {}
        for seg in (raw or "").replace(",", ";").split(";"):
            if "=" in seg:
                k, v = seg.split("=", 1)
                k = k.strip()
                if k and v.strip():
                    ck[k] = v.strip()
        return ck

    @staticmethod
    def session_value(cookie, name):
        for seg in (cookie or "").split(";"):
            seg = seg.strip()
            if seg.startswith(name + "="):
                return seg[len(name) + 1:]
        return ""


class NeteaseAccount:
    """当前登录账号的凭据与派生缓存."""

    def __init__(self, cookie_file=COOKIE_FILE):
        self.cookie_file = cookie_file
        self._lock = threading.Lock()
        self._override = threading.local()
        # UID 缓存绑定账号标识(MUSIC_U): 换号后的迟到响应不会污染新账号的缓存
        self._uid_cache = {"key": None, "uid": None}

    # ---- Cookie ----
    @contextlib.contextmanager
    def use_cookie(self, ck):
        prev = getattr(self._override, "value", None)
        self._override.value = dict(ck) if isinstance(ck, dict) else {}
        try:
            yield
        finally:
            if prev is None:
                try:
                    delattr(self._override, "value")
                except AttributeError:
                    pass
            else:
                self._override.value = prev

    def export_cookie(self):
        ck = secure_store.load_json(self.cookie_file)
        if not isinstance(ck, dict) or not ck.get("MUSIC_U"):
            return {}
        return {k: str(ck[k]) for k in ("MUSIC_U", "NMTID") if ck.get(k)}

    def cookie_str(self):
        if hasattr(self._override, "value"):
            ck = self._override.value
        else:
            ck = secure_store.load_json(self.cookie_file)
        if not isinstance(ck, dict):
            return None
        parts = ["%s=%s" % (k, v) for k, v in ck.items() if v]
        return "; ".join(parts) if parts else None

    def save_cookie(self, ck):
        if not ck.get("MUSIC_U"):
            return False
        secure_store.save_json(self.cookie_file,
                               {"MUSIC_U": ck["MUSIC_U"], "NMTID": ck.get("NMTID", "")})
        return True

    def clear_cookie(self):
        try:
            os.remove(self.cookie_file)
        except OSError:
            pass

    def is_logged_in(self):
        return bool(self.cookie_str())

    # ---- UID 缓存 ----
    def reset_uid_cache(self):
        with self._lock:
            self._uid_cache["key"] = None
            self._uid_cache["uid"] = None

    def get_uid(self, client, ck):
        key = CookieParser.account_key(ck)
        if not key:
            return None
        with self._lock:
            if self._uid_cache["key"] == key and self._uid_cache["uid"]:
                return self._uid_cache["uid"]
        j = client.get("https://music.163.com/api/nuser/account/get", cookie=ck)
        uid = (j.get("account") or {}).get("id")
        if uid:
            with self._lock:
                # 仅当当前账号仍是发起请求时的账号才写缓存
                if CookieParser.account_key(self.cookie_str()) == key:
                    self._uid_cache["key"] = key
                    self._uid_cache["uid"] = uid
        return uid
