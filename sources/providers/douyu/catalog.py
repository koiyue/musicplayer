# -*- coding: utf-8 -*-
'''斗鱼直播目录: 分区 / 热门与关注列表 / 房间详情 / 搜索.'''
import copy
import time
import urllib.parse

from sources.core.common import http_get
from .parser import DouyuParser


class DouyuLiveCatalog:
    AREAS_TTL = 1800

    def __init__(self, account):
        self.account = account
        self._areas = (0.0, [])

    def live_areas(self):
        now = time.monotonic()
        exp, cached = self._areas
        if cached and now < exp:
            return {'areas': copy.deepcopy(cached)}
        base = [{'id': 0, 'name': '全部'}, {'id': -1, 'name': '关注'}]
        try:
            j = http_get('https://m.douyu.com/api/cate/list',
                         headers=self.account.headers(with_cookie=False), timeout=8, attempts=1)
            for a in (j.get('data') or {}).get('cate1Info') or []:
                aid = int(a.get('cate1Id') or 0)
                name = str(a.get('cate1Name') or '').strip()
                if aid > 0 and name:
                    base.append({'id': aid, 'name': name})
        except Exception:
            pass
        self._areas = (now + self.AREAS_TTL, base)
        return {'areas': copy.deepcopy(base)}

    def live_list(self, area_id=0, page=1, page_size=24):
        area_id = int(area_id or 0)
        page = max(1, min(int(page or 1), 100))
        page_size = max(1, min(int(page_size or 24), 60))
        if area_id == -1:
            return self._follow_list(page, page_size)
        return self._mix_list(area_id, page, page_size)

    def _follow_list(self, page, page_size):
        if not self.account.cookie_str():
            return {'rooms': [], 'page': page, 'has_more': False, 'need_login': True,
                    'error': '登录斗鱼账号后可查看关注的正在直播'}
        j = http_get(
            'https://www.douyu.com/wgapi/livenc/liveweb/follow/list?page=%d&limit=%d' % (page, page_size),
            headers=self.account.headers(with_cookie=True),
            timeout=8,
            attempts=1,
        )
        err = j.get('error') if 'error' in j else j.get('code')
        if err != 0:
            return {'rooms': [], 'page': page, 'has_more': False,
                    'error': j.get('msg') or '获取斗鱼关注直播失败'}
        data = j.get('data') or {}
        raw = data.get('list') or []
        rooms = [r for r in (DouyuParser.norm_room(it, 'follow') for it in raw) if r]
        # 关注列表把正在直播的排在最前面
        rooms.sort(key=lambda x: (0 if x['live_status'] == 1 else 1, -x['online']))
        total = int(data.get('total') or 0)
        has_more = (page * page_size < total) if total else (len(rooms) >= page_size)
        return {'rooms': rooms, 'page': page, 'has_more': has_more, 'total': total}

    def _mix_list(self, area_id, page, page_size):
        # mixList 每页 120 条, 按 page_size 逻辑切片以保持流畅翻页
        api_page = ((page - 1) * page_size) // 120 + 1
        offset = ((page - 1) * page_size) % 120
        path = '0_0/%d' % api_page if area_id <= 0 else '1_%d/%d' % (area_id, api_page)
        j = http_get('https://www.douyu.com/gapi/rkc/directory/mixList/' + path,
                     headers=self.account.headers(with_cookie=False), timeout=8, attempts=1)
        if j.get('code') != 0:
            return {'rooms': [], 'page': page, 'has_more': False, 'error': '获取斗鱼直播列表失败'}
        data = j.get('data') or {}
        raw = data.get('rl') or []
        sliced = raw[offset:offset + page_size]
        rooms = [r for r in (DouyuParser.norm_room(it, 'mix') for it in sliced) if r]
        pgcnt = int(data.get('pgcnt') or 1)
        has_more = (offset + page_size < len(raw)) or (api_page < pgcnt)
        return {'rooms': rooms, 'page': page, 'has_more': has_more}

    def live_room_info(self, room_id):
        p = DouyuParser
        rid = p.extract_room_id(room_id)
        if rid <= 0:
            return {'ok': False, 'error': '斗鱼直播间号无效'}
        j = http_get('https://www.douyu.com/betard/%d' % rid,
                     headers=self.account.headers(with_cookie=True), timeout=8, attempts=1)
        rm = j.get('room') if isinstance(j, dict) else None
        if not isinstance(rm, dict) or not rm.get('room_id'):
            return {'ok': False, 'error': '未找到该斗鱼直播间'}
        real_id = int(rm.get('room_id') or rid)
        live_status = p.live_status_of(int(rm.get('show_status') or 0), int(rm.get('videoLoop') or 0))
        return {
            'ok': True,
            'platform': 'douyu',
            'room_id': real_id,
            'uid': int(rm.get('owner_uid') or 0),
            'title': p.clean_text(rm.get('room_name') or ('斗鱼直播间 %d' % real_id)),
            'uname': p.clean_text(rm.get('nickname') or ''),
            'face': p.avatar_url(rm.get('owner_avatar')),
            'cover': p.https(rm.get('room_pic')),
            'online': p.parse_hot((rm.get('room_biz_all') or {}).get('hot') or rm.get('online')),
            'watched_text': '',
            'fans': int(rm.get('fans_num') or 0),
            'area_name': p.clean_text(rm.get('second_lvl_name') or ''),
            'parent_area': '',
            'description': p.clean_text(rm.get('show_details') or ''),
            'live_status': live_status,
            'followed': False,
            'url': 'https://www.douyu.com/%d' % real_id,
        }

    def _direct_room(self, kw):
        '''关键字是房间号/链接时, 把该房间放到搜索结果最前.'''
        direct_id = DouyuParser.extract_room_id(kw)
        if direct_id <= 0:
            return None
        try:
            info = self.live_room_info(direct_id)
        except Exception:
            return None
        if not (info.get('ok') and info.get('room_id')):
            return None
        return {
            'platform': 'douyu',
            'room_id': info['room_id'],
            'uid': info['uid'],
            'title': info['title'],
            'uname': info['uname'],
            'face': info['face'],
            'cover': info['cover'],
            'online': info['online'],
            'watched_text': '',
            'area_name': info['area_name'],
            'parent_area': '',
            'live_status': info['live_status'],
        }

    def live_search(self, keyword, page=1):
        kw = str(keyword or '').strip()
        page = max(1, min(int(page or 1), 50))
        if not kw:
            return {'rooms': [], 'page': page, 'has_more': False}
        rooms = []
        seen = set()
        if page == 1:
            direct = self._direct_room(kw)
            if direct:
                rooms.append(direct)
                seen.add(direct['room_id'])
        try:
            url = 'https://www.douyu.com/japi/search/api/searchShow?' + urllib.parse.urlencode({
                'kw': kw, 'page': page, 'pageSize': 20,
            })
            j = http_get(url, headers=self.account.headers(with_cookie=False), timeout=8, attempts=1)
            data = j.get('data') or {}
            raw = data.get('relateShow') or []
            for it in raw:
                r = DouyuParser.norm_room(it, 'search')
                if r and r['room_id'] not in seen:
                    seen.add(r['room_id'])
                    rooms.append(r)
            total = int(data.get('total') or 0)
            has_more = (page * 20 < total) if total else (len(raw) >= 20)
        except Exception:
            has_more = False
        return {'rooms': rooms, 'page': page, 'has_more': has_more}

    def unified_search(self, keyword, page=1):
        '''兼容 MusicHub 统一搜索入口.'''
        res = self.live_search(keyword, page=page)
        return {
            'songs': [],
            'live_rooms': res.get('rooms') or [],
            'platform': 'douyu',
            'page': res.get('page', 1),
            'has_more': bool(res.get('has_more')),
        }
