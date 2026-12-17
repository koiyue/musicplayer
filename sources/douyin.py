# -*- coding: utf-8 -*-
'''抖音兼容层:全部转发到 sources.providers.douyin(新代码请直接用 registry / provider)。'''
from .providers.douyin import provider as _p
from .providers.douyin import constants as _c
from .providers.douyin.parser import DouyinParser as _Parser

COOKIE_FILE = getattr(_c, 'COOKIE_FILE', None)
HEADERS = getattr(_c, 'HEADERS', None)
MOBILE_HEADERS = getattr(_c, 'MOBILE_HEADERS', None)

# 共享同一份缓存对象,server.py 直接读写仍然有效
_STREAM_CACHE = _p.streams.stream_cache
_VIDEO_CACHE = _p.streams.video_cache
_CACHE_LOCK = _p.streams.lock
_HOME_CACHE = _p.feed.home_cache

_aweme_to_song = _Parser.aweme_to_song
_pick_url = _Parser.pick_url
_pick_video_url = _Parser.pick_video_url
_music_to_song = _Parser.music_to_song
_num = _Parser.num
_fetch_detail = _p.client.fetch_detail
_extract_aweme_id = _p.client.extract_aweme_id
_load_cookie = _p.account.load
_cookie_str = _p.account.cookie_str
_headers = _p.account.headers

invalidate_stream_cache = _p.streams.invalidate
use_cookie = _p.account.use_cookie
export_cookie = _p.account.export_cookie
status = _p.account.status
login_cookies = _p.account.login_cookies
manual_cookie = _p.account.manual_cookie
logout = _p.logout

songs_from_awemes = _Parser.songs_from_awemes
songs_from_music_tracks = _Parser.songs_from_music_tracks

search = _p.search
feed_page = _p.feed.feed_page
home = _p.home
recommend = _p.recommend
get_playlist = _p.get_playlist
list_my_playlists = _p.list_my_playlists
get_stream = _p.streams.get_stream
get_video = _p.get_video
comments = _p.comments
get_lyrics = _p.get_lyrics
resolve_share = _p.catalog.resolve_share
history = _p.catalog.history
