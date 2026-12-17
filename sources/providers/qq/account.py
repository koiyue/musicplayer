# -*- coding: utf-8 -*-
'''QQ 音乐账号状态: Cookie 磁盘存取 + 线程内借用覆盖(一起看房间) + 校验/冷却缓存.'''
import contextlib
import os
import random
import threading
import time

from sources.core import secure_store
from . import cookie_utils as cu
from .constants import COOKIE_FILE, DATA_DIR, GUID_FILE, KEY_KEYS, SHARE_CK_KEYS


class QqAccount:
    '''持有账号相关的全部可变状态(原先散落为模块全局变量).'''

    def __init__(self, cookie_file=COOKIE_FILE, guid_file=GUID_FILE):
        self.cookie_file = cookie_file
        self.guid_file = guid_file
        self._local = threading.local()
        # 校验 / 续期失败缓存(受 check_lock 保护)
        self.check_lock = threading.Lock()
        self.check_cache = {'fp': '', 'ts': 0.0, 'expired': None}
        self.refresh_fail = {'fp': '', 'ts': 0.0}
        self.override_fail = {}  # fp -> monotonic ts
        self.refresh_lock = threading.Lock()

    # ---------- 一起看借用 Cookie ----------

    @contextlib.contextmanager
    def use_cookie(self, ck, on_update=None):
        local = self._local
        prev = getattr(local, 'value', None)
        prev_cb = getattr(local, 'on_update', None)
        local.value = dict(ck) if isinstance(ck, dict) else {}
        local.on_update = on_update if callable(on_update) else None
        try:
            yield
        finally:
            if prev is None:
                for name in ('value', 'on_update'):
                    try:
                        delattr(local, name)
                    except AttributeError:
                        pass
            else:
                local.value = prev
                local.on_update = prev_cb

    def has_override(self):
        return hasattr(self._local, 'value')

    def replace_override(self, ck):
        self._local.value = dict(ck)

    def override_callback(self):
        return getattr(self._local, 'on_update', None)

    # ---------- 读取 ----------

    def read_disk(self):
        ck = secure_store.load_json(self.cookie_file)
        return ck if isinstance(ck, dict) else {}

    def load(self):
        if self.has_override():
            return dict(self._local.value)
        return self.read_disk()

    def cookie_str(self):
        return cu.cookie_str_of(self.load())

    def uin(self):
        return cu.uin_of(self.load())

    def gtk_login(self):
        return cu.gtk_of(self.load())

    def snapshot(self):
        '''本机磁盘 Cookie 快照(纯读, 不受借用覆盖影响, 不触发续期).'''
        ck = secure_store.load_json(self.cookie_file)
        if not isinstance(ck, dict) or not (ck.get('uin') or any(ck.get(k) for k in ('p_uin', 'luin', 'wxuin'))):
            return {}
        ck = cu.with_uin(ck)
        return {k: str(v) for k, v in ck.items() if k in SHARE_CK_KEYS and v}

    def key_create_time(self, ck):
        ts = cu.cookie_created_ts(ck)
        if ts > 0:
            return ts
        if not self.has_override():
            try:
                return int(os.path.getmtime(self.cookie_file))
            except OSError:
                return 0
        return 0

    # ---------- 写入 ----------

    def write_disk(self, ck):
        secure_store.save_json(self.cookie_file, ck)

    def save(self, ck):
        ck = cu.with_uin(ck)
        if not (ck.get('uin') and any(ck.get(k) for k in KEY_KEYS)):
            return False
        now_ts = int(time.time())
        ck.setdefault('_saved_at', now_ts)
        if not ck.get('psrf_musickey_createtime') and not ck.get('musickeyCreateTime'):
            ck['psrf_musickey_createtime'] = str(now_ts)
        self.write_disk(ck)
        self.reset_auth_cache()
        return True

    def remove(self):
        try:
            os.remove(self.cookie_file)
        except OSError:
            pass
        self.reset_auth_cache()

    def reset_auth_cache(self):
        with self.check_lock:
            self.check_cache.update({'fp': '', 'ts': 0.0, 'expired': None})
            self.refresh_fail.update({'fp': '', 'ts': 0.0})

    # ---------- 设备 guid ----------

    def guid(self):
        try:
            with open(self.guid_file, 'r', encoding='utf-8') as f:
                g = f.read().strip()
                if g:
                    return g
        except Exception:
            pass
        g = str(random.randint(10 ** 9, 10 ** 10 - 1))
        try:
            os.makedirs(DATA_DIR, exist_ok=True)
            with open(self.guid_file, 'w', encoding='utf-8') as f:
                f.write(g)
        except Exception:
            pass
        return g
