# -*- coding: utf-8 -*-
'''QQ 音乐首页与推荐: 各区块并行抓取, 短超时 + 总预算内返回.'''
import contextvars
import gzip
import html
import json
import re
import threading
import time
import urllib.parse
import zlib
from concurrent.futures import ThreadPoolExecutor, as_completed

from sources.core.common import http_get
from . import cookie_utils as cu
from .constants import (HOME_BUDGET, HOME_FALLBACK_ACTIVITIES, HOME_FALLBACK_PLAYLISTS,
                        HOME_TOPLIST_META, HOME_TTL, QQ_HEADERS)
from .parser import QqParser

_BANNER_PATTERN = (r'<p class="focus__pic[^>]*>\s*<a[^>]*data-rid="(\d+)"'
                   r'[^>]*data-type="(\d+)"[^>]*>\s*<picture>\s*<img[^>]*src="([^"]+)')
_ALBUM_BANNER_TYPE = '10002'


class QqHomeService:

    def __init__(self, account):
        self._account = account
        self._cache = {}
        self._cache_lock = threading.Lock()
        self._deadline = contextvars.ContextVar('qq_home_deadline', default=None)

    # ---------- 短超时网络 / 缓存 / 并行 ----------

    def _timeout(self):
        default = 1.5
        try:
            deadline = self._deadline.get()
            if deadline is None:
                return default
            return max(0.4, min(default, float(deadline) - time.monotonic()))
        except Exception:
            return default

    def fast_get(self, url, headers=None, raw=False):
        '''首页专用请求: 单次尝试、短超时, 失败直接返回空结果.'''
        timeout = self._timeout()
        args = {'headers': headers, 'timeout': timeout, 'attempts': 1, 'budget': timeout}
        if raw:
            args['raw'] = True
        j = http_get(url, **args)
        if isinstance(j, dict) and ('error' in j or '_nonjson' in j):
            return {} if not raw else b''
        return j

    def _cached(self, key, fn, allow_empty=True, nocache=False):
        now = time.monotonic()
        if not nocache:
            with self._cache_lock:
                hit = self._cache.get(key)
                if hit and hit[0] > now:
                    return hit[1]
        val = fn()
        if allow_empty or val:
            with self._cache_lock:
                self._cache[key] = (now + HOME_TTL, val)
        return val

    def _parallel_map(self, fn, items, limit=8):
        '''并行执行; 总截止时间到后不再等待剩余任务, 保留输入顺序.'''
        out = [None] * len(items)
        if not items:
            return out
        ctx = contextvars.copy_context()
        pool = ThreadPoolExecutor(max_workers=min(limit, len(items)))
        try:
            futures = {ctx.run(pool.submit, fn, item): i for i, item in enumerate(items)}
            deadline = self._deadline.get()
            try:
                for f in as_completed(futures, timeout=(
                        max(0.1, deadline - time.monotonic()) if deadline else None)):
                    try:
                        out[futures[f]] = f.result()
                    except Exception:
                        pass
            except TimeoutError:
                pass
        finally:
            pool.shutdown(wait=False, cancel_futures=True)
        return out

    # ---------- 区块 ----------

    def _public_playlists(self, limit=12):
        url = ('https://c.y.qq.com/splcloud/fcgi-bin/fcg_get_diss_by_tag.fcg'
               '?format=json&inCharset=utf8&outCharset=utf-8&notice=0&platform=yqq.json'
               '&needNewCode=0&picmid=1&categoryId=10000000&sortId=3&sin=0&ein=%d'
               '&g_tk=%d' % (max(1, limit - 1), cu.anon_gtk()))
        j = self.fast_get(url, headers=QQ_HEADERS)
        out = []
        for p in ((j.get('data') or {}).get('list') or [])[:limit]:
            ref = p.get('dissid')
            if not ref:
                continue
            out.append({'id': ref, 'ref': ref, 'title': p.get('dissname') or '推荐歌单',
                        'cover': p.get('imgurl') or '', 'sub': QqParser.fmt_count(p.get('listennum')),
                        'tag': '热门歌单', 'action': 'playlist'})
        return out[:limit] if out else [dict(p) for p in HOME_FALLBACK_PLAYLISTS][:limit]

    def _page_html(self):
        '''读取 QQ 音乐馆推荐页 HTML(服务端 gzip/deflate 压缩).'''
        if time.monotonic() >= (self._deadline.get() or float('inf')):
            return ''
        payload = self.fast_get('https://c.y.qq.com/node/musicmac/v6/index.html',
                                headers=cu.build_headers(self._account.cookie_str()), raw=True)
        if not isinstance(payload, (bytes, bytearray)):
            return ''
        payload = bytes(payload)
        try:
            text = gzip.decompress(payload).decode('utf-8', 'replace')
        except Exception:
            try:
                text = zlib.decompress(payload, -zlib.MAX_WBITS).decode('utf-8', 'replace')
            except Exception:
                text = payload.decode('utf-8', 'replace')
        return html.unescape(text)

    @staticmethod
    def _banner_card(m):
        ref, typ, cover = m.group(1), m.group(2), m.group(3)
        if typ != _ALBUM_BANNER_TYPE:
            return None
        return {'id': ref, 'ref': ref, 'albumid': ref, 'title': 'QQ音乐精选专辑', 'cover': cover,
                'sub': 'QQ音乐 · 精选活动', 'tag': '精选活动', 'action': 'album'}

    def _banners(self, limit=5):
        s = self._page_html()
        cards = self._parallel_map(self._banner_card, list(re.finditer(_BANNER_PATTERN, s)), limit=5)
        out, seen = [], set()
        for c in cards:
            if not c or c['ref'] in seen:
                continue
            seen.add(c['ref'])
            out.append(c)
            if len(out) >= limit:
                break
        return out

    @staticmethod
    def toplist_info(topid):
        '''巅峰榜卡片: 静态元数据, 点击时再请求真实榜单.'''
        title, cover = HOME_TOPLIST_META.get(int(topid), ('巅峰榜', ''))
        return {'title': title, 'cover': cover, 'sub': 'QQ音乐 · 巅峰榜',
                'topid': int(topid), 'action': 'toplist'}

    def _new_songs(self, limit=30):
        data = {'comm': {'ct': 24, 'cv': 4747474},
                'new_song': {'module': 'QQMusic.MusichallServer', 'method': 'GetNewSong',
                             'param': {'type': 0}}}
        url = ('https://u.y.qq.com/cgi-bin/musicu.fcg?format=json&data=' +
               urllib.parse.quote(json.dumps(data, separators=(',', ':'))))
        j = self.fast_get(url, headers=QQ_HEADERS)
        rows = ((j.get('new_song') or {}).get('data') or {}).get('song_list') or []
        out = []
        for t in rows[:limit]:
            item = QqParser.new_song(t)
            if item:
                out.append(item)
        return out

    @staticmethod
    def _quick_cards(playlists):
        def pl_cover(i):
            '''快捷卡片借用推荐歌单封面, 避免空 cover 渲染成空白块.'''
            return (playlists[i % len(playlists)].get('cover') or '') if playlists else ''

        return [
            {'title': '每日推荐', 'sub': 'QQ音乐新歌速递', 'cover': pl_cover(0), 'tag': '每日更新',
             'action': 'songs', 'mode': 'new'},
            {'title': '新歌速递', 'sub': '最新上架歌曲', 'cover': pl_cover(1), 'tag': '新歌',
             'action': 'songs', 'mode': 'new'},
            {'title': '巅峰榜·热歌', 'sub': '站内播放热度', 'cover': HOME_TOPLIST_META[26][1],
             'tag': '榜单', 'action': 'toplist', 'topid': 26},
            {'title': '私人推荐', 'sub': '根据常听风格推荐', 'cover': pl_cover(0), 'tag': '个性化',
             'action': 'playlist', 'ref': playlists[0].get('ref') if playlists else ''},
            {'title': '经典专区', 'sub': '热门怀旧金曲', 'cover': pl_cover(2), 'tag': '精选',
             'action': 'search', 'keyword': '经典老歌'},
            {'title': '听·周杰伦', 'sub': '艺人歌曲精选', 'cover': pl_cover(3), 'tag': '艺人',
             'action': 'search', 'keyword': '周杰伦'},
        ]

    # ---------- 对外 ----------

    def home(self, limit=30, nocache=False):
        '''QQ 首页: 各区块并行抓取, 单次请求短超时且总预算内返回.'''
        token = self._deadline.set(time.monotonic() + HOME_BUDGET)
        try:
            def task_playlists():
                return self._cached('playlists', lambda: self._public_playlists(limit=12),
                                    allow_empty=False, nocache=nocache)

            def task_charts():
                return self._cached('charts', lambda: [self.toplist_info(t) for t in HOME_TOPLIST_META],
                                    allow_empty=False, nocache=nocache)

            def task_activities():
                def load():
                    return self._banners(limit=4) or [dict(a) for a in HOME_FALLBACK_ACTIVITIES]
                return self._cached('activities', load, allow_empty=False, nocache=nocache)

            results = self._parallel_map(lambda fn: fn(), [task_playlists, task_charts, task_activities], limit=3)
            playlists = (results[0] or [])[:12]
            return {'quick': self._quick_cards(playlists), 'playlists': playlists,
                    'charts': results[1] or [], 'activities': results[2] or [],
                    'songs': [], 'source': 'qq'}
        finally:
            self._deadline.reset(token)

    def recommend(self, limit=30, mode=None, topid=None, albumid=None):
        '''默认新歌; topid 指定巅峰榜, albumid 指定精选专辑.'''
        headers = cu.build_headers(self._account.cookie_str())
        if albumid:
            return self._album_songs(albumid, limit, headers)
        if topid:
            return self._toplist_songs(topid, limit, headers)
        try:
            limit = int(limit)
        except (TypeError, ValueError):
            limit = 30
        limit = max(1, min(300, limit))
        return {'songs': self._new_songs(limit), 'has_more': False}

    @staticmethod
    def _album_songs(albumid, limit, headers):
        try:
            j = http_get('https://c.y.qq.com/v8/fcg-bin/fcg_v8_album_info_cp.fcg'
                         '?albumid=%s&format=json' % urllib.parse.quote(str(albumid)), headers=headers)
        except Exception as e:
            return {'songs': [], 'error': str(e)}
        out = []
        for t in ((j.get('data') or {}).get('list') or [])[:limit]:
            item = QqParser.album_song(t)
            if item:
                out.append(item)
        return {'songs': out, 'has_more': False}

    @staticmethod
    def _toplist_songs(topid, limit, headers):
        try:
            j = http_get('https://c.y.qq.com/v8/fcg-bin/fcg_v8_toplist_cp.fcg'
                         '?topid=%s&format=json' % urllib.parse.quote(str(topid)), headers=headers)
        except Exception as e:
            return {'songs': [], 'error': str(e)}
        rows = []
        for r in (j.get('songlist') or [])[:limit]:
            t = r.get('data') or {}
            if t.get('songmid'):
                rows.append(QqParser.home_song(t))
        return {'songs': rows, 'has_more': False}
