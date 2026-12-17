# -*- coding: utf-8 -*-
'''QQ 音乐带登录态的写接口客户端: 表单 POST / 签名 RPC, 过期自动续期重试一次.'''
import json
import time
import urllib.parse
import urllib.request

from sources.core.common import UA, http_get
from . import cookie_utils as cu
from .constants import AUTH_EXPIRED_CODES, EXPIRED_MSG, NEED_LOGIN_MSG
from .signer import ZzcSigner

PROFILE_REFERER = 'https://y.qq.com/n/ryqq/profile/create'
_MAX_BODY = 256 * 1024


class QqClient:

    def __init__(self, account, refresher):
        self._account = account
        self._refresher = refresher

    # ---------- 表单 POST ----------

    @staticmethod
    def _decode_json(text):
        '''解析 JSON; QQ splcloud 接口可能返回 <script>callback({...})</script> 或 JSONP.'''
        try:
            j = json.loads(text)
            if isinstance(j, dict):
                return j
        except Exception:
            pass
        s, e = text.find('{'), text.rfind('}')
        if s >= 0 and e > s:
            try:
                j = json.loads(text[s:e + 1])
                if isinstance(j, dict):
                    return j
            except Exception:
                pass
        return None

    def post_form(self, url, form_data, ck, referer=PROFILE_REFERER):
        h = dict(cu.build_headers())
        h['User-Agent'] = UA
        h['Cookie'] = ck
        h['Referer'] = referer
        h['Origin'] = 'https://y.qq.com'
        h['Content-Type'] = 'application/x-www-form-urlencoded; charset=UTF-8'
        body = urllib.parse.urlencode(form_data).encode('utf-8')
        req = urllib.request.Request(url, data=body, headers=h, method='POST')
        try:
            with urllib.request.urlopen(req, timeout=12) as resp:
                text = resp.read(_MAX_BODY).decode('utf-8', 'replace')
        except Exception as e:
            return {'error': '网络请求失败: %s' % e}
        j = self._decode_json(text)
        return j if j is not None else {'error': 'QQ 音乐返回格式异常: ' + text.strip()[:120]}

    def post_auth(self, url_tpl, extra_fields, referer=PROFILE_REFERER):
        '''带自动续期重试的写接口 POST.'''
        acc = self._account
        self._refresher.maybe_auto_refresh(force=False)
        for attempt in range(2):
            ck = acc.cookie_str()
            if not ck:
                return {'error': NEED_LOGIN_MSG}
            gk = acc.gtk_login()
            form = {
                'loginUin': acc.uin(), 'hostUin': '0', 'format': 'json',
                'inCharset': 'utf8', 'outCharset': 'utf-8', 'notice': '0',
                'platform': 'yqq', 'needNewCode': '0',
                'g_tk': str(gk), 'g_tk_new_20200303': str(gk),
                'utf8': '1', 'formsender': '4',
            }
            form.update(extra_fields)
            j = self.post_form(url_tpl % gk, form, ck, referer=referer)
            if isinstance(j, dict) and j.get('code') in AUTH_EXPIRED_CODES:
                if attempt == 0 and self._refresher.refresh(force=True).get('ok'):
                    continue
                return {'error': EXPIRED_MSG, 'expired': True}
            return j
        return {'error': EXPIRED_MSG, 'expired': True}

    # ---------- 签名 RPC ----------

    def _rpc_payload(self, module, method, param):
        acc = self._account
        ck_dict = acc.load()
        return {
            'comm': {
                'ct': 24, 'cv': 4747474, 'format': 'json', 'inCharset': 'utf-8',
                'outCharset': 'utf-8', 'notice': 0, 'platform': 'yqq.json',
                'needNewCode': 1, 'uin': acc.uin(),
                'g_tk_new_20200303': acc.gtk_login(), 'g_tk': acc.gtk_login(),
                'authst': cu.music_key(ck_dict), 'tmeLoginType': cu.tme_login_type(ck_dict),
            },
            'req': {'module': module, 'method': method, 'param': param},
        }

    def _rpc_once(self, module, method, param, ck_str, timeout):
        payload = self._rpc_payload(module, method, param)
        raw = json.dumps(payload, ensure_ascii=False, separators=(',', ':')).encode('utf-8')
        url = ('https://u.y.qq.com/cgi-bin/musics.fcg?_=%d&sign=%s'
               % (int(time.time() * 1000), ZzcSigner.sign(raw)))
        h = cu.build_headers(ck_str)
        h['User-Agent'] = UA
        h['Content-Type'] = 'application/json; charset=UTF-8'
        req = urllib.request.Request(url, data=raw, headers=h, method='POST')
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read(_MAX_BODY).decode('utf-8', 'replace'))

    def musics_rpc(self, module, method, param, timeout=12):
        '''带自动续期重试的 musics.fcg 签名 RPC; 成功返回 req 对象, 失败返回 {error}.'''
        self._refresher.maybe_auto_refresh(force=False)
        for attempt in range(2):
            ck_str = self._account.cookie_str()
            if not ck_str:
                return {'error': NEED_LOGIN_MSG}
            try:
                j = self._rpc_once(module, method, param, ck_str, timeout)
            except Exception as e:
                return {'error': '网络请求失败: %s' % e}
            if not isinstance(j, dict):
                return {'error': 'QQ 音乐返回格式异常'}
            code = j.get('code')
            req_obj = j.get('req') if isinstance(j.get('req'), dict) else {}
            if code in AUTH_EXPIRED_CODES or req_obj.get('code') in AUTH_EXPIRED_CODES:
                if attempt == 0 and self._refresher.refresh(force=True).get('ok'):
                    continue
                return {'error': EXPIRED_MSG, 'expired': True}
            if code not in (0, None):
                return {'error': str(j.get('msg') or ('QQ 音乐请求失败(code=%s)' % code))}
            return req_obj
        return {'error': EXPIRED_MSG, 'expired': True}

    # ---------- 歌曲 id 解析 ----------

    def resolve_songid(self, song_mid, ck):
        mid = str(song_mid or '').strip()
        if not mid:
            return ''
        if mid.isdigit():
            return mid
        uin = self._account.uin()
        gk = self._account.gtk_login()
        data = {
            'songinfo': {'module': 'music.pf_song_detail_svr', 'method': 'get_song_detail_yqq',
                         'param': {'song_mid': mid}},
            'comm': {'uin': uin, 'format': 'json', 'ct': 24, 'cv': 0},
        }
        url = ('https://u.y.qq.com/cgi-bin/musicu.fcg?format=json&g_tk=%d&loginUin=%s'
               '&hostUin=0&inCharset=utf8&outCharset=utf-8&notice=0&platform=yqq.json'
               '&needNewCode=0&data=%s' % (gk, uin, urllib.parse.quote(json.dumps(data))))
        try:
            j = http_get(url, headers=cu.build_headers(ck), timeout=8)
            ti = ((j.get('songinfo') or {}).get('data') or {}).get('track_info') or {}
            sid = ti.get('id')
            return str(sid) if sid else ''
        except Exception:
            return ''
