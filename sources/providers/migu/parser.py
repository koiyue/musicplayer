# -*- coding: utf-8 -*-
"""咪咕响应解析: 把接口原始 JSON 转成统一 song 结构(纯函数, 无网络、无状态)."""
import re

from ... import song


class MiguParser:
    @staticmethod
    def cover(item):
        """从 imgItems / albumImgs / imgItem 提取封面 URL."""
        for key in ("imgItems", "albumImgs"):
            for it in item.get(key) or []:
                if isinstance(it, dict):
                    url = it.get("imgUrl") or it.get("img") or it.get("url")
                    if url:
                        return url
        img_item = item.get("imgItem")
        if isinstance(img_item, dict):
            url = img_item.get("img") or img_item.get("webpImg") or img_item.get("imgOri")
            if url:
                return url
        for key in ("originalImgUrl", "imgUrl", "picUrl", "cover"):
            if item.get(key):
                return str(item[key])
        return ""

    @staticmethod
    def duration(item):
        raw_len = item.get("length")
        if isinstance(raw_len, (int, float)) and raw_len > 0:
            return int(raw_len)
        if isinstance(raw_len, str):
            m = re.match(r"^(?:(\d+):)?(\d+):(\d+)$", raw_len.strip())
            if m:
                h = int(m.group(1) or 0)
                return h * 3600 + int(m.group(2)) * 60 + int(m.group(3))
            if raw_len.strip().isdigit():
                return int(raw_len.strip())
        for rf in item.get("rateFormats") or item.get("newRateFormats") or []:
            if isinstance(rf, dict) and rf.get("formatType") == "LQ" and rf.get("size"):
                try:
                    return int(int(rf["size"]) * 8 / 64000)
                except Exception:
                    pass
                break
        return 0

    @classmethod
    def song_from_item(cls, t):
        if not isinstance(t, dict):
            return None
        cid = str(t.get("contentId") or "").strip()
        crid = str(t.get("copyrightId") or "").strip()
        sid = cid or str(t.get("songId") or t.get("id") or "").strip()
        title = str(t.get("songName") or t.get("name") or "").strip()
        if not sid or not title:
            return None
        if t.get("singers") and isinstance(t["singers"], list):
            artists = " / ".join((a.get("name") or "") for a in t["singers"] if isinstance(a, dict))
        elif t.get("artists") and isinstance(t["artists"], list):
            artists = " / ".join((a.get("name") or "") for a in t["artists"] if isinstance(a, dict))
        else:
            artists = str(t.get("singer") or "").replace("|", " / ")
        album = str(t.get("album") or "")
        if not album:
            albums = t.get("albums") or []
            if albums and isinstance(albums[0], dict):
                album = str(albums[0].get("name") or "")
        lrc = str(t.get("lyricUrl") or t.get("lrcUrl") or "")
        return song("migu", sid, title, artists, album, cls.duration(t), cls.cover(t),
                    extra={"contentId": cid or sid, "copyrightId": crid, "lyricUrl": lrc})

    @staticmethod
    def extract_playlist_id(ref):
        s = str(ref or "").strip()
        if not s:
            return ""
        if s.isdigit():
            return s
        m = re.search(r"(?:playlist/|musicListId=|playListId=|id=)(\d{5,20})", s)
        if m:
            return m.group(1)
        m = re.search(r"(\d{6,20})", s)
        return m.group(1) if m else ""
