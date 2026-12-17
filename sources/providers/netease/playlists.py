# -*- coding: utf-8 -*-
"""网易云歌单管理: 列表、创建、重命名、删除、增删歌曲."""
import json
import urllib.parse

from .account import CookieParser

_OK = (200, 201)


class NeteasePlaylistManager:
    def __init__(self, account, client):
        self._account = account
        self._client = client

    def _authed(self, path, payload):
        ck = self._account.cookie_str()
        if not ck:
            return {"error": "请先登录网易云音乐"}
        if "os=" not in ck:
            ck = ck + "; os=pc"
        if "appver=" not in ck:
            ck = ck + "; appver=2.9.7"
        csrf = CookieParser.session_value(ck, "__csrf")
        body = dict(payload or {})
        if csrf:
            body["csrf_token"] = csrf
        full_path = path + ("?csrf_token=" + urllib.parse.quote(csrf) if csrf and "?" not in path else "")
        j, _ = self._client.weapi_post(full_path, body, ck)
        return j if isinstance(j, dict) else {"error": "响应格式异常"}

    @staticmethod
    def _fail(j, default):
        return {"error": str(j.get("message") or j.get("msg") or (default % j.get("code")))}

    def list_mine(self):
        ck = self._account.cookie_str()
        if not ck:
            return {"error": "未登录"}
        uid = self._account.get_uid(self._client, ck)
        if not uid:
            return {"error": "获取账号信息失败, cookie 可能已失效, 请重新登录"}
        j = self._client.get("https://music.163.com/api/user/playlist?uid=%s&limit=1000&offset=0" % uid,
                             cookie=ck)
        if j.get("code") not in _OK and not j.get("playlist"):
            return {"error": "获取歌单失败: " + str(j.get("msg") or j.get("code"))}
        out = []
        for p in j.get("playlist") or []:
            creator_uid = str((p.get("creator") or {}).get("userId") or "")
            subscribed = bool(p.get("subscribed")) or (bool(creator_uid) and creator_uid != str(uid))
            special_type = int(p.get("specialType") or 0)
            out.append({
                "id": p.get("id"),
                "name": p.get("name"),
                "cover": p.get("coverImgUrl"),
                "count": p.get("trackCount"),
                "editable": not subscribed,
                "subscribed": subscribed,
                "isLike": special_type == 5,
                "specialType": special_type,
            })
        return {"playlists": out}

    def create(self, name, privacy=0):
        name = str(name or "").strip()[:40]
        if not name:
            return {"error": "歌单名称不能为空"}
        j = self._authed("/weapi/playlist/create", {
            "name": name, "privacy": "10" if privacy else "0", "type": "NORMAL"})
        if j.get("error"):
            return j
        if j.get("code") not in _OK:
            return self._fail(j, "创建歌单失败: %s")
        pl = j.get("playlist") or {}
        return {"ok": True, "id": pl.get("id") or j.get("id"), "name": pl.get("name") or name}

    def rename(self, pid, name):
        pid = str(pid or "").strip()
        name = str(name or "").strip()[:40]
        if not pid or not name:
            return {"error": "歌单 ID 或名称不能为空"}
        j = self._authed("/weapi/playlist/update/name", {"id": pid, "name": name})
        if j.get("error"):
            return j
        if j.get("code") not in _OK:
            return self._fail(j, "重命名失败: %s")
        return {"ok": True, "id": pid, "name": name}

    def delete(self, pid, subscribed=False):
        pid = str(pid or "").strip()
        if not pid:
            return {"error": "歌单 ID 无效"}
        if subscribed:
            j = self._authed("/weapi/playlist/unsubscribe", {"id": pid})
        else:
            j = self._authed("/weapi/playlist/remove", {"ids": "[%s]" % pid})
        if j.get("error"):
            return j
        if j.get("code") not in _OK:
            return self._fail(j, "删除歌单失败: %s")
        return {"ok": True}

    def _manipulate(self, op, pid, song_id):
        pid = str(pid or "").strip()
        sid = str(song_id or "").strip()
        if not pid or not sid:
            return None, {"error": "参数不完整"}
        j = self._authed("/weapi/playlist/manipulate/tracks", {
            "op": op, "pid": pid, "trackIds": json.dumps([sid]), "imme": "true"})
        return j, None

    def add_song(self, pid, song_id):
        j, err = self._manipulate("add", pid, song_id)
        if err:
            return err
        if j.get("error"):
            return j
        code = j.get("code")
        if code == 502:
            return {"ok": True, "existed": True}
        if code not in _OK:
            return self._fail(j, "添加歌曲失败: %s")
        return {"ok": True, "existed": False}

    def remove_song(self, pid, song_id):
        j, err = self._manipulate("del", pid, song_id)
        if err:
            return err
        if j.get("error"):
            return j
        if j.get("code") not in _OK:
            return self._fail(j, "移除歌曲失败: %s")
        return {"ok": True}
