# -*- coding: utf-8 -*-
'''斗鱼 Provider: 组合账号/历史/目录/取流/弹幕各协作者(直播音源, 无歌曲).'''
from ..base import MusicProvider
from .account import DouyuAccount
from .catalog import DouyuLiveCatalog
from .danmaku_hub import DouyuDanmakuHub
from .history import DouyuHistory
from .stream import DouyuLiveStream


class DouyuProvider(MusicProvider):
    name = 'douyu'
    display_name = '斗鱼'

    def __init__(self):
        self.account = DouyuAccount()
        self.history = DouyuHistory(self.account)
        self.catalog = DouyuLiveCatalog(self.account)
        self.streams = DouyuLiveStream(self.account)
        self.danmaku = DouyuDanmakuHub(self.account)

    # ---------- MusicProvider 接口 ----------

    def search(self, keyword, limit=30, page=1):
        return self.catalog.unified_search(keyword, page=page)

    def get_playlist(self, ref):
        return {'songs': []}

    def get_stream(self, song, quality=None):
        raise NotImplementedError('斗鱼只提供直播流, 请使用 streams.stream_info')

    # ---------- 斗鱼特有能力 ----------

    def logout(self):
        return self.account.logout()

    def export_cookie(self):
        return self.account.export_cookie()

    def use_cookie(self, ck):
        return self.account.use_cookie(ck)
