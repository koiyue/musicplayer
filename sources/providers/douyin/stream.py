# -*- coding: utf-8 -*-
'''抖音取流: 音频流 / 视频流, 各带带 TTL 的内存缓存.'''
import threading
import time

from sources.core.common import UA
from .constants import STREAM_CACHE_MAX, STREAM_TTL
from .parser import DouyinParser


class DouyinStreamResolver:

    def __init__(self, client):
        self._client = client
        self.lock = threading.Lock()
        self.stream_cache = {}
        self.video_cache = {}

    @staticmethod
    def _play_headers():
        return {'Referer': 'https://www.douyin.com/', 'User-Agent': UA}

    def invalidate(self, aid=None):
        with self.lock:
            if aid is None:
                self.stream_cache.clear()
                self.video_cache.clear()
            else:
                key = str(aid)
                self.stream_cache.pop(key, None)
                self.video_cache.pop(key, None)

    def clear_streams(self):
        self.stream_cache.clear()

    def _lookup(self, cache, key, now):
        with self.lock:
            rec = cache.get(key)
        if rec and now - rec[0] < STREAM_TTL and rec[1]:
            return rec[1]
        return ''

    def _store(self, cache, key, now, url):
        with self.lock:
            if len(cache) >= STREAM_CACHE_MAX:
                oldest = min(cache.items(), key=lambda kv: kv[1][0])[0]
                cache.pop(oldest, None)
            cache[key] = (now, url)

    def _fresh_extra(self, s, aid):
        detail = self._client.fetch_detail(self._client.extract_aweme_id(str(s.get('id') or '')) or aid)
        fresh = DouyinParser.aweme_to_song(detail) if detail else None
        return (fresh or {}).get('extra') or {}

    def get_stream(self, s):
        extra = s.get('extra') or {}
        aid = str(extra.get('aweme_id') or s.get('id') or '')
        url = str(extra.get('audio_url') or '')
        if not url:
            play = str(extra.get('play_url') or '')
            # 视频 CDN 常 403, 只有音频 CDN 可直接播放
            url = '' if 'douyinvod.com' in play else play
        key = aid or url
        now = time.time()
        hit = self._lookup(self.stream_cache, key, now)
        if hit:
            return {'url': hit, 'headers': self._play_headers()}
        if not url:
            url = self._fresh_extra(s, aid).get('audio_url') or ''
        if not url:
            return {'error': '未取得播放地址；请粘贴分享链接重试，或配置抖音 Cookie'}
        self._store(self.stream_cache, key, now, url)
        return {'url': url, 'headers': self._play_headers()}

    def get_video(self, s, qn=None):
        '''视频流地址(供 /proxy?kind=video 代理播放).'''
        extra = s.get('extra') or {}
        aid = str(extra.get('aweme_id') or s.get('id') or '')
        url = str(extra.get('video_url') or '')
        # 旧数据里可能是 douyinvod 直链(服务端 403), 需要重新解析
        if url and 'douyinvod.com' in url:
            url = ''
        key = aid or url
        now = time.time()
        hit = self._lookup(self.video_cache, key, now)
        if hit:
            return {'url': hit, 'headers': self._play_headers()}
        if not url:
            url = str(self._fresh_extra(s, aid).get('video_url') or '')
        if not url:
            return {'error': '未取得视频地址'}
        self._store(self.video_cache, key, now, url)
        return {'url': url, 'headers': self._play_headers()}
