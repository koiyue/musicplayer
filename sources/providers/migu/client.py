# -*- coding: utf-8 -*-
"""咪咕 HTTP 访问层: 只负责请求与解码, 不含业务解析."""
import gzip
import json
import urllib.request

from sources.core.common import UA
from .constants import APP_HEADERS


class MiguClient:
    def app_get_json(self, url, timeout=12):
        req = urllib.request.Request(url, headers={**APP_HEADERS, "User-Agent": UA})
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                raw = resp.read()
                if "gzip" in (resp.headers.get("Content-Encoding") or "").lower():
                    raw = gzip.decompress(raw)
                return json.loads(raw.decode("utf-8", "replace"))
        except Exception:
            return {}
