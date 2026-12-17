# -*- coding: utf-8 -*-
'''斗鱼账号: Cookie 持久化 / 线程局部覆盖(KOOK 共享房间) / 登录态校验.'''
import contextlib
import os
import threading

from sources.core import secure_store
from sources.core.common import UA, http_get
from .constants import COOKIE_FILE, COOKIE_KEYS, DEFAULT_DID
from .parser import DouyuParser


class DouyuAccount:
    def __init__(self, cookie_file=COOKIE_FILE):
        self.cookie_file = cookie_file
        self._local = threading.local()

    @contextlib.contextmanager
    def use_cookie(self, ck):
        '''临时以线程局部 Cookie 覆盖本机磁盘 Cookie(仅存内存, 用于 KOOK 共享房间).'''
        prev = getattr(self._local, 'value', None)
        self._local.value = dict(ck) if isinstance(ck, dict) else {}
        try:
            yield
        finally:
            if prev is None:
                try:
                    delattr(self._local, 'value')
                except AttributeError:
                    pass
            else:
                self._local.value = prev

    def override_value(self):
        return getattr(self._local, 'value', None)

    def export_cookie(self):
        '''读取本机磁盘保存的斗鱼登录 Cookie 字典(用于加密上传至 KOOK 持久房间).'''
        d = secure_store.load_json(self.cookie_file)
        if not isinstance(d, dict) or not d.get('acf_uid'):
            return {}
        return {k: str(d[k]) for k in COOKIE_KEYS if d.get(k)}

    def load(self):
        if hasattr(self._local, 'value'):
            return dict(self._local.value)
        d = secure_store.load_json(self.cookie_file)
        return d if isinstance(d, dict) else {}

    def cookie_str(self):
        ck = self.load()
        parts = ['%s=%s' % (k, v) for k, v in ck.items() if v]
        return '; '.join(parts) if parts else ''

    def did(self):
        ck = self.load()
        return str(ck.get('dy_did') or ck.get('acf_did') or DEFAULT_DID)

    def headers(self, with_cookie=True):
        h = {
            'User-Agent': UA,
            'Referer': 'https://www.douyu.com/',
            'Origin': 'https://www.douyu.com',
        }
        if with_cookie:
            ck = self.cookie_str()
            if ck:
                h['Cookie'] = ck
        return h

    def save(self, ck):
        if not ck.get('acf_uid'):
            return False
        keep = {k: str(ck[k]) for k in COOKIE_KEYS if ck.get(k)}
        secure_store.save_json(self.cookie_file, keep)
        return True

    def logout(self):
        try:
            if os.path.exists(self.cookie_file):
                os.remove(self.cookie_file)
            return {'ok': True}
        except Exception as e:
            return {'error': str(e)}

    @staticmethod
    def _has_auth(ck):
        return bool(ck.get('acf_auth') or ck.get('acf_ltkid') or ck.get('acf_stk'))

    def status(self):
        '''返回斗鱼登录状态: {logged_in, uname, uid}.'''
        ck = self.load()
        uid = str(ck.get('acf_uid') or '').strip()
        if not uid or not self._has_auth(ck):
            return {'logged_in': False}
        uname = DouyuParser.decode_name(ck.get('acf_nickname') or ck.get('acf_username') or ('斗鱼用户' + uid))
        try:
            j = http_get(
                'https://www.douyu.com/wgapi/livenc/liveweb/follow/list?page=1&limit=1',
                headers=self.headers(with_cookie=True),
                timeout=6,
                attempts=1,
            )
            err = j.get('error') if 'error' in j else j.get('code')
            if err == 0:
                return {'logged_in': True, 'uname': uname, 'uid': uid}
            return {'logged_in': False, 'error': j.get('msg') or '登录态已过期'}
        except Exception:
            return {'logged_in': True, 'uname': uname, 'uid': uid}

    def manual_cookie(self, raw):
        '''解析并保存斗鱼 Cookie.'''
        ck = {}
        for seg in (raw or '').replace('\n', ';').split(';'):
            if '=' in seg:
                k, v = seg.split('=', 1)
                k = k.strip()
                if k in COOKIE_KEYS:
                    ck[k] = v.strip()
        if not ck.get('acf_uid') or not self._has_auth(ck):
            return {'ok': False, 'error': 'Cookie 中未找到有效的斗鱼登录凭据（需包含 acf_uid 与 acf_auth/acf_ltkid）'}
        if not self.save(ck):
            return {'ok': False, 'error': '保存失败'}
        st = self.status()
        if not st.get('logged_in'):
            return {'ok': False, 'error': st.get('error') or '斗鱼 Cookie 无效或已过期'}
        return {'ok': True, 'logged_in': True, 'uname': st.get('uname', ''), 'uid': st.get('uid', '')}
