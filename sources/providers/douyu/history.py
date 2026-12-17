# -*- coding: utf-8 -*-
'''斗鱼观看历史: 本机最近播放 + 登录账号历史(只读合并).'''
import json
import threading
import time

from sources.core import secure_store
from sources.core.common import http_get
from .constants import HISTORY_FILE, HISTORY_LIMIT
from .parser import DouyuParser


class DouyuHistory:
    def __init__(self, account, history_file=HISTORY_FILE, limit=HISTORY_LIMIT):
        self.account = account
        self.history_file = history_file
        self.limit = limit
        self._lock = threading.Lock()

    def live_history(self):
        rooms = secure_store.load_json(self.history_file)
        return rooms if isinstance(rooms, list) else []

    def watch_history(self):
        '''本机最近播放在前，补充登录账号的观看历史。历史与弹幕均不借用一起看房间的账号。'''
        rooms = self.live_history()
        out = {'rooms': rooms, 'local_count': len(rooms)}
        ck = self.account.export_cookie()
        if not ck:
            return out
        try:
            self._merge_account_rooms(ck, rooms, out)
        except (OSError, ValueError, TypeError):
            out['warning'] = '暂时无法读取斗鱼账号历史'
        return out

    def _merge_account_rooms(self, ck, rooms, out):
        seen = {r['room_id'] for r in rooms}
        with self.account.use_cookie(ck):
            res = http_get('https://www.douyu.com/japi/watchHistory/apinc/getHistoryList?filterLive=0&view=0',
                           headers=self.account.headers(), timeout=5, attempts=1)
        if str(res.get('error')) != '0' or not isinstance(res.get('data'), list):
            out['warning'] = res.get('msg') or '暂时无法读取斗鱼账号历史'
            return
        for raw in res['data']:
            try:
                item = json.loads(raw) if isinstance(raw, str) else raw
                room = DouyuParser.norm_room(item, 'search')
            except (ValueError, TypeError):
                continue
            if room and room['room_id'] not in seen:
                seen.add(room['room_id'])
                rooms.append(room)

    def update(self, body):
        '''只保留本机实际播放过的房间及展示信息，不保存鉴权、流地址或过时的开播状态。'''
        with self._lock:
            if body.get('clear') is True:
                rooms = []
            else:
                rid = DouyuParser.extract_room_id(body.get('room_id'))
                if rid <= 0:
                    return {'ok': False, 'error': '斗鱼直播间号无效'}
                item = {'platform': 'douyu', 'room_id': rid, 'watched_at': int(time.time())}
                for key in ('title', 'uname', 'area_name', 'cover'):
                    item[key] = str(body.get(key) or '')[:1024 if key == 'cover' else 128]
                rooms = [item] + [r for r in self.live_history() if r.get('room_id') != rid]
            secure_store.save_json(self.history_file, rooms[:self.limit])
        return {'ok': True}
