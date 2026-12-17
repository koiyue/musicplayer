# -*- coding: utf-8 -*-
"""P2P 一起听: 权威房间状态与独立 LAN 监听."""
from http.server import BaseHTTPRequestHandler
from http.server import ThreadingHTTPServer
import base64
import copy
import hashlib
import hmac
import inspect
import ipaddress
import json
import os
import re
import secrets
import socket
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from sources.room import discovery
from sources.core.common import UA
from sources.validation.validators import _validate_queue
from sources.routes._core import S


# ---------- P2P 一起听: 权威房间状态 + 独立 LAN 监听 ----------
ROOM_MAX_MEMBERS = 3
ROOM_PORT_FIRST = 8797
ROOM_PORT_LAST = 8806
ROOM_GRANT_TTL = 600
ROOM_FIREWALL_HINT = ("若局域网设备无法连接，请在 Windows 防火墙中允许 Python 的专用网络入站连接，"
                      "或临时关闭防火墙；本程序不会自动修改防火墙规则。")
_ROOM_PROPOSAL_RE = re.compile(r"^[A-Za-z0-9_.-]{1,32}$")
_ROOM_RFC1918 = tuple(ipaddress.ip_network(x) for x in
                      ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16"))

_room_cond = threading.Condition(threading.RLock())
_room_state = None
_room_stopping = []
_room_beacon_started = False


def _room_beacon_info(room):
    with _room_cond:
        state = room.state if isinstance(room.state, dict) else {}
        song = state.get("song") if isinstance(state.get("song"), dict) else {}
        return {
            "room_id": room.room_id,
            "host_id": room.host_id,
            "epoch": room.epoch,
            "room_port": room.room_port,
            "fallback_urls": list(room.fallback_urls),
            "lan_available": bool(room.lan_available),
            "members": len(room.members),
            "max_members": room.max_members,
            "song": song.get("title") or "",
            "artist": song.get("artist") or "",
            "status": state.get("status") or "idle",
        }


def _room_beacon():
    """房主在线时每 3 秒广播房间 beacon, 供局域网内其他实例直接发现并加入."""
    while True:
        time.sleep(3.0)
        room = _room_state
        if room is None:
            continue
        try:
            discovery.beacon(_room_beacon_info(room))
        except Exception:
            continue


def _room_start_beacon():
    global _room_beacon_started
    if _room_beacon_started:
        return
    _room_beacon_started = True
    # 即使还没创建房间也先监听组播, 这样房主端能收到其他人的 join 请求
    discovery.start()
    threading.Thread(target=_room_beacon, daemon=True).start()


class RoomState:
    def __init__(self, epoch=1):
        self.room_id = secrets.token_urlsafe(12)
        self.host_id = secrets.token_urlsafe(9)
        self.epoch = epoch
        self.room_secret = secrets.token_bytes(32)
        self.max_members = ROOM_MAX_MEMBERS
        self.seq = 0
        self.rev = 0
        self.generation = 0
        self.transport = "http"
        self.state = {}
        self.members = []
        self.chat_tail = []
        self.events = []
        self.proposals = []
        self.proposal_seq = 0
        self.nonces = {}
        self.revoked_nonces = set()
        self.used_ops = {}
        self.rate = {}
        self.slots = []
        self.lan_ips = []
        self.lan_available = False
        self.firewall_hint = ROOM_FIREWALL_HINT
        self.room_port = 0
        self.bound_ips = ["127.0.0.1"]
        self.servers = []
        self.fallback_urls = []
        self.loopback_url = ""
        self.start_error = ""
        self.saved_at = 0.0


def _room_state_file():
    # 延迟读取 DATA_DIR, 避免模块加载时与 server 循环导入
    return os.path.join(S.DATA_DIR, "room.json")


def _room_save_locked(room, force=False):
    """把房间持久化到 data/room.json, 关闭应用后还能恢复同一个房间.

    只有纯进度更新走 2 秒节流; 切歌/播放状态变化必须立即落盘,
    否则刚切歌就退出会丢失当前歌曲。
    """
    now = time.time()
    if not force and now - room.saved_at < 2.0:
        return
    room.saved_at = now
    data = {
        "room_id": room.room_id,
        "host_id": room.host_id,
        "epoch": room.epoch,
        "secret": base64.b64encode(room.room_secret).decode("ascii"),
        "seq": room.seq,
        "rev": room.rev,
        "state": room.state,
        "members": room.members,
        "chat_tail": room.chat_tail[-50:],
        "slots": [{"slot": s["slot"], "member_id": s["member_id"]}
                  for s in room.slots],
        "saved_at": now,
    }
    try:
        os.makedirs(S.DATA_DIR, exist_ok=True)
        tmp = _room_state_file() + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False)
        os.replace(tmp, _room_state_file())
    except Exception:
        pass


def _room_drop_saved():
    try:
        os.remove(_room_state_file())
    except OSError:
        pass


def _room_restore_on_boot():
    """启动时恢复上次没解散的房间: 重新监听端口并广播, 成员可直接连回."""
    global _room_state
    with _room_cond:
        if _room_state is not None:
            return
        room = _room_restore_locked()
        if room is None:
            return
        _room_state = room
        _room_cond.notify_all()
    try:
        _room_save_locked(room, force=True)
        discovery.beacon(_room_beacon_info(room))
    except Exception:
        pass


def _room_refresh_slot(room, slot):
    """签发短期 HMAC grant; nonce 为一次性凭据, 轮换/重置后旧凭据立即撤销."""
    old = slot.get("nonce")
    if old:
        room.revoked_nonces.add(old)
        room.nonces.pop(old, None)
    nonce = secrets.token_urlsafe(12)
    exp = int(time.time()) + ROOM_GRANT_TTL
    payload = {"room_id": room.room_id, "member_id": slot["member_id"],
               "epoch": room.epoch, "scope": "member", "exp": exp,
               "nonce": nonce, "slot": slot["slot"]}
    raw = json.dumps(payload, sort_keys=True, separators=(",", ":"),
                     ensure_ascii=False).encode("utf-8")
    b64 = base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")
    sig = base64.urlsafe_b64encode(
        hmac.new(room.room_secret, b64.encode("ascii"), hashlib.sha256).digest()
    ).rstrip(b"=").decode("ascii")
    slot["grant"] = b64 + "." + sig
    slot["exp"] = exp
    slot["nonce"] = nonce
    room.nonces[nonce] = {"exp": exp, "member_id": slot["member_id"],
                          "epoch": room.epoch}


def _room_new_slots(room):
    room.slots = []
    for i in range(1, ROOM_MAX_MEMBERS + 1):
        slot = {"slot": i, "member_id": secrets.token_urlsafe(9),
                "grant": "", "exp": 0, "nonce": ""}
        room.slots.append(slot)
        _room_refresh_slot(room, slot)


class _RoomServer(ThreadingHTTPServer):
    allow_reuse_address = False
    daemon_threads = True

    def __init__(self, addr, bound_ips):
        self.room_bound_ips = tuple(bound_ips)
        super().__init__(addr, RoomHandler)


def _room_lan_ips():
    """默认路由探测 + 主机名解析, 排除无效地址, RFC1918 优先, 最多 3 个."""
    found = []
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            s.connect(("223.5.5.5", 80))
            found.append(s.getsockname()[0])
        finally:
            s.close()
    except Exception:
        pass
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None,
                                       socket.AF_INET, socket.SOCK_DGRAM):
            ip = info[4][0]
            if ip not in found:
                found.append(ip)
    except Exception:
        pass
    out = []
    for ip in found:
        try:
            a = ipaddress.IPv4Address(ip)
        except Exception:
            continue
        if (a.is_loopback or a.is_link_local or a.is_reserved or
                a.is_multicast or a.is_unspecified or ip in out):
            continue
        out.append(ip)
    out.sort(key=lambda ip: 0 if any(ipaddress.IPv4Address(ip) in n
                                     for n in _ROOM_RFC1918) else 1)
    usable = []
    for ip in out[:3]:
        try:
            t = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            try:
                t.bind((ip, 0))
            finally:
                t.close()
            usable.append(ip)
        except OSError:
            continue
    return usable[:3]


def _room_stop_servers(servers, port):
    """后台 shutdown + server_close, 不阻塞请求线程."""
    if not servers:
        return
    ev = threading.Event()
    with _room_cond:
        _room_stopping.append({"port": port, "event": ev})

    def _run():
        for httpd, _ in servers:
            try:
                httpd.shutdown()
            except Exception:
                pass
            try:
                httpd.server_close()
            except Exception:
                pass
        ev.set()
        with _room_cond:
            for d in list(_room_stopping):
                if d["event"] is ev:
                    _room_stopping.remove(d)

    threading.Thread(target=_run, daemon=True).start()


def _room_start_locked(room):
    lan = _room_lan_ips()
    room.lan_ips = lan
    room.lan_available = bool(lan)
    ips = ["127.0.0.1"] + [ip for ip in lan if ip != "127.0.0.1"]
    busy = {d["port"] for d in _room_stopping if not d["event"].is_set()}
    servers = []
    chosen = 0
    last = None
    for port in range(ROOM_PORT_FIRST, ROOM_PORT_LAST + 1):
        if port in busy:
            continue
        try:
            for ip in ips:
                servers.append([_RoomServer((ip, port), ips), None])
            chosen = port
            break
        except OSError as e:
            last = e
            for srv, _ in servers:
                try:
                    srv.server_close()
                except Exception:
                    pass
            servers = []
    if not chosen:
        room.start_error = str(last or "端口均被占用")
        return False
    room.room_port = chosen
    room.bound_ips = ips
    room.loopback_url = "http://127.0.0.1:%d" % chosen
    room.fallback_urls = (["http://%s:%d" % (ip, chosen) for ip in lan]
                          if lan else ["http://127.0.0.1:%d" % chosen])
    for item in servers:
        t = threading.Thread(target=item[0].serve_forever,
                             kwargs={"poll_interval": 0.2}, daemon=True)
        t.start()
        item[1] = t
    room.servers = [tuple(x) for x in servers]
    return True


def _room_restore_locked():
    """启动时恢复上次未解散的房间: 复用 room_id/密钥/播放状态, 端口重新监听.

    成员侧保存的邀请码里有 room_id 与 epoch, 只要房间没解散, 重新打开应用后仍能连上。
    """
    try:
        with open(_room_state_file(), "r", encoding="utf-8") as f:
            data = json.load(f)
    except Exception:
        return None
    if not isinstance(data, dict) or not data.get("room_id"):
        return None
    room = RoomState(epoch=int(data.get("epoch") or 1))
    try:
        room.room_id = str(data["room_id"])
        room.host_id = str(data.get("host_id") or room.host_id)
        room.room_secret = base64.b64decode(data.get("secret") or "") or room.room_secret
        room.seq = int(data.get("seq") or 0)
        room.rev = int(data.get("rev") or 0)
        room.state = data.get("state") if isinstance(data.get("state"), dict) else {}
        room.members = data.get("members") if isinstance(data.get("members"), list) else []
        room.chat_tail = data.get("chat_tail") if isinstance(data.get("chat_tail"), list) else []
    except Exception:
        return None
    # 席位 member_id 必须沿用, 否则已发出去的邀请码对不上
    room.slots = []
    saved = data.get("slots") if isinstance(data.get("slots"), list) else []
    for i in range(1, ROOM_MAX_MEMBERS + 1):
        old = next((s for s in saved if int(s.get("slot") or 0) == i), None)
        slot = {"slot": i,
                "member_id": str((old or {}).get("member_id") or secrets.token_urlsafe(9)),
                "grant": "", "exp": 0, "nonce": ""}
        room.slots.append(slot)
        _room_refresh_slot(room, slot)
    if not _room_start_locked(room):
        return None
    return room


def _room_status():
    """查询当前房间. 若磁盘上有未解散的房间但还没加载, 顺手恢复, 保证房主总能接管."""
    global _room_state
    with _room_cond:
        room = _room_state
        if room is None and os.path.exists(_room_state_file()):
            room = _room_restore_locked()
            if room is not None:
                _room_state = room
                _room_cond.notify_all()
                try:
                    discovery.beacon(_room_beacon_info(room))
                except Exception:
                    pass
        if room is None:
            return {"ok": True, "active": False, "saved": False}
        return {"ok": True, "active": True,
                "room_id": room.room_id, "host_id": room.host_id,
                "epoch": room.epoch, "seq": room.seq, "rev": room.rev,
                "state": copy.deepcopy(room.state),
                "members": copy.deepcopy(room.members),
                "chat_tail": copy.deepcopy(room.chat_tail[-50:]),
                "room_port": room.room_port, "loopback_url": room.loopback_url,
                "fallback_urls": list(room.fallback_urls),
                "lan_available": bool(room.lan_available),
                "max_members": room.max_members,
                "firewall_hint": room.firewall_hint}


def _room_local(reset):
    global _room_state
    with _room_cond:
        room = _room_state
        restored = False
        existing = room is not None
        if room is None:
            # reset=1 表示显式新建房间, 不复用磁盘上的旧房间
            room = None if reset else _room_restore_locked()
            if room is not None:
                _room_state = room
                restored = True
                existing = True
            else:
                room = RoomState(epoch=1)
                _room_state = room
                _room_new_slots(room)
                if not _room_start_locked(room):
                    _room_state = None
                    return {"ok": False, "error": "无法启动房间监听: " + room.start_error}
        elif reset:
            old_room = room
            room = RoomState(epoch=old_room.epoch + 1)
            room.room_port = old_room.room_port
            room.loopback_url = old_room.loopback_url
            room.bound_ips = old_room.bound_ips
            room.servers = old_room.servers
            room.lan_ips = old_room.lan_ips
            room.lan_available = old_room.lan_available
            room.fallback_urls = old_room.fallback_urls
            _room_state = room
            _room_new_slots(room)
            _room_cond.notify_all()
        now = int(time.time())
        for slot in room.slots:
            if slot["exp"] - now < 30:
                _room_refresh_slot(room, slot)
        _room_save_locked(room, force=True)
        _room_start_beacon()
        # 新建/恢复后立刻广播一次, 不必等下一个 3 秒周期
        try:
            discovery.beacon(_room_beacon_info(room))
        except Exception:
            pass
        return {"ok": True, "restored": restored or existing,
                "members": copy.deepcopy(room.members),
                "chat_tail": copy.deepcopy(room.chat_tail[-50:]),
                "seq": room.seq, "rev": room.rev,
                "room_id": room.room_id, "host_id": room.host_id,
                "epoch": room.epoch, "max_members": room.max_members,
                "room_port": room.room_port, "loopback_url": room.loopback_url,
                "fallback_urls": list(room.fallback_urls),
                "lan_available": bool(room.lan_available),
                "firewall_hint": room.firewall_hint,
                "slots": [{"slot": s["slot"], "member_id": s["member_id"],
                           "grant": s["grant"]} for s in room.slots]}


def _room_grant_slot(num):
    with _room_cond:
        room = _room_state
        if room is None:
            return {"ok": False, "error": "房间不存在"}
        slot = next((s for s in room.slots if s["slot"] == num), None)
        if not slot:
            return {"ok": False, "error": "slot 无效"}
        _room_refresh_slot(room, slot)
        return {"ok": True, "member_id": slot["member_id"],
                "grant": slot["grant"], "firewall_hint": room.firewall_hint}


def _room_proposal_view(p):
    return {"id": p["id"], "member_id": p["member_id"], "type": p["type"],
            "payload": copy.deepcopy(p["payload"]), "actor": p["actor"],
            "ts": p["ts"], "op_id": p["op_id"]}


def _room_proposals(since, wait):
    try:
        deadline = time.monotonic() + min(max(float(wait or 0), 0.0), 5.0)
    except (TypeError, ValueError):
        deadline = time.monotonic()
    with _room_cond:
        while True:
            room = _room_state
            if room is None:
                return {"ok": True, "proposals": [], "seq": 0}
            items = [_room_proposal_view(p) for p in room.proposals
                     if p["_seq"] > since]
            if items or time.monotonic() >= deadline:
                return {"ok": True, "proposals": items, "seq": room.proposal_seq}
            rem = deadline - time.monotonic()
            if rem > 0:
                _room_cond.wait(rem)


def _room_stale_check(room, state, ev_in, prev):
    """陈旧状态守卫: 返回 (song_rev, state_seq, anchor_wall_ms); 状态陈旧时返回 None."""
    try:
        cur_rev = int(prev.get("song_rev") or 0)
        cur_seq = int(prev.get("state_seq") or room.seq)
        cur_wall = int(prev.get("anchor_wall_ms") or 0)
        in_rev = int(state.get("song_rev") or ev_in.get("song_rev") or cur_rev)
        in_seq = int(state.get("state_seq") or ev_in.get("state_seq") or cur_seq)
        in_wall = int(state.get("anchor_wall_ms") or ev_in.get("anchor_wall_ms") or 0)
    except (TypeError, ValueError):
        cur_rev = cur_seq = cur_wall = 0
        in_rev, in_seq, in_wall = cur_rev, cur_seq, 0
    if in_rev < cur_rev or (in_rev == cur_rev and in_seq < cur_seq) or \
            (in_rev == cur_rev and in_seq == cur_seq and in_wall and cur_wall and in_wall < cur_wall):
        return None
    return in_rev, in_seq, in_wall


def _room_apply_anchor(room, prev, state, ev_in, members, chat, gen, transport):
    """心跳 anchor: 只刷新同一歌曲版本的权威快照, 不增加事件序号 (调用方已持有 _room_cond)."""
    # 心跳只刷新同一歌曲版本的权威快照, 不增加事件序号。
    ev = copy.deepcopy(ev_in)
    ev["seq"] = room.seq
    ev["rev"] = room.rev
    ev["room_id"] = room.room_id
    ev.setdefault("v", 1)
    ev.setdefault("actor", room.host_id)
    ev.setdefault("ts", time.time())
    ev["transport"] = ev.get("transport") if ev.get("transport") in ("webrtc", "http") else transport
    room.state = state
    room.members = copy.deepcopy(members[:ROOM_MAX_MEMBERS + 1])
    room.chat_tail = copy.deepcopy(chat[-50:])
    room.generation = gen
    room.transport = transport
    # anchor 每 2 秒一次, 只在歌曲或状态发生变化时落盘
    changed = (state.get("song_key") != (prev.get("song_key") if isinstance(prev, dict) else None)
               or state.get("status") != (prev.get("status") if isinstance(prev, dict) else None))
    _room_save_locked(room, force=changed)
    _room_cond.notify_all()
    return {"ok": True, "event": ev, "seq": room.seq, "rev": room.rev}


def _room_commit(body):
    ev_in, state_in = body.get("event"), body.get("state")
    if not isinstance(ev_in, dict) or not isinstance(state_in, dict):
        return {"ok": False, "error": "请求体无效"}
    q, fq = state_in.get("queue") or [], state_in.get("feedQueue") or []
    if not isinstance(q, list) or not isinstance(fq, list):
        return {"ok": False, "error": "queue 无效"}
    err = _validate_queue({"songs": q, "index": -1})
    if err:
        return {"ok": False, "error": "queue 数据无效: " + err}
    err = _validate_queue({"songs": fq, "index": -1})
    if err:
        return {"ok": False, "error": "feedQueue 数据无效: " + err}
    state = copy.deepcopy(state_in)
    song = state.get("song")
    if (isinstance(song, dict) and song.get("source") and
            song.get("id") is not None and not state.get("song_key")):
        try:
            state["song_key"] = S._song_identity(song.get("source"),
                                               str(song.get("id")),
                                               song.get("extra"))
        except Exception:
            pass
    members = body.get("members") if isinstance(body.get("members"), list) else []
    chat = body.get("chat_tail") if isinstance(body.get("chat_tail"), list) else []
    try:
        gen = int(body.get("generation") or 0)
    except (TypeError, ValueError):
        gen = 0
    transport = body.get("transport") if body.get("transport") in ("webrtc", "http") else "http"
    with _room_cond:
        room = _room_state
        if room is None:
            return {"ok": False, "error": "房间不存在"}
        # 陈旧状态守卫: 旧歌曲版本、旧状态序号或旧墙钟锚点不得覆盖权威状态。
        prev = room.state if isinstance(room.state, dict) else {}
        guard = _room_stale_check(room, state, ev_in, prev)
        if guard is None:
            return {"ok": False, "error": "陈旧状态已丢弃"}
        in_rev, in_seq, in_wall = guard
        state["song_rev"] = in_rev
        state["state_seq"] = in_seq
        state["anchor_wall_ms"] = in_wall or int(time.time() * 1000)
        state.setdefault("server_time_ms", int(time.time() * 1000))
        ev_in["song_key"] = state.get("song_key") or ev_in.get("song_key") or ""
        ev_in["song_rev"] = in_rev
        ev_in["state_seq"] = in_seq
        ev_in["status"] = state.get("status") or ev_in.get("status") or "playing"
        ev_in["anchor_wall_ms"] = state["anchor_wall_ms"]
        ev_in["server_time_ms"] = state["server_time_ms"]
        try:
            want = int(ev_in.get("seq") or 0)
        except (TypeError, ValueError):
            want = 0
        if ev_in.get("type") == "anchor":
            return _room_apply_anchor(room, prev, state, ev_in, members, chat, gen, transport)
        seq = max(want, room.seq + 1)
        ev = copy.deepcopy(ev_in)
        ev["seq"] = seq
        ev["rev"] = seq
        ev["room_id"] = room.room_id
        ev.setdefault("v", 1)
        ev.setdefault("type", "commit")
        ev.setdefault("actor", "host")
        ev.setdefault("ts", time.time())
        ev["transport"] = ev.get("transport") if ev.get("transport") in ("webrtc", "http") else transport
        room.events.append(ev)
        if len(room.events) > 500:
            del room.events[:-500]
        room.seq = room.rev = seq
        room.state = state
        room.members = copy.deepcopy(members[:ROOM_MAX_MEMBERS + 1])
        room.chat_tail = copy.deepcopy(chat[-50:])
        room.generation = gen
        room.transport = transport
        # 正常 commit(切歌/播放/暂停/拖动)立即落盘
        _room_save_locked(room, force=True)
        _room_cond.notify_all()
    return {"ok": True, "event": ev, "seq": seq, "rev": seq}


def _room_debug_state():
    with _room_cond:
        room = _room_state
        if room is None:
            return {"ok": True, "active": False, "events": [], "seq": 0, "rev": 0}
        return {"ok": True, "active": True, "room_id": room.room_id,
                "host_id": room.host_id, "epoch": room.epoch,
                "seq": room.seq, "rev": room.rev,
                "generation": room.generation, "transport": room.transport,
                "state": copy.deepcopy(room.state),
                "members": copy.deepcopy(room.members),
                "chat_tail": copy.deepcopy(room.chat_tail),
                "events": copy.deepcopy(room.events[-100:]),
                "event_count": len(room.events),
                "proposal_count": len(room.proposals),
                "room_port": room.room_port,
                "lan_available": room.lan_available,
                "server_time": time.time()}


def _room_close():
    global _room_state
    with _room_cond:
        room = _room_state
        _room_state = None
        if room is not None:
            _room_cond.notify_all()
            _room_stop_servers(room.servers, room.room_port)
    # 解散后删除持久化文件, 下次启动不会恢复这个房间
    _room_drop_saved()
    return {"ok": True}


def _room_verify_locked(room, token):
    try:
        b64, sig = (token or "").split(".", 1)
        want = hmac.new(room.room_secret, b64.encode("ascii"), hashlib.sha256).digest()
        got = base64.urlsafe_b64decode(sig + "=" * (-len(sig) % 4))
        if not hmac.compare_digest(want, got):
            return None
        p = json.loads(base64.urlsafe_b64decode(
            b64 + "=" * (-len(b64) % 4)).decode("utf-8"))
    except Exception:
        return None
    if not isinstance(p, dict):
        return None
    if p.get("room_id") != room.room_id or p.get("epoch") != room.epoch:
        return None
    if p.get("scope") not in ("member", "guest"):
        return None
    try:
        exp = int(p.get("exp") or 0)
    except (TypeError, ValueError):
        return None
    if exp <= int(time.time()):
        return None
    nonce = p.get("nonce")
    if not isinstance(nonce, str) or not nonce or nonce in room.revoked_nonces:
        return None
    rec = room.nonces.get(nonce)
    if (not rec or rec["exp"] != exp or rec["epoch"] != room.epoch or
            rec["member_id"] != p.get("member_id")):
        return None
    return p


def _room_auth(token):
    with _room_cond:
        room = _room_state
        if room is None:
            return None
        p = _room_verify_locked(room, token)
        if not p:
            return None
        return room, p


def _room_replay_locked(room, p, key):
    """nonce + 操作键的一次性防重放; 只针对写请求."""
    now = time.time()
    for k, v in list(room.used_ops.items()):
        if v <= now:
            del room.used_ops[k]
    k = (p["nonce"],) + tuple(key)
    if k in room.used_ops:
        return False
    room.used_ops[k] = now + 60
    return True


def _room_append_proposal(room, p, body, typ, payload):
    now = time.time()
    times = [t for t in room.rate.get(p["member_id"], []) if now - t < 60]
    if len(times) >= 20:
        return False, "请求过于频繁"
    times.append(now)
    room.rate[p["member_id"]] = times
    room.proposal_seq += 1
    room.proposals.append({
        "id": secrets.token_urlsafe(9), "member_id": p["member_id"],
        "type": typ, "payload": copy.deepcopy(payload),
        "actor": body.get("actor"), "ts": body.get("ts"),
        "op_id": body.get("op_id"), "_seq": room.proposal_seq})
    if len(room.proposals) > 200:
        del room.proposals[:-200]
    _room_cond.notify_all()
    return True, None


class RoomHandler(BaseHTTPRequestHandler):
    """独立 LAN 房间接口: 仅 /room/*, 不复用主服务令牌与路由."""
    protocol_version = "HTTP/1.1"
    server_version = "MusicHubRoom/1.0"
    sys_version = ""

    def log_message(self, *a):
        pass

    def _host_ok(self):
        host = (self.headers.get("Host") or "").strip().lower()
        port = self.server.server_address[1]
        allowed = {"127.0.0.1:%d" % port, "localhost:%d" % port}
        for ip in getattr(self.server, "room_bound_ips", ()):
            allowed.add(("%s:%d" % (ip, port)).lower())
        return host in allowed

    def _origin_ok(self, origin):
        o = origin.strip().rstrip("/")
        if re.match(r"^http://(?:127\.0\.0\.1|localhost):\d+$", o, re.I):
            return True
        port = self.server.server_address[1]
        for ip in getattr(self.server, "room_bound_ips", ("127.0.0.1",)):
            if o.lower() == ("http://%s:%d" % (ip, port)).lower():
                return True
        return False

    def _cors(self):
        h = {}
        origin = self.headers.get("Origin")
        if not origin or not self._origin_ok(origin):
            return h
        h["Access-Control-Allow-Origin"] = origin
        h["Vary"] = "Origin"
        h["Access-Control-Allow-Headers"] = "X-Room-Grant, Content-Type"
        h["Access-Control-Allow-Methods"] = "GET, POST, OPTIONS"
        if (self.headers.get("Access-Control-Request-Private-Network") or
                "").strip().lower() == "true":
            h["Access-Control-Allow-Private-Network"] = "true"
        return h

    def _common(self):
        h = {"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"}
        h.update(self._cors())
        return h

    def _send(self, code, body, ctype="application/json; charset=utf-8", extra=None):
        if isinstance(body, (dict, list)):
            body = json.dumps(body, ensure_ascii=False).encode("utf-8")
        elif isinstance(body, str):
            body = body.encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", ctype or "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        for k, v in self._common().items():
            self.send_header(k, v)
        self.end_headers()
        if body:
            try:
                self.wfile.write(body)
            except (BrokenPipeError, ConnectionResetError,
                    ConnectionAbortedError, OSError):
                pass

    def _begin_stream(self, code, ctype, extra, length=None):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        for k, v in self._common().items():
            self.send_header(k, v)
        if length is not None:
            self.send_header("Content-Length", str(length))
        else:
            self.send_header("Connection", "close")
            self.close_connection = True
        self.end_headers()

    def _grant_token(self, qs):
        return (qs.get("grant") or [""])[0] or self.headers.get("X-Room-Grant") or ""

    def do_OPTIONS(self):
        if not self._host_ok():
            return self._send(403, {"ok": False, "error": "forbidden"})
        path = urllib.parse.urlparse(self.path).path
        if not path.startswith("/room/"):
            return self._send(403, {"ok": False, "error": "forbidden"})
        return self._send(204, b"", ctype=None)

    def do_GET(self):
        if not self._host_ok():
            return self._send(403, {"ok": False, "error": "forbidden"})
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path
        qs = urllib.parse.parse_qs(parsed.query)
        g = lambda k, d="": (qs.get(k) or [d])[0]
        if path == "/room/":
            with _room_cond:
                rid = _room_state.room_id if _room_state else "-"
            return self._send(200, "ok\nroom_id: %s\n" % rid,
                              "text/plain; charset=utf-8")
        if not path.startswith("/room/"):
            return self._send(404, {"ok": False, "error": "not found"})
        auth = _room_auth(self._grant_token(qs))
        if not auth:
            return self._send(403, {"ok": False, "error": "grant 无效或已过期"})
        room, p = auth
        with _room_cond:
            if room is not _room_state:
                return self._send(403, {"ok": False, "error": "房间已重置"})
        if path == "/room/ping":
            return self._send(200, {"ok": True, "room_id": room.room_id,
                                    "member_id": p["member_id"],
                                    "epoch": room.epoch,
                                    "server_time": time.time(),
                                    "transport": "http"})
        if path == "/room/state":
            with _room_cond:
                if room is not _room_state:
                    return self._send(403, {"ok": False, "error": "房间已重置"})
                out = {"ok": True, "room_id": room.room_id,
                       "state": copy.deepcopy(room.state),
                       "members": copy.deepcopy(room.members),
                       "chat_tail": copy.deepcopy(room.chat_tail),
                       "seq": room.seq, "rev": room.rev,
                       "transport": room.transport,
                       "generation": room.generation,
                       "server_time": time.time()}
            return self._send(200 if out.get("ok") else 403, out)
        if path == "/room/events":
            try:
                since = int(g("since", "0") or 0)
            except ValueError:
                since = 0
            try:
                wait = min(max(float(g("wait", "0") or 0), 0.0), 5.0)
            except ValueError:
                wait = 0.0
            deadline = time.monotonic() + wait
            with _room_cond:
                while True:
                    if room is not _room_state:
                        return self._send(403, {"ok": False, "error": "房间已重置"})
                    evs = [e for e in room.events if (e.get("seq") or 0) > since]
                    if evs or time.monotonic() >= deadline:
                        out = {"ok": True, "events": copy.deepcopy(evs),
                               "seq": room.seq, "rev": room.rev,
                               "state": copy.deepcopy(room.state),
                               "members": copy.deepcopy(room.members),
                               "chat_tail": copy.deepcopy(room.chat_tail),
                               "server_time": time.time()}
                        break
                    rem = deadline - time.monotonic()
                    if rem > 0:
                        _room_cond.wait(rem)
            return self._send(200, out)
        if path == "/room/stream":
            return self._room_stream(g("kind"), room)
        return self._send(404, {"ok": False, "error": "not found"})

    def do_POST(self):
        if not self._host_ok():
            return self._send(403, {"ok": False, "error": "forbidden"})
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path
        qs = urllib.parse.parse_qs(parsed.query)
        if path not in ("/room/propose", "/room/chat"):
            return self._send(404, {"ok": False, "error": "not found"})
        raw = b""
        try:
            n = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            n = 0
        if n <= 0 or n > 4096:
            self.close_connection = True
            return self._send(413, {"ok": False, "error": "请求体无效或过大"})
        raw = self.rfile.read(n)
        try:
            body = json.loads(raw.decode("utf-8"))
        except Exception:
            return self._send(400, {"ok": False, "error": "请求体无效"})
        if not isinstance(body, dict):
            return self._send(400, {"ok": False, "error": "请求体无效"})
        auth = _room_auth(self._grant_token(qs))
        if not auth:
            return self._send(403, {"ok": False, "error": "grant 无效或已过期"})
        room, p = auth
        if body.get("member_id") != p["member_id"]:
            return self._send(403, {"ok": False, "error": "member_id 不匹配"})
        if path == "/room/chat":
            typ = "chat"
            text = str(body.get("text") or "")[:200]
            payload = {"text": text,
                       "nickname": str(body.get("nickname") or "")[:40]}
        else:
            typ = body.get("type")
            payload = body.get("payload")
            if not isinstance(typ, str) or not _ROOM_PROPOSAL_RE.match(typ):
                return self._send(400, {"ok": False, "error": "type 无效"})
            if not isinstance(payload, dict):
                return self._send(400, {"ok": False, "error": "payload 无效"})
            try:
                if len(json.dumps(payload, ensure_ascii=False)) > 2048:
                    return self._send(400, {"ok": False, "error": "payload 过大"})
            except (TypeError, ValueError):
                return self._send(400, {"ok": False, "error": "payload 无效"})
        op_id = str(body.get("op_id") or "")[:80]
        replay = ("POST", path, op_id or hashlib.sha256(raw).hexdigest())
        with _room_cond:
            if room is not _room_state:
                return self._send(403, {"ok": False, "error": "房间已重置"})
            if not _room_replay_locked(room, p, replay):
                return self._send(409, {"ok": False, "error": "重复请求"})
            ok, err = _room_append_proposal(room, p, body, typ, payload)
        if not ok:
            return self._send(429, {"ok": False, "error": err})
        return self._send(200, {"ok": True})

    def _room_local_file(self, name):
        fname = os.path.basename(name or "")
        fp = os.path.join(S.DL_DIR, fname)
        root = os.path.realpath(S.DL_DIR)
        real = os.path.realpath(fp)
        if (not fname or not real.startswith(root + os.sep) or
                not os.path.isfile(real)):
            return self._send(404, {"ok": False, "error": "not found"})
        size = os.path.getsize(real)
        rng = self.headers.get("Range")
        start, end, code = 0, size - 1, 200
        bad = False
        if rng:
            m = re.match(r"^bytes=(\d*)-(\d*)$", rng)
            if m and (m.group(1) or m.group(2)):
                if m.group(1):
                    start = int(m.group(1))
                    end = min(int(m.group(2)), size - 1) if m.group(2) else size - 1
                else:
                    suffix = int(m.group(2))
                    if suffix <= 0:
                        bad = True
                    else:
                        start, end = max(0, size - suffix), size - 1
                code = 206
        if bad or start > end or start >= size:
            return self._send(416, {"ok": False, "error": "range not satisfiable"},
                              extra={"Content-Range": "bytes */%d" % size})
        ext = os.path.splitext(fname)[1].lower()
        ctype = S.AUDIO_TYPES.get(ext, "application/octet-stream")
        extra = {"Accept-Ranges": "bytes"}
        if code == 206:
            extra["Content-Range"] = "bytes %d-%d/%d" % (start, end, size)
        self._begin_stream(code, ctype, extra, length=end - start + 1)
        try:
            with open(real, "rb") as f:
                f.seek(start)
                remain = end - start + 1
                while remain > 0:
                    chunk = f.read(min(64 * 1024, remain))
                    if not chunk:
                        break
                    remain -= len(chunk)
                    self.wfile.write(chunk)
        except (BrokenPipeError, ConnectionResetError,
                ConnectionAbortedError, OSError):
            pass

    def _room_stream(self, kind, room):
        if kind not in ("audio", "video"):
            return self._send(400, {"ok": False, "error": "kind 无效"})
        with _room_cond:
            if room is not _room_state:
                return self._send(403, {"ok": False, "error": "房间已重置"})
            state = copy.deepcopy(room.state)
        song = state.get("song") if isinstance(state, dict) else None
        if not isinstance(song, dict) or not song.get("source") or song.get("id") is None:
            return self._send(502, {"ok": False, "error": "当前无歌曲"})
        source = song.get("source")
        if source == "local":
            return self._room_local_file(song.get("file") or song.get("id"))
        src = S.SRC.get(source)
        if not src:
            return self._send(502, {"ok": False, "error": "未知音源"})
        s = {"id": str(song.get("id")), "extra": song.get("extra") or {}}
        try:
            qn = int(state.get("qn") or 16)
        except (TypeError, ValueError):
            qn = 16
        try:
            if kind == "video" and hasattr(src, "get_video"):
                args = inspect.signature(src.get_video).parameters
                if "room" in args:
                    info = src.get_video(s, qn=qn, room=True)
                else:
                    info = src.get_video(s, qn=qn)
            else:
                info = S._call_get_stream(src, s)
        except Exception as e:
            return self._send(502, {"ok": False, "error": "取流失败: %s" % e})
        if (not isinstance(info, dict) or info.get("error") or
                not info.get("url")):
            err = info.get("error") if isinstance(info, dict) else "无可用流"
            return self._send(502, {"ok": False,
                                    "error": str(err or "无可用流")})
        url = info["url"]
        segs = [u for u in (info.get("segments") or []) if u and u != url]
        headers = dict(info.get("headers") or {})
        headers.setdefault("User-Agent", UA)
        for u in [url] + segs:
            if urllib.parse.urlparse(u).scheme not in ("http", "https"):
                return self._send(502, {"ok": False, "error": "上游地址无效"})
        rng = self.headers.get("Range")
        m = re.match(r"bytes=(\d+)-", rng or "")
        multi = bool(segs) and (not rng or (m and int(m.group(1)) == 0))
        if rng and not multi:
            headers["Range"] = rng if rng.lower().startswith("bytes=") else "bytes=" + rng.strip()
        try:
            resp = urllib.request.urlopen(
                urllib.request.Request(url, headers=headers), timeout=20)
        except urllib.error.HTTPError as e:
            if e.code == 416:
                cr = e.headers.get("Content-Range") if e.headers else None
                return self._send(416, {"ok": False, "error": "range not satisfiable"},
                                  extra={"Content-Range": cr or "bytes */0"})
            return self._send(502, {"ok": False, "error": "上游取流失败: %s" % e})
        except Exception as e:
            return self._send(502, {"ok": False, "error": "上游取流失败: %s" % e})
        self._room_begin_stream(kind, resp, multi)

        if not self._room_pump(resp):
            return
        if multi:
            seg_headers = dict(headers)
            seg_headers.pop("Range", None)
            for u in segs:
                try:
                    r2 = urllib.request.urlopen(
                        urllib.request.Request(u, headers=seg_headers), timeout=20)
                except Exception:
                    break
                if not self._room_pump(r2):
                    break

    def _room_begin_stream(self, kind, resp, multi):
        """根据上游响应与是否多分片拼接, 写出本地响应头."""
        code = 200 if multi else resp.getcode()
        default_type = "video/mp4" if kind == "video" else "audio/mpeg"
        ctype = (resp.headers.get("Content-Type") or default_type).split(";")[0].strip()
        extra = {}
        if multi:
            extra["Accept-Ranges"] = "none"
            length = None
        else:
            extra["Accept-Ranges"] = resp.headers.get("Accept-Ranges") or "bytes"
            for k in ("Content-Range", "Content-Encoding"):
                v = resp.headers.get(k)
                if v:
                    extra[k] = v
            try:
                length = int(resp.headers.get("Content-Length"))
            except (TypeError, ValueError):
                length = None
        self._begin_stream(code, ctype, extra, length=length)

    def _room_pump(self, r):
        """把上游响应按 64KB 写给客户端; 客户端断开返回 False."""
        try:
            while True:
                chunk = r.read(64 * 1024)
                if not chunk:
                    return True
                self.wfile.write(chunk)
        except (BrokenPipeError, ConnectionResetError,
                ConnectionAbortedError, OSError):
            return False
        finally:
            try:
                r.close()
            except Exception:
                pass
