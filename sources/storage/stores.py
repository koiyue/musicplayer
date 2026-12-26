# -*- coding: utf-8 -*-
"""队列、设置与歌单的本地持久化."""
import json
import os
import secrets
import threading
import urllib.parse
from sources.routes._core import S


_pending_skin_lock = threading.Lock()
_pending_skin_file = ""


def _extract_skin_filename(skin_cfg):
    """从皮肤配置提取当前激活的本地皮肤文件名(未启用或非 /skin 路径返回空串)."""
    if not isinstance(skin_cfg, dict) or not skin_cfg.get("enabled"):
        return ""
    raw = str(skin_cfg.get("url") or "").strip()
    if not raw:
        data_val = str(skin_cfg.get("data") or "").strip()
        if data_val.startswith("/skin"):
            raw = data_val
    if not raw:
        return ""
    try:
        parsed = urllib.parse.urlparse(raw)
        if parsed.scheme or parsed.netloc or parsed.path != "/skin":
            return ""
        stored = (urllib.parse.parse_qs(parsed.query).get("name") or [""])[0]
    except Exception:
        return ""
    stored = urllib.parse.unquote(stored or "")
    if not stored or os.path.basename(stored) != stored:
        return ""
    return stored


def _try_remove_skin_file(fp, fname, allow_retry=True):
    """删除单个皮肤文件; 遇到 Windows 流式读取瞬时占用时异步重试一次."""
    try:
        os.remove(fp)
        return True
    except FileNotFoundError:
        return True
    except PermissionError:
        if allow_retry:
            def _retry():
                try:
                    active = _extract_skin_filename(_load_settings().get("skin"))
                    if active == fname:
                        return
                    _try_remove_skin_file(fp, fname, allow_retry=False)
                except Exception:
                    pass
            timer = threading.Timer(1.5, _retry)
            timer.daemon = True
            timer.start()
        return False
    except OSError:
        return False


def _cleanup_unused_skins(active_skin, exclude=None):
    """清理 SKIN_DIR 下所有非当前激活且不在 exclude 中的旧皮肤文件."""
    skin_dir = S.SKIN_DIR
    if not os.path.isdir(skin_dir):
        return 0
    keep = set()
    active_name = _extract_skin_filename(active_skin)
    if active_name:
        keep.add(active_name)
    if exclude:
        if isinstance(exclude, str):
            keep.add(exclude)
        else:
            keep.update(x for x in exclude if x)
    removed = 0
    try:
        entries = list(os.listdir(skin_dir))
    except OSError:
        return 0
    for entry in entries:
        if entry in keep:
            continue
        fp = os.path.join(skin_dir, entry)
        if not os.path.isfile(fp):
            continue
        if _try_remove_skin_file(fp, entry):
            removed += 1
    return removed


def _track_uploaded_skin(fname):
    """记录最新上传的未保存皮肤草稿, 连续重传时立即清理上一个未保存草稿."""
    global _pending_skin_file
    if not fname or os.path.basename(fname) != fname:
        return
    with _pending_skin_lock:
        prev = _pending_skin_file
        _pending_skin_file = fname
    if prev and prev != fname:
        active = _extract_skin_filename(_load_settings().get("skin"))
        if prev != active:
            _try_remove_skin_file(os.path.join(S.SKIN_DIR, prev), prev)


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
    global _pending_skin_file
    os.makedirs(S.DATA_DIR, exist_ok=True)
    skin_changed = False
    saved_skin = None
    with S._settings_lock:
        prev_settings = _load_settings()
        if merge:
            saved = dict(prev_settings, **(obj if isinstance(obj, dict) else {}))
        else:
            saved = dict(obj) if isinstance(obj, dict) else {}
        tmp = S.SETTINGS_FILE + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(saved, f, ensure_ascii=False)
        os.replace(tmp, S.SETTINGS_FILE)
        prev_skin = _extract_skin_filename(prev_settings.get("skin"))
        new_skin = _extract_skin_filename(saved.get("skin"))
        if prev_skin != new_skin:
            skin_changed = True
            saved_skin = saved.get("skin")
            with _pending_skin_lock:
                _pending_skin_file = ""
    if skin_changed:
        _cleanup_unused_skins(saved_skin)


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
