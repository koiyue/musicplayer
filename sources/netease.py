# -*- coding: utf-8 -*-
"""兼容层: 网易云音源已迁移到 sources.providers.netease.

旧代码仍以模块函数方式调用(netease.search 等), 这里把调用转发给 provider 实例,
待 server 全部改走注册表后即可删除本文件.
"""
from .providers.netease import provider as _provider

# 账号 / Cookie
use_cookie = _provider.account.use_cookie
export_cookie = _provider.account.export_cookie

# 登录
sms_send = _provider.auth.sms_send
login_cellphone = _provider.auth.login_cellphone
new_qr = _provider.auth.new_qr
poll = _provider.auth.poll
manual_cookie = _provider.auth.manual_cookie
status = _provider.auth.status
logout = _provider.auth.logout

# 歌单管理
list_my_playlists = _provider.playlists.list_mine
create_playlist = _provider.playlists.create
rename_playlist = _provider.playlists.rename
delete_playlist = _provider.playlists.delete
add_to_playlist = _provider.playlists.add_song
remove_from_playlist = _provider.playlists.remove_song

# 内容
search = _provider.search
home = _provider.home
recommend = _provider.recommend
get_playlist = _provider.get_playlist
get_stream = _provider.get_stream
get_lyrics = _provider.get_lyrics

# server.py 仍直接使用的底层请求
_get = _provider.client.get
