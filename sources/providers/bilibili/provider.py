# -*- coding: utf-8 -*-
"""哔哩哔哩 Provider: 对外统一入口, 把 MusicProvider 接口委托给各功能模块."""
from ..base import MusicProvider
from . import video, video_search, recommend as _rec


class BilibiliProvider(MusicProvider):
    name = "bilibili"
    display_name = "哔哩哔哩"

    def search(self, keyword, limit=20, page=1):
        return video_search.search(keyword, limit, page)

    def get_playlist(self, ref):
        return video.get_playlist(ref)

    def get_stream(self, song, quality=None):
        return video.get_stream(song)

    def recommend(self, limit=30, mode=None, topid=None, albumid=None):
        return _rec.recommend(None, limit=limit, mode=mode, topid=topid, albumid=albumid)
