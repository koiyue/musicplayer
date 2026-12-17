# -*- coding: utf-8 -*-
"""直播: 弹幕发送与实时接收"""
from . import client as _client
from sources.core.common import UA
from sources.core.common import http_get
from sources.core.common import http_post
from sources.core.common import open_tcp
import base64
import json
import os
import socket
import ssl
import struct
import threading
import time
import zlib
from .account import _load_cookie
from .client import _ensure_buvid, _wbi_sign
from .constants import LIVE_API
from .live_common import _live_headers
from .parsers import _extract_live_room_id


def live_send_danmaku(room_id, msg, color=16777215):
    rid = _extract_live_room_id(room_id)
    text = str(msg or "").strip()
    if rid <= 0:
        return {"ok": False, "error": "直播间号无效"}
    if not text:
        return {"ok": False, "error": "弹幕内容不能为空"}
    ck = _load_cookie()
    csrf = ck.get("bili_jct") or ""
    if not ck.get("SESSDATA") or not csrf:
        return {"ok": False, "error": "请先登录哔哩哔哩账号后再发送直播弹幕"}
    form = {
        "bubble": 0,
        "msg": text[:30],
        "color": int(color or 16777215),
        "mode": 1,
        "room_type": 0,
        "jumpfrom": 0,
        "reply_mid": 0,
        "fontsize": 25,
        "rnd": int(time.time()),
        "roomid": rid,
        "csrf": csrf,
        "csrf_token": csrf,
    }
    try:
        j = http_post(LIVE_API + "/msg/send", data=form, headers=_live_headers(with_cookie=True), timeout=8)
        if j.get("code") == 0 and not j.get("msg"):
            return {"ok": True}
        return {"ok": False, "error": j.get("message") or j.get("msg") or ("发送失败(%s)" % j.get("code"))}
    except Exception as e:
        return {"ok": False, "error": "发送弹幕失败: %s" % e}


class _LiveDanmakuRoom:
    """单个直播间的纯标准库 RFC6455 WebSocket 弹幕接收器 (无订阅 45s 自动关闭)."""

    def __init__(self, room_id):
        self.room_id = int(room_id)
        self.lock = threading.Lock()
        self.last_poll = time.monotonic()
        self.seq = 0
        self.items = []
        self.seen_hist = set()
        self.online = 0
        self.watched_text = ""
        self.connected = False
        self.ever_connected = False
        self.live_ended = False
        self.stop_ev = threading.Event()
        self.sock = None
        # 本机登录账号 uid: 用于给"自己发的弹幕"打标记
        try:
            self.uid = int((_load_cookie() or {}).get("DedeUserID") or 0)
        except (TypeError, ValueError):
            self.uid = 0
        self.thread = threading.Thread(target=self._run, name="bili-live-dm-%d" % self.room_id, daemon=True)
        self.thread.start()

    def _push(self, item):
        with self.lock:
            self.seq += 1
            entry = dict(item, seq=self.seq)
            self.items.append(entry)
            if len(self.items) > 220:
                self.items = self.items[-180:]

    def _load_history(self):
        try:
            j = http_get(LIVE_API + "/xlive/web-room/v1/dM/gethistory?roomid=%d" % self.room_id,
                         headers=_live_headers(with_cookie=True), timeout=6, attempts=1)
            for m in ((j.get("data") or {}).get("room") or [])[-12:]:
                text = str(m.get("text") or "").strip()
                user = str(m.get("nickname") or "").strip()
                tl = str(m.get("timeline") or "")
                sig = (tl, user, text)
                if not text or sig in self.seen_hist:
                    continue
                self.seen_hist.add(sig)
                self._push({
                    "type": "dm",
                    "text": text,
                    "user": user,
                    "color": "#ffffff",
                    "ts": time.time(),
                    "history": True,
                })
        except Exception:
            pass

    @staticmethod
    def _pack_bili(op, body):
        return struct.pack(">IHHII", 16 + len(body), 16, 1, op, 1) + body

    @staticmethod
    def _ws_send(sock, opcode, payload):
        mask = os.urandom(4)
        n = len(payload)
        head = bytearray([0x80 | (opcode & 0x0F)])
        if n < 126:
            head.append(0x80 | n)
        elif n < 65536:
            head.append(0x80 | 126)
            head.extend(struct.pack(">H", n))
        else:
            head.append(0x80 | 127)
            head.extend(struct.pack(">Q", n))
        head.extend(mask)
        masked = bytes(b ^ mask[i & 3] for i, b in enumerate(payload))
        sock.sendall(bytes(head) + masked)

    def _unpack_bili(self, data):
        pos = 0
        out = []
        n = len(data)
        while pos + 16 <= n:
            plen, hlen, ver, op, _ = struct.unpack(">IHHII", data[pos:pos + 16])
            if plen < 16 or hlen < 16 or pos + plen > n:
                break
            body = data[pos + hlen:pos + plen]
            pos += plen
            if ver == 2:
                try:
                    out.extend(self._unpack_bili(zlib.decompress(body)))
                except Exception:
                    pass
            elif op == 3 and len(body) >= 4:
                pop = struct.unpack(">I", body[:4])[0]
                out.append({"cmd": "_POP", "val": pop})
            elif op == 5:
                try:
                    out.append(json.loads(body.decode("utf-8", "replace")))
                except Exception:
                    pass
            elif op == 8:
                out.append({"cmd": "_AUTH_OK"})
        return out

    def _handle_msg(self, m):
        cmd = str(m.get("cmd") or "")
        if cmd == "_AUTH_OK":
            self.connected = True
            self.ever_connected = True
            return
        if cmd == "_POP":
            val = int(m.get("val") or 0)
            if val > 0:
                with self.lock:
                    if not self.online:
                        self.online = val
            return
        if cmd.startswith("DANMU_MSG"):
            info = m.get("info") or []
            text = str(info[1]).strip() if len(info) > 1 else ""
            if not text:
                return
            user = ""
            if len(info) > 2 and isinstance(info[2], list) and len(info[2]) > 1:
                user = str(info[2][1] or "").strip()
            color_int = 16777215
            if len(info) > 0 and isinstance(info[0], list) and len(info[0]) > 3:
                try:
                    color_int = int(info[0][3] or 16777215)
                except (TypeError, ValueError):
                    color_int = 16777215
            color_hex = "#%06x" % (color_int & 0xFFFFFF)
            uid = 0
            if len(info) > 2 and isinstance(info[2], list) and info[2]:
                try:
                    uid = int(info[2][0] or 0)
                except (TypeError, ValueError):
                    uid = 0
            self._push({"type": "dm", "text": text, "user": user, "color": color_hex,
                        "ts": time.time(), "self": bool(self.uid and uid == self.uid)})
            return
        if cmd == "SUPER_CHAT_MESSAGE":
            d = m.get("data") or {}
            text = str(d.get("message") or "").strip()
            user = str((d.get("user_info") or {}).get("uname") or "").strip()
            price = int(d.get("price") or 0)
            if text:
                self._push({
                    "type": "sc",
                    "text": text,
                    "user": user,
                    "price": price,
                    "color": str(d.get("background_bottom_color") or "#e85d75"),
                    "ts": time.time(),
                })
            return
        if cmd == "WATCHED_CHANGE":
            d = m.get("data") or {}
            txt = str(d.get("text_large") or d.get("text_small") or "").strip()
            num = int(d.get("num") or 0)
            with self.lock:
                if txt:
                    self.watched_text = txt
                if num > 0:
                    self.online = num
            return
        if cmd == "ONLINE_RANK_COUNT":
            num = int((m.get("data") or {}).get("count") or 0)
            if num > 0:
                with self.lock:
                    self.online = num
            return
        if cmd == "PREPARING":
            self.live_ended = True
        elif cmd == "LIVE":
            self.live_ended = False

    def _danmu_endpoint(self):
        _ensure_buvid()
        hdr = _live_headers(with_cookie=True)
        dm = http_get(LIVE_API + "/xlive/web-room/v1/index/getDanmuInfo?" + _wbi_sign({"id": self.room_id, "type": 0}),
                      headers=hdr, timeout=8, attempts=1)
        data = dm.get("data") or {}
        token = str(data.get("token") or "")
        hosts = data.get("host_list") or [{"host": "broadcastlv.chat.bilibili.com", "wss_port": 443}]
        hinfo = hosts[0]
        host = str(hinfo.get("host") or "broadcastlv.chat.bilibili.com")
        port = int(hinfo.get("wss_port") or 443)
        return token, host, port

    def _ws_handshake(self, sock, host, port):
        ws_key = base64.b64encode(os.urandom(16)).decode("ascii")
        req = (
            "GET /sub HTTP/1.1\r\n"
            "Host: %s:%d\r\n"
            "Upgrade: websocket\r\n"
            "Connection: Upgrade\r\n"
            "Sec-WebSocket-Key: %s\r\n"
            "Sec-WebSocket-Version: 13\r\n"
            "Origin: https://live.bilibili.com\r\n"
            "User-Agent: %s\r\n\r\n" % (host, port, ws_key, UA)
        ).encode("utf-8")
        sock.sendall(req)
        rbuf = b""
        while b"\r\n\r\n" not in rbuf:
            chunk = sock.recv(4096)
            if not chunk:
                raise EOFError("handshake closed")
            rbuf += chunk
            if len(rbuf) > 65536:
                raise ValueError("handshake overflow")
        head, rbuf = rbuf.split(b"\r\n\r\n", 1)
        if b"101" not in head.split(b"\r\n", 1)[0]:
            raise ValueError("ws upgrade rejected")
        return rbuf

    def _auth_packet(self, token):
        ck = _load_cookie()
        try:
            uid = int(ck.get("DedeUserID") or 0)
        except (TypeError, ValueError):
            uid = 0
        buvid = str(ck.get("buvid3") or _client._buvid or "")
        auth = json.dumps({
            "uid": uid,
            "roomid": self.room_id,
            "protover": 2,
            "buvid": buvid,
            "platform": "web",
            "type": 2,
            "key": token,
        }, separators=(",", ":")).encode("utf-8")
        return auth

    def _ws_frame_body(self, recv_exact, b1, b2):
        op = b1 & 0x0F
        ln = b2 & 0x7F
        if ln == 126:
            ln = struct.unpack(">H", recv_exact(2))[0]
        elif ln == 127:
            ln = struct.unpack(">Q", recv_exact(8))[0]
        mask = recv_exact(4) if (b2 & 0x80) else None
        payload = recv_exact(ln) if ln else b""
        if mask:
            payload = bytes(b ^ mask[i & 3] for i, b in enumerate(payload))
        return op, payload

    def _connect_once(self):
        token, host, port = self._danmu_endpoint()

        raw = open_tcp(host, port, timeout=8, scheme="https")
        ctx = ssl.create_default_context()
        sock = ctx.wrap_socket(raw, server_hostname=host)
        self.sock = sock
        try:
            rbuf = self._ws_handshake(sock, host, port)

            self._ws_send(sock, 0x2, self._pack_bili(7, self._auth_packet(token)))
            last_hb = time.monotonic()
            sock.settimeout(2.0)

            def recv_exact(cnt):
                nonlocal rbuf
                while len(rbuf) < cnt:
                    c = sock.recv(16384)
                    if not c:
                        raise EOFError("ws eof")
                    rbuf += c
                out_b, rbuf = rbuf[:cnt], rbuf[cnt:]
                return out_b

            while not self.stop_ev.is_set():
                now = time.monotonic()
                if now - self.last_poll > 45.0:
                    self.stop_ev.set()
                    break
                if now - last_hb >= 28.0:
                    self._ws_send(sock, 0x2, self._pack_bili(2, b"[object Object]"))
                    last_hb = now
                try:
                    b1, b2 = recv_exact(2)
                except socket.timeout:
                    continue
                op, payload = self._ws_frame_body(recv_exact, b1, b2)
                if op == 0x8:
                    break
                if op == 0x9:
                    self._ws_send(sock, 0xA, payload)
                    continue
                if op in (0x1, 0x2) and payload:
                    for m in self._unpack_bili(payload):
                        self._handle_msg(m)
        finally:
            self.connected = False
            try:
                sock.close()
            except Exception:
                pass
            self.sock = None

    def _run(self):
        threading.Thread(target=self._load_history, daemon=True).start()
        backoff = 1.5
        while not self.stop_ev.is_set():
            if time.monotonic() - self.last_poll > 45.0:
                break
            try:
                self._connect_once()
                backoff = 1.5
            except Exception:
                pass
            if self.stop_ev.wait(backoff):
                break
            backoff = min(backoff * 1.8, 10.0)
        with _LIVE_DM_LOCK:
            if _LIVE_DM_HUB.get(self.room_id) is self:
                _LIVE_DM_HUB.pop(self.room_id, None)

    def poll(self, since=0):
        self.last_poll = time.monotonic()
        since_i = int(since or 0)
        with self.lock:
            items = [it for it in self.items if it["seq"] > since_i]
            return {
                "ok": True,
                "room_id": self.room_id,
                "seq": self.seq,
                "items": items[-80:],
                "online": self.online,
                "watched_text": self.watched_text,
                "connected": self.connected,
                "state": "connected" if self.connected else ("reconnecting" if self.ever_connected else "connecting"),
                "live_ended": self.live_ended,
            }

    def close(self):
        self.stop_ev.set()
        s = self.sock
        if s is not None:
            try:
                s.close()
            except Exception:
                pass


_LIVE_DM_LOCK = threading.Lock()
_LIVE_DM_HUB = {}  # room_id -> _LiveDanmakuRoom


def live_danmaku_poll(room_id, since=0):
    rid = _extract_live_room_id(room_id)
    if rid <= 0:
        return {"ok": False, "items": [], "seq": 0, "error": "直播间号无效"}
    with _LIVE_DM_LOCK:
        # 清理超时的房间连接, 同时最多保持 4 个活跃直播弹幕连接
        now = time.monotonic()
        for k, r in list(_LIVE_DM_HUB.items()):
            if now - r.last_poll > 50.0:
                _LIVE_DM_HUB.pop(k, None)
                r.close()
        room = _LIVE_DM_HUB.get(rid)
        if room is None or room.stop_ev.is_set():
            if len(_LIVE_DM_HUB) >= 4:
                oldest_k = min(_LIVE_DM_HUB.items(), key=lambda kv: kv[1].last_poll)[0]
                old_r = _LIVE_DM_HUB.pop(oldest_k, None)
                if old_r:
                    old_r.close()
            room = _LiveDanmakuRoom(rid)
            _LIVE_DM_HUB[rid] = room
    return room.poll(since)


def live_danmaku_close(room_id):
    rid = _extract_live_room_id(room_id)
    if rid <= 0:
        return {"ok": True}
    with _LIVE_DM_LOCK:
        room = _LIVE_DM_HUB.pop(rid, None)
    if room:
        room.close()
    return {"ok": True}
