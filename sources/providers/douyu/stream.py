# -*- coding: utf-8 -*-
'''斗鱼取流: getEncryption + getH5PlayV1 (HTTP-FLV), 画质/线路回退, FLV 令牌.'''
import copy
import hashlib
import re
import secrets
import threading
import time
import urllib.parse

from sources.core.common import UA, http_get, http_post
from .constants import DEFAULT_DID
from .parser import DouyuParser


class _PlaySession:
    '''一次取流请求中会被回退逻辑改写的状态.'''

    def __init__(self, headers, did, source, rate, cdn):
        self.headers = headers
        self.did = did
        self.source = source
        self.rate = rate
        self.cdn = cdn
        self.notices = []


class DouyuLiveStream:
    ENC_LIMIT = 32
    TOKEN_LIMIT = 120

    def __init__(self, account):
        self.account = account
        self.lock = threading.Lock()
        self.enc_cache = {}     # (did, cookie_hash) -> (expire_ts, data_dict)
        self.flv_tokens = {}    # token -> (ts, url, headers)

    def get_encryption(self, did, headers, force=False):
        now = time.time()
        # 取流参数与请求身份绑定，同设备切换房间账号后不能复用旧参数。
        cache_key = (did, hashlib.sha256(headers.get('Cookie', '').encode()).digest())
        if not force:
            with self.lock:
                rec = self.enc_cache.get(cache_key)
                if rec and now < rec[0] - 30:
                    return copy.deepcopy(rec[1])
        j = http_get(
            'https://www.douyu.com/wgapi/livenc/liveweb/websec/getEncryption?did=' + urllib.parse.quote(did),
            headers=headers,
            timeout=8,
            attempts=1,
        )
        if str(j.get('error')) != '0' or not isinstance(j.get('data'), dict):
            raise ValueError('%s（%s）' % (j.get('msg') or '获取斗鱼取流参数失败', j.get('error')))
        d = j['data']
        exp = float(d.get('expire_at') or (now + 300))
        with self.lock:
            if len(self.enc_cache) >= self.ENC_LIMIT:
                self.enc_cache.pop(next(iter(self.enc_cache)))
            self.enc_cache[cache_key] = (exp, copy.deepcopy(d))
        return d

    def register_flv_token(self, url, headers):
        now = time.monotonic()
        with self.lock:
            if len(self.flv_tokens) > self.TOKEN_LIMIT:
                cutoff = now - 600.0
                for k in [k for k, v in self.flv_tokens.items() if v[0] < cutoff]:
                    self.flv_tokens.pop(k, None)
            tok = secrets.token_urlsafe(16)
            self.flv_tokens[tok] = (now, url, dict(headers))
            return tok

    def resolve_flv(self, token):
        tok = str(token or '').strip()
        if not tok:
            return None, None, 'missing token'
        now = time.monotonic()
        with self.lock:
            rec = self.flv_tokens.get(tok)
        if not rec or now - rec[0] > 900.0:
            return None, None, 'stream expired'
        return rec[1], rec[2], None

    def _post_play(self, rid, ses):
        enc = self.get_encryption(ses.did, ses.headers, force=ses.force_enc)
        enc_time = int(enc.get('enc_time') or 1)
        key = str(enc.get('key') or '')
        ts = int(time.time())
        u = str(enc.get('rand_str') or '')
        for _ in range(enc_time):
            u = hashlib.md5((u + key).encode('utf-8')).hexdigest()
        salt = '' if int(enc.get('is_special') or 0) else ('%d%d' % (rid, ts))
        form = {
            'enc_data': str(enc.get('enc_data') or ''),
            'tt': str(ts),
            'did': ses.did,
            'auth': hashlib.md5((u + key + salt).encode('utf-8')).hexdigest(),
            'cdn': ses.cdn,
            'rate': str(ses.rate),
            'hevc': '0',
            'fa': '0',
            'ive': '0',
        }
        return http_post('https://www.douyu.com/lapi/live/getH5PlayV1/%d' % rid,
                         data=form, headers=ses.headers, timeout=8, attempts=1)

    def _adjust_after_failure(self, ses, attempt, err_code, last_err):
        '''按失败原因降级(游客/自动选线/原画), 返回 True 表示不必再重试.'''
        if ses.headers.get('Cookie') and (err_code in ('401', '403', '-403') or
                                          re.search(r'401|403|未登录|登录失效|登录已过期', last_err)):
            ses.notices.append(ses.source + '未通过斗鱼验证，已切换到游客画质，请检查登录状态并重新同步账号')
            ses.source, ses.did, ses.headers = '游客', DEFAULT_DID, self.account.headers(with_cookie=False)
        elif ses.cdn:
            # 某条线路不提供所选画质时，先保留画质，让平台重新分配线路。
            ses.cdn = ''
            ses.notices.append('所选线路不可用，已自动选线')
        elif ses.rate and err_code and (attempt or err_code not in ('-9', '-15')):
            ses.rate = 0
        elif attempt:
            return True
        return False

    def _request_play(self, rid, ses):
        last_err = None
        for attempt in range(3):
            err_code = ''
            ses.force_enc = attempt > 0
            try:
                j = self._post_play(rid, ses)
                result = j.get('data') or {}
                err_code = str(j.get('error'))
                if err_code == '0' and isinstance(result, dict) and result.get('rtmp_url') and result.get('rtmp_live'):
                    return result, None
                if err_code == '-5':
                    return None, {'ok': False, 'room_id': rid, 'live_status': 0,
                                  'error': j.get('msg') or '主播当前未开播'}
                last_err = '未返回可播放的直播流' if err_code == '0' else str(j.get('msg') or err_code)
            except Exception as e:
                err_code = ''
                last_err = str(e)
            if self._adjust_after_failure(ses, attempt, err_code, last_err):
                break
        return None, {'ok': False, 'room_id': rid, 'error': '获取斗鱼直播流失败: %s' % (last_err or '未知错误')}

    def _build_result(self, rid, data, ses, requested):
        flv_url = str(data.get('rtmp_url') or '').rstrip('/') + '/' + str(data.get('rtmp_live') or '').lstrip('/')
        tok = self.register_flv_token(flv_url, {'User-Agent': UA, 'Referer': 'https://www.douyu.com/'})
        qualities = []
        for m in data.get('multirates') or []:
            if not isinstance(m, dict) or not str(m.get('rate')).isdigit():
                continue
            rval = int(m['rate'])
            qualities.append({'qn': rval, 'desc': str(m.get('name') or ('画质%d' % rval))})
        cdns = []
        for c in data.get('cdnsWithName') or []:
            if isinstance(c, dict) and c.get('cdn'):
                cdns.append({'cdn': str(c['cdn']), 'name': str(c.get('name') or c['cdn'])})
        actual = int(data['rate']) if str(data.get('rate')).isdigit() else None
        labels = {q['qn']: q['desc'] for q in qualities}
        if actual is not None and actual != requested:
            want = labels.get(requested, '原画' if requested == 0 else '所选画质')
            got = labels.get(actual, '原画' if actual == 0 else '其他画质')
            ses.notices.append('斗鱼未提供%s，实际播放%s' % (want, got))
        return {
            'ok': True,
            'platform': 'douyu',
            'room_id': int(data.get('room_id') or rid),
            'live_status': 1,
            'format': 'flv',
            'stream_token': tok,
            'current_qn': actual,
            'account_source': ses.source,
            'quality_notice': '。'.join(ses.notices),
            'qualities': qualities,
            'current_cdn': str(data.get('rtmp_cdn') or ses.cdn),
            'cdns': cdns,
        }

    def stream_info(self, room_id, rate=0, cdn=''):
        '''通过斗鱼官方 getEncryption + getH5PlayV1 获取 HTTP-FLV 直播流与画质/线路列表.'''
        rid = DouyuParser.extract_room_id(room_id)
        if rid <= 0:
            return {'ok': False, 'error': '斗鱼直播间号无效'}
        ck = self.account.load()
        # 保持同一次取流使用同一份登录态。只发到斗鱼官方接口，绝不转发给 FLV CDN。
        with self.account.use_cookie(ck):
            headers = self.account.headers()
            did = self.account.did()
        source = '房间账号' if self.account.override_value() else '本机账号'
        if not headers.get('Cookie'):
            source = '游客'
        requested = int(rate or 0)
        ses = _PlaySession(headers, did, source, requested, str(cdn or '').strip())
        data, failure = self._request_play(rid, ses)
        if failure:
            return failure
        return self._build_result(rid, data, ses, requested)
