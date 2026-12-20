# -*- coding: utf-8 -*-
"""网易云音乐音源: 组合账号、客户端、登录、歌单、首页与播放解析各协作者."""
import urllib.parse

from ..base import MusicProvider
from .account import NeteaseAccount
from .auth import NeteaseAuth
from .client import NeteaseClient
from .home import NeteaseHomeService
from .parser import NeteaseParser
from .playlists import NeteasePlaylistManager
from .stream import NeteaseStreamResolver


class NeteaseProvider(MusicProvider):
    name = "netease"
    display_name = "网易云音乐"

    def __init__(self, account=None, client=None):
        self.account = account or NeteaseAccount()
        self.client = client or NeteaseClient()
        self.auth = NeteaseAuth(self.account, self.client)
        self.playlists = NeteasePlaylistManager(self.account, self.client)
        self._home = NeteaseHomeService(self.account, self.client)
        self._stream = NeteaseStreamResolver(self.account, self.client)

    # ---- 搜索 ----
    def search(self, keyword, limit=30, page=1):
        """cloudsearch/pc 表单 POST(实测可用; api/search/pc/get 已 404)."""
        page = max(1, int(page))
        j = self.client.post("https://music.163.com/api/cloudsearch/pc",
                             {"s": keyword, "type": 1, "limit": limit, "offset": (page - 1) * limit},
                             cookie=self.account.cookie_str())
        result = j.get("result") or {}
        out = [NeteaseParser.song_from_track(t) for t in result.get("songs") or []]
        total = result.get("songCount") or result.get("total") or None
        total = int(total) if total else None
        has_more = (page * limit < total) if total else (len(out) >= limit)
        return {"songs": out, "page": page, "total": total, "page_size": limit, "has_more": has_more}

    # ---- 推荐 / 首页 ----
    def home(self, limit=30, nocache=False):
        return self._home.build(nocache=nocache)

    def recommend(self, limit=30, mode=None, topid=None, albumid=None):
        """daily=每日推荐, fm=私人漫游, toplist=榜单, personalized/newsong=个性化新歌(默认)."""
        try:
            limit = int(limit)
        except (TypeError, ValueError):
            limit = 30
        limit = max(1, min(300, limit))
        ck = self.account.cookie_str()
        get = self.client.safe_get
        if mode == "daily":
            j = get("https://music.163.com/api/v3/discovery/recommend/songs", ck)
            rows = (j.get("data") or {}).get("dailySongs") or []
        elif mode == "fm":
            j = get("https://music.163.com/api/v1/radio/get", ck)
            rows = j.get("data") or []
        elif mode == "toplist" and topid:
            j = get("https://music.163.com/api/v3/playlist/detail?id=%s&n=1000&s=0"
                    % urllib.parse.quote(str(topid)), ck)
            pl = j.get("playlist") or j.get("result") or {}
            rows = pl.get("tracks") or []
        else:
            # limit=1/2 偶尔会被接口风控返回404，因此请求至少10条，再按调用方要求截断。
            j = get("https://music.163.com/api/personalized/newsong?limit=%d" % max(10, limit), ck)
            rows = j.get("result") or []
        out = []
        for item in rows:
            t = item.get("song") or item
            if not t.get("id"):
                continue
            out.append(NeteaseParser.song_from_track(
                t, loose_album=True, cover_fallback=item.get("picUrl", "")))
            if len(out) >= limit:
                break
        return {"songs": out, "has_more": False}

    # ---- 歌单 / 播放 / 歌词 ----
    def get_playlist(self, ref):
        ck = self.account.cookie_str()
        j = self.client.get("https://music.163.com/api/v3/playlist/detail?id=%s&n=1000&s=0" % ref,
                            cookie=ck)
        pl = j.get("playlist") or {}
        tracks = pl.get("tracks")
        if not tracks:
            ids = [ti.get("id") for ti in (pl.get("trackIds") or []) if ti.get("id")]
            if ids:
                sj = self.client.post("https://music.163.com/api/song/detail",
                                      {"ids": ids, "c": "[]"}, cookie=ck)
                tracks = sj.get("songs") or []
        return {"songs": [NeteaseParser.song_from_track(t) for t in tracks or []]}

    def get_stream(self, s, quality="exhigh"):
        return self._stream.resolve(s, quality)

    def get_lyrics(self, s):
        """返回 {lyric, tlyric?, romalrc?}. 经典歌词接口, 无需登录."""
        try:
            j = self.client.get("https://music.163.com/api/song/lyric?id=%s&lv=-1&kv=-1&tv=-1&rv=-1" % s["id"],
                                cookie=self.account.cookie_str())
            ly = (j.get("lrc") or {}).get("lyric") or ""
            if not ly or "暂无歌词" in ly:
                return {"error": "暂无歌词"}
            out = {"lyric": ly}
            tl = (j.get("tlyric") or {}).get("lyric") or ""
            if tl.strip():
                out["tlyric"] = tl
            rl = (j.get("romalrc") or {}).get("lyric") or ""
            if rl.strip():
                out["romalrc"] = rl
            return out
        except Exception as e:
            return {"error": "获取歌词失败: %s" % e}

    # ---- 歌单管理(委托 playlists 协作者) ----
    def list_my_playlists(self, *a, **k):
        return self.playlists.list_mine(*a, **k)

    def create_playlist(self, *a, **k):
        return self.playlists.create(*a, **k)

    def rename_playlist(self, *a, **k):
        return self.playlists.rename(*a, **k)

    def delete_playlist(self, *a, **k):
        return self.playlists.delete(*a, **k)

    def add_to_playlist(self, *a, **k):
        return self.playlists.add_song(*a, **k)

    def remove_from_playlist(self, *a, **k):
        return self.playlists.remove_song(*a, **k)

    def cloud_playlist_action(self, action, body):
        """云歌单统一入口: 把 HTTP 请求体映射到网易云的歌单参数; 未知操作返回 None."""
        name = str(body.get("name") or "").strip()
        s = body.get("song") if isinstance(body.get("song"), dict) else {}
        sid = str(s.get("id") or body.get("songId") or "").strip()
        pid = body.get("id")
        if action == "create":
            return self.create_playlist(name)
        if action == "rename":
            return self.rename_playlist(pid, name)
        if action == "delete":
            return self.delete_playlist(pid, subscribed=bool(body.get("subscribed")))
        if action == "add":
            return self.add_to_playlist(pid, sid)
        if action == "remove":
            return self.remove_from_playlist(pid, sid)
        return None

    def export_cookie(self):
        return self.account.export_cookie()

    def use_cookie(self, ck):
        return self.account.use_cookie(ck)
