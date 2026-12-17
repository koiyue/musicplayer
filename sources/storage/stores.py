# -*- coding: utf-8 -*-
"""队列、设置与歌单的本地持久化."""
import json
import os
import secrets
from sources.routes._core import S


def _song_identity(source, sid, extra):
    """歌曲唯一身份键. 必须与前端 JSON.stringify 口径一致:
    紧凑分隔符(默认分隔符是 ", " / ": ", 不显式指定就对不上)、非 ASCII 原样、键递归排序;
    %s 渲染 sid 等价于前端 String(id)(整数不带引号)."""
    return "%s:%s:%s" % (source, sid,
                         json.dumps(extra or {}, sort_keys=True, ensure_ascii=False,
                                    separators=(",", ":")))


def _load_queue():
    try:
        with open(S.QUEUE_FILE, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {"songs": [], "index": -1}


def _save_queue(obj):
    os.makedirs(S.DATA_DIR, exist_ok=True)
    tmp = S.QUEUE_FILE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False)
    os.replace(tmp, S.QUEUE_FILE)


def _load_settings():
    try:
        with open(S.SETTINGS_FILE, "r", encoding="utf-8") as f:
            d = json.load(f)
        if isinstance(d, dict):
            return d
    except Exception:
        pass
    return {}


def _save_settings(obj, merge=False):
    os.makedirs(S.DATA_DIR, exist_ok=True)
    with S._settings_lock:
        if merge:
            obj = dict(_load_settings(), **obj)
        tmp = S.SETTINGS_FILE + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(obj if isinstance(obj, dict) else {}, f, ensure_ascii=False)
        os.replace(tmp, S.SETTINGS_FILE)


def _watch_client_nickname(value=None):
    with S._settings_lock:
        try:
            with open(S.WATCH_PROFILE_FILE, encoding="utf-8") as profile:
                current = json.load(profile)
        except (FileNotFoundError, ValueError):
            current = ""
        if not isinstance(current, str) or len(current) > 20:
            current = ""
        if value is None:
            return current
        nickname = value or current or "用户-" + secrets.token_hex(2).upper()
        if nickname != current:
            os.makedirs(S.DATA_DIR, exist_ok=True)
            temporary = S.WATCH_PROFILE_FILE + ".tmp"
            with open(temporary, "w", encoding="utf-8") as profile:
                json.dump(nickname, profile)
            os.replace(temporary, S.WATCH_PROFILE_FILE)
        return nickname


def _load_pls():
    try:
        with open(S.PLAYLISTS_FILE, "r", encoding="utf-8") as f:
            d = json.load(f)
        if isinstance(d, dict) and isinstance(d.get("lists"), list):
            return d
    except Exception:
        pass
    return {"lists": []}


def _save_pls(obj):
    os.makedirs(S.DATA_DIR, exist_ok=True)
    tmp = S.PLAYLISTS_FILE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False)
    os.replace(tmp, S.PLAYLISTS_FILE)
