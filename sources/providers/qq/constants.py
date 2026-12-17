# -*- coding: utf-8 -*-
'''QQ 音乐常量: 文件路径、请求头、Cookie 键集合、签名表、音质档位、首页静态数据.'''
import os

from sources.core.common import data_dir

DATA_DIR = data_dir()
GUID_FILE = os.path.join(DATA_DIR, 'qq_guid.txt')
COOKIE_FILE = os.path.join(DATA_DIR, 'qq_cookie.json')

QQ_HEADERS = {'Referer': 'https://y.qq.com/', 'Origin': 'https://y.qq.com'}

# 登录后可携带的 cookie 键(含取流凭证 + 微信/QQ 自动续期凭证)
CK_KEYS = (
    # 账号标识
    'uin', 'p_uin', 'luin', 'wxuin', 'euin', 'str_musicid',
    # 核心取流/鉴权密钥
    'qm_keyst', 'qqmusic_key', 'music_key', 'skey', 'qm36',
    # 微信登录自动续期字段(y.qq.com 登录后写入)
    'wxopenid', 'wxrefresh_token', 'wxunionid',
    # QQ 登录自动续期字段
    'psrf_qqopenid', 'psrf_qqunionid', 'psrf_qqaccess_token',
    'psrf_qqrefresh_token', 'psrf_access_token_expiresAt',
    'psrf_musickey_createtime',
    # LoginServer.Login 返回的续期凭据与过期元数据
    'openid', 'unionid', 'access_token', 'refresh_token',
    'refresh_key', 'expired_at', 'musickeyCreateTime', 'keyExpiresIn',
    # 其他会话字段
    'RKD', 'RK', 'music_ignore_pskey', 'ptcz',
    'login_type', 'tmeLoginType',
)
# 一起看房间共享导出键: 含自动续期凭证(全程走 seal_wire 信道加密与服务端加密落盘)
SHARE_CK_KEYS = CK_KEYS
# 仅用于本地续期逻辑、不拼入 HTTP Cookie 头的内部/响应字段
NON_HEADER_KEYS = frozenset((
    'refresh_key', 'musickeyCreateTime', 'keyExpiresIn', 'expired_at',
    'str_musicid', 'openid', 'unionid', 'access_token', 'refresh_token',
))
# 微信登录只写 wxuin/p_uin/luin, 需要回退成 uin
UIN_ALIASES = ('p_uin', 'luin', 'wxuin')
# 取流必需的密钥键(任一即可)
KEY_KEYS = ('qqmusic_key', 'qm_keyst', 'music_key', 'skey', 'qm36')
AUTH_EXPIRED_CODES = (1000, 100001, 104400, 104401)

ZZC_PART1 = (23, 14, 6, 36, 16, 7, 19)
ZZC_PART2 = (16, 1, 32, 12, 19, 27, 8, 5)
ZZC_SCRAMBLE = (89, 39, 179, 150, 218, 82, 58, 252, 177, 52, 186, 123, 120, 64, 242, 133, 143, 161, 121, 179)

# 续期/校验节奏
CHECK_TTL = 300.0
REFRESH_FAIL_COOLDOWN = 600.0
AUTO_REFRESH_FIRST_DELAY = 15
AUTO_REFRESH_INTERVAL = 7200
NO_REFRESH_MSG = '当前 Cookie 缺少续期凭证，请重新登录后即可开启自动续期'
EXPIRED_MSG = 'QQ 音乐 Cookie 已过期，请重新登录'
NEED_LOGIN_MSG = '请先登录 QQ 音乐'

# 取流音质
SONG_FILE_TTL = 3600
SONG_FILE_CACHE_MAX = 1024
SIZE_KEYS = {
    'RS01': ('size_hires',),
    'F000': ('size_flac',),
    'M800': ('size_320mp3',),
    'M500': ('size_128mp3',),
    'C400': ('size_96aac', 'size_48aac', 'size_192aac'),
}
ALL_SIZE_KEYS = ('size_hires', 'size_flac', 'size_320mp3', 'size_128mp3', 'size_96aac', 'size_48aac', 'size_192aac')
QUALITY_PLAN = {
    'standard': (('C400', 'm4a', 'standard'), ('M500', 'mp3', 'higher')),
    'higher': (('M500', 'mp3', 'higher'), ('C400', 'm4a', 'standard')),
    'exhigh': (('M800', 'mp3', 'exhigh'), ('M500', 'mp3', 'higher'), ('C400', 'm4a', 'standard')),
    'lossless': (('F000', 'flac', 'lossless'), ('M800', 'mp3', 'exhigh'), ('M500', 'mp3', 'higher'), ('C400', 'm4a', 'standard')),
    'hires': (('RS01', 'flac', 'hires'), ('F000', 'flac', 'lossless'), ('M800', 'mp3', 'exhigh'), ('M500', 'mp3', 'higher'), ('C400', 'm4a', 'standard')),
}
DEFAULT_STREAM_BASE = 'http://dl.stream.qqmusic.qq.com/'

# 首页
HOME_TTL = 300
HOME_BUDGET = 2.0
HOME_TOPLIST_META = {
    26: ('巅峰榜·热歌', 'https://y.gtimg.cn/music/common/upload/iphone_order_channel/20150820174743.jpg'),
    27: ('巅峰榜·新歌', 'https://y.gtimg.cn/music/common/upload/iphone_order_channel/20150820174831.jpg'),
    4: ('巅峰榜·流行指数', 'https://y.gtimg.cn/music/common/upload/test_order_channel_hitlist_con/1847681.png'),
    3: ('巅峰榜·欧美', 'https://y.gtimg.cn/music/common/upload/iphone_order_channel/20150122151215.jpg'),
    5: ('巅峰榜·内地', 'https://y.gtimg.cn/music/common/upload/iphone_order_channel/20150122151407.jpg'),
    62: ('飙升榜', 'https://y.gtimg.cn/music/common/upload/t_order_channel_hitlist_conf/1743216.png'),
    64: ('综艺新歌榜', 'https://y.gtimg.cn/music/common/upload/test_order_channel_hitlist_con/1743522.png'),
    65: ('国风热歌榜', 'https://y.gtimg.cn/music/common/upload/test_order_channel_hitlist_con/1743517.png'),
    17: ('巅峰榜·日本', 'https://y.gtimg.cn/music/common/upload/iphone_order_channel/20150122151730.jpg'),
    52: ('腾讯音乐人原创榜', 'https://y.gtimg.cn/music/common/upload/t_order_channel_hitlist_conf/141029.png'),
}
HOME_FALLBACK_PLAYLISTS = (
    {'id': '7707261125', 'ref': '7707261125', 'title': '甜度爆表 | 旋律说唱狙击少女心',
     'cover': 'http://qpic.y.qq.com/music_cover/s4SoBc0IrDEDpHKlDkDflKbCgbic5ldSQrdsEafqvxULdib5CvKhaibww/300?n=1',
     'sub': '855.8万次播放', 'tag': '热门歌单', 'action': 'playlist'},
    {'id': '7729596131', 'ref': '7729596131', 'title': '耳机里的秘密 | 宝藏女声集合站',
     'cover': 'http://qpic.y.qq.com/music_cover/qhuJFHlwiayRp1rhWoJk9HaAkric2uNwiaX5vwuDF1mb4LgEId9z2eExg/300?n=1',
     'sub': '5550.4万次播放', 'tag': '热门歌单', 'action': 'playlist'},
    {'id': '7614366897', 'ref': '7614366897', 'title': '侠气古风 : 腰间两把刀！断和了',
     'cover': 'http://qpic.y.qq.com/music_cover/nKLrO3Sp1ctkpqK9rmuze9wmyUcyQV38GpUdnwYNkAyEUicTQ2dCBoA/300?n=1',
     'sub': '4082.7万次播放', 'tag': '热门歌单', 'action': 'playlist'},
    {'id': '7426529126', 'ref': '7426529126', 'title': '「片段」你与星河皆不可及',
     'cover': 'http://qpic.y.qq.com/music_cover/LQ4zic8aEyNEreHko5rQ2a6S0JjhXjvoxzTWXvqiaZDDvJWlibGcCWa4g/300?n=1',
     'sub': '3944.7万次播放', 'tag': '热门歌单', 'action': 'playlist'},
)
HOME_FALLBACK_ACTIVITIES = (
    {'id': '67421058', 'ref': '67421058', 'albumid': '67421058', 'title': 'QQ音乐精选专辑',
     'cover': 'https://y.qq.com/music/common/upload/MUSIC_FOCUS/7032830.png?max_age=2592000',
     'sub': 'QQ音乐 · 精选活动', 'tag': '精选活动', 'action': 'album'},
    {'id': '67445700', 'ref': '67445700', 'albumid': '67445700', 'title': 'QQ音乐新碟',
     'cover': 'https://y.qq.com/music/common/upload/ocs/a784ddef0b4632a2c9fa822a16f5a6a6.jpg?max_age=2592000',
     'sub': 'QQ音乐 · 精选活动', 'tag': '精选活动', 'action': 'album'},
)
