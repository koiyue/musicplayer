# -*- coding: utf-8 -*-
'''抖音首页与推荐流: 短 TTL 缓存 + 静态入口卡片.'''
import time

from .constants import FEED_TTL, HOME_TTL
from .parser import DouyinParser


class DouyinFeedService:

    def __init__(self, client):
        self._client = client
        self.home_cache = {}
        self._feed_cache = {'songs': [], 'ts': 0.0}

    def _cached(self, key, ttl, fn):
        now = time.time()
        rec = self.home_cache.get(key)
        if rec and now - rec[0] < ttl:
            return rec[1]
        val = fn()
        self.home_cache[key] = (now, val)
        return val

    def feed_songs(self, limit=30, start=1):
        '''缓存推荐流; 缓存不足一页时重新拉取, 避免永远只返回少量结果.'''
        now = time.time()
        cached = self._feed_cache['songs']
        fresh = cached and now - self._feed_cache['ts'] < FEED_TTL
        if fresh and len(cached) >= limit:
            return cached[:limit]
        items = self._client.fetch_feed(start, max(limit, 30))
        base = cached if fresh else []
        out = list(base)
        seen = {s.get('id') for s in base}
        for aweme in items:
            s = DouyinParser.aweme_to_song(aweme)
            if s and s['id'] not in seen:
                seen.add(s['id'])
                out.append(s)
        if out:
            self._feed_cache.update({'songs': out, 'ts': now})
        return out[:limit]

    def feed_page(self, limit=20, index=1):
        '''推荐流分页: 返回当前页歌曲与下一页游标.'''
        limit = min(max(1, int(limit or 20)), 40)
        index = max(1, int(index or 1))
        pages = 4 if index == 1 else 3
        items = self._client.fetch_feed_pages(index, pages)
        songs = DouyinParser.songs_from_awemes(items, limit)
        return {'songs': songs, 'next_index': index + pages, 'has_more': bool(songs)}

    @staticmethod
    def static_cards():
        return {
            'quick': [
                {'title': '抖音推荐', 'sub': '调用网页首页推荐流', 'cover': '', 'tag': '个性化',
                 'action': 'songs', 'mode': 'feed'},
                {'title': '粘贴分享链接', 'sub': '解析抖音视频/音乐', 'cover': '', 'tag': '稳定入口',
                 'action': 'search', 'keyword': 'https://v.douyin.com/'},
                {'title': '抖音热歌', 'sub': '热门音乐搜索', 'cover': '', 'tag': '热歌',
                 'action': 'search', 'keyword': '抖音热歌'},
            ],
            'playlists': [
                {'id': 'feed', 'ref': 'feed', 'title': '抖音推荐流', 'cover': '', 'sub': '网页首页推荐', 'tag': '推荐', 'count': 20, 'action': 'songs', 'mode': 'feed'},
                {'id': 'hot', 'ref': 'hot', 'title': '抖音热歌', 'cover': '', 'sub': '关键词精选', 'tag': '歌单', 'count': 30, 'action': 'songs', 'mode': 'hot'},
            ],
            'charts': [
                {'id': 'hot', 'ref': 'hot', 'topid': 'hot', 'title': '抖音热歌榜', 'cover': '', 'sub': '需要 Cookie/签名', 'tag': '榜单', 'action': 'toplist'},
            ],
            'activities': [
                {'id': 'cookie', 'ref': 'cookie', 'title': '配置抖音登录', 'cover': '', 'sub': '扫码/应用内登录', 'tag': '账号', 'action': 'search', 'keyword': '请在账号设置中配置抖音登录'},
            ],
            'songs': [], 'source': 'douyin',
        }

    def home(self, limit=30):
        data = dict(self._cached('home', HOME_TTL, self.static_cards))
        data['songs'] = self.feed_songs(min(max(1, int(limit or 30)), 30))
        return data
