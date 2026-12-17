# -*- coding: utf-8 -*-
"""兼容层: 咪咕音源已迁移到 sources.providers.migu.

旧代码仍以模块函数方式调用(migu.search 等), 这里把调用转发给 provider 实例,
待 server 全部改走注册表后即可删除本文件.
"""
from .providers.migu import provider as _provider

search = _provider.search
home = _provider.home
recommend = _provider.recommend
get_playlist = _provider.get_playlist
get_stream = _provider.get_stream
get_lyrics = _provider.get_lyrics
