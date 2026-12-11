# -*- coding: utf-8 -*-
"""局域网 P2P 房间发现与信令(无中心服务器).

房主每 3 秒向组播组广播一条 beacon, 局域网内的其他 MusicHub 直接看到房间;
成员加入时的 WebRTC 邀请码/应答码通过同一条组播通道交换(超过 MTU 时分片重组),
所以整个流程不依赖任何公网服务, 也不需要手工复制粘贴邀请码。

消息格式(JSON):
  {"t":"beacon","room":{...}}          房主在线广播
  {"t":"join","room_id":"...","from":"...","nickname":"..."}   成员请求加入
  {"t":"offer"/"answer","room_id":"...","from":"...","to":"...","code":"MH1...."}
  {"t":"bye","room_id":"...","from":"..."}
超过 CHUNK 字节的消息按 {"t":"chunk","id":..,"i":..,"n":..,"d":..} 分片。
"""
import json
import socket
import threading
import time
import uuid

GROUP = "239.255.77.78"
PORT = 45455
CHUNK = 1200
BEACON_EVERY = 3.0
ROOM_TTL = 12.0
MSG_TTL = 60.0

_lock = threading.RLock()
_sock = None
_seq = 0
_events = []          # 需要交给前端处理的信令(join/offer/answer)
_rooms = {}           # room_id -> {info, ts}
_watch_rooms = {}
_parts = {}           # 分片重组缓冲
_started = False
_error = ""


def _setup():
    global _sock, _error
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    try:
        s.bind(("", PORT))
    except OSError as e:
        _error = "组播端口被占用: %s" % e
        s.close()
        return None
    try:
        s.setsockopt(socket.IPPROTO_IP, socket.IP_ADD_MEMBERSHIP,
                     socket.inet_aton(GROUP) + socket.inet_aton("0.0.0.0"))
    except OSError as e:
        _error = "加入组播组失败: %s" % e
        s.close()
        return None
    s.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_TTL, 1)
    s.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_LOOP, 1)
    s.settimeout(0.5)
    return s


def _send_raw(obj):
    s = _sock
    if not s:
        return False
    raw = json.dumps(obj, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    try:
        if len(raw) <= CHUNK:
            s.sendto(raw, (GROUP, PORT))
        else:
            mid = uuid.uuid4().hex
            n = (len(raw) + CHUNK - 1) // CHUNK
            for i in range(n):
                part = {"t": "chunk", "id": mid, "i": i, "n": n,
                        "d": raw[i * CHUNK:(i + 1) * CHUNK].decode("utf-8", "ignore")}
                s.sendto(json.dumps(part, ensure_ascii=False).encode("utf-8"),
                         (GROUP, PORT))
        return True
    except OSError as e:
        global _error
        _error = str(e)
        return False


def _handle(msg, address=""):
    global _seq
    kind = msg.get("t")
    if kind == "watch-beacon":
        room_id, port = msg.get("roomId"), msg.get("port")
        if (isinstance(room_id, str) and 8 <= len(room_id) <= 32 and
                isinstance(port, int) and not isinstance(port, bool) and 1 <= port <= 65535 and address):
            with _lock:
                room_key = (address, port, room_id)
                if len(_watch_rooms) < 100 or room_key in _watch_rooms:
                    _watch_rooms[room_key] = {
                        "roomId": room_id, "name": str(msg.get("name") or "房主")[:32],
                        "title": str(msg.get("title") or "")[:100], "base": "http://%s:%d" % (address, port),
                        "seen": time.monotonic(),
                    }
        return
    if kind == "beacon":
        room = msg.get("room")
        if isinstance(room, dict) and room.get("room_id"):
            with _lock:
                _rooms[room["room_id"]] = {"info": room, "ts": time.time()}
        return
    if kind in ("join", "offer", "answer", "bye"):
        with _lock:
            _seq += 1
            msg["_seq"] = _seq
            _events.append(msg)
            if len(_events) > 200:
                del _events[:-200]
        if kind == "bye":
            with _lock:
                _rooms.pop(msg.get("room_id"), None)


def _reassemble(msg):
    mid = msg.get("id")
    total = int(msg.get("n") or 0)
    idx = int(msg.get("i") or 0)
    if not mid or total <= 0 or not 0 <= idx < total:
        return None
    with _lock:
        rec = _parts.setdefault(mid, {"n": total, "parts": {}, "ts": time.time()})
        rec["parts"][idx] = msg.get("d") or ""
        if len(rec["parts"]) < total:
            return None
        _parts.pop(mid, None)
        full = "".join(rec["parts"][i] for i in range(total))
    try:
        return json.loads(full)
    except ValueError:
        return None


def _loop():
    while True:
        try:
            data, sender = _sock.recvfrom(65535)
        except socket.timeout:
            continue
        except OSError:
            return
        try:
            msg = json.loads(data.decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            continue
        if not isinstance(msg, dict):
            continue
        if msg.get("t") == "chunk":
            msg = _reassemble(msg)
            if not msg:
                continue
        try:
            _handle(msg, sender[0])
        except Exception:
            continue


def start():
    global _sock, _started
    with _lock:
        if _started:
            return True
    s = _setup()
    if not s:
        return False
    with _lock:
        _sock = s
        _started = True
    threading.Thread(target=_loop, daemon=True).start()
    return True


def send(obj):
    if not _started:
        start()
    return _send_raw(obj)


def beacon(room):
    if not _started:
        start()
    return _send_raw({"t": "beacon", "room": room})


def watch_rooms():
    if not _started:
        start()
    now = time.monotonic()
    with _lock:
        for room_id, room in list(_watch_rooms.items()):
            if now - room["seen"] > ROOM_TTL:
                _watch_rooms.pop(room_id, None)
        return [{key: value for key, value in room.items() if key != "seen"}
                for room in _watch_rooms.values()]


def watch_beacon(room, interface):
    payload = json.dumps(dict(room, t="watch-beacon"), ensure_ascii=False).encode("utf-8")
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sender:
        sender.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_IF, socket.inet_aton(interface))
        sender.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_TTL, 1)
        sender.sendto(payload, (GROUP, PORT))


def events(since):
    if not _started:
        start()
    now = time.time()
    with _lock:
        for k, rec in list(_parts.items()):
            if now - rec["ts"] > MSG_TTL:
                _parts.pop(k, None)
        items = [m for m in _events if m.get("_seq", 0) > since]
        for k, rec in list(_rooms.items()):
            if now - rec["ts"] > ROOM_TTL:
                _rooms.pop(k, None)
        rooms = [dict(rec["info"], seen=round(now - rec["ts"], 1))
                 for rec in _rooms.values()]
        return {"ok": True, "seq": _seq, "events": items, "rooms": rooms,
                "error": _error}


def status():
    return {"started": _started, "error": _error, "group": GROUP, "port": PORT}
