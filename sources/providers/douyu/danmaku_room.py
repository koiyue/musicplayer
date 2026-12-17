# -*- coding: utf-8 -*-
'''斗鱼实时弹幕接收: 单房间一条 WSS 连接, 轮询驱动保活(45s 无轮询自动断开).'''
import re
import socket
import threading
import time

from .constants import DANMAKU_COLORS
from .parser import DouyuParser
from .ws import WsCodec, WsReader


class DouyuDanmakuRoom:
    PORTS = (8506, 8505, 8504, 8503, 8502, 8501)
    HOST = 'danmuproxy.douyu.com'
    IDLE_LIMIT = 45.0

    def __init__(self, room_id, account, on_exit=None):
        self.room_id = int(room_id)
        self.on_exit = on_exit
        self.lock = threading.Lock()
        self.last_poll = time.monotonic()
        self.seq = 0
        self.items = []
        self.notice = ''
        self.connected = False
        self.ever_connected = False
        self.live_uid = str(account.load().get('acf_uid') or '').strip()
        self.echo_seen = {}  # 本地已回显的弹幕文本 -> 时间, 用于丢弃服务端回传的同一条
        self.stop_ev = threading.Event()
        self.sock = None
        self.reader = WsReader()
        self.thread = threading.Thread(target=self._run, name='douyu-dm-%d' % self.room_id, daemon=True)
        self.thread.start()

    def push(self, item):
        with self.lock:
            self.seq += 1
            self.items.append(dict(item, seq=self.seq))
            if len(self.items) > 220:
                self.items = self.items[-180:]

    def mark_echo(self, text):
        with self.lock:
            self.echo_seen[str(text or '')] = time.monotonic()

    def _field(self, body, name):
        m = re.search(r'(?:^|/)%s@=([^/]+)' % name, body)
        return m.group(1) if m else None

    def _handle_chat(self, body):
        raw_txt = self._field(body, 'txt')
        if raw_txt is None:
            return
        text = DouyuParser.stt_unescape(raw_txt).strip()
        if not text:
            return
        nn = self._field(body, 'nn')
        col = self._field(body, 'col')
        user = DouyuParser.stt_unescape(nn).strip() if nn is not None else '斗鱼观众'
        color = DANMAKU_COLORS.get(col, '#ffffff') if col is not None else '#ffffff'
        send_uid = (self._field(body, 'uid') or '').strip()
        is_self = bool(self.live_uid and send_uid == self.live_uid)
        if is_self:
            # 自己发的弹幕本地已经回显过, 服务端回传同一条时不再重复插入
            with self.lock:
                seen_at = self.echo_seen.pop(text, None)
            if seen_at and time.monotonic() - seen_at < 20.0:
                return
        self.push({'type': 'dm', 'text': text, 'user': user, 'color': color,
                   'ts': time.time(), 'self': is_self})

    def _parse_packets(self, data):
        for body in WsCodec.iter_stt(data):
            if 'type@=loginres/' in body:
                self.connected = True
                self.ever_connected = True
                self.notice = ''
            elif 'type@=error/' in body or 'type@=chatres/' in body:
                reply = DouyuParser.danmaku_reply(body)
                if reply and not reply['ok']:
                    self.notice = reply['error']
            elif 'type@=chatmsg/' in body:
                self._handle_chat(body)

    def _read_loop(self, sock):
        last_hb = time.monotonic()
        while not self.stop_ev.is_set():
            now = time.monotonic()
            if now - self.last_poll > self.IDLE_LIMIT:
                self.stop_ev.set()
                break
            if now - last_hb >= 40.0:
                WsCodec.send_frame(sock, 0x2, WsCodec.pack_stt('type@=mrkl/'))
                last_hb = now
            try:
                head = self.reader.recv_exact(2)
            except socket.timeout:
                continue
            op, payload = self.reader.recv_frame(head)
            if op == 0x8:
                break
            if op == 0x9:
                WsCodec.send_frame(sock, 0xA, payload)
            elif op in (0x1, 0x2) and payload:
                self._parse_packets(payload)

    def _set_sock(self, sock):
        self.sock = sock

    def _connect_once(self, port):
        sock, rest = WsCodec.open(self.HOST, port, 7, on_socket=self._set_sock)
        self.reader.attach(sock, rest)
        try:
            WsCodec.send_frame(sock, 0x2, WsCodec.pack_stt('type@=loginreq/roomid@=%d/' % self.room_id))
            WsCodec.send_frame(sock, 0x2, WsCodec.pack_stt('type@=joingroup/rid@=%d/gid@=-9999/' % self.room_id))
            self.connected = True
            self.ever_connected = True
            sock.settimeout(2.0)
            self._read_loop(sock)
        finally:
            self.connected = False
            try:
                sock.close()
            except Exception:
                pass
            self.sock = None
            self.reader.detach()

    def _run(self):
        idx = 0
        backoff = 1.5
        while not self.stop_ev.is_set():
            if time.monotonic() - self.last_poll > self.IDLE_LIMIT:
                break
            port = self.PORTS[idx % len(self.PORTS)]
            idx += 1
            try:
                self._connect_once(port)
                backoff = 1.5
            except Exception:
                pass
            if self.stop_ev.wait(backoff):
                break
            backoff = min(backoff * 1.6, 8.0)
        if self.on_exit:
            self.on_exit(self)

    def poll(self, since=0):
        self.last_poll = time.monotonic()
        since_i = int(since or 0)
        with self.lock:
            items = [it for it in self.items if it['seq'] > since_i]
            return {
                'ok': True,
                'room_id': self.room_id,
                'seq': self.seq,
                'items': items[-80:],
                'notice': self.notice,
                'connected': self.connected,
                'state': 'connected' if self.connected else ('reconnecting' if self.ever_connected else 'connecting'),
            }

    def close(self):
        self.stop_ev.set()
        s = self.sock
        if s is not None:
            try:
                s.close()
            except Exception:
                pass
