# -*- coding: utf-8 -*-
'''QQ 音乐取流: 解析真实 media_mid 与有效档位, CgiGetVkey 一次请求多档位.'''
import json
import threading
import time
import urllib.parse

from sources.core.common import UA, http_get
from . import cookie_utils as cu
from .constants import (ALL_SIZE_KEYS, DEFAULT_STREAM_BASE, EXPIRED_MSG, QQ_HEADERS, QUALITY_PLAN,
                        SIZE_KEYS, SONG_FILE_CACHE_MAX, SONG_FILE_TTL)

_VKEY_URL = ('https://u.y.qq.com/cgi-bin/musicu.fcg?format=json&g_tk=%d&loginUin=%s'
             '&hostUin=0&inCharset=utf8&outCharset=utf-8&notice=0&platform=yqq.json'
             '&needNewCode=0&data=%s')


class QqStreamResolver:

    def __init__(self, account, refresher):
        self._account = account
        self._refresher = refresher
        self._file_cache = {}
        self._file_lock = threading.Lock()

    # ---------- 档位 / 文件信息 ----------

    @staticmethod
    def filter_plan(plan, sizes):
        '''按 track_info.file 的各档位大小过滤掉大小为 0 的档位.'''
        if not sizes:
            return plan
        kept = []
        for item in plan:
            pre = item[0]
            keys = SIZE_KEYS.get(pre) or ()
            if not keys:
                kept.append(item)
                continue
            if not any(k in sizes for k in keys):
                if pre == 'C400':
                    kept.append(item)
                continue
            if any(sizes.get(k, 0) > 0 for k in keys):
                kept.append(item)
        return tuple(kept) if kept else plan

    @staticmethod
    def _parse_file_info(j):
        track = ((j.get('songinfo') or {}).get('data') or {}).get('track_info') or {}
        f = track.get('file') or {}
        if not (isinstance(f, dict) and f):
            return {}
        sizes = {}
        for k in ALL_SIZE_KEYS:
            if k in f and f[k] is not None:
                try:
                    sizes[k] = int(f[k])
                except (TypeError, ValueError):
                    pass
        return {'media_mid': str(f.get('media_mid') or track.get('mid') or '').strip(), 'sizes': sizes}

    def song_file_info(self, mid, ck_s='', uin_s='0', gk_i=None):
        '''查询 track_info.file 的真实 media_mid 与各档位大小(带内存缓存).'''
        key = str(mid or '').strip()
        if not key:
            return {}
        now = time.monotonic()
        with self._file_lock:
            hit = self._file_cache.get(key)
            if hit and now - hit[0] < SONG_FILE_TTL:
                return hit[1]
        if gk_i is None:
            gk_i = self._account.gtk_login() if ck_s else cu.anon_gtk()
        data = {'songinfo': {'module': 'music.pf_song_detail_svr', 'method': 'get_song_detail_yqq',
                             'param': {'song_mid': key}},
                'comm': {'uin': uin_s or '0', 'format': 'json', 'ct': 24, 'cv': 0}}
        url = _VKEY_URL % (gk_i, uin_s or '0', urllib.parse.quote(json.dumps(data)))
        try:
            j = http_get(url, headers=cu.build_headers(ck_s) if ck_s else QQ_HEADERS, timeout=6, attempts=1)
            info = self._parse_file_info(j)
        except Exception:
            info = {}
        if info:
            self._remember(key, now, info)
        return info

    def _remember(self, key, now, info):
        with self._file_lock:
            if len(self._file_cache) >= SONG_FILE_CACHE_MAX:
                oldest = sorted(self._file_cache.items(), key=lambda kv: kv[1][0])[:256]
                for old_k, _ in oldest:
                    self._file_cache.pop(old_k, None)
            self._file_cache[key] = (now, info)

    # ---------- vkey ----------

    @staticmethod
    def _query_vkey(mid, guid, filenames, ck_s, uin_s, gk_i):
        if filenames:
            param = {'guid': guid, 'songmid': [mid] * len(filenames), 'songtype': [0] * len(filenames),
                     'filename': filenames, 'uin': uin_s, 'loginflag': 1, 'platform': '20'}
        else:
            param = {'guid': guid, 'songmid': [mid], 'songtype': [0],
                     'uin': uin_s, 'loginflag': 1, 'platform': '20'}
        data = {'req_0': {'module': 'vkey.GetVkeyServer', 'method': 'CgiGetVkey', 'param': param},
                'comm': {'uin': uin_s, 'format': 'json', 'ct': 24, 'cv': 0}}
        url = _VKEY_URL % (gk_i, uin_s, urllib.parse.quote(json.dumps(data)))
        return http_get(url, headers=cu.build_headers(ck_s))

    @staticmethod
    def _stream_result(d, purl, quality):
        sip = [b for b in (d.get('sip') or []) if b]
        base = sip[0] if sip else DEFAULT_STREAM_BASE
        res = {'url': base + purl, 'headers': {'Referer': 'https://y.qq.com/', 'User-Agent': UA},
               'quality': quality}
        backups = [b + purl for b in sip[1:] if b != base]
        if backups:
            res['backup_urls'] = backups
        return res

    def _attempt(self, mid, mmid, q, plan, guid):
        '''单次取流; 返回 (结果或 None, cookie 串, vkey data).'''
        acc = self._account
        ck_s = acc.cookie_str()
        uin_s = acc.uin()
        gk_i = acc.gtk_login() if ck_s else cu.anon_gtk()
        finfo = self.song_file_info(mid, ck_s, uin_s, gk_i)
        real_mmid = str(finfo.get('media_mid') or mmid or mid)
        active = self.filter_plan(plan, finfo.get('sizes') or {})
        fns = ['%s%s.%s' % (pre, real_mmid, ext) for pre, ext, _ in active]
        j = self._query_vkey(mid, guid, fns, ck_s, uin_s, gk_i)
        d = (j.get('req_0') or {}).get('data') or {}
        for idx, it in enumerate(d.get('midurlinfo') or []):
            purl = (it or {}).get('purl') or ''
            if purl:
                got_q = active[idx][2] if idx < len(active) else q
                return self._stream_result(d, purl, got_q), ck_s, d
        # 兜底: 不指定 filename, 取默认档
        d2 = (self._query_vkey(mid, guid, None, ck_s, uin_s, gk_i).get('req_0') or {}).get('data') or {}
        items2 = d2.get('midurlinfo') or []
        purl2 = items2[0].get('purl') if items2 else ''
        if purl2:
            return self._stream_result(d2, purl2, 'standard'), ck_s, d2
        return None, ck_s, d

    def get_stream(self, s, quality='exhigh'):
        mid = str(s['id'])
        mmid = str((s.get('extra') or {}).get('media_mid') or mid)
        q = str(quality or 'exhigh').strip().lower()
        plan = QUALITY_PLAN.get(q) or QUALITY_PLAN['exhigh']
        guid = self._account.guid()
        self._refresher.maybe_auto_refresh(force=False)
        try:
            res, ck, d = self._attempt(mid, mmid, q, plan, guid)
            if res:
                return res
            if ck and not d.get('login_key'):
                if self._refresher.refresh(force=True).get('ok'):
                    res2, ck, d = self._attempt(mid, mmid, q, plan, guid)
                    if res2:
                        return res2
            if ck and self._refresher.check_expired(force=False) is True:
                return {'error': EXPIRED_MSG}
            return {'error': '该曲目需要VIP或付费' + ('(Cookie 可能失效)' if ck and not d.get('login_key') else '')}
        except Exception as e:
            return {'error': '获取播放地址失败: %s' % e}

    def hq_purl(self, songmid, quality='M800'):
        '''只取指定音质的播放地址(不下载), 用于判定账号会员权益.'''
        mid = str(songmid or '')
        if not mid:
            return ''
        acc = self._account
        guid = acc.guid()
        ck = acc.cookie_str()
        uin = acc.uin()
        gk = acc.gtk_login() if ck else cu.anon_gtk()
        finfo = self.song_file_info(mid, ck, uin, gk)
        mmid = str(finfo.get('media_mid') or mid)
        name = '%s%s.%s' % (quality, mmid, 'flac' if quality.startswith('F') else 'mp3')
        data = {'req_0': {'module': 'vkey.GetVkeyServer', 'method': 'CgiGetVkey',
                          'param': {'guid': guid, 'songmid': [mid], 'songtype': [0], 'filename': [name],
                                    'uin': uin, 'loginflag': 1, 'platform': '20'}},
                'comm': {'uin': uin, 'format': 'json', 'ct': 24, 'cv': 0}}
        url = _VKEY_URL % (gk, uin, urllib.parse.quote(json.dumps(data)))
        try:
            j = http_get(url, headers=cu.build_headers(ck), timeout=6, attempts=1)
            items = ((j.get('req_0') or {}).get('data') or {}).get('midurlinfo') or []
            return str(items[0].get('purl') or '') if items else ''
        except Exception:
            return ''
