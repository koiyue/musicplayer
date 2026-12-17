# -*- coding: utf-8 -*-
"""网易云响应解析: 接口 JSON -> 统一 song 结构(纯函数)."""
from ... import song


class NeteaseParser:
    @staticmethod
    def artists(t):
        arr = t.get("ar") or t.get("artists") or []
        return "/".join((a.get("name") or "") for a in arr if a)

    @staticmethod
    def cover(t):
        al = t.get("al") or t.get("album") or {}
        return al.get("picUrl") or ""

    @staticmethod
    def duration(t):
        return (t.get("dt") or t.get("duration") or 0) // 1000

    @staticmethod
    def extra(t):
        # fee: 1=VIP, 4=付费专辑, 8=免费低音质/会员高音质。
        fee = t.get("fee") or 0
        return {"vip": fee in (1, 4, 8), "fee": fee}

    @staticmethod
    def fmt_count(v):
        try:
            n = float(v or 0)
        except (TypeError, ValueError):
            return ""
        if n >= 100000000:
            return "%.1f亿播放" % (n / 100000000)
        if n >= 10000:
            return "%.1f万播放" % (n / 10000)
        return "%d播放" % int(n)

    @classmethod
    def song_from_track(cls, t, loose_album=False, cover_fallback=""):
        """loose_album=True 时专辑名同时兼容 album 字段(推荐接口格式)."""
        album = (t.get("al") or t.get("album") or {}) if loose_album else (t.get("al") or {})
        return song("netease", t.get("id"), t.get("name"), cls.artists(t),
                    album.get("name", ""), cls.duration(t),
                    cls.cover(t) or cover_fallback, extra=cls.extra(t))
