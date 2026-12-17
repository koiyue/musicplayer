# -*- coding: utf-8 -*-
'''QQ 音乐 musics.fcg 请求 zzc 签名(纯标准库实现).'''
import hashlib
import re
from base64 import b64encode

from .constants import ZZC_PART1, ZZC_PART2, ZZC_SCRAMBLE


class ZzcSigner:
    '''无状态签名器.'''

    @staticmethod
    def sign(payload_bytes):
        if isinstance(payload_bytes, str):
            payload_bytes = payload_bytes.encode('utf-8')
        h = hashlib.sha1(payload_bytes).hexdigest().upper()
        p1 = ''.join(h[i] for i in ZZC_PART1)
        p2 = ''.join(h[i] for i in ZZC_PART2)
        p3 = bytes(v ^ int(h[i * 2:i * 2 + 2], 16) for i, v in enumerate(ZZC_SCRAMBLE))
        b64 = re.sub(rb'[\\/+=]', b'', b64encode(p3)).decode('utf-8')
        return ('zzc%s%s%s' % (p1, b64, p2)).lower()
