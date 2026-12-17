# -*- coding: utf-8 -*-
'''斗鱼解析器: 纯函数, 不碰网络与磁盘.'''
import html
import re
import urllib.parse

from .constants import ROOM_URL_RE, SEND_ERR


class DouyuParser:
    @staticmethod
    def https(url):
        u = str(url or '').strip()
        if not u:
            return ''
        if u.startswith('//'):
            return 'https:' + u
        if u.startswith('http://'):
            return 'https://' + u[7:]
        return u

    @staticmethod
    def clean_text(text):
        if not text:
            return ''
        return html.unescape(re.sub(r'<[^>]+>', '', str(text))).strip()

    @staticmethod
    def extract_room_id(keyword):
        s = str(keyword or '').strip()
        if not s:
            return 0
        if re.fullmatch(r'\d{1,12}', s):
            return int(s)
        m = ROOM_URL_RE.search(s)
        return int(m.group(1)) if m else 0

    @classmethod
    def avatar_url(cls, av):
        u = str(av or '').strip()
        if not u:
            return ''
        if u.startswith(('http://', 'https://', '//')):
            return cls.https(u)
        return 'https://apic.douyucdn.cn/upload/%s_middle.jpg' % u.lstrip('/')

    @staticmethod
    def parse_hot(val):
        if isinstance(val, (int, float)):
            return int(val)
        s = str(val or '').strip()
        if not s:
            return 0
        try:
            if s.endswith('亿'):
                return int(float(s[:-1]) * 100000000)
            if s.endswith('万'):
                return int(float(s[:-1]) * 10000)
            return int(float(s))
        except ValueError:
            return 0

    @staticmethod
    def decode_name(raw):
        if not raw:
            return ''
        try:
            return urllib.parse.unquote(str(raw)).strip()
        except Exception:
            return str(raw).strip()

    @staticmethod
    def stt_unescape(val):
        return str(val or '').replace('@S', '/').replace('@A', '@')

    @staticmethod
    def stt_escape(val):
        return str(val or '').replace('@', '@A').replace('/', '@S')

    @staticmethod
    def live_status_of(show_status, video_loop):
        if show_status == 1 and video_loop != 1:
            return 1
        return 2 if video_loop == 1 else 0

    @classmethod
    def _search_fields(cls, it, rid):
        is_live = it.get('isLive') if it.get('isLive') is not None else 1
        return {
            'title': cls.clean_text(it.get('roomName') or ('斗鱼直播间 %d' % rid)),
            'uname': cls.clean_text(it.get('nickName') or ''),
            'cover': cls.https(it.get('roomSrc') or it.get('room_src')),
            'face': cls.avatar_url(it.get('avatar')),
            'online': cls.parse_hot(it.get('hot')),
            'area': cls.clean_text(it.get('cateName') or ''),
            'live_status': 1 if int(is_live) == 1 else 0,
        }

    @classmethod
    def _follow_fields(cls, it, rid):
        show_st = int(it.get('show_status') if it.get('show_status') is not None else 1)
        loop = int(it.get('videoLoop') or 0)
        return {
            'title': cls.clean_text(it.get('room_name') or it.get('rn') or ('斗鱼直播间 %d' % rid)),
            'uname': cls.clean_text(it.get('nickname') or it.get('nn') or ''),
            'cover': cls.https(it.get('room_src') or it.get('rs16') or it.get('room_pic')),
            'face': cls.avatar_url(it.get('avatar_small') or it.get('avatar') or it.get('av')),
            'online': cls.parse_hot(it.get('online') or it.get('ol')),
            'area': cls.clean_text(it.get('game_name') or it.get('c2name') or ''),
            'live_status': cls.live_status_of(show_st, loop),
        }

    @classmethod
    def _mix_fields(cls, it, rid):
        return {
            'title': cls.clean_text(it.get('rn') or it.get('room_name') or ('斗鱼直播间 %d' % rid)),
            'uname': cls.clean_text(it.get('nn') or it.get('nickname') or ''),
            'cover': cls.https(it.get('rs16') or it.get('rs1') or it.get('room_src')),
            'face': cls.avatar_url(it.get('av')),
            'online': cls.parse_hot(it.get('ol')),
            'area': cls.clean_text(it.get('c2name') or ''),
            'live_status': 1,
        }

    @classmethod
    def norm_room(cls, it, kind='mix'):
        if not isinstance(it, dict):
            return None
        rid = int(it.get('rid') or it.get('room_id') or 0)
        if rid <= 0:
            return None
        pick = {'search': cls._search_fields, 'follow': cls._follow_fields}.get(kind, cls._mix_fields)
        f = pick(it, rid)
        return {
            'platform': 'douyu',
            'room_id': rid,
            'uid': int(it.get('uid') or it.get('owner_uid') or 0),
            'title': f['title'],
            'uname': f['uname'],
            'face': f['face'],
            'cover': f['cover'],
            'online': f['online'],
            'watched_text': '',
            'area_name': f['area'],
            'parent_area': '',
            'live_status': f['live_status'],
        }

    @classmethod
    def danmaku_reply(cls, body):
        '''只解析服务端的弹幕回执和错误包，普通聊天内容不能触发限制提示。'''
        fields = dict(part.split('@=', 1) for part in body.rstrip('\x00').split('/') if '@=' in part)
        kind = fields.get('type')
        if kind not in ('chatres', 'error'):
            return None
        codes = [int(fields[k]) for k in ('res', 'code', 'errcode')
                 if re.fullmatch(r'-?\d{1,10}', fields.get(k, ''))]
        code = next((n for n in codes if n), 0)
        cooldown = fields.get('cd', '')
        wait = int(cooldown) if re.fullmatch(r'\d{1,4}', cooldown) else 0
        if kind == 'chatres' and codes and code == 0:
            return {'ok': True, 'cooldown': wait}
        message = next((cls.stt_unescape(fields[k]).strip()
                        for k in ('msg', 'errmsg', 'reason', 'message', 'tips', 'resmsg')
                        if fields.get(k)), '')[:160]
        if kind == 'chatres' and not code and not message:
            return None
        reason = message or SEND_ERR.get(code) or '斗鱼弹幕服务拒绝了请求'
        # 288 是“被其它端挤掉”, 自动重连就能恢复, 不按受限处理
        restricted = code in (2, 5, 6, 56, 63, 289, 290, 310, 311, 313, 353, 354, 362, 391) or bool(
            re.search(r'禁言|受限|限制|频繁|敏感|禁止发言|发言条件|刷屏', reason))
        if code and code != 288:
            reason += '（错误码 %d）' % code
        return {'ok': False, 'error': reason, 'restricted': restricted, 'code': code, 'cooldown': wait}
