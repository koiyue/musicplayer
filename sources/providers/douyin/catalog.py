# -*- coding: utf-8 -*-
'''抖音内容查询: 搜索 / 推荐 / 歌单 / 分享链接解析 / 播放历史 / 歌词.'''
import re

from .constants import HOT_KEYWORDS, RISK_HINT
from .parser import DouyinParser


class DouyinCatalog:

    def __init__(self, account, client, feed):
        self._account = account
        self._client = client
        self._feed = feed

    def search(self, keyword, limit=30, page=1):
        page = max(1, int(page))
        limit = min(max(1, int(limit)), 50)
        keyword = (keyword or '').strip()
        if not keyword:
            return {'songs': [], 'page': page, 'total': 0, 'page_size': limit, 'has_more': False}
        aid = self._client.extract_aweme_id(keyword)
        linked = self._client.fetch_detail(aid) if aid else {}
        linked_song = DouyinParser.aweme_to_song(linked) if linked else None
        items, _raw = self._client.web_search(keyword, limit, (page - 1) * limit)
        out = [linked_song] if linked_song else []
        for aweme in items:
            s = DouyinParser.aweme_to_song(aweme)
            if s and s['id'] != (linked_song or {}).get('id'):
                out.append(s)
            if len(out) >= limit:
                break
        if not out:
            return self._search_fallback(keyword, limit, page)
        return {'songs': out, 'page': page, 'total': None, 'page_size': limit,
                'has_more': len(out) >= limit}

    def _search_fallback(self, keyword, limit, page):
        '''搜索接口风控时回退到推荐流中的相关内容, 再退到联想词.'''
        feed = self._feed.feed_songs(max(limit * 2, 30), page)
        needle = keyword.lower()
        matched = [s for s in feed
                   if needle in s.get('title', '').lower() or needle in s.get('artist', '').lower()]
        if matched:
            return {'songs': matched[:limit], 'page': page, 'total': len(matched),
                    'page_size': limit, 'has_more': len(matched) >= limit,
                    'note': '搜索接口触发风控，已展示推荐流中的相关内容'}
        words = self._client.suggest(keyword, limit)
        if words:
            return {'songs': [], 'page': page, 'total': 0, 'page_size': limit,
                    'has_more': False, 'suggestions': words,
                    'error': '抖音搜索需要 Cookie/签名；可粘贴分享链接，或尝试联想词'}
        return {'songs': [], 'page': page, 'total': 0, 'page_size': limit, 'has_more': False,
                'error': '抖音搜索未返回结果；请粘贴分享链接或在账号设置中配置 Cookie'}

    def recommend(self, limit=30, mode=None, topid=None, albumid=None):
        limit = min(max(1, int(limit or 30)), 50)
        mode = mode or topid or 'feed'
        if mode == 'feed':
            out = self._feed.feed_songs(limit, 1)
            if out:
                return {'songs': out, 'has_more': bool(out)}
            return {'songs': [], 'has_more': False, 'error': RISK_HINT}
        word = HOT_KEYWORDS.get(mode, str(mode))
        items, _raw = self._client.web_search(word, limit, 0)
        out = [s for s in (DouyinParser.aweme_to_song(a) for a in items) if s]
        if not out:
            # 搜索接口风控时仍展示推荐流, 避免首页/热歌入口完全空白
            out = self._feed.feed_songs(limit, 2)
        if not out:
            return {'songs': [], 'has_more': False, 'error': RISK_HINT}
        return {'songs': out[:limit], 'has_more': len(out) >= limit}

    def get_playlist(self, ref):
        ref = str(ref or '').strip()
        if ref.startswith('http') or re.search(r'[0-9]{6,24}', ref):
            aid = self._client.extract_aweme_id(ref)
            s = DouyinParser.aweme_to_song(self._client.fetch_detail(aid))
            if s:
                return {'songs': [s]}
        if ref in ('hot', 'share', 'cookie'):
            return self.recommend(limit=30, mode='hot')
        items, _raw = self._client.web_search(ref, 30, 0)
        out = [s for s in (DouyinParser.aweme_to_song(a) for a in items) if s]
        if out:
            return {'songs': out}
        return {'songs': [], 'error': '歌单为空；抖音网页歌单需要登录态，可粘贴分享链接'}

    def list_my_playlists(self):
        if not self._account.cookie_str():
            return {'playlists': [], 'error': '未登录抖音账号'}
        # 网页端收藏/歌单接口签名随版本变化, 稳定返回空列表而非错误数据
        return {'playlists': [], 'error': '抖音网页歌单暂未开放'}

    def resolve_share(self, text):
        aid = self._client.extract_aweme_id(text)
        detail = self._client.fetch_detail(aid) if aid else {}
        s = DouyinParser.aweme_to_song(detail)
        if not s:
            return {'error': '无法解析该分享链接；请确认链接完整，或配置 Cookie'}
        return {'songs': [s]}

    def history(self, limit=30):
        '''播放历史(需登录): 网页观看记录, 尽量映射为可播放的 song.'''
        if not self._account.load():
            return {'songs': [], 'error': '未登录抖音'}
        try:
            j = self._client.fetch_history(limit)
        except Exception as e:
            return {'songs': [], 'error': '获取播放历史失败: %s' % e}
        if not isinstance(j, dict):
            return {'songs': [], 'error': '抖音历史接口返回异常(可能需要网页签名)'}
        if j.get('status_code') not in (0, None):
            return {'songs': [], 'error': '抖音播放历史被风控拦截, 请稍后重试'}
        items = j.get('aweme_list') or j.get('data') or []
        if not isinstance(items, list):
            items = []
        flat = [(it.get('aweme_detail') or it.get('aweme') or it) for it in items if isinstance(it, dict)]
        songs = DouyinParser.songs_from_awemes(flat, limit)
        return {'songs': songs, 'error': '' if songs else '暂无播放历史'}

    @staticmethod
    def get_lyrics(s):
        extra = s.get('extra') or {}
        lyric = extra.get('lyric') or ''
        if lyric:
            return {'lyric': str(lyric)}
        return {'lyric': '[00:00.00]该抖音内容暂无歌词\n[00:04.00]可粘贴分享链接播放视频原声'}
