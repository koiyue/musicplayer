# -*- coding: utf-8 -*-
'''抖音常量: 文件路径、请求头、缓存 TTL、网页端公共参数.'''
import os

from sources.core.common import data_dir

DATA_DIR = data_dir()
COOKIE_FILE = os.path.join(DATA_DIR, 'douyin_cookie.json')
CACHE_FILE = os.path.join(DATA_DIR, 'douyin_cache.json')

HEADERS = {
    'Referer': 'https://www.douyin.com/',
    'Origin': 'https://www.douyin.com',
    'Accept': 'application/json, text/plain, */*',
}
MOBILE_HEADERS = {
    'Referer': 'https://www.iesdouyin.com/',
    'User-Agent': ('Mozilla/5.0 (iPhone; CPU iPhone OS 16_6 like Mac OS X) '
                   'AppleWebKit/605.1.15 Mobile/15E148 Safari/604.1'),
}
HOME_TTL = 300
STREAM_TTL = 1800
FEED_TTL = 180
STREAM_CACHE_MAX = 256

# 网页端公共查询参数(各接口在此基础上追加自己的字段)
WEB_BASE = {
    'device_platform': 'webapp', 'aid': '6383', 'channel': 'channel_pc_web',
    'pc_client_type': '1', 'version_code': '170400', 'version_name': '17.4.0',
    'cookie_enabled': 'true', 'platform': 'PC', 'downlink': '10',
}
HOT_KEYWORDS = {'hot': '抖音热歌', 'new': '抖音新歌', 'toplist': '抖音热歌榜'}
DEFAULT_DOUYIN_URL = 'https://www.douyin.com/'
RISK_HINT = '抖音推荐需要 Cookie/签名；可粘贴分享链接播放'
