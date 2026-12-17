# -*- coding: utf-8 -*-
'''QQ 音乐登录态服务: 状态 / 手动粘贴 Cookie / 退出 / 导出共享.
官方扫码接口(ptlogin2)已风控 403, 采用手动粘贴 Cookie(uin+qm36+music_key/skey).'''
import time

from . import cookie_utils as cu


class QqAuthService:

    def __init__(self, account, refresher):
        self._account = account
        self._refresher = refresher

    def export_cookie(self):
        if not self._account.has_override():
            try:
                self._refresher.maybe_auto_refresh(force=False)
            except Exception:
                pass
        return self._account.snapshot()

    def _verify(self, ck, refreshable):
        '''校验并在必要时续期; 返回 (ck, refreshable, expired).'''
        acc, rf = self._account, self._refresher
        if refreshable and rf.needs_proactive(ck):
            rf.maybe_auto_refresh(force=False)
            ck = acc.load()
            refreshable = cu.can_refresh(ck)
        exp = rf.check_expired(force=False)
        if exp is True and refreshable:
            if rf.refresh(force=False).get('ok'):
                ck = acc.load()
                exp = False
        return ck, refreshable, bool(exp is True)

    @staticmethod
    def _int(v):
        try:
            return int(v or 0)
        except (TypeError, ValueError):
            return 0

    def status(self, verify=True):
        acc = self._account
        ck = acc.load()
        has_cookie = bool(acc.cookie_str())
        if not has_cookie:
            return {'logged_in': False, 'has_cookie': False, 'expired': False,
                    'can_refresh': False, 'uin': ''}
        refreshable = cu.can_refresh(ck)
        expired = False
        if verify:
            ck, refreshable, expired = self._verify(ck, refreshable)
        return {
            'logged_in': has_cookie and not expired,
            'has_cookie': has_cookie,
            'expired': expired,
            'can_refresh': refreshable,
            'uin': acc.uin(),
            'last_refresh_at': self._int(ck.get('_last_refresh_at')),
            'key_expires_in': self._int(ck.get('keyExpiresIn')),
        }

    def manual_cookie(self, raw):
        raw = (raw or '').strip()
        if not raw:
            return {'error': 'cookie 为空'}
        ck = cu.with_uin(cu.parse_cookie(raw))
        if not ck.get('uin'):
            return {'error': '未解析到 uin/wxuin, 请粘贴完整 Cookie(含 uin= 与 qqmusic_key=/qm_keyst=)'}
        if not cu.has_key(ck):
            return {'error': '未解析到 qqmusic_key/qm_keyst 等取流密钥, 登录信息不完整'}
        ck['_saved_at'] = int(time.time())
        ok = self._account.save(ck)
        return {'ok': ok, 'logged_in': bool(self._account.cookie_str()), 'can_refresh': cu.can_refresh(ck)}

    def logout(self):
        self._account.remove()
        return {'ok': True}
