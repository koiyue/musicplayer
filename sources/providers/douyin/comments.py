# -*- coding: utf-8 -*-
'''抖音网页版评论列表(分页).

网关当前只校验 a_bogus 参数是否存在, 不校验内容, 因此自己拼 64 位随机串即可.'''
import os
import urllib.parse

from sources.core.common import UA, http_get
from .constants import WEB_BASE
from .parser import DouyinParser


class DouyinComments:

    def __init__(self, account):
        self._account = account

    @staticmethod
    def _empty(error):
        return {'comments': [], 'cursor': 0, 'has_more': False, 'total': 0, 'error': error}

    def list(self, aweme_id, cursor=0, count=20):
        aid = str(aweme_id or '').strip()
        if not aid:
            return self._empty('缺少视频 ID')
        params = {
            'aweme_id': aid,
            'cursor': str(max(0, int(cursor or 0))),
            'count': str(max(1, min(int(count or 20), 50))),
            'item_type': '0',
        }
        params.update(WEB_BASE)
        params['a_bogus'] = os.urandom(32).hex()
        ms = self._account.load().get('msToken')
        if ms:
            params['msToken'] = ms
        url = 'https://www.douyin.com/aweme/v1/web/comment/list/?' + urllib.parse.urlencode(params)
        headers = {
            'Referer': 'https://www.douyin.com/video/%s' % aid,
            'User-Agent': UA,
            'Accept': 'application/json, text/plain, */*',
            'x-tt-argus': '1',
        }
        ck = self._account.cookie_str()
        if ck:
            headers['Cookie'] = ck
        j = http_get(url, headers=headers, timeout=6, attempts=1)
        if not isinstance(j, dict) or j.get('error'):
            return self._empty('评论接口无响应')
        out = DouyinParser.comment_rows(j)
        return {'comments': out,
                'cursor': DouyinParser.num(j.get('cursor'), max(0, int(cursor or 0)) + len(out)),
                'has_more': bool(j.get('has_more')),
                'total': DouyinParser.num(j.get('total'), len(out))}
