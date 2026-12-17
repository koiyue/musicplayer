# -*- coding: utf-8 -*-
'''QQ 音乐内容查询: 搜索 / 歌单内容 / 歌词.'''
import base64
import urllib.parse

from sources.core.common import http_get
from . import cookie_utils as cu
from .constants import AUTH_EXPIRED_CODES, EXPIRED_MSG, QQ_HEADERS
from .parser import QqParser


class QqCatalog:

    def __init__(self, account, refresher, fast_get):
        self._account = account
        self._refresher = refresher
        self._fast_get = fast_get  # 首页短超时请求, 用于 quick 探测

    def search(self, keyword, limit=30, page=1):
        page = max(1, int(page))
        url = ('https://c.y.qq.com/soso/fcgi-bin/client_search_cp?format=json&p=%d&n=%d&w=%s'
               '&g_tk=%d&loginUin=0&hostUin=0&inCharset=utf8&outCharset=utf-8&notice=0'
               '&platform=yqq.json&needNewCode=0'
               % (page, limit, urllib.parse.quote(keyword), cu.anon_gtk()))
        return QqParser.search_page(http_get(url, headers=QQ_HEADERS), page, limit)

    def _fetch_playlist(self, ref, quick):
        acc = self._account
        ck = acc.cookie_str()
        uin = acc.uin()
        gk = acc.gtk_login() if ck else cu.anon_gtk()
        url = ('https://c.y.qq.com/qzone/fcg-bin/fcg_ucc_getcdinfo_byids_cp.fcg'
               '?type=1&json=1&utf8=1&onlysong=0&disstid=%s&g_tk=%d&loginUin=%s'
               '&hostUin=0&format=json&inCharset=utf8&outCharset=utf-8&notice=0'
               '&platform=yqq&needNewCode=0' % (urllib.parse.quote(ref), gk, uin if ck else '0'))
        headers = cu.build_headers(ck) if ck else QQ_HEADERS
        if quick:
            return ck, self._fast_get(url, headers=headers)
        return ck, http_get(url, headers=headers)

    def get_playlist(self, ref, quick=False):
        '''经典端点 fcg_ucc_getcdinfo_byids_cp; 登录态可读私有歌单.
        quick=True 供首页可用性探测, 使用短超时且不重试.'''
        ref = ('%s' % ref).strip()
        if not quick:
            self._refresher.maybe_auto_refresh(force=False)
        try:
            ck, j = self._fetch_playlist(ref, quick)
            cds = j.get('cdlist') or []
            if not cds and not quick and ck:
                if j.get('code') in AUTH_EXPIRED_CODES or self._refresher.check_expired(force=False) is True:
                    if self._refresher.refresh(force=True).get('ok'):
                        ck, j = self._fetch_playlist(ref, quick)
                        cds = j.get('cdlist') or []
        except Exception as e:
            return {'error': '获取歌单失败: %s' % e}
        if not cds:
            if not quick and ck and self._refresher.check_expired(force=False) is True:
                return {'error': EXPIRED_MSG}
            return {'error': '歌单为空或无权限'}
        return {'songs': [QqParser.track_song(t) for t in (cds[0].get('songlist') or [])]}

    @staticmethod
    def _decode_lrc(raw):
        try:
            return base64.b64decode(raw).decode('utf-8', 'replace')
        except Exception:
            return raw

    def get_lyrics(self, s):
        '''fcg_query_lyric_new 返回 base64 编码的 LRC(trans 为翻译歌词).'''
        mid = s['id']
        url = ('https://c.y.qq.com/lyric/fcgi-bin/fcg_query_lyric_new.fcg'
               '?songmid=%s&g_tk=%d&loginUin=%s&hostUin=0&format=json&inCharset=utf8'
               '&outCharset=utf-8&notice=0&platform=yqq.json&needNewCode=0'
               % (urllib.parse.quote(str(mid)), self._account.gtk_login(), self._account.uin()))
        h = cu.build_headers()
        h['Referer'] = 'https://y.qq.com/portal/player.html'
        try:
            j = http_get(url, headers=h)
            raw = j.get('lyric') or ''
            if not raw:
                return {'error': '暂无歌词'}
            ly = self._decode_lrc(raw)
            if not ly.strip():
                return {'error': '暂无歌词'}
            out = {'lyric': ly}
            raw_t = j.get('trans') or ''
            if raw_t:
                tr = self._decode_lrc(raw_t)
                if tr.strip():
                    out['tlyric'] = tr
            return out
        except Exception as e:
            return {'error': '获取歌词失败: %s' % e}
