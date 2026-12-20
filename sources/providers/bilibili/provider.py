# -*- coding: utf-8 -*-
"""哔哩哔哩 Provider: 对外统一入口, 把 MusicProvider 接口委托给各功能模块."""
from ..base import MusicProvider
from . import account, cache, comments, meta, video, video_search, recommend as _rec


class BilibiliProvider(MusicProvider):
    name = "bilibili"
    display_name = "哔哩哔哩"

    def search(self, keyword, limit=20, page=1):
        return video_search.search(keyword, limit, page)

    def get_playlist(self, ref):
        return video.get_playlist(ref)

    def get_stream(self, song, quality=None):
        return video.get_stream(song)

    def recommend(self, limit=30, mode=None, topid=None, albumid=None, pn=1):
        return _rec.recommend(None, limit=limit, pn=pn, mode=mode, topid=topid, albumid=albumid)

    # ---- 哔哩哔哩特有能力 ----
    def get_video(self, s, qn=None, room=False):
        return video.get_video(s, qn=qn, room=room)

    def get_subtitles(self, bvid, cid=None):
        return video.get_subtitles(bvid, cid)

    def get_danmaku(self, s):
        return video.get_danmaku(s)

    def get_stats(self, s):
        return meta.get_stats(s)

    def get_comments(self, *a, **k):
        return comments.get_comments(*a, **k)

    def get_comment_replies(self, *a, **k):
        return comments.get_comment_replies(*a, **k)

    def invalidate_stream_cache(self, bvid=None):
        return cache.invalidate_stream_cache(bvid)

    def export_cookie(self):
        return account.export_cookie()

    def use_cookie(self, ck):
        return account.use_cookie(ck)
