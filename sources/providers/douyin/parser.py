# -*- coding: utf-8 -*-
'''抖音响应 -> 统一 song 结构(纯函数, 无网络/磁盘依赖).'''
import html
import re

from ... import song
from .constants import MOBILE_HEADERS

_ID_PATTERN = r'(?:aweme_id|modal_id|item_id|video/|share/video/|share/slide/)[=/]?([0-9]{6,24})'
_URL_PATTERN = r'''https?://[^\s"']+'''


class DouyinParser:

    @staticmethod
    def num(v, default=0):
        try:
            return int(float(v or 0))
        except (TypeError, ValueError):
            return default

    @classmethod
    def pick_url(cls, obj):
        '''从 url_list / play_addr / download_addr 等常见结构中取一个 http(s) URL.'''
        if isinstance(obj, str):
            return obj if obj.startswith('http') else ''
        if not isinstance(obj, dict):
            return ''
        for key in ('url_list', 'urls', 'url', 'src', 'uri', 'play_addr', 'download_addr', 'bitrateInfo'):
            val = obj.get(key)
            if isinstance(val, list):
                for x in val:
                    u = cls.pick_url(x)
                    if u:
                        return u
            elif isinstance(val, str) and val.startswith('http'):
                return val
            elif isinstance(val, dict):
                u = cls.pick_url(val)
                if u:
                    return u
        return ''

    @staticmethod
    def aweme_id_from_text(text):
        '''本地解析 aweme_id; 返回 (aid, 需要跟随跳转的短链或空串).'''
        text = html.unescape(str(text or '')).strip()
        m = re.search(_ID_PATTERN, text)
        if m:
            return m.group(1), ''
        m = re.search(_URL_PATTERN, text)
        if not m:
            return '', ''
        url = m.group(0)
        m = re.search(r'/([0-9]{6,24})(?:[/?#]|$)', url)
        if m:
            return m.group(1), ''
        return '', url

    @staticmethod
    def aweme_id_from_final_url(final):
        m = re.search(r'/(?:video|slide|note)/([0-9]{6,24})', final or '')
        return m.group(1) if m else ''

    @staticmethod
    def pick_video_url(video):
        '''优先取 /aweme/v1/play/ 跳转地址(douyinvod 直链在服务端常被防盗链 403).'''
        if not isinstance(video, dict):
            return ''
        for key in ('play_addr', 'download_addr'):
            addr = video.get(key) or {}
            urls = addr.get('url_list') if isinstance(addr, dict) else None
            for u in urls or []:
                if isinstance(u, str) and '/aweme/v1/play/' in u:
                    return u
        return ''

    @classmethod
    def aweme_to_song(cls, aweme):
        '''aweme_detail / aweme_list 中的一项 -> 统一 song(无 id 返回 None).'''
        if not isinstance(aweme, dict):
            return None
        aid = str(aweme.get('aweme_id') or aweme.get('id') or '')
        if not aid:
            return None
        author = aweme.get('author') or {}
        music = aweme.get('music') or {}
        video = aweme.get('video') or {}
        cover = cls.pick_url(aweme.get('cover') or video.get('cover') or video.get('origin_cover')
                             or music.get('cover_hd') or music.get('cover_medium'))
        # 视频 CDN(douyinvod) 直链常 403; 原声音频(douyinstatic/mp3)可直接播放
        audio = cls.pick_url(music.get('play_url') or music.get('play_addr'))
        video_url = (cls.pick_video_url(video)
                     or cls.pick_url(video.get('play_addr') or video.get('download_addr')))
        play = audio or video_url
        title = (aweme.get('desc') or music.get('title') or '抖音视频').strip()
        artist = (author.get('nickname') or music.get('author') or '抖音用户').strip()
        duration = cls.num((music.get('duration') or aweme.get('duration') or video.get('duration')), 0)
        if duration > 10000:
            duration = duration // 1000
        stats = aweme.get('statistics') or {}
        avatar = cls.pick_url(author.get('avatar_thumb') or author.get('avatar_medium')
                              or author.get('avatar_larger'))
        s = song('douyin', aid, title[:120], artist[:80], '抖音', duration, cover,
                 extra={'aweme_id': aid, 'play_url': play, 'audio_url': audio,
                        'video_url': video_url,
                        'share_url': 'https://www.douyin.com/video/' + aid,
                        'music_id': str(music.get('id') or '')})
        # 展示用统计放顶层, 不进 extra: extra 参与 songKey 身份计算, 数值变化会造成去重失效
        s['stats'] = {'digg': cls.num(stats.get('digg_count')),
                      'comment': cls.num(stats.get('comment_count')),
                      'collect': cls.num(stats.get('collect_count')),
                      'share': cls.num(stats.get('share_count')),
                      'create_time': cls.num(aweme.get('create_time')),
                      'author_avatar': avatar}
        return s

    @classmethod
    def songs_from_awemes(cls, items, limit=30):
        '''aweme 列表 -> 统一 song, 去重并限制数量.'''
        out, seen = [], set()
        for aweme in items or []:
            s = cls.aweme_to_song(aweme)
            if s and s['id'] not in seen:
                seen.add(s['id'])
                out.append(s)
            if len(out) >= limit:
                break
        return out

    @classmethod
    def music_to_song(cls, m):
        '''搜索音乐卡片里的曲目(带 mp3 play_url) -> 统一 song.'''
        if not isinstance(m, dict):
            return None
        mid = str(m.get('id_str') or m.get('id') or '')
        if not mid:
            return None
        title = (m.get('title') or '').strip()
        author = (m.get('author') or '').strip() or '抖音音乐'
        if not title:
            return None
        cover = cls.pick_url(m.get('cover_large') or m.get('cover_hd')
                             or m.get('cover_medium') or m.get('cover_thumb'))
        play = cls.pick_url(m.get('play_url'))
        duration = cls.num(m.get('duration'), 0)
        if duration > 10000:
            duration = duration // 1000
        return song('douyin', mid, title[:120], author[:80], (m.get('album') or '抖音')[:60],
                    duration, cover,
                    extra={'music_id': mid, 'play_url': play, 'audio_url': play,
                           'share_url': m.get('schema_url') or ''})

    @classmethod
    def songs_from_music_tracks(cls, tracks, limit=30):
        out, seen = [], set()
        for m in tracks or []:
            s = cls.music_to_song(m)
            if s and s['id'] not in seen:
                seen.add(s['id'])
                out.append(s)
            if len(out) >= limit:
                break
        return out

    @staticmethod
    def aweme_batch(j):
        '''推荐流响应 -> aweme 列表.'''
        if not isinstance(j, dict):
            return []
        items = j.get('aweme_list') or j.get('data') or []
        if not isinstance(items, list):
            items = []
        if not items and isinstance(j.get('data'), dict):
            items = j['data'].get('aweme_list') or []
        return items

    @staticmethod
    def search_items(j):
        '''网页通用搜索响应 -> aweme 列表.'''
        items = []
        if isinstance(j, dict):
            for row in j.get('data') or []:
                aweme = ((row.get('aweme_info') or row.get('aweme_detail') or {}) if isinstance(row, dict) else {})
                if aweme:
                    items.append(aweme)
                elif isinstance(row, dict) and row.get('aweme_list'):
                    items.extend(row['aweme_list'])
        return items

    @staticmethod
    def suggest_words(j, limit):
        words = []
        if isinstance(j, dict):
            for group in j.get('data') or j.get('suggest_words') or []:
                if isinstance(group, dict):
                    for w in group.get('words') or []:
                        word = w.get('word') if isinstance(w, dict) else str(w)
                        if word:
                            words.append(word)
        return words[:limit]

    @classmethod
    def comment_rows(cls, j):
        out = []
        for c in j.get('comments') or []:
            if not isinstance(c, dict):
                continue
            user = c.get('user') or {}
            out.append({
                'cid': str(c.get('cid') or ''),
                'text': c.get('text') or '',
                'user': user.get('nickname') or '抖音用户',
                'avatar': cls.pick_url(user.get('avatar_thumb') or user.get('avatar_medium')),
                'like': cls.num(c.get('digg_count')),
                'time': cls.num(c.get('create_time') or c.get('createTime')),
                'reply': cls.num(c.get('reply_comment_total')),
                'ip': c.get('ip_label') or '',
            })
        return out

    @staticmethod
    def detail_from_router_html(text):
        '''分享页 HTML -> aweme 详情(解析失败返回 {}).'''
        import json
        m = re.search(r'window\._ROUTER_DATA\s*=\s*(\{.*?\})\s*</script>', text, re.S)
        if m:
            try:
                data = json.loads(m.group(1))
                loader = ((data.get('loaderData') or {}).get('video_(id)/page') or {})
                return loader.get('videoInfoRes', {}).get('item_list', [{}])[0] or {}
            except Exception:
                pass
        m = re.search(r'''"aweme_id"\s*:\s*"(\d+)"''', text)
        if m:
            return {'aweme_id': m.group(1), 'desc': '抖音分享视频'}
        return {}

    @staticmethod
    def mobile_ua():
        return MOBILE_HEADERS['User-Agent']
