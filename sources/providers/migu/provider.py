# -*- coding: utf-8 -*-
"""咪咕音乐音源: 免登录搜索、推荐首页、歌单与排行榜浏览, 播放地址解密 listen-url token."""
import json
import random
import threading
import time
import urllib.parse
from concurrent.futures import ThreadPoolExecutor

from sources.core.common import http_get
from ..base import MusicProvider
from .client import MiguClient
from .constants import (APP_BASE, DEFAULT_CHARTS, DEFAULT_PLAYLISTS, HEADERS,
                        HOME_TTL, REFERER)
from .parser import MiguParser
from .stream import MiguStreamResolver


class MiguProvider(MusicProvider):
    name = "migu"
    display_name = "咪咕音乐"

    def __init__(self, client=None):
        self._client = client or MiguClient()
        self._home_cache = {}
        self._home_cache_lock = threading.Lock()

    # ---- 搜索 ----
    def search(self, keyword, limit=20, page=1):
        page = max(1, int(page))
        limit = min(max(1, int(limit)), 20)  # 接口单页上限 20
        sw = json.dumps({"song": 1, "album": 0, "singer": 0,
                         "tagSong": 1, "mvSong": 0, "bestShow": 1},
                        separators=(",", ":"))
        url = ("https://c.musicapp.migu.cn/v1.0/content/search_all.do"
               "?text=%s&pageNo=%d&pageSize=%d&isCopyright=1&sort=1&searchSwitch=%s"
               % (urllib.parse.quote(keyword), page, limit, urllib.parse.quote(sw)))
        j = http_get(url, headers=HEADERS)
        if j.get("code") != "000000":
            return {"songs": [], "error": "咪咕搜索返回异常: %s" % j.get("message")}
        song_data = j.get("songResultData") or {}
        out = []
        for t in song_data.get("result") or []:
            s = MiguParser.song_from_item(t)
            if s:
                out.append(s)
        total = (song_data.get("totalCount") or song_data.get("totalRecord")
                 or song_data.get("recordCount") or song_data.get("total") or None)
        total = int(total) if total else None
        has_more = (page * limit < total) if total else (len(out) >= limit)
        return {"songs": out, "page": page, "total": total, "page_size": limit, "has_more": has_more}

    # ---- 推荐首页 ----
    def _fetch_column_playlists(self, column_id):
        url = "%s/MIGUM2.0/v1.0/content/querycontentbyId.do?columnId=%s" % (
            APP_BASE, urllib.parse.quote(str(column_id)))
        j = self._client.app_get_json(url, timeout=12)
        contents = ((j.get("columnInfo") or {}).get("contents") or []) if isinstance(j, dict) else []
        out, seen = [], set()
        for it in contents:
            oi = it.get("objectInfo") if isinstance(it, dict) else None
            if not isinstance(oi, dict):
                continue
            pid = str(oi.get("musicListId") or "").strip()
            title = str(oi.get("title") or "").strip()
            if not pid or not title or pid in seen:
                continue
            seen.add(pid)
            op = oi.get("opNumItem") if isinstance(oi.get("opNumItem"), dict) else {}
            play_desc = str(op.get("playNumDesc") or "").strip()
            num = oi.get("musicNum")
            sub = (play_desc + "次播放") if play_desc and play_desc != "0" else (("%s 首" % num) if num else "咪咕歌单")
            out.append({
                "id": pid, "ref": pid, "title": title,
                "cover": MiguParser.cover(oi), "sub": sub,
                "tag": "推荐歌单", "action": "playlist",
            })
        return out

    @staticmethod
    def _chart_item(rid, rname, cover):
        return {"id": rid, "topid": rid, "title": rname, "cover": cover,
                "sub": "咪咕音乐 · 排行榜", "tag": "排行榜", "action": "toplist"}

    def _fetch_charts(self):
        url = "%s/MIGUM3.0/v1.0/template/rank-list/release?templateVersion=9" % APP_BASE
        j = self._client.app_get_json(url, timeout=10)
        out, seen = [], set()

        def _walk(obj):
            if isinstance(obj, dict):
                dl = (obj.get("displayLogId") or {}).get("param") if isinstance(obj.get("displayLogId"), dict) else None
                if isinstance(dl, dict) and dl.get("rankId") and dl.get("rankName"):
                    rid = str(dl["rankId"]).strip()
                    rname = str(dl["rankName"]).strip()
                    if rid and rid not in seen:
                        seen.add(rid)
                        cov = str(obj.get("imageUrl") or obj.get("imgUrl") or obj.get("picUrl") or "")
                        out.append(self._chart_item(rid, rname, cov))
                for v in obj.values():
                    _walk(v)
            elif isinstance(obj, list):
                for x in obj:
                    _walk(x)

        if isinstance(j, dict) and j.get("code") == "000000":
            _walk(j.get("data"))
        if not out:
            out = [self._chart_item(rid, rname, cov) for rid, rname, cov in DEFAULT_CHARTS]
        return out

    def _cached_home_part(self, key, now):
        with self._home_cache_lock:
            hit = self._home_cache.get(key)
        return hit[1] if (hit and hit[0] > now and hit[1]) else None

    def _store_home_part(self, key, now, value):
        if value:
            with self._home_cache_lock:
                self._home_cache[key] = (now + HOME_TTL, value)

    def _load_home_parts(self, now):
        all_pls = self._cached_home_part("playlists", now)
        charts = self._cached_home_part("charts", now)
        if all_pls is not None and charts is not None:
            return all_pls, charts
        with ThreadPoolExecutor(max_workers=2) as pool:
            f_pl = pool.submit(lambda: self._fetch_column_playlists("15127315")
                               or self._fetch_column_playlists("15127272")) if all_pls is None else None
            f_ch = pool.submit(self._fetch_charts) if charts is None else None
            if f_pl is not None:
                try:
                    all_pls = f_pl.result() or []
                except Exception:
                    all_pls = []
                self._store_home_part("playlists", now, all_pls)
            if f_ch is not None:
                try:
                    charts = f_ch.result() or []
                except Exception:
                    charts = []
                self._store_home_part("charts", now, charts)
        return all_pls, charts

    def home(self, limit=30, nocache=False):
        """咪咕推荐首页: 快捷入口 + 推荐歌单 + 官方排行榜(均免登录)."""
        now = time.monotonic()
        all_pls, charts = self._load_home_parts(now)
        all_pls = all_pls or [
            {"id": pid, "ref": pid, "title": title, "cover": cov,
             "sub": "咪咕精选歌单", "tag": "推荐歌单", "action": "playlist"}
            for pid, title, cov in DEFAULT_PLAYLISTS
        ]
        charts = charts or [self._chart_item(rid, rname, cov) for rid, rname, cov in DEFAULT_CHARTS]
        pl_count = min(max(6, int(limit or 12)), 18)
        if nocache and len(all_pls) > pl_count:
            playlists = random.sample(all_pls, pl_count)
        else:
            playlists = all_pls[:pl_count]
        return {
            "quick": self._quick_entries(playlists, charts),
            "playlists": playlists,
            "charts": charts,
            "activities": [],
            "songs": [],
            "source": self.name,
        }

    @staticmethod
    def _quick_entries(playlists, charts):
        def pl_cov(i):
            if playlists:
                return playlists[i % len(playlists)].get("cover") or ""
            if charts:
                return charts[i % len(charts)].get("cover") or ""
            return ""

        return [
            {"title": "每日推荐", "sub": "咪咕尖叫热歌精选", "cover": pl_cov(0), "tag": "每日更新",
             "action": "songs", "mode": "hot"},
            {"title": "新歌速递", "sub": "尖叫新歌实时榜", "cover": pl_cov(1), "tag": "新歌",
             "action": "toplist", "topid": "27553319"},
            {"title": "尖叫热歌榜", "sub": "全站热门单曲",
             "cover": charts[0].get("cover") if charts else pl_cov(2), "tag": "榜单",
             "action": "toplist", "topid": "27186466"},
            {"title": "精选歌单", "sub": playlists[0].get("title") if playlists else "编辑精选",
             "cover": pl_cov(0), "tag": "歌单",
             "action": "playlist", "ref": playlists[0].get("ref") if playlists else ""},
            {"title": "华语经典", "sub": "热门怀旧金曲", "cover": pl_cov(2), "tag": "精选",
             "action": "search", "keyword": "经典老歌"},
            {"title": "听·周杰伦", "sub": "咪咕高人气艺人", "cover": pl_cov(3), "tag": "艺人",
             "action": "search", "keyword": "周杰伦"},
        ]

    def recommend(self, limit=30, mode=None, topid=None, albumid=None):
        """咪咕推荐 / 排行榜歌曲列表."""
        try:
            limit = max(1, min(int(limit or 30), 200))
        except (TypeError, ValueError):
            limit = 30
        cid = str(topid or "").strip()
        if not cid:
            cid = "27553319" if str(mode or "").strip().lower() == "new" else "27186466"
        url = "%s/MIGUM2.0/v1.0/content/querycontentbyId.do?columnId=%s" % (APP_BASE, urllib.parse.quote(cid))
        try:
            j = self._client.app_get_json(url, timeout=10)
        except Exception as e:
            return {"songs": [], "error": "获取咪咕推荐失败: %s" % e}
        ci = j.get("columnInfo") if isinstance(j, dict) else None
        contents = (ci or {}).get("contents") or []
        out, seen = [], set()
        for it in contents:
            oi = it.get("objectInfo") if isinstance(it, dict) else None
            s = MiguParser.song_from_item(oi)
            if s and s["id"] not in seen:
                seen.add(s["id"])
                out.append(s)
                if len(out) >= limit:
                    break
        return {"songs": out, "title": (ci or {}).get("columnTitle") or "咪咕推荐", "has_more": False}

    # ---- 歌单 ----
    def get_playlist(self, ref):
        """咪咕歌单歌曲列表: 支持直接传入歌单 ID 或分享链接."""
        pid = MiguParser.extract_playlist_id(ref)
        if not pid:
            return {"songs": [], "error": "无效的咪咕歌单 ID"}
        out, seen = [], set()
        try:
            for page_no in (1, 2):
                url = ("%s/MIGUM3.0/v1.0/user/queryMusicListSongs.do"
                       "?musicListId=%s&pageNo=%d&pageSize=100"
                       % (APP_BASE, urllib.parse.quote(pid), page_no))
                j = self._client.app_get_json(url, timeout=10)
                if not isinstance(j, dict) or j.get("code") != "000000":
                    if page_no == 1:
                        return {"songs": [], "error": "获取咪咕歌单失败: %s" % ((j or {}).get("info") or "接口异常")}
                    break
                rows = j.get("list") or []
                for t in rows:
                    s = MiguParser.song_from_item(t)
                    if s and s["id"] not in seen:
                        seen.add(s["id"])
                        out.append(s)
                total = int(j.get("totalCount") or 0)
                if len(rows) < 100 or (total and len(out) >= total):
                    break
        except Exception as e:
            return {"songs": [], "error": "获取咪咕歌单失败: %s" % e}
        if not out:
            return {"songs": [], "error": "歌单为空或无权限"}
        return {"songs": out}

    # ---- 播放 ----
    def get_stream(self, s, quality="exhigh"):
        extra = s.get("extra") or {}
        cid = extra.get("contentId") or s.get("id")
        crid = extra.get("copyrightId")
        if not cid or not crid:
            return {"error": "咪咕缺少播放参数"}
        q = str(quality or "exhigh").strip().lower()
        # 注意: 正确路径无 /v2.0 前缀; 响应为二进制密文
        url = ("https://c.musicapp.migu.cn/strategy/listen-url/h5/v2.4"
               "?contentId=%s&copyrightId=%s&resourceType=2&netType=01"
               "&toneFlag=PQ&scene=&lowerQualityContentId=%s" % (cid, crid, cid))
        hdr = dict(HEADERS)
        hdr.update({"birth": "h5page", "channel": "014X031", "subchannel": "014X031"})
        try:
            raw = http_get(url, headers=hdr, raw=True)
        except Exception as e:
            return {"error": "咪咕取播放地址失败: %s" % e}
        real = MiguStreamResolver.decrypt_token(raw)
        if not real:
            return {"error": "咪咕该曲目无免费音源"}
        headers = {"Referer": REFERER}
        if q in ("standard", "higher"):
            return {"url": real, "headers": headers, "quality": "standard"}
        # 极高/无损尝试升级到 320k(路径替换 + HEAD 探测), 失败保持 128k
        hq = MiguStreamResolver.upgrade_quality(real)
        return {"url": hq or real, "headers": headers,
                "quality": "exhigh" if hq else "standard"}

    def get_lyrics(self, s):
        """搜索接口返回的 lyricUrl 直接指向 LRC 文本文件."""
        extra = s.get("extra") or {}
        lu = extra.get("lyricUrl")
        if not lu:
            return {"error": "该曲目无歌词地址(请从搜索/歌单重新加入)"}
        try:
            raw = http_get(lu, headers={"Referer": REFERER}, raw=True)
            ly = raw.decode("utf-8", "replace") if isinstance(raw, bytes) else str(raw)
            if not ly.strip():
                return {"error": "暂无歌词"}
            return {"lyric": ly}
        except Exception as e:
            return {"error": "获取歌词失败: %s" % e}
