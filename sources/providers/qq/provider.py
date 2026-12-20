# -*- coding: utf-8 -*-
'''QQ 音乐 Provider: 组合账号/续期/客户端/歌单/首页/目录/取流各协作者.'''
from ..base import MusicProvider
from .account import QqAccount
from .auth import QqAuthService
from .catalog import QqCatalog
from .client import QqClient
from .home import QqHomeService
from .playlists import QqPlaylistManager
from .refresher import QqCookieRefresher
from .stream import QqStreamResolver


class QqProvider(MusicProvider):
    name = 'qq'
    display_name = 'QQ音乐'

    def __init__(self):
        self.account = QqAccount()
        self.refresher = QqCookieRefresher(self.account)
        self.auth = QqAuthService(self.account, self.refresher)
        self.client = QqClient(self.account, self.refresher)
        self.playlists = QqPlaylistManager(self.account, self.refresher, self.client)
        self.home_service = QqHomeService(self.account)
        self.catalog = QqCatalog(self.account, self.refresher, self.home_service.fast_get)
        self.streams = QqStreamResolver(self.account, self.refresher)

    # ---------- MusicProvider 接口 ----------

    def search(self, keyword, limit=30, page=1):
        return self.catalog.search(keyword, limit=limit, page=page)

    def get_playlist(self, ref, quick=False):
        return self.catalog.get_playlist(ref, quick=quick)

    def get_stream(self, song, quality='exhigh'):
        return self.streams.get_stream(song, quality)

    def get_lyrics(self, song):
        return self.catalog.get_lyrics(song)

    def home(self, limit=30, nocache=False):
        return self.home_service.home(limit=limit, nocache=nocache)

    def recommend(self, limit=30, mode=None, topid=None, albumid=None):
        return self.home_service.recommend(limit=limit, mode=mode, topid=topid, albumid=albumid)

    # ---------- QQ 特有能力 ----------

    def list_my_playlists(self):
        return self.playlists.list_mine()

    def hq_purl(self, songmid, quality='M800'):
        return self.streams.hq_purl(songmid, quality)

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
        """云歌单统一入口: 把 HTTP 请求体映射到 QQ 音乐的歌单参数; 未知操作返回 None."""
        name = str(body.get("name") or "").strip()
        s = body.get("song") if isinstance(body.get("song"), dict) else {}
        sid = str(s.get("id") or body.get("songId") or "").strip()
        extra = s.get("extra") if isinstance(s.get("extra"), dict) else {}
        num_id = str(extra.get("songid") or body.get("numSongId") or "")
        dirid = body.get("dirid")
        if action == "create":
            return self.create_playlist(name)
        if action == "rename":
            return self.rename_playlist(dirid, name)
        if action == "delete":
            return self.delete_playlist(dirid)
        if action == "add":
            return self.add_to_playlist(dirid, sid, song_id=num_id)
        if action == "remove":
            return self.remove_from_playlist(dirid, song_id=num_id, song_mid=sid)
        return None

    def export_cookie(self):
        return self.auth.export_cookie()

    def use_cookie(self, ck, on_update=None):
        return self.account.use_cookie(ck, on_update=on_update)
