# -*- coding: utf-8 -*-
"""ZViewer 风格一起看: 状态同步与各端独立播放, 不集中转码/分发媒体."""
import copy
import hashlib
import hmac
import json
import math
import os
import re
import secrets
import threading
import time

from sources.providers.bilibili.emote import emote_image_url


SCHEMA = 1
MAX_SONGS = 100
EVENT_LIMIT = 300
HEARTBEAT_SECONDS = 2.0
HOST_RECONNECT_SECONDS = 20.0
HOST_OFFLINE_SECONDS = 45.0
MEMBER_OFFLINE_SECONDS = 60.0
MAX_IDLE_SESSIONS = 128
MAX_MEMBERS = 20
SAVE_INTERVAL = 2.0
SECRET_KEYS = ("headers", "cookie", "authorization", "sourceurl", "source_url",
               "audio_url", "video_url", "stream_url", "signed_url", "play_url", "playurl")


def public_song(song):
    """只共享资源描述; Cookie 和代理/上游请求头留在房主后端."""
    if not isinstance(song, dict):
        return None
    out = copy.deepcopy(song)
    for key in list(out):
        if key.lower() in SECRET_KEYS:
            out.pop(key, None)
    extra = out.get("extra")
    if isinstance(extra, dict):
        for key in list(extra):
            if key.lower() in SECRET_KEYS:
                extra.pop(key, None)
    return out


def public_state(state):
    out = copy.deepcopy(state)
    out["song"] = public_song(out.get("song"))
    out["queue"] = [public_song(song) for song in out.get("queue") or []]
    return out


def new_state():
    return {
        "song": None, "queue": [], "index": -1, "isPlaying": False,
        "currentTime": 0.0, "playbackRate": 1.0, "duration": 0.0,
        "currentQn": 127, "seq": 0, "mediaRevision": 0,
        "hostOnline": True, "hostStatus": "online", "hostBuffering": False,
        "seekRevision": 0, "updatedAt": 0,
        "allowMemberControl": True, "controlEpoch": 0,
    }


def advance(state, now_ms=None):
    out = public_state(state)
    now_ms = int(time.time() * 1000 if now_ms is None else now_ms)
    if (out.get("isPlaying") and not out.get("hostBuffering") and
            out.get("hostOnline", True) and out.get("hostStatus") != "reconnecting"):
        elapsed = min(10.0, max(0.0, (now_ms - int(out.get("updatedAt") or now_ms)) / 1000.0))
        out["currentTime"] = max(0.0, float(out.get("currentTime") or 0.0) +
                                 elapsed * float(out.get("playbackRate") or 1.0))
        duration = float(out.get("duration") or 0.0)
        if duration > 0:
            out["currentTime"] = min(duration, out["currentTime"])
    out["updatedAt"] = now_ms
    return out


class WatchService:
    def __init__(self, data_dir):
        self.path = os.path.join(data_dir, "watch.json")
        self.cond = threading.Condition(threading.RLock())
        self.room = None
        self.sessions = {}
        self.idle_sessions = {}
        self.host_id = ""
        self.offline_host_id = ""
        self.revoked = set()
        self.saved_at = 0.0
        self._restore()
        threading.Thread(target=self._heartbeat_loop, daemon=True).start()

    def _restore(self):
        try:
            with open(self.path, "r", encoding="utf-8") as f:
                data = json.load(f)
            if not isinstance(data, dict) or not data.get("roomId"):
                return
            self.room = {"roomId": str(data["roomId"]), "seq": int(data.get("seq") or 0),
                         "state": public_state(data.get("state") or new_state()), "events": [],
                         "memberLimit": int(data.get("memberLimit") or 0),
                         "passwordSalt": bytes.fromhex(data.get("passwordSalt", "")),
                         "passwordHash": bytes.fromhex(data.get("passwordHash", ""))}
            self.room["state"]["hostOnline"] = False
            self.room["state"]["hostStatus"] = "offline"
            self.room["state"]["isPlaying"] = False
            self.host_id = str(data.get("hostId") or "")
            self.offline_host_id = str(data.get("offlineHostId") or data.get("hostId") or "")
            self.host_id = ""
        except Exception:
            self.room = None

    def _save_locked(self, force=False):
        if not self.room:
            return
        now = time.time()
        if not force and now - self.saved_at < SAVE_INTERVAL:
            return
        self.saved_at = now
        data = {"schema": SCHEMA, "roomId": self.room["roomId"], "hostId": self.host_id,
                "offlineHostId": self.offline_host_id,
                "memberLimit": self.room["memberLimit"],
                "passwordSalt": self.room["passwordSalt"].hex(),
                "passwordHash": self.room["passwordHash"].hex(),
                "seq": self.room["seq"], "state": public_state(self.room["state"])}
        try:
            os.makedirs(os.path.dirname(self.path), exist_ok=True)
            tmp = self.path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(data, f, ensure_ascii=False)
            os.replace(tmp, self.path)
        except OSError:
            pass

    @staticmethod
    def _name(body):
        return str(body.get("nickname") or "观众").strip()[:20] or "观众"

    @staticmethod
    def _sid():
        return secrets.token_urlsafe(24)

    def _new_member(self, name, host=False):
        record = {"id": secrets.token_urlsafe(12), "name": name, "host": host}
        record["lastSync" if host else "lastSeen"] = time.monotonic()
        return record

    def _members_locked(self, sid):
        return {"memberLimit": self.room["memberLimit"], "members": [
            {"id": member["id"], "name": member["name"], "host": member["host"], "self": key == sid}
            for key, member in self.sessions.items()
        ]}

    SHARED_SOURCES = ("netease", "qq", "migu", "bilibili", "bilibili_live", "douyin", "douyu", "douyu_live")

    def _validate_song(self, song):
        if not isinstance(song, dict) or song.get("source") not in self.SHARED_SOURCES:
            return False
        sid = song.get("id")
        return not isinstance(sid, bool) and isinstance(sid, (str, int)) and 0 < len(str(sid)) <= 300

    def _validate_state(self, state):
        if not isinstance(state, dict) or not isinstance(state.get("queue"), list):
            return False
        if len(state["queue"]) > MAX_SONGS or any(not self._validate_song(s) for s in state["queue"]):
            return False
        if state.get("song") is not None and not self._validate_song(state["song"]):
            return False
        try:
            index = state.get("index")
            if isinstance(index, bool) or not isinstance(index, int) or not -1 <= index < len(state["queue"]):
                return False
            for key in ("currentTime", "duration", "playbackRate"):
                value = state.get(key)
                if isinstance(value, bool) or not isinstance(value, (int, float)):
                    return False
                if value < 0 or value != value or value == float("inf"):
                    return False
            if not 0.25 <= float(state["playbackRate"]) <= 4:
                return False
            if not isinstance(state.get("isPlaying"), bool):
                return False
        except (TypeError, ValueError):
            return False
        return True

    @staticmethod
    def _password_hash(password, salt):
        return hashlib.pbkdf2_hmac("sha256", password.encode("utf-8", errors="surrogatepass"), salt, 120_000)

    def create(self, body):
        room_code = body.get("roomCode", "")
        password = body.get("password", "")
        member_limit = body.get("memberLimit", 0)
        if type(member_limit) is not int or not 0 <= member_limit <= MAX_MEMBERS:
            return {"ok": False, "error": "人数上限须为 0–20 的整数"}
        if not isinstance(room_code, str) or (room_code and not re.fullmatch(r"[A-Za-z0-9_-]{8,32}", room_code)):
            return {"ok": False, "error": "房间码须为 8–32 位字母、数字、下划线或连字符"}
        if not isinstance(password, str) or len(password) > 64:
            return {"ok": False, "error": "房间密码最多 64 个字符"}
        salt = secrets.token_bytes(16) if password else b""
        password_hash = self._password_hash(password, salt) if salt else b""
        with self.cond:
            if self.room:
                self.revoked.update(self.sessions)
            self.room = {"roomId": room_code or secrets.token_urlsafe(8), "seq": 0,
                         "memberLimit": member_limit,
                         "passwordSalt": salt, "passwordHash": password_hash,
                         "state": new_state(), "events": []}
            self.sessions = {}
            self.idle_sessions.clear()
            self.revoked = set()
            sid = self._sid()
            self.host_id = sid
            self.offline_host_id = ""
            self.sessions[sid] = self._new_member(self._name(body) if body.get("nickname") else "房主", host=True)
            self._save_locked(force=True)
            return {"ok": True, "sessionId": sid, "roomId": self.room["roomId"],
                    "state": public_state(self.room["state"]),
                    **self._members_locked(sid)}

    def join(self, body):
        with self.cond:
            if not self.room:
                return {"ok": False, "error": "房主还没有创建一起看房间"}
            if body.get("roomId") and body["roomId"] != self.room["roomId"]:
                return {"ok": False, "error": "房间已更换，请刷新列表并确认房间码"}
            state = self._snapshot_locked()
            if not self.host_id:
                return {"ok": False, "error": "房间已关闭，请刷新列表"}
            if not state["hostOnline"]:
                return {"ok": False, "error": "房主连接已中断，请让房主打开播放器后再加入"}
            if self.room["passwordHash"]:
                password = body.get("password", "")
                if not isinstance(password, str) or not password or len(password) > 64:
                    return {"ok": False, "error": "请输入房间密码"}
                if not hmac.compare_digest(self._password_hash(password, self.room["passwordSalt"]),
                                           self.room["passwordHash"]):
                    return {"ok": False, "error": "房间密码错误"}
            self._expire_idle_locked()
            if len(self.sessions) >= (self.room["memberLimit"] or MAX_MEMBERS):
                return {"ok": False, "error": "房间已满"}
            sid = self._sid()
            self.sessions[sid] = self._new_member(self._name(body))
            self._event_locked("viewer-joined", {"name": self.sessions[sid]["name"]})
            return {"ok": True, "sessionId": sid, "roomId": self.room["roomId"],
                    "state": state, "seq": self.room["seq"],
                    **self._members_locked(sid)}

    def _expire_idle_locked(self):
        # 超时即释放在线名额。只在本次开房期间保留有限的恢复记录，不能直接控制或播放。
        now = time.monotonic()
        expired = [sid for sid, m in self.sessions.items()
                   if not m["host"] and now - m["lastSeen"] >= MEMBER_OFFLINE_SECONDS]
        for sid in expired:
            self.idle_sessions[sid] = self.sessions.pop(sid)
        while len(self.idle_sessions) > MAX_IDLE_SESSIONS:
            del self.idle_sessions[next(iter(self.idle_sessions))]
        if expired:
            self._event_locked("members-changed", {})

    def resume(self, sid, room_id):
        """仅在成员确认重连后调用。普通轮询（包括后台保活）不能恢复已离线的会话。"""
        with self.cond:
            if not self.room or room_id != self.room["roomId"] or not self.host_id:
                return {"ok": False, "code": "watch-session-ended", "error": "原房间已关闭或更换"}
            self._expire_idle_locked()
            member = self.sessions.get(sid) or self.idle_sessions.get(sid)
            if not member or member["host"] or sid in self.revoked:
                error = "你已被移出房间" if sid in self.revoked else "会话已结束，请重新加入"
                return {"ok": False, "code": "watch-session-ended", "error": error}
            state = self._snapshot_locked()
            if not state["hostOnline"]:
                return {"ok": False, "error": "房主已离线"}
            if sid in self.idle_sessions:
                if len(self.sessions) >= (self.room["memberLimit"] or MAX_MEMBERS):
                    return {"ok": False, "code": "watch-room-full", "error": "房间已满"}
                self.sessions[sid] = self.idle_sessions.pop(sid)
                self._event_locked("viewer-joined", {"name": member["name"]})
            member["lastSeen"] = time.monotonic()
            return {"ok": True, "sessionId": sid, "roomId": room_id, "state": state,
                    "seq": self.room["seq"], **self._members_locked(sid)}

    def reconnect_host(self, body):
        """持久化房主恢复控制权; 旧会话仍保留, 不能把控制权发给普通成员."""
        with self.cond:
            if not self.room or self.host_id or body.get("session") != self.offline_host_id:
                return {"ok": False, "error": "房主仍在线"}
            sid = self.offline_host_id or self._sid()
            self.host_id = sid
            self.offline_host_id = ""
            self.revoked.discard(sid)
            self.sessions[sid] = self._new_member(self._name(body), host=True)
            self.room["state"]["hostOnline"] = True
            self.room["state"]["hostStatus"] = "online"
            self._event_locked("sharer-ready", {})
            self._save_locked(force=True)
            return {"ok": True, "sessionId": sid, "roomId": self.room["roomId"], "state": self._snapshot_locked(),
                    "seq": self.room["seq"],
                    **self._members_locked(sid)}

    def _session_locked(self, sid, host=False):
        rec = self.sessions.get(sid or "")
        if not self.room or not rec or sid in self.revoked:
            return None
        if host and (not rec["host"] or sid != self.host_id):
            return None
        return rec

    def _snapshot_locked(self):
        state = advance(self.room["state"])
        host = self.sessions.get(self.host_id)
        elapsed = time.monotonic() - host["lastSync"] if host else float("inf")
        state["hostOnline"] = elapsed < HOST_OFFLINE_SECONDS
        if not state["hostOnline"]:
            state["hostStatus"] = "offline"
        elif elapsed >= HOST_RECONNECT_SECONDS:
            state["hostStatus"] = "reconnecting"
        else:
            state["hostStatus"] = "online"
        return state

    def discovery_info(self):
        with self.cond:
            host = self.sessions.get(self.host_id)
            if not host or not self._snapshot_locked()["hostOnline"]:
                return None
            song = self.room["state"].get("song") or {}
            return {"roomId": self.room["roomId"], "name": host["name"], "title": str(song.get("title") or "")[:100]}

    def _mark_host_sync(self, host, state):
        host["lastSync"] = time.monotonic()
        state["hostOnline"] = True
        state["hostStatus"] = "online"

    def _event_locked(self, typ, payload):
        self.room["seq"] += 1
        ev = {"seq": self.room["seq"], "type": typ, "payload": copy.deepcopy(payload),
              "serverTs": int(time.time() * 1000)}
        self.room["events"].append(ev)
        del self.room["events"][:-EVENT_LIMIT]
        self.cond.notify_all()
        return ev

    def set_state(self, sid, body):
        with self.cond:
            host = self._session_locked(sid, host=True)
            if not host:
                return {"ok": False, "error": "仅房主可以同步影片"}
            if not self._validate_state(body.get("state")):
                return {"ok": False, "error": "播放状态无效"}
            previous = self.room["state"]
            state = public_state(body["state"])
            try:
                state["mediaRevision"] = int(state.get("mediaRevision") or 0)
            except (TypeError, ValueError):
                return {"ok": False, "error": "媒体版本无效"}
            state["mediaRevision"] = max(state["mediaRevision"], int(previous.get("mediaRevision") or 0))
            if previous.get("song") != state.get("song") or previous.get("currentQn") != state.get("currentQn"):
                state["mediaRevision"] += 1
            # 服务端统一分配状态版本。前端并发 native 事件即使使用同一个本地
            # seq，也不能让换片/分P/清晰度状态互相覆盖。
            state["seq"] = int(previous.get("seq") or 0) + 1
            state["hostBuffering"] = state["isPlaying"] and bool(state.get("hostBuffering"))
            state["allowMemberControl"] = previous.get("allowMemberControl", True)
            state["controlEpoch"] = previous.get("controlEpoch", 0)
            state["seekRevision"] = int(previous.get("seekRevision") or 0) + (body.get("seek") is True)
            # clientTs 来自不可信的设备时钟，不能用于改变共享播放位置。
            # 权威基线就是房主在 play/seek/换片时给出的实际位置。
            state["updatedAt"] = int(time.time() * 1000)
            self._mark_host_sync(host, state)
            self.room["state"] = state
            self._event_locked("watch-together-state", {"state": state, "reason": "media"})
            self._save_locked(force=True)
            return {"ok": True, "seq": self.room["seq"], "state": public_state(state)}

    def control(self, sid, body):
        with self.cond:
            host = self._session_locked(sid, host=True)
            if not host:
                return {"ok": False, "error": "仅房主可以控制播放"}
            action = body.get("action")
            if action not in ("play", "pause", "seek", "rate"):
                return {"ok": False, "error": "控制动作无效"}
            state = advance(self.room["state"])
            # play/pause/rate 可以同时携带房主的真实采样位置，避免从几秒前的
            # 基线外推。seek 的 value 仍然是目标进度。
            if action in ("play", "pause", "rate") and body.get("position") is not None:
                try:
                    position = float(body.get("position"))
                except (TypeError, ValueError):
                    return {"ok": False, "error": "进度无效"}
                if position < 0 or position != position or position == float("inf"):
                    return {"ok": False, "error": "进度无效"}
                state["currentTime"] = position
            if action == "play":
                state["isPlaying"] = True
                state["hostBuffering"] = False
            elif action == "pause":
                state["isPlaying"] = False
                state["hostBuffering"] = False
            elif action == "seek":
                try:
                    value = float(body.get("value"))
                except (TypeError, ValueError):
                    return {"ok": False, "error": "进度无效"}
                if value < 0 or value != value or value == float("inf"):
                    return {"ok": False, "error": "进度无效"}
                state["currentTime"] = value
                state["seekRevision"] = int(state.get("seekRevision") or 0) + 1
            else:
                try:
                    value = float(body.get("value"))
                except (TypeError, ValueError):
                    return {"ok": False, "error": "倍速无效"}
                if not 0.25 <= value <= 4:
                    return {"ok": False, "error": "倍速无效"}
                state["playbackRate"] = value
            state["seq"] = int(state.get("seq") or 0) + 1
            state["updatedAt"] = int(time.time() * 1000)
            self._mark_host_sync(host, state)
            self.room["state"] = state
            # 离散控制也携带完整状态，接收端只应用一次，不另走本地事件补偿。
            self._event_locked("watch-together-state", {"state": state, "reason": action})
            self._save_locked(force=True)
            return {"ok": True, "state": public_state(state)}

    def chat(self, sid, text, image=None):
        with self.cond:
            rec = self._session_locked(sid)
            if not rec:
                return {"ok": False, "error": "观看会话无效"}
            text = str(text or "").strip()[:200]
            if not text:
                return {"ok": False, "error": "消息不能为空"}
            message = {"name": rec["name"], "text": text, "ts": int(time.time() * 1000)}
            if image is not None:
                image_url = emote_image_url(image)
                if not image_url:
                    return {"ok": False, "error": "表情图片地址无效"}
                message["image"] = image_url
            self._event_locked("chat", message)
            return {"ok": True}

    def can_control(self, sid):
        with self.cond:
            rec = self._session_locked(sid)
            return bool(rec and (rec["host"] or self.room["state"].get("allowMemberControl", True)))

    def permissions(self, sid, body):
        with self.cond:
            if not self._session_locked(sid, host=True):
                return {"ok": False, "error": "仅房主可以设置操作权限"}
            allowed = body.get("allowMemberControl")
            if not isinstance(allowed, bool):
                return {"ok": False, "error": "操作权限无效"}
            state = self.room["state"]
            if allowed != state.get("allowMemberControl", True):
                state["controlEpoch"] = int(state.get("controlEpoch") or 0) + 1
                state["allowMemberControl"] = allowed
                self._event_locked("watch-permissions", {})
                self._save_locked(force=True)
            return {"ok": True, "allowMemberControl": allowed, "controlEpoch": state.get("controlEpoch", 0)}

    def _membership_command_locked(self, sid, body):
        rec = self._session_locked(sid)
        if not rec:
            return {"ok": False, "error": "观看会话无效"}
        if body["action"] == "rename":
            name = body.get("nickname")
            if not isinstance(name, str) or not 1 <= len(name.strip()) <= 20:
                return {"ok": False, "error": "请输入 1–20 个字符的昵称"}
            if rec["name"] != name.strip():
                rec["name"] = name.strip()
                self._event_locked("members-changed", {})
        else:
            if sid != self.host_id:
                return {"ok": False, "error": "仅房主可移出成员"}
            target = next((key for pool in (self.sessions, self.idle_sessions) for key, member in pool.items()
                           if not member["host"] and member["id"] == body.get("memberId")), None)
            if not target:
                return {"ok": False, "error": "成员已离开或无法移出"}
            self.sessions.pop(target, None)
            self.idle_sessions.pop(target, None)
            if len(self.revoked) > 512:
                self.revoked.clear()
            self.revoked.add(target)
            self._event_locked("members-changed", {})
        return {"ok": True, **self._members_locked(sid)}

    def command(self, sid, body):
        with self.cond:
            action = body.get("action")
            if action in ("rename", "kick"):
                return self._membership_command_locked(sid, body)
            if not self.can_control(sid):
                return {"ok": False, "error": "房主已限制成员操作"}
            if not self._snapshot_locked()["hostOnline"]:
                return {"ok": False, "error": "房主已断开连接"}
            command = {"action": action, "controlEpoch": self.room["state"].get("controlEpoch", 0)}
            if action == "select":
                song = body.get("song")
                queue = body.get("queue")
                if (not self._validate_song(song) or not isinstance(queue, list) or
                        len(queue) > MAX_SONGS or any(not self._validate_song(item) for item in queue)):
                    return {"ok": False, "error": "媒体信息无效"}
                command.update(song=public_song(song), queue=[public_song(item) for item in queue])
            elif action in ("seek", "set_rate", "media_reload"):
                value = body.get("value")
                bounds = {"seek": (0, 864000), "set_rate": (0.25, 4), "media_reload": (1, 127)}
                minimum, maximum = bounds[action]
                if (isinstance(value, bool) or not isinstance(value, (int, float)) or
                        not minimum <= value <= maximum or not math.isfinite(value)):
                    return {"ok": False, "error": "操作值无效"}
                command["value"] = int(value) if action == "media_reload" else value
                if action in ("seek", "media_reload"):
                    revision = body.get("mediaRevision")
                    if revision != self.room["state"].get("mediaRevision", 0):
                        return {"ok": False, "error": "房间已切换媒体，请重试"}
            elif action not in ("play", "pause", "prev", "next"):
                return {"ok": False, "error": "不支持此播放操作"}
            self._event_locked("watch-command", command)
            return {"ok": True}

    def heartbeat(self, sid, body):
        with self.cond:
            host = self._session_locked(sid, host=True)
            if not host:
                return {"ok": False, "error": "房主会话无效"}
            state = self.room["state"]
            try:
                incoming_seq = int(body.get("seq") or 0)
                position = float(body.get("currentTime"))
                rate = float(body.get("playbackRate") or 1.0)
            except (TypeError, ValueError):
                return {"ok": False, "error": "心跳无效"}
            if incoming_seq != int(state.get("seq") or 0):
                return {"ok": True, "resync": True}
            if (position < 0 or position != position or position == float("inf") or not 0.25 <= rate <= 4 or
                    not isinstance(body.get("isPlaying"), bool)):
                return {"ok": False, "error": "心跳无效"}
            buffering = body["isPlaying"] and bool(body.get("hostBuffering"))
            changed = (buffering != state.get("hostBuffering", False) or
                       state.get("hostStatus") != "online")
            state.update({"currentTime": position,
                "hostBuffering": buffering,
                "updatedAt": int(time.time() * 1000)})
            self._mark_host_sync(host, state)
            if changed:
                self._event_locked("sync-heartbeat", {"source": "host"})
            self._save_locked()
            return {"ok": True}

    def status(self, sid, check=False):
        with self.cond:
            if not self._session_locked(sid):
                return {"ok": False, "error": "会话无效，请重新加入"}
            state = self._snapshot_locked()
            return {"ok": True, "state": state, "serverTs": int(time.time() * 1000),
                    "hostOnline": bool(state.get("hostOnline"))}

    def poll(self, sid, since, wait, keepalive=False):
        deadline = time.monotonic() + min(20.0, max(0.0, float(wait or 0)))
        with self.cond:
            self._expire_idle_locked()
            member = self._session_locked(sid)
            if member and not member["host"]:
                member["lastSeen"] = time.monotonic()
            elif member and keepalive:
                member["lastSync"] = time.monotonic()
            if member and keepalive:
                return {"ok": True}
            while True:
                if not self._session_locked(sid):
                    if sid in self.idle_sessions:
                        return {"ok": False, "code": "watch-session-expired", "error": "房间连接已超时"}
                    error = "你已被移出房间" if sid in self.revoked else "会话已结束，请重新加入"
                    return {"ok": False, "error": error, "code": "watch-session-ended"}
                oldest = self.room["events"][0]["seq"] if self.room["events"] else self.room["seq"]
                if since < oldest - 1:
                    return {"ok": True, "reset": True, "state": self._snapshot_locked(),
                            "seq": self.room["seq"], "events": [], **self._members_locked(sid)}
                events = [copy.deepcopy(e) for e in self.room["events"] if e["seq"] > since]
                if events or time.monotonic() >= deadline:
                    return {"ok": True, "events": events, "seq": self.room["seq"],
                            "state": self._snapshot_locked(), **self._members_locked(sid)}
                self.cond.wait(min(1.0, max(0.01, deadline - time.monotonic())))

    def leave(self, sid):
        with self.cond:
            self.idle_sessions.pop(sid, None)
            rec = self._session_locked(sid)
            if not rec:
                return {"ok": True}
            if rec["host"]:
                self.room["state"] = advance(self.room["state"])
                self.room["state"]["hostOnline"] = False
                self.room["state"]["hostStatus"] = "offline"
                self.room["state"]["isPlaying"] = False
                self.room["state"]["hostBuffering"] = False
                self.offline_host_id = sid
                self.host_id = ""
                self._event_locked("host-disconnected", {})
            else:
                self._event_locked("viewer-left", {"name": rec["name"]})
            self.sessions.pop(sid, None)
            self._save_locked(force=True)
            return {"ok": True}

    def flush_to_disk(self):
        """在内存回收前确保一起看房间状态及时落盘."""
        with self.cond:
            if self.room:
                self._save_locked(force=True)
            if len(self.revoked) > 512:
                self.revoked.clear()

    def media_grant(self, sid):
        """为已加入的成员签发短期媒体凭证; 不暴露房主 Cookie."""
        with self.cond:
            if not self._session_locked(sid):
                return {"ok": False, "error": "观看会话无效"}
            return {"ok": True, "mediaKey": self._sid()}

    def media_song(self, sid, source, song_id, cid=""):
        """媒体代理只能取当前共享列表中的资源, 不能变成任意源站代理."""
        with self.cond:
            if not self._session_locked(sid):
                return None
            state = self.room["state"]
            songs = list(state.get("queue") or [])
            if state.get("song"):
                songs.append(state["song"])
            for song in songs:
                if song.get("source") != source or str(song.get("id")) != str(song_id):
                    continue
                extra = song.get("extra") or {}
                if cid and str(extra.get("cid") or "") != str(cid):
                    continue
                return public_song(song)
            return None

    def media_key_ok(self, sid, key):
        with self.cond:
            rec = self._session_locked(sid)
            return bool(rec and key and len(key) <= 128)

    def _heartbeat_loop(self):
        while True:
            time.sleep(HEARTBEAT_SECONDS)
            with self.cond:
                if not self.room:
                    continue
                self._expire_idle_locked()
                projected = self._snapshot_locked()
                self._event_locked("sync-heartbeat", {"source": "server",
                    "hostOnline": projected["hostOnline"], "hostStatus": projected["hostStatus"]})
                self.room["state"] = projected
                self._save_locked()
