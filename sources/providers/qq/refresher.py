# -*- coding: utf-8 -*-
'''QQ 音乐 Cookie 校验与自动续期(music.login.LoginServer.Login).'''
import json
import threading
import time
import urllib.request

from sources.core.common import UA, http_get
from . import cookie_utils as cu
from .constants import (AUTH_EXPIRED_CODES, AUTO_REFRESH_FIRST_DELAY, AUTO_REFRESH_INTERVAL, CHECK_TTL,
                        NO_REFRESH_MSG, REFRESH_FAIL_COOLDOWN, SHARE_CK_KEYS)
from .signer import ZzcSigner


class QqCookieRefresher:
    '''依赖 QqAccount 的状态, 负责: 过期校验 / 续期 / 跨端同步 / 后台守护线程.'''

    def __init__(self, account):
        self._account = account
        self._hooks = []
        self._loop_started = False
        self._loop_lock = threading.Lock()

    # ---------- 钩子 ----------

    def register_hook(self, fn):
        '''注册本地 Cookie 续期成功后的回调(如同步更新一起看持久房).'''
        if callable(fn) and fn not in self._hooks:
            self._hooks.append(fn)

    # ---------- 判定 ----------

    def needs_proactive(self, ck):
        '''距离上次签发超过 60% 有效期(或未知有效期满 12 小时)时提前续期.'''
        if not cu.can_refresh(ck):
            return False
        created = self._account.key_create_time(ck)
        if created <= 0:
            return True
        age = time.time() - created
        try:
            exp_in = int(ck.get('keyExpiresIn') or 0)
        except (TypeError, ValueError):
            exp_in = 0
        if exp_in > 0:
            threshold = max(3600, min(exp_in - 6 * 3600, int(exp_in * 0.6)))
            return age >= threshold
        return age >= 12 * 3600

    def check_expired(self, force=False):
        '''真实校验 Cookie 是否过期: True=已过期, False=有效, None=网络异常无法判断.'''
        acc = self._account
        ck_str = acc.cookie_str()
        if not ck_str:
            return True
        ck = acc.load()
        fp = cu.cookie_fp(ck)
        now = time.monotonic()
        is_override = acc.has_override()
        if not force and not is_override and fp:
            with acc.check_lock:
                cache = acc.check_cache
                if cache['fp'] == fp and (now - cache['ts']) < CHECK_TTL:
                    return cache['expired']
        expired = self._probe_expired(ck_str)
        if not is_override and fp and expired is not None:
            with acc.check_lock:
                acc.check_cache.update({'fp': fp, 'ts': now, 'expired': expired})
        return expired

    def _probe_expired(self, ck_str):
        uin = self._account.uin()
        gk = self._account.gtk_login()
        url = ('https://c6.y.qq.com/rsc/fcgi-bin/fcg_get_profile_homepage.fcg'
               '?g_tk=%d&format=json&inCharset=utf-8&outCharset=utf-8&notice=0'
               '&cid=205360838&needNewCode=0&loginUin=%s&hostUin=0&userid=%s&reqfrom=1'
               % (gk, uin, uin))
        try:
            j = http_get(url, headers=cu.build_headers(ck_str), timeout=6, attempts=1)
            if isinstance(j, dict) and 'code' in j:
                code = j.get('code')
                if code == 0:
                    return False
                if code in AUTH_EXPIRED_CODES:
                    return True
        except Exception:
            pass
        return None

    # ---------- 续期(纯函数部分) ----------

    def refresh_dict(self, ck, timeout=12):
        '''对任意一份 Cookie 字典执行 LoginServer.Login 续期(不改本地文件).

        返回 (ok, updated_ck_or_None, result_dict).'''
        if not isinstance(ck, dict) or not cu.has_key(ck):
            return False, None, {'ok': False, 'error': '未登录 QQ 音乐'}
        if not cu.can_refresh(ck):
            return False, None, {'ok': False, 'can_refresh': False, 'error': NO_REFRESH_MSG}
        tme_type = cu.tme_login_type(ck)
        raw = json.dumps(self._login_payload(ck, tme_type), separators=(',', ':')).encode('utf-8')
        url = ('https://u.y.qq.com/cgi-bin/musics.fcg?_=%d&sign=%s'
               % (int(time.time() * 1000), ZzcSigner.sign(raw)))
        h = cu.build_headers(cu.cookie_str_of(ck))
        h['User-Agent'] = UA
        h['Content-Type'] = 'application/json; charset=UTF-8'
        req = urllib.request.Request(url, data=raw, headers=h, method='POST')
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                j = json.loads(resp.read(256 * 1024).decode('utf-8', 'replace'))
        except Exception as e:
            return False, None, {'ok': False, 'error': '续期网络请求失败: %s' % e}
        return self._parse_login_response(ck, j, tme_type)

    @staticmethod
    def _login_param(ck, tme_type, uin, key):
        if tme_type == 1:
            return {
                'openid': str(ck.get('wxopenid') or ck.get('openid') or ''),
                'refresh_token': str(ck.get('wxrefresh_token') or ck.get('refresh_token') or ''),
                'str_musicid': str(ck.get('str_musicid') or uin),
                'musickey': key,
                'unionid': str(ck.get('wxunionid') or ck.get('unionid') or ''),
                'refresh_key': str(ck.get('refresh_key') or ''),
                'loginMode': 2,
            }
        try:
            musicid_int = int(uin)
        except (TypeError, ValueError):
            musicid_int = 0
        try:
            expired_in = int(ck.get('psrf_access_token_expiresAt') or ck.get('expired_at') or 0)
        except (TypeError, ValueError):
            expired_in = 0
        return {
            'openid': str(ck.get('psrf_qqopenid') or ck.get('openid') or ''),
            'access_token': str(ck.get('psrf_qqaccess_token') or ck.get('access_token') or ''),
            'refresh_token': str(ck.get('psrf_qqrefresh_token') or ck.get('refresh_token') or ''),
            'expired_in': expired_in,
            'musicid': musicid_int,
            'musickey': key,
            'refresh_key': str(ck.get('refresh_key') or ''),
            'loginMode': 2,
        }

    def _login_payload(self, ck, tme_type):
        uin = cu.uin_of(ck)
        gk = cu.gtk_of(ck)
        key = cu.music_key(ck)
        return {
            'comm': {
                'ct': '24', 'cv': '4747474', 'platform': 'yqq.json', 'chid': '0',
                'uin': str(uin), 'authst': key, 'g_tk': str(gk), 'g_tk_new_20200303': str(gk),
                'format': 'json', 'inCharset': 'utf-8', 'outCharset': 'utf-8',
                'notice': '0', 'need_new_code': '1', 'tmeLoginType': str(tme_type),
            },
            'req_0': {
                'module': 'music.login.LoginServer',
                'method': 'Login',
                'param': self._login_param(ck, tme_type, uin, key),
            },
        }

    def _parse_login_response(self, ck, j, tme_type):
        req0 = j.get('req_0') if isinstance(j, dict) else None
        if not isinstance(req0, dict):
            return False, None, {'ok': False, 'error': '续期响应异常'}
        code = req0.get('code')
        data = req0.get('data') if isinstance(req0.get('data'), dict) else {}
        new_key = str(data.get('musickey') or '').strip()
        if code == 0 and new_key:
            updated, now_ts = self._merge_login_data(ck, data, new_key, tme_type)
            return True, updated, {
                'ok': True, 'refreshed': True, 'uin': cu.uin_of(updated),
                'key_expires_in': int(data.get('keyExpiresIn') or 0),
                'last_refresh_at': now_ts,
            }
        if code in AUTH_EXPIRED_CODES:
            return False, None, {'ok': False, 'expired': True, 'code': code,
                                 'error': '续期凭证已失效，请重新登录 QQ 音乐'}
        msg = str(data.get('errMsg') or data.get('errtip') or ('续期失败(code=%s)' % code))
        return False, None, {'ok': False, 'code': code, 'error': msg}

    @staticmethod
    def _merge_login_data(ck, data, new_key, tme_type):
        now_ts = int(time.time())
        wx = tme_type == 1
        updated = dict(ck)
        updated['qqmusic_key'] = new_key
        updated['qm_keyst'] = new_key
        ctime = int(data.get('musickeyCreateTime') or now_ts)
        updated['psrf_musickey_createtime'] = str(ctime)
        updated['musickeyCreateTime'] = str(ctime)
        if data.get('keyExpiresIn'):
            updated['keyExpiresIn'] = str(data['keyExpiresIn'])
        if data.get('refresh_key'):
            updated['refresh_key'] = str(data['refresh_key'])
        # (响应字段, 通用键, 微信键, QQ键)
        for field, common, wx_key, qq_key in (
                ('refresh_token', 'refresh_token', 'wxrefresh_token', 'psrf_qqrefresh_token'),
                ('openid', 'openid', 'wxopenid', 'psrf_qqopenid'),
                ('unionid', 'unionid', 'wxunionid', 'psrf_qqunionid')):
            if data.get(field):
                v = str(data[field])
                updated[common] = v
                updated[wx_key if wx else qq_key] = v
        if data.get('access_token'):
            at = str(data['access_token'])
            updated['access_token'] = at
            updated['psrf_qqaccess_token'] = at
        if data.get('expired_at'):
            ea = str(data['expired_at'])
            updated['expired_at'] = ea
            updated['psrf_access_token_expiresAt'] = ea
        if data.get('encryptUin'):
            updated['euin'] = str(data['encryptUin'])
        new_uid = str(data.get('str_musicid') or data.get('musicid') or '').strip()
        if new_uid and new_uid != '0':
            updated['str_musicid'] = new_uid
            updated['uin'] = new_uid
            if wx:
                updated['wxuin'] = new_uid
        if data.get('loginType'):
            updated['tmeLoginType'] = str(data['loginType'])
        updated['_last_refresh_at'] = now_ts
        updated['_saved_at'] = now_ts
        return updated, now_ts

    # ---------- 续期(带状态) ----------

    def refresh(self, force=False):
        '''普通场景刷新本机 Cookie 并通知钩子; 一起看借用场景仅刷新内存副本, 绝不改动本机账号.'''
        if self._account.has_override():
            return self._refresh_override(force)
        return self._refresh_local(force)

    def _refresh_override(self, force):
        acc = self._account
        ck = acc.load()
        if not ck or not cu.can_refresh(ck):
            return {'ok': False, 'can_refresh': False, 'error': '房间 QQ Cookie 缺少续期凭证'}
        fp = cu.cookie_fp(ck)
        now = time.monotonic()
        with acc.check_lock:
            last_fail = acc.override_fail.get(fp, 0.0) if fp else 0.0
        if not force and fp and (now - last_fail) < REFRESH_FAIL_COOLDOWN:
            return {'ok': False, 'cooldown': True, 'error': '房间 QQ Cookie 续期冷却中'}
        ok, updated, res = self.refresh_dict(ck, timeout=10)
        if ok and updated:
            clean = cu.share_subset(updated)
            acc.replace_override(clean)
            with acc.check_lock:
                acc.override_fail.pop(fp, None)
            cb = acc.override_callback()
            if callable(cb):
                try:
                    cb(dict(clean))
                except Exception:
                    pass
            return res
        with acc.check_lock:
            if fp:
                acc.override_fail[fp] = now
                if len(acc.override_fail) > 32:
                    for old_k in list(acc.override_fail.keys())[:-32]:
                        acc.override_fail.pop(old_k, None)
        return res

    def _refresh_local(self, force):
        acc = self._account
        hooks_arg = None
        with acc.refresh_lock:
            ck = acc.load()
            if not cu.has_key(ck):
                return {'ok': False, 'error': '未登录 QQ 音乐'}
            if not cu.can_refresh(ck):
                return {'ok': False, 'can_refresh': False, 'error': NO_REFRESH_MSG}
            fp = cu.cookie_fp(ck)
            now = time.monotonic()
            if (not force and fp and acc.refresh_fail['fp'] == fp
                    and (now - acc.refresh_fail['ts']) < REFRESH_FAIL_COOLDOWN):
                return {'ok': False, 'cooldown': True, 'error': '续期暂不可用，稍后再试或重新登录'}
            ok, updated, res = self.refresh_dict(ck, timeout=12)
            if ok and updated:
                acc.write_disk(updated)
                new_fp = cu.cookie_fp(updated)
                with acc.check_lock:
                    acc.check_cache.update({'fp': new_fp, 'ts': time.monotonic(), 'expired': False})
                    acc.refresh_fail.update({'fp': '', 'ts': 0.0})
                hooks_arg = cu.share_subset(updated)
            else:
                with acc.check_lock:
                    acc.refresh_fail.update({'fp': fp, 'ts': now})
                    if res.get('expired'):
                        acc.check_cache.update({'fp': fp, 'ts': now, 'expired': True})
                return res
        if hooks_arg:
            for fn in list(self._hooks):
                try:
                    fn(dict(hooks_arg))
                except Exception:
                    pass
        return res

    def sync_if_newer(self, incoming_qq):
        '''一起看房间内同账号 Cookie 签发时间更新时回写本机(严格校验 uin 一致, 不回呼钩子).'''
        acc = self._account
        if not isinstance(incoming_qq, dict) or not cu.has_key(incoming_qq):
            return False
        inc_uin = cu.uin_of(incoming_qq).lstrip('0')
        inc_ts = cu.cookie_created_ts(incoming_qq)
        if not inc_uin or inc_ts <= 0:
            return False
        with acc.refresh_lock:
            local_ck = acc.read_disk()
            if not local_ck:
                return False
            loc_uin = cu.uin_of(local_ck).lstrip('0')
            if not loc_uin or loc_uin != inc_uin:
                return False
            if inc_ts <= cu.cookie_created_ts(local_ck):
                return False
            merged = dict(local_ck)
            for k in SHARE_CK_KEYS:
                v = incoming_qq.get(k)
                if v:
                    merged[k] = str(v)
            k_val = str(merged.get('qqmusic_key') or merged.get('qm_keyst') or '')
            if k_val:
                merged['qqmusic_key'] = k_val
                merged['qm_keyst'] = k_val
            now_ts = int(time.time())
            merged['_last_refresh_at'] = now_ts
            merged['_saved_at'] = now_ts
            acc.write_disk(merged)
            new_fp = cu.cookie_fp(merged)
            with acc.check_lock:
                acc.check_cache.update({'fp': new_fp, 'ts': time.monotonic(), 'expired': False})
                acc.refresh_fail.update({'fp': '', 'ts': 0.0})
        return True

    def maybe_auto_refresh(self, force=False):
        '''按需自动续期: 临期、已过期或强制触发时静默刷新(支持本机与一起看借用 Cookie).'''
        ck = self._account.load()
        if not ck or not cu.can_refresh(ck):
            return False
        if not force and not self.needs_proactive(ck):
            return False
        return bool(self.refresh(force=force).get('ok'))

    # ---------- 守护线程 ----------

    def start_auto_loop(self):
        '''启动后台续期守护线程(启动后 15s 首次检查, 之后每 2 小时巡检).'''
        with self._loop_lock:
            if self._loop_started:
                return
            self._loop_started = True
        threading.Thread(target=self._loop, name='qq-cookie-refresh', daemon=True).start()

    def _loop(self):
        time.sleep(AUTO_REFRESH_FIRST_DELAY)
        while True:
            try:
                self._patrol_once()
            except Exception:
                pass
            time.sleep(AUTO_REFRESH_INTERVAL)

    def _patrol_once(self):
        ck = self._account.load()
        if not cu.has_key(ck):
            return
        if self.needs_proactive(ck):
            self.refresh(force=False)
        elif self.check_expired(force=False) is True and cu.can_refresh(ck):
            self.refresh(force=False)
