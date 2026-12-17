# -*- coding: utf-8 -*-
"""音源抽象基类.

约定:
  - search / get_playlist / get_stream 为必须实现的核心能力;
  - home / recommend / get_lyrics 为可选能力, 默认返回 "不支持" 错误, 子类按需覆盖;
  - 失败统一返回 {"error": str}, 不向调用方抛出业务异常.
"""
from abc import ABC, abstractmethod


class MusicProvider(ABC):
    """音源提供者基类(模板方法 + 默认空实现)."""

    #: 音源唯一标识, 与 song["source"] 保持一致
    name = ""
    #: 展示名称
    display_name = ""

    # ---- 核心能力(必须实现) ----
    @abstractmethod
    def search(self, keyword, limit=20, page=1):
        """搜索歌曲 -> {"songs": [song], "error": str?}."""

    @abstractmethod
    def get_playlist(self, ref):
        """歌单/收藏夹歌曲 -> {"songs": [song], "error": str?}."""

    @abstractmethod
    def get_stream(self, song, quality="exhigh"):
        """播放地址 -> {"url", "headers"} 或 {"error"}."""

    # ---- 可选能力(默认不支持) ----
    def get_lyrics(self, song):
        return self._unsupported("歌词")

    def home(self, limit=30, nocache=False):
        return self._unsupported("推荐首页")

    def recommend(self, limit=30, mode=None, topid=None, albumid=None):
        return {"songs": [], "error": self._unsupported_msg("推荐")}

    # ---- 内部辅助 ----
    def _unsupported_msg(self, feature):
        return "%s暂不支持%s" % (self.display_name or self.name, feature)

    def _unsupported(self, feature):
        return {"error": self._unsupported_msg(feature)}

    def __repr__(self):
        return "<%s %s>" % (type(self).__name__, self.name)
