# -*- coding: utf-8 -*-
'''QQ 音乐 Cookie 纯函数工具(无状态, 不碰磁盘/网络).'''
import hashlib
import re

from .constants import CK_KEYS, KEY_KEYS, NON_HEADER_KEYS, QQ_HEADERS, SHARE_CK_KEYS, UIN_ALIASES


def build_headers(cookie=None):
    h = dict(QQ_HEADERS)
    if cookie:
        h['Cookie'] = cookie
    return h


def with_uin(ck):
    '''补齐 uin: 微信登录态可能只有 wxuin/p_uin/luin.'''
    ck = dict(ck or {})
    if not ck.get('uin'):
        for k in UIN_ALIASES:
            if ck.get(k):
                ck['uin'] = ck[k]
                break
    return ck


def uin_of(ck):
    '''登录 uin(去掉 u/o 前缀与补位 0); 未登录返回 0 字符串.'''
    ck = ck or {}
    u = str(ck.get('uin') or '')
    if not u:
        for k in UIN_ALIASES:
            if ck.get(k):
                u = str(ck[k])
                break
    m = re.match(r'^[ouOU]0*(\d+)$', u.strip())
    u = m.group(1) if m else u.strip()
    return u or '0'


def cookie_str_of(ck):
    parts = [
        '%s=%s' % (k, v)
        for k, v in (ck or {}).items()
        if v and not str(k).startswith('_') and k not in NON_HEADER_KEYS
    ]
    return '; '.join(parts) if parts else None


def gtk_from(skey):
    '''QQ 标准 g_tk: hash=5381; 逐字符 hash*33+ord; 末尾 &0x7fffffff.'''
    h = 5381
    for ch in skey or '':
        h = (h + ((h << 5) & 0xFFFFFFFF) + ord(ch)) & 0xFFFFFFFF
    return h & 0x7fffffff


def anon_gtk(seed=5381):
    '''匿名 g_tk(无登录回退值).'''
    m = hashlib.md5()
    m.update((str(seed) + '6726303674571591091').encode('utf-8'))
    return int(m.hexdigest(), 16)


def gtk_of(ck):
    '''登录态 g_tk 由取流密钥派生; 无登录回退匿名值.'''
    for k in KEY_KEYS:
        if (ck or {}).get(k):
            return gtk_from(ck[k])
    return anon_gtk()


def music_key(ck):
    ck = ck or {}
    return str(ck.get('qqmusic_key') or ck.get('qm_keyst') or ck.get('music_key') or '')


def has_key(ck):
    return bool(ck) and any(ck.get(k) for k in KEY_KEYS)


def tme_login_type(ck):
    '''推断 TME LoginServer 所需登录类型: 1=微信(W_X_), 2=QQ(Q_H_L_).'''
    key = music_key(ck)
    if key.startswith('W_X'):
        return 1
    if key.startswith('Q_H_L'):
        return 2
    if ck.get('wxrefresh_token') or ck.get('wxopenid') or ck.get('wxuin'):
        return 1
    if ck.get('psrf_qqrefresh_token') or ck.get('psrf_qqopenid'):
        return 2
    tme = str(ck.get('tmeLoginType') or '').strip()
    if tme in ('1', '2'):
        return int(tme)
    # y.qq.com Cookie 的 login_type 与 tmeLoginType 相反: 2=微信, 1=QQ
    lt = str(ck.get('login_type') or '').strip()
    if lt == '2':
        return 1
    if lt == '1':
        return 2
    return 2


def can_refresh(ck):
    '''Cookie 是否带有可用于自动续期的 refresh_token / refresh_key.'''
    if not ck or not any(ck.get(k) for k in KEY_KEYS):
        return False
    return bool(
        ck.get('refresh_key')
        or ck.get('wxrefresh_token')
        or ck.get('psrf_qqrefresh_token')
        or ck.get('refresh_token')
    )


def parse_cookie(raw):
    '''从粘贴的 Cookie 串中挑出登录相关键.'''
    ck = {}
    for seg in (raw or '').replace('\n', ';').replace(',', ';').split(';'):
        if '=' in seg:
            k, v = seg.split('=', 1)
            k = k.strip()
            if k in CK_KEYS:
                ck[k] = v.strip()
    return ck


def cookie_created_ts(ck):
    '''提取 Cookie 字典内记录的签发/刷新时间戳(不回退文件 mtime).'''
    if not isinstance(ck, dict):
        return 0
    for k in ('musickeyCreateTime', 'psrf_musickey_createtime', '_last_refresh_at', '_saved_at'):
        v = ck.get(k)
        if v:
            try:
                ts = int(v)
                if ts > 1_000_000_000:
                    return ts
            except (TypeError, ValueError):
                pass
    return 0


def cookie_fp(ck):
    '''Cookie 指纹: uin|key, 用于失败冷却/校验缓存的键.'''
    u = str(ck.get('uin') or ck.get('wxuin') or '')
    k = str(ck.get('qqmusic_key') or ck.get('qm_keyst') or ck.get('music_key') or ck.get('skey') or '')
    return '%s|%s' % (u, k) if (u and k) else ''


def share_subset(ck):
    '''一起看共享导出的 Cookie 子集.'''
    return {k: str(v) for k, v in (ck or {}).items() if k in SHARE_CK_KEYS and v}
