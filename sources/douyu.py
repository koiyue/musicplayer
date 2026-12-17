# -*- coding: utf-8 -*-
'''斗鱼兼容层:全部转发到 sources.providers.douyu(新代码请直接用 registry / provider)。'''
from .providers.douyu import provider as _p
from .providers.douyu import constants as _c
from .providers.douyu.danmaku_sender import DouyuDanmakuSender as _DouyuDanmakuSender
from .providers.douyu.danmaku_sender import DouyuKicked as _DouyuKicked
from .providers.douyu.parser import DouyuParser as _Parser

COOKIE_FILE = _c.COOKIE_FILE
HISTORY_FILE = _c.HISTORY_FILE
DEFAULT_DID = _c.DEFAULT_DID

# 纯函数
_https = _Parser.https
_clean_text = _Parser.clean_text
_extract_room_id = _Parser.extract_room_id
_avatar_url = _Parser.avatar_url
_parse_hot = _Parser.parse_hot
_norm_room = _Parser.norm_room
_decode_name = _Parser.decode_name
_stt_unescape = _Parser.stt_unescape
_stt_escape = _Parser.stt_escape
_danmaku_reply = _Parser.danmaku_reply

# 账号
use_cookie = _p.account.use_cookie
export_cookie = _p.account.export_cookie
status = _p.account.status
manual_cookie = _p.account.manual_cookie
logout = _p.account.logout
_load_cookie = _p.account.load
_cookie_str = _p.account.cookie_str
_did = _p.account.did
_headers = _p.account.headers
_save_cookie = _p.account.save

# 历史
live_history = _p.history.live_history
watch_history = _p.history.watch_history
update_live_history = _p.history.update

# 目录
live_areas = _p.catalog.live_areas
live_list = _p.catalog.live_list
live_room_info = _p.catalog.live_room_info
live_search = _p.catalog.live_search
search = _p.search

# 取流
live_stream_info = _p.streams.stream_info
live_resolve_flv = _p.streams.resolve_flv

# 弹幕
queue_local_danmaku = _p.danmaku.queue_local
live_danmaku_poll = _p.danmaku.poll
live_danmaku_close = _p.danmaku.close_room
live_send_danmaku = _p.danmaku.send
