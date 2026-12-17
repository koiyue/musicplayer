# -*- coding: utf-8 -*-
'''斗鱼弹幕中心: 管理接收房间(最多 4)、本地回显队列、发送会话(最多 3).'''
import hashlib
import threading
import time

from .danmaku_room import DouyuDanmakuRoom
from .danmaku_sender import DouyuDanmakuSender
from .parser import DouyuParser


class DouyuDanmakuHub:
    ROOM_LIMIT = 4
    SENDER_LIMIT = 3

    def __init__(self, account):
        self.account = account
        self.rooms = {}
        self.rooms_lock = threading.Lock()
        self.pending = {}
        self.pending_lock = threading.Lock()
        self.senders = {}
        self.senders_lock = threading.Lock()

    def _on_room_exit(self, room):
        with self.rooms_lock:
            if self.rooms.get(room.room_id) is room:
                self.rooms.pop(room.room_id, None)

    def queue_local(self, room_id, text, user='我', color=0):
        '''把刚发出的弹幕排入本地回显队列, 下一次轮询就显示出来.'''
        rid = DouyuParser.extract_room_id(room_id)
        text = str(text or '').strip()
        if rid <= 0 or not text:
            return False
        item = {'type': 'dm', 'text': text, 'user': str(user or '我'),
                'color': int(color or 0), 'ts': time.time(), 'self': True}
        with self.pending_lock:
            self.pending.setdefault(rid, []).append(item)
            if len(self.pending[rid]) > 20:
                self.pending[rid] = self.pending[rid][-20:]
        return True

    def _room_for(self, rid):
        with self.rooms_lock:
            now = time.monotonic()
            for k, r in list(self.rooms.items()):
                if now - r.last_poll > 50.0:
                    self.rooms.pop(k, None)
                    r.close()
            room = self.rooms.get(rid)
            if room is None or room.stop_ev.is_set():
                if len(self.rooms) >= self.ROOM_LIMIT:
                    oldest = min(self.rooms.items(), key=lambda kv: kv[1].last_poll)[0]
                    old = self.rooms.pop(oldest, None)
                    if old:
                        old.close()
                room = DouyuDanmakuRoom(rid, self.account, on_exit=self._on_room_exit)
                self.rooms[rid] = room
            return room

    def poll(self, room_id, since=0):
        rid = DouyuParser.extract_room_id(room_id)
        if rid <= 0:
            return {'ok': False, 'items': [], 'seq': 0, 'error': '斗鱼直播间号无效'}
        room = self._room_for(rid)
        # 每次轮询都补一次本地回显(自己刚发的弹幕), 已存在的连接同样要显示
        with self.pending_lock:
            pending = self.pending.pop(rid, [])
        for it in pending:
            room.push(it)
            room.mark_echo(it.get('text'))
        return room.poll(since)

    def close_room(self, room_id):
        rid = DouyuParser.extract_room_id(room_id)
        if rid <= 0:
            return {'ok': True}
        with self.rooms_lock:
            room = self.rooms.pop(rid, None)
        if room:
            room.close()
        with self.senders_lock:
            sender = self.senders.pop(rid, None)
        if sender:
            sender.close()
        return {'ok': True}

    def _sender_for(self, rid, ck_fp):
        with self.senders_lock:
            now = time.monotonic()
            for k, s in list(self.senders.items()):
                if now - s.last_used > 95.0:
                    self.senders.pop(k, None)
                    s.close()
            sender = self.senders.get(rid)
            if sender is None or sender.ck_fp != ck_fp:
                if sender is not None:
                    sender.close()
                if len(self.senders) >= self.SENDER_LIMIT:
                    oldest = min(self.senders.items(), key=lambda kv: kv[1].last_used)[0]
                    old = self.senders.pop(oldest, None)
                    if old:
                        old.close()
                sender = DouyuDanmakuSender(rid, ck_fp)
                self.senders[rid] = sender
            return sender

    def send(self, room_id, msg, color=0):
        rid = DouyuParser.extract_room_id(room_id)
        text = str(msg or '').strip()
        if rid <= 0:
            return {'ok': False, 'error': '斗鱼直播间号无效'}
        if not text:
            return {'ok': False, 'error': '弹幕内容不能为空'}
        ck = self.account.export_cookie()
        if not ck.get('acf_uid'):
            return {'ok': False, 'error': '请先登录斗鱼账号后再发送弹幕'}
        if not ck.get('acf_ltkid') or not ck.get('acf_stk'):
            return {'ok': False, 'error': '本机斗鱼登录信息不完整，请重新登录斗鱼后再发弹幕'}
        raw = '%s|%s|%s' % (ck.get('acf_uid'), ck.get('acf_ltkid'), ck.get('acf_stk'))
        ck_fp = hashlib.md5(raw.encode('utf-8')).hexdigest()[:12]
        return self._sender_for(rid, ck_fp).send(ck, text[:50], color=color)
