# -*- coding: utf-8 -*-
'''抖音网页接口客户端: 详情 / 搜索 / 联想词 / 推荐流 / 播放历史 / 分享链接解析.'''
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed

from sources.core.common import http_get
from .constants import DEFAULT_DOUYIN_URL, MOBILE_HEADERS, WEB_BASE
from .parser import DouyinParser

_FEED_URL = 'https://www.douyin.com/aweme/v1/web/tab/feed/?'
_FEED_REFERER = {'Referer': 'https://www.douyin.com/?recommend=1'}


class DouyinClient:

    def __init__(self, account):
        self._account = account

    # ---------- 分享链接 / 详情 ----------

    def extract_aweme_id(self, text):
        aid, url = DouyinParser.aweme_id_from_text(text)
        if aid or not url:
            return aid
        try:
            req = urllib.request.Request(url, headers={'User-Agent': DouyinParser.mobile_ua()})
            with urllib.request.urlopen(req, timeout=3) as resp:
                final = resp.geturl()
            return DouyinParser.aweme_id_from_final_url(final)
        except Exception:
            return ''

    @staticmethod
    def detail_params(aweme_id):
        p = {'aweme_id': aweme_id}
        p.update(WEB_BASE)
        return p

    def fetch_detail(self, aweme_id):
        if not aweme_id:
            return {}
        url = ('https://www.douyin.com/aweme/v1/web/aweme/detail/?'
               + urllib.parse.urlencode(self.detail_params(aweme_id)))
        j = http_get(url, headers=self._account.headers(), timeout=3, attempts=1)
        if isinstance(j, dict) and isinstance(j.get('aweme_detail'), dict):
            return j['aweme_detail']
        share = 'https://www.iesdouyin.com/share/video/%s/' % aweme_id
        raw = http_get(share, headers=MOBILE_HEADERS, raw=True, timeout=3, attempts=1)
        if isinstance(raw, bytes):
            return DouyinParser.detail_from_router_html(raw.decode('utf-8', 'replace'))
        return {}

    # ---------- 搜索 ----------

    def web_search(self, keyword, limit, offset):
        '''网页通用搜索; 需要 Cookie/签名时可自然失败. 返回 (items, raw).'''
        params = {
            'device_platform': 'webapp', 'aid': '6383', 'channel': 'channel_pc_web',
            'search_channel': 'aweme_general', 'sort_type': 'general', 'publish_time': '0',
            'keyword': keyword, 'search_source': 'normal_search', 'query_correct_type': '1',
            'is_filter_search': '0', 'offset': offset, 'count': limit,
            'version_code': '170400', 'version_name': '17.4.0', 'cookie_enabled': 'true',
            'platform': 'PC', 'downlink': '10',
        }
        url = ('https://www.douyin.com/aweme/v1/web/general/search/single/?'
               + urllib.parse.urlencode(params))
        j = http_get(url, headers=self._account.headers(
            {'Referer': 'https://www.douyin.com/search/' + urllib.parse.quote(keyword)}),
            timeout=8, attempts=1)
        return DouyinParser.search_items(j), j

    def suggest(self, keyword, limit):
        '''无需签名的公开联想词接口.'''
        url = ('https://www.douyin.com/aweme/v1/web/api/suggest_words/?'
               + urllib.parse.urlencode({'keyword': keyword, 'aid': '6383', 'device_platform': 'webapp'}))
        j = http_get(url, headers=self._account.headers(), timeout=5, attempts=1)
        return DouyinParser.suggest_words(j, limit)

    # ---------- 推荐流 ----------

    @staticmethod
    def recommend_params(refresh_index=1):
        p = dict(WEB_BASE)
        p.update({
            'count': 20, 'refresh_index': refresh_index, 'fresh_idx': refresh_index,
            'fresh_id': '', 'feed_style': '1', 'pull_type': '2',
            'last_ad_show_interval': '-1', 'need_personalized': 'true',
            'filter_warn': '0', 'is_vcd': '0', 'category': '0',
        })
        return p

    def fetch_feed_page(self, refresh_index, timeout=6):
        '''单页推荐流.'''
        url = _FEED_URL + urllib.parse.urlencode(self.recommend_params(max(1, refresh_index)))
        j = http_get(url, headers=self._account.headers(_FEED_REFERER), timeout=timeout, attempts=1)
        return DouyinParser.aweme_batch(j)

    def fetch_feed(self, refresh_index=1, limit=30):
        '''并发拉取几页推荐流, 只等待一次网络往返时间.'''
        start = max(1, refresh_index)
        pages = 8
        items = []
        with ThreadPoolExecutor(max_workers=pages) as pool:
            futures = [pool.submit(self.fetch_feed_page, i, 4) for i in range(start, start + pages)]
            for fut in as_completed(futures):
                try:
                    items.extend(fut.result())
                except Exception:
                    continue
        return items[:max(limit * 3, 80)]

    def fetch_feed_pages(self, index, pages):
        '''并发拉取 [index, index+pages) 页, 供前端无限下拉.'''
        items = []
        with ThreadPoolExecutor(max_workers=pages) as pool:
            futures = [pool.submit(self.fetch_feed_page, i) for i in range(index, index + pages)]
            for fut in as_completed(futures):
                try:
                    items.extend(fut.result())
                except Exception:
                    continue
        return items

    # ---------- 播放历史 ----------

    def fetch_history(self, limit):
        params = dict(WEB_BASE)
        params.update({'count': min(max(1, int(limit)), 30), 'cursor': 0})
        url = ('https://www.douyin.com/aweme/v1/web/history/read/?'
               + urllib.parse.urlencode(params))
        return http_get(url, headers=self._account.headers({'Referer': DEFAULT_DOUYIN_URL}),
                        timeout=8, attempts=1)
