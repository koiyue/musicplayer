# -*- coding: utf-8 -*-
'''斗鱼弹幕发送: 单房间复用已认证的 wsproxy 长连接, 空闲 90s 自动断开.'''
import hashlib
import re
import socket
import threading
import time

from .constants import DEFAULT_DID, KICKED_TIP, VK_SALT
from .parser import DouyuParser
from .ws import WsCodec, WsReader


class DouyuKicked(Exception):
    '''弹幕会话被其它端抢占(288 / kickoff), 需要断开重连后重试.'''


class DouyuDanmakuSender:
    PORTS = (6671, 6672, 6673, 6674, 6675)
    HOST = 'wsproxy.douyu.com'

    def __init__(self, room_id, ck_fp):
        self.room_id = int(room_id)
        self.ck_fp = ck_fp
        self.lock = threading.Lock()
        self.sock = None
        self.reader = WsReader()
        self.authed = False
        self.last_used = time.monotonic()
        self.last_hb = 0.0

    def close(self):
        s = self.sock
        self.sock = None
        self.reader.detach()
        self.authed = False
        if s is not None:
            try:
                s.close()
            except Exception:
                pass

    def _recv_frame(self):
        self.reader.sock = self.sock
        return self.reader.recv_frame()

    @staticmethod
    def _identity(ck):
        return {
            'uid': str(ck.get('acf_uid') or '').strip(),
            'uname': str(ck.get('acf_username') or ck.get('acf_uid') or '').strip(),
            'ltkid': str(ck.get('acf_ltkid') or '').strip(),
            'stk': str(ck.get('acf_stk') or '').strip(),
            'biz': str(ck.get('acf_biz') or '1').strip(),
            'did': str(ck.get('dy_did') or ck.get('acf_did') or DEFAULT_DID).strip(),
        }

    def _keepalive(self, now):
        '''已认证连接仍可复用时返回 True.'''
        if self.sock is None or not self.authed or (now - self.last_used) >= 85.0:
            return False
        if now - self.last_hb < 35.0:
            return True
        try:
            WsCodec.send_frame(self.sock, 0x2, WsCodec.pack_stt('type@=keeplive/tick@=%d/' % int(time.time())))
            self.last_hb = now
            return True
        except Exception:
            self.close()
            return False

    def _login_msg(self, idt):
        esc = DouyuParser.stt_escape
        rt = str(int(time.time()))
        vk = hashlib.md5((rt + VK_SALT + idt['did']).encode('utf-8')).hexdigest()
        return (
            'type@=loginreq/roomid@=%d/dfl@=/username@=%s/uid@=%s/'
            'ver@=20220825/aver@=218101901/ct@=0/'
            'ltkid@=%s/biz@=%s/stk@=%s/devid@=%s/rt@=%s/vk@=%s/'
            % (self.room_id, esc(idt['uname']), esc(idt['uid']), esc(idt['ltkid']),
               esc(idt['biz']), esc(idt['stk']), esc(idt['did']), rt, vk)
        )

    def _await_login(self):
        '''等待 loginres, 返回 (ok, err) 或 None(超时).'''
        self.sock.settimeout(4.0)
        deadline = time.monotonic() + 4.5
        while time.monotonic() < deadline:
            op, payload = self._recv_frame()
            if op == 0x8:
                raise EOFError('ws closed')
            if op == 0x9:
                WsCodec.send_frame(self.sock, 0xA, payload)
                continue
            if op not in (0x1, 0x2) or not payload:
                continue
            for body in WsCodec.iter_stt(payload):
                if 'type@=kickoff' in body:
                    return False, '账号在另一地点登录，弹幕连接已断开，请先退出其他设备后再试'
                if 'type@=loginres/' in body:
                    m_uid = re.search(r'(?:^|/)userid@=([^/]+)', body)
                    if m_uid and m_uid.group(1) not in ('', '0'):
                        return True, ''
                    return False, '斗鱼登录态无效或已过期，请重新登录斗鱼账号'
                if 'type@=error/' in body:
                    reply = DouyuParser.danmaku_reply(body)
                    return False, reply['error'] if reply else '斗鱼认证失败'
        return None

    def _connect_port(self, port, idt):
        sock, rest = WsCodec.open(self.HOST, port, 6, on_socket=self._set_sock)
        self.reader.attach(sock, rest)
        WsCodec.send_frame(sock, 0x2, WsCodec.pack_stt(self._login_msg(idt)))
        return self._await_login()

    def _set_sock(self, sock):
        self.sock = sock

    def _ensure_connected(self, ck):
        if self._keepalive(time.monotonic()):
            return True, ''
        self.close()
        idt = self._identity(ck)
        if not idt['uid'] or not idt['ltkid'] or not idt['stk']:
            return False, '请先登录斗鱼账号后再发送弹幕（需包含 acf_uid / acf_ltkid / acf_stk）'
        last_err = '连接斗鱼弹幕发送服务失败'
        for port in self.PORTS[:3]:
            try:
                res = self._connect_port(port, idt)
            except Exception as e:
                self.close()
                last_err = '连接斗鱼弹幕服务器失败: %s' % e
                continue
            if res is None:
                self.close()
                last_err = '斗鱼弹幕登录超时'
            elif res[0]:
                self.authed = True
                self.last_used = self.last_hb = time.monotonic()
                return True, ''
            else:
                self.close()
                return False, res[1]
        return False, last_err

    def _drain_stale(self):
        '''先非阻塞排空旧缓冲帧, 避免误读历史 chatres.'''
        self.sock.settimeout(0.05)
        try:
            while True:
                op, pl = self._recv_frame()
                if op == 0x9:
                    WsCodec.send_frame(self.sock, 0xA, pl)
                elif op == 0x8:
                    raise EOFError('closed')
        except socket.timeout:
            pass

    @staticmethod
    def _chat_msg(ck, text, color):
        uid_s = str(ck.get('acf_uid') or '').strip()
        did_s = str(ck.get('dy_did') or ck.get('acf_did') or DEFAULT_DID).strip()
        # 字段名与官方网页逐字节一致: 接收方字段是 pe(不是 receiver),
        # 且必须带 sender(uid) 与 dy(设备id), 否则服务端按会话异常拒绝(res=288)
        return (
            'pe@=0/content@=%s/col@=%d/type@=chatmessage/dy@=%s/'
            'sender@=%s/ifs@=0/nc@=0/dat@=0/rev@=0/tts@=0/admzq@=0/cst@=%d/'
            % (DouyuParser.stt_escape(text), int(color or 0), did_s, uid_s, int(time.time() * 1000))
        )

    def _await_receipt(self):
        self.sock.settimeout(3.5)
        deadline = time.monotonic() + 3.8
        while time.monotonic() < deadline:
            op, payload = self._recv_frame()
            if op == 0x8:
                raise EOFError('closed')
            if op == 0x9:
                WsCodec.send_frame(self.sock, 0xA, payload)
                continue
            if op not in (0x1, 0x2) or not payload:
                continue
            confirmed = None
            for body in WsCodec.iter_stt(payload):
                if 'type@=kickoff' in body:
                    raise DouyuKicked()
                reply = DouyuParser.danmaku_reply(body)
                if reply is None:
                    continue
                if not reply['ok']:
                    # 51/52/288: 会话失效或被其它端抢占, 断开重连后重发
                    if reply.get('code') in (51, 52, 288):
                        raise DouyuKicked()
                    return reply
                confirmed = reply
            if confirmed:
                return confirmed
        raise TimeoutError('chatres')

    def _send_once(self, ck, text, color):
        '''返回 (reply, sent_flag); 异常由调用方处理.'''
        self._drain_stale()
        msg = self._chat_msg(ck, text, color)
        WsCodec.send_frame(self.sock, 0x2, WsCodec.pack_stt(msg))
        self.last_used = time.monotonic()
        return self._await_receipt()

    @staticmethod
    def _kicked_result():
        return {'ok': False, 'code': 288, 'cooldown': 0, 'error': KICKED_TIP}

    def send(self, ck, text, color=0):
        with self.lock:
            for attempt in range(3):
                ok, err = self._ensure_connected(ck)
                if not ok:
                    # 登录阶段就被踢: 断开后重连再试(网页的“重新连接弹幕”等价行为)
                    if '另一地点' in (err or '') or '288' in (err or ''):
                        if attempt < 2:
                            time.sleep(0.8 + attempt * 0.6)
                            continue
                        return {'ok': False, 'code': 288, 'error': KICKED_TIP}
                    return {'ok': False, 'error': err}
                sent = False
                try:
                    self._drain_stale()
                    msg = self._chat_msg(ck, text, color)
                    sent = True
                    WsCodec.send_frame(self.sock, 0x2, WsCodec.pack_stt(msg))
                    self.last_used = time.monotonic()
                    return self._await_receipt()
                except DouyuKicked:
                    self.close()
                    # 288 表示这条弹幕没有发出, 重连后重发不会产生重复
                    if attempt < 2:
                        time.sleep(0.8 + attempt * 0.6)
                        continue
                    return self._kicked_result()
                except Exception as e:
                    self.close()
                    # 写出后丢失回执时不能自动重发，否则会发送重复弹幕并触发限频。
                    if sent:
                        return {'ok': False, 'unconfirmed': True, 'error': '斗鱼未确认弹幕是否送达，请勿重复发送'}
                    if attempt == 0:
                        continue
                    return {'ok': False, 'error': '发送斗鱼弹幕失败: %s' % e}
            return {'ok': False, 'error': '发送斗鱼弹幕失败'}
