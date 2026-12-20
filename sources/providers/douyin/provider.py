# -*- coding: utf-8 -*-
'''抖音 Provider: 组合账号/客户端/推荐流/目录/取流/评论各协作者.'''
from ..base import MusicProvider
from .account import DouyinAccount
from .catalog import DouyinCatalog
from .client import DouyinClient
from .comments import DouyinComments
from .feed import DouyinFeedService
from .stream import DouyinStreamResolver


class DouyinProvider(MusicProvider):
    name = 'douyin'
    display_name = '抖音'

    def __init__(self):
        self.account = DouyinAccount()
        self.client = DouyinClient(self.account)
        self.feed = DouyinFeedService(self.client)
        self.catalog = DouyinCatalog(self.account, self.client, self.feed)
        self.streams = DouyinStreamResolver(self.client)
        self.comment_service = DouyinComments(self.account)

    # ---------- MusicProvider 接口 ----------

    def search(self, keyword, limit=30, page=1):
        return self.catalog.search(keyword, limit=limit, page=page)

    def get_playlist(self, ref):
        return self.catalog.get_playlist(ref)

    def get_stream(self, song, quality=None):
        return self.streams.get_stream(song)

    def get_lyrics(self, song):
        return self.catalog.get_lyrics(song)

    def home(self, limit=30):
        return self.feed.home(limit)

    def recommend(self, limit=30, mode=None, topid=None, albumid=None):
        return self.catalog.recommend(limit=limit, mode=mode, topid=topid, albumid=albumid)

    # ---------- 抖音特有能力 ----------

    def list_my_playlists(self):
        return self.catalog.list_my_playlists()

    def get_video(self, song, qn=None):
        return self.streams.get_video(song, qn)

    def comments(self, aweme_id, cursor=0, count=20):
        return self.comment_service.list(aweme_id, cursor, count)

    def logout(self):
        self.account.remove()
        self.streams.clear_streams()
        return {'ok': True}

    def invalidate_stream_cache(self, *a, **k):
        return self.streams.invalidate(*a, **k)

    def export_cookie(self):
        return self.account.export_cookie()

    def use_cookie(self, ck):
        return self.account.use_cookie(ck)
