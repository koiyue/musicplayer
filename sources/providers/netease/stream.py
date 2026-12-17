# -*- coding: utf-8 -*-
"""网易云播放地址: 按音质链逐级降级."""
from sources.core.common import UA
from .constants import QUALITY_BR, QUALITY_CHAIN

_PLAY_HEADERS = {"Referer": "https://music.163.com/", "User-Agent": UA}


class NeteaseStreamResolver:
    def __init__(self, account, client):
        self._account = account
        self._client = client

    def resolve(self, s, quality="exhigh"):
        q = str(quality or "exhigh").strip().lower()
        if q not in QUALITY_CHAIN:
            q = "exhigh"
        ck = self._account.cookie_str()
        sid = s["id"]
        # 优先使用 v1 音质等级接口(支持 standard / higher / exhigh / lossless / hires 并自动向下兼容)
        for lvl in QUALITY_CHAIN[q]:
            try:
                j = self._client.get(
                    "https://music.163.com/api/song/enhance/player/url/v1?ids=[%s]&level=%s&encodeType=flac"
                    % (sid, lvl), cookie=ck)
                data = j.get("data") or []
                item = data[0] if data and isinstance(data[0], dict) else {}
                url = item.get("url")
                if url:
                    return {"url": url, "headers": dict(_PLAY_HEADERS),
                            "quality": item.get("level") or lvl, "br": item.get("br") or 0}
            except Exception:
                continue
        # 兜底经典 br 接口
        br = QUALITY_BR.get(q, 320000)
        j = self._client.get("https://music.163.com/api/song/enhance/player/url?ids=[%s]&br=%d"
                             % (sid, br), cookie=ck)
        data = j.get("data") or []
        url = data[0].get("url") if data else None
        if not url:
            return {"error": "无版权或需要VIP"}
        return {"url": url, "headers": dict(_PLAY_HEADERS), "quality": q}
