# -*- coding: utf-8 -*-
'''QQ 音乐响应 -> 统一 song 结构(纯函数, 无网络/磁盘依赖).'''
from ... import song


class QqParser:

    @staticmethod
    def cover(albummid):
        return ('https://y.gtimg.cn/music/photo_new/T002R300x300M000%s.jpg' % albummid
                if albummid else '')

    @staticmethod
    def fmt_count(v):
        try:
            n = int(v or 0)
        except (TypeError, ValueError):
            return ''
        return '%.1f万次播放' % (n / 10000.0) if n >= 10000 else '%d次播放' % n

    @staticmethod
    def singers(t):
        return '/'.join((s.get('name') or '') for s in (t.get('singer') or []))

    @classmethod
    def track_song(cls, t):
        '''搜索 / 歌单里的曲目条目.'''
        pay = t.get('pay') or {}
        vip = bool(pay.get('payplay') or pay.get('payfull') or pay.get('note') not in (0, None))
        return song('qq', t.get('songmid') or t.get('id'), t.get('songname'),
                    cls.singers(t), t.get('albumname', ''), t.get('interval', 0),
                    cls.cover(t.get('albummid')),
                    extra={'vip': vip,
                           'media_mid': t.get('strMediaMid') or t.get('media_mid') or '',
                           'songid': t.get('songid') or t.get('id') or ''})

    @classmethod
    def search_page(cls, j, page, limit):
        song_data = (j.get('data') or {}).get('song') or {}
        out = [cls.track_song(t) for t in (song_data.get('list') or [])]
        total = song_data.get('totalnum') or song_data.get('totalcount') or song_data.get('sum') or None
        total = int(total) if total else None
        has_more = (page * limit < total) if total else (len(out) >= limit)
        return {'songs': out, 'page': page, 'total': total, 'page_size': limit, 'has_more': has_more}

    @classmethod
    def home_song(cls, t):
        '''榜单里的曲目条目.'''
        pay = t.get('pay') or {}
        vip = bool(pay.get('pay_play') or pay.get('payplay') or
                   pay.get('pay_status') or pay.get('paystatus') or
                   pay.get('pay_month') or pay.get('paymonth'))
        return song('qq', t.get('songmid') or t.get('mid') or t.get('songid'),
                    t.get('songname') or t.get('name') or t.get('title') or '',
                    cls.singers(t), t.get('albumname') or '', t.get('interval') or 0,
                    cls.cover(t.get('albummid')),
                    extra={'vip': vip, 'media_mid': t.get('strMediaMid') or ''})

    @classmethod
    def new_song(cls, t):
        '''GetNewSong 的曲目条目; 缺 mid 返回 None.'''
        mid = t.get('mid') or t.get('songmid') or t.get('id')
        if not mid:
            return None
        album = t.get('album') or {}
        pay = t.get('pay') or {}
        vip = bool(pay.get('pay_play') or pay.get('payplay') or
                   pay.get('pay_status') or pay.get('paystatus') or
                   pay.get('pay_month') or pay.get('paymonth') or
                   pay.get('note') not in (0, None))
        media = ((t.get('file') or {}).get('media_mid') or t.get('media_mid') or '')
        return song('qq', mid, t.get('name') or t.get('title') or '',
                    cls.singers(t), album.get('name', ''), t.get('interval', 0),
                    cls.cover(album.get('mid')),
                    extra={'vip': vip, 'media_mid': media})

    @classmethod
    def album_song(cls, t):
        '''专辑曲目条目; 缺 mid 返回 None.'''
        if not (t.get('songmid') or t.get('songid')):
            return None
        pay = t.get('pay') or {}
        return song('qq', t.get('songmid') or t.get('songid'),
                    t.get('songname') or t.get('songorig') or '',
                    cls.singers(t), t.get('albumname') or '', t.get('interval') or 0,
                    cls.cover(t.get('albummid') or t.get('strMediaMid')),
                    extra={'vip': bool(pay.get('payplay') or pay.get('payalbum')),
                           'media_mid': t.get('strMediaMid') or ''})

    @classmethod
    def my_playlists(cls, j):
        '''fcg_user_created_diss 响应 -> 歌单列表(跳过 tid=0 的特殊文件夹).'''
        out = []
        for f in ((j.get('data') or {}).get('disslist') or []):
            tid = f.get('tid')
            if not tid:
                continue
            cover = f.get('diss_cover') or ''
            if cover.startswith('http') is False:
                cover = ''
            dirid = f.get('dirid')
            out.append({'id': tid, 'dirid': dirid, 'name': f.get('diss_name'), 'cover': cover,
                        'count': f.get('song_cnt'), 'editable': dirid is not None,
                        'subscribed': False, 'isLike': str(dirid) == '201'})
        return out
