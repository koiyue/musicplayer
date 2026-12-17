# -*- coding: utf-8 -*-
"""咪咕播放地址: listen-url 密文解密与音质升级."""
import json
import urllib.parse
import urllib.request

from sources.core.common import UA
from .constants import REFERER

# 固定密钥滚动异或(非 AES): plain[j] = (cipher[j] + seed - key[j % 32]) mod 256
_XOR_KEY = b"Jk8qzuePiJ1qE3mDYhLQ3T73DtDoAhLP"
_TONE_PQ = urllib.parse.quote("标清高清/MP3_128_16_Stero")
_TONE_HQ = urllib.parse.quote("标清高清/MP3_320_16_Stero")


class MiguStreamResolver:
    @staticmethod
    def decrypt_token(raw):
        """解密 listen-url 二进制响应 -> 播放 URL 字符串; 失败返回 None."""
        try:
            if len(raw) < 5 or raw[:3] != bytes.fromhex("abcd01"):
                return None
            seed = raw[3]
            out = bytearray((raw[i] + seed - _XOR_KEY[(i - 4) % len(_XOR_KEY)]) & 0xFF
                            for i in range(4, len(raw)))
            j = json.loads(out.decode("utf-8"))
            if j.get("code") != "000000":
                return None
            return ((j.get("data") or {}).get("url")) or None
        except Exception:
            return None

    @staticmethod
    def upgrade_quality(url128):
        """128k -> 320k: 替换 CDN 路径段, HEAD 探测可用才返回."""
        try:
            base = url128.split("?")[0]
            if _TONE_PQ not in base:
                return None
            hq = base.replace(_TONE_PQ, _TONE_HQ)
            req = urllib.request.Request(hq, method="HEAD",
                                         headers={"User-Agent": UA, "Referer": REFERER})
            with urllib.request.urlopen(req, timeout=8) as r:
                if r.status == 200:
                    return hq
        except Exception:
            pass
        return None
