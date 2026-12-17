# -*- coding: utf-8 -*-
'''抖音账号状态: Cookie 存取 + 线程内借用覆盖(一起看房间).'''
import contextlib
import os
import threading

from sources.core import secure_store
from .constants import COOKIE_FILE, HEADERS


class DouyinAccount:

    def __init__(self, cookie_file=COOKIE_FILE):
        self.cookie_file = cookie_file
        self._local = threading.local()

    @contextlib.contextmanager
    def use_cookie(self, ck):
        local = self._local
        prev = getattr(local, 'value', None)
        local.value = dict(ck) if isinstance(ck, dict) else {}
        try:
            yield
        finally:
            if prev is None:
                try:
                    delattr(local, 'value')
                except AttributeError:
                    pass
            else:
                local.value = prev

    def load(self):
        if hasattr(self._local, 'value'):
            return dict(self._local.value)
        ck = secure_store.load_json(self.cookie_file)
        return ck if isinstance(ck, dict) else {}

    def cookie_str(self):
        parts = ['%s=%s' % (k, v) for k, v in self.load().items() if v]
        return '; '.join(parts) if parts else ''

    def headers(self, extra=None):
        h = dict(HEADERS)
        ck = self.cookie_str()
        if ck:
            h['Cookie'] = ck
        if extra:
            h.update(extra)
        return h

    def export_cookie(self):
        ck = secure_store.load_json(self.cookie_file)
        if not isinstance(ck, dict) or not ck:
            return {}
        return {str(k): str(v) for k, v in ck.items() if k and v}

    def status(self):
        ck = self.load()
        return {'logged_in': bool(ck), 'uin': str(ck.get('uid_tt') or ck.get('sessionid') or '')[:32]}

    def login_cookies(self):
        '''已保存的登录 Cookie, 供应用内隐藏 WebView2 注入后由页面自行签名搜索.'''
        return dict(self.load())

    def manual_cookie(self, raw):
        raw = (raw or '').strip()
        if not raw:
            return {'error': 'Cookie 为空'}
        ck = {}
        # 不按白名单过滤: 抖音登录态还依赖 LOGIN_STATUS 等字段, 过滤会丢登录标记
        for seg in raw.replace('\n', ';').replace(',', ';').split(';'):
            if '=' not in seg:
                continue
            k, v = seg.split('=', 1)
            k = k.strip()
            if k and v.strip():
                ck[k] = v.strip()
        if not ck:
            return {'error': '未解析到抖音 Cookie 字段'}
        secure_store.save_json(self.cookie_file, ck)
        return {'ok': True, 'logged_in': True}

    def remove(self):
        try:
            os.remove(self.cookie_file)
        except OSError:
            pass
