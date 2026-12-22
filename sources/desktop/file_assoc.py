# -*- coding: utf-8 -*-
"""Windows 默认音视频应用关联、打开方式菜单注册与外部打开文件白名单."""
import os
import secrets
import sys
import threading

APP_NAME = "Galaxveil"
APP_DESC = "Galaxveil 音视频播放器"
AUDIO_PROG_ID = "Galaxveil.Audio"
VIDEO_PROG_ID = "Galaxveil.Video"
CAPABILITIES_KEY = r"Software\Galaxveil\Capabilities"
REGISTERED_APPS_KEY = r"Software\RegisteredApplications"

AUDIO_EXTS = (".mp3", ".flac", ".wav", ".m4a", ".ogg", ".aac", ".opus", ".wma")
VIDEO_EXTS = (".mp4", ".m4v", ".webm", ".mkv", ".mov", ".avi", ".flv", ".ts", ".wmv")
ALL_MEDIA_EXTS = AUDIO_EXTS + VIDEO_EXTS

MEDIA_MIME_TYPES = {
    ".mp3": "audio/mpeg",
    ".flac": "audio/flac",
    ".wav": "audio/wav",
    ".m4a": "audio/mp4",
    ".ogg": "audio/ogg",
    ".aac": "audio/aac",
    ".opus": "audio/ogg",
    ".wma": "audio/x-ms-wma",
    ".mp4": "video/mp4",
    ".m4v": "video/mp4",
    ".webm": "video/webm",
    ".mkv": "video/x-matroska",
    ".mov": "video/quicktime",
    ".avi": "video/x-msvideo",
    ".flv": "video/x-flv",
    ".ts": "video/mp2t",
    ".wmv": "video/x-ms-wmv",
}

_SHCNE_ASSOCCHANGED = 0x08000000
_SHCNF_IDLIST = 0x0000
_MAX_OPEN_FILES = 128


def _repo_root():
    return os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def _default_winreg(reg):
    if reg is not None:
        return reg
    import winreg
    return winreg


def build_launch_command(frozen=None, executable=None, main_py=None, icon_path=None):
    """构建 (open_command, icon_spec, is_frozen, exe_basename)."""
    is_frozen = bool(getattr(sys, "frozen", False)) if frozen is None else bool(frozen)
    exe = executable or sys.executable
    if is_frozen:
        exe_abs = os.path.abspath(exe)
        ico = os.path.abspath(icon_path) if icon_path else exe_abs
        return '"%s" "%%1"' % exe_abs, "%s,0" % ico, True, os.path.basename(exe_abs)
    root = _repo_root()
    py_exe = exe.replace("python.exe", "pythonw.exe") if exe.lower().endswith("python.exe") else exe
    py_abs = os.path.abspath(py_exe)
    script = os.path.abspath(main_py or os.path.join(root, "main.py"))
    ico_file = os.path.abspath(icon_path or os.path.join(root, "assets", "app.ico"))
    ico_spec = ("%s,0" % ico_file) if os.path.isfile(ico_file) else ("%s,0" % py_abs)
    return '"%s" "%s" "%%1"' % (py_abs, script), ico_spec, False, ""


def notify_shell_assoc_changed():
    """通知资源管理器刷新文件关联缓存."""
    if sys.platform != "win32":
        return
    try:
        import ctypes
        ctypes.windll.shell32.SHChangeNotify(_SHCNE_ASSOCCHANGED, _SHCNF_IDLIST, None, None)
    except Exception:
        pass


def _write_str_value(reg, subkey, name, value):
    with reg.CreateKeyEx(reg.HKEY_CURRENT_USER, subkey, 0, reg.KEY_WRITE) as k:
        reg.SetValueEx(k, name, 0, reg.REG_SZ, str(value))


def _write_none_value(reg, subkey, name):
    with reg.CreateKeyEx(reg.HKEY_CURRENT_USER, subkey, 0, reg.KEY_WRITE) as k:
        reg.SetValueEx(k, name, 0, reg.REG_NONE, b"")


def _read_value(reg, subkey, name=""):
    try:
        with reg.OpenKey(reg.HKEY_CURRENT_USER, subkey, 0, reg.KEY_READ) as k:
            val, _ = reg.QueryValueEx(k, name)
            return val
    except OSError:
        return None


def _delete_value_if_exists(reg, subkey, name):
    try:
        with reg.OpenKey(reg.HKEY_CURRENT_USER, subkey, 0, reg.KEY_SET_VALUE) as k:
            reg.DeleteValue(k, name)
    except OSError:
        pass


def _delete_key_tree(reg, subkey):
    """递归删除 HKCU 下的子键树; 不存在则静默忽略."""
    try:
        with reg.OpenKey(reg.HKEY_CURRENT_USER, subkey, 0, reg.KEY_READ) as k:
            children = []
            idx = 0
            while True:
                try:
                    children.append(reg.EnumKey(k, idx))
                    idx += 1
                except OSError:
                    break
    except OSError:
        return
    for child in children:
        _delete_key_tree(reg, subkey + "\\" + child)
    try:
        reg.DeleteKey(reg.HKEY_CURRENT_USER, subkey)
    except OSError:
        pass


def _write_prog_id(reg, prog_id, label, command, icon_spec):
    base = r"Software\Classes\%s" % prog_id
    _write_str_value(reg, base, "", label)
    _write_str_value(reg, base, "FriendlyTypeName", label)
    _write_str_value(reg, base + r"\DefaultIcon", "", icon_spec)
    app_key = base + r"\Application"
    _write_str_value(reg, app_key, "ApplicationName", APP_NAME)
    _write_str_value(reg, app_key, "ApplicationDescription", APP_DESC)
    _write_str_value(reg, app_key, "ApplicationIcon", icon_spec)
    open_key = base + r"\shell\open"
    _write_str_value(reg, open_key, "", "使用 %s 播放" % APP_NAME)
    _write_str_value(reg, open_key, "Icon", icon_spec)
    _write_str_value(reg, open_key + r"\command", "", command)


def _write_frozen_application(reg, exe_basename, command, icon_spec):
    if not exe_basename:
        return
    app_key = r"Software\Classes\Applications\%s" % exe_basename
    _write_str_value(reg, app_key, "FriendlyAppName", APP_NAME)
    _write_str_value(reg, app_key + r"\DefaultIcon", "", icon_spec)
    _write_str_value(reg, app_key + r"\shell\open\command", "", command)
    st_key = app_key + r"\SupportedTypes"
    for ext in ALL_MEDIA_EXTS:
        _write_str_value(reg, st_key, ext, "")


def register_file_associations(reg=None, notify=True, frozen=None,
                               executable=None, main_py=None, icon_path=None):
    """在 HKCU 注册 Galaxveil 音视频 ProgID、打开方式与默认应用 Capabilities(免管理员)."""
    if sys.platform != "win32" and reg is None:
        return {"ok": False, "error": "仅支持 Windows"}
    try:
        r = _default_winreg(reg)
        cmd, icon_spec, is_frozen, exe_name = build_launch_command(
            frozen=frozen, executable=executable, main_py=main_py, icon_path=icon_path,
        )
        _write_prog_id(r, AUDIO_PROG_ID, "Galaxveil 音频文件", cmd, icon_spec)
        _write_prog_id(r, VIDEO_PROG_ID, "Galaxveil 视频文件", cmd, icon_spec)

        fa_key = CAPABILITIES_KEY + r"\FileAssociations"
        _write_str_value(r, CAPABILITIES_KEY, "ApplicationName", APP_NAME)
        _write_str_value(r, CAPABILITIES_KEY, "ApplicationDescription", APP_DESC)
        _write_str_value(r, CAPABILITIES_KEY, "ApplicationIcon", icon_spec)
        for ext in AUDIO_EXTS:
            _write_none_value(r, r"Software\Classes\%s\OpenWithProgids" % ext, AUDIO_PROG_ID)
            _write_str_value(r, fa_key, ext, AUDIO_PROG_ID)
        for ext in VIDEO_EXTS:
            _write_none_value(r, r"Software\Classes\%s\OpenWithProgids" % ext, VIDEO_PROG_ID)
            _write_str_value(r, fa_key, ext, VIDEO_PROG_ID)

        _write_str_value(r, REGISTERED_APPS_KEY, APP_NAME, CAPABILITIES_KEY)
        if is_frozen:
            _write_frozen_application(r, exe_name, cmd, icon_spec)
        if notify:
            notify_shell_assoc_changed()
        return {"ok": True, "command": cmd, "frozen": is_frozen}
    except Exception as e:
        return {"ok": False, "error": str(e)}


def unregister_file_associations(reg=None, notify=True, frozen=None, executable=None):
    """移除 HKCU 中的 Galaxveil 文件关联与默认应用注册(不删除其他应用关联)."""
    if sys.platform != "win32" and reg is None:
        return {"ok": False, "error": "仅支持 Windows"}
    try:
        r = _default_winreg(reg)
        for ext in AUDIO_EXTS:
            _delete_value_if_exists(r, r"Software\Classes\%s\OpenWithProgids" % ext, AUDIO_PROG_ID)
        for ext in VIDEO_EXTS:
            _delete_value_if_exists(r, r"Software\Classes\%s\OpenWithProgids" % ext, VIDEO_PROG_ID)
        _delete_key_tree(r, r"Software\Classes\%s" % AUDIO_PROG_ID)
        _delete_key_tree(r, r"Software\Classes\%s" % VIDEO_PROG_ID)
        _delete_key_tree(r, r"Software\Galaxveil")
        _delete_value_if_exists(r, REGISTERED_APPS_KEY, APP_NAME)
        is_frozen = bool(getattr(sys, "frozen", False)) if frozen is None else bool(frozen)
        if is_frozen:
            exe_name = os.path.basename(os.path.abspath(executable or sys.executable))
            if exe_name:
                _delete_key_tree(r, r"Software\Classes\Applications\%s" % exe_name)
        if notify:
            notify_shell_assoc_changed()
        return {"ok": True}
    except Exception as e:
        return {"ok": False, "error": str(e)}


def _is_default_for_ext(reg, ext, prog_id):
    uc = r"Software\Microsoft\Windows\CurrentVersion\Explorer\FileExts\%s\UserChoice" % ext
    chosen = _read_value(reg, uc, "ProgId")
    if isinstance(chosen, str) and chosen:
        return chosen == prog_id
    fallback = _read_value(reg, r"Software\Classes\%s" % ext, "")
    return fallback == prog_id


def get_association_status(reg=None, frozen=None, executable=None, main_py=None, icon_path=None):
    """只读查询注册状态、启动命令是否匹配当前程序及默认音频/视频格式数."""
    if sys.platform != "win32" and reg is None:
        return {"ok": False, "supported": False, "registered": False}
    try:
        r = _default_winreg(reg)
        expected_cmd, _, _, _ = build_launch_command(
            frozen=frozen, executable=executable, main_py=main_py, icon_path=icon_path,
        )
        cap_val = _read_value(r, REGISTERED_APPS_KEY, APP_NAME)
        audio_cmd = _read_value(r, r"Software\Classes\%s\shell\open\command" % AUDIO_PROG_ID, "")
        video_cmd = _read_value(r, r"Software\Classes\%s\shell\open\command" % VIDEO_PROG_ID, "")
        registered = bool(cap_val == CAPABILITIES_KEY and audio_cmd and video_cmd)
        command_match = bool(registered and audio_cmd == expected_cmd and video_cmd == expected_cmd)
        audio_default = sum(1 for ext in AUDIO_EXTS if _is_default_for_ext(r, ext, AUDIO_PROG_ID))
        video_default = sum(1 for ext in VIDEO_EXTS if _is_default_for_ext(r, ext, VIDEO_PROG_ID))
        return {
            "ok": True,
            "supported": True,
            "registered": registered,
            "command_match": command_match,
            "audio_default": audio_default,
            "audio_total": len(AUDIO_EXTS),
            "video_default": video_default,
            "video_total": len(VIDEO_EXTS),
        }
    except Exception as e:
        return {"ok": False, "supported": True, "registered": False, "error": str(e)}


def ensure_registered_if_needed(reg=None, frozen=None, executable=None, main_py=None, icon_path=None):
    """启动时按需静默注册: 仅在未注册或程序路径变更时写入注册表."""
    st = get_association_status(
        reg=reg, frozen=frozen, executable=executable, main_py=main_py, icon_path=icon_path,
    )
    if st.get("ok") and st.get("command_match"):
        return st
    return register_file_associations(
        reg=reg, frozen=frozen, executable=executable, main_py=main_py, icon_path=icon_path,
    )


def _is_win11():
    try:
        return sys.platform == "win32" and sys.getwindowsversion().build >= 22000
    except Exception:
        return False


def open_default_apps_settings(reg=None, starter=None):
    """先确保已注册, 再打开 Windows 默认应用设置页(绝不伪造 UserChoice 哈希)."""
    if sys.platform != "win32" and reg is None:
        return {"ok": False, "error": "仅支持 Windows"}
    res = register_file_associations(reg=reg)
    if not res.get("ok"):
        return res
    start_fn = starter or os.startfile
    targets = ["ms-settings:defaultapps"]
    if _is_win11():
        targets.insert(0, "ms-settings:defaultapps?registeredAppUser=%s" % APP_NAME)
    last_err = None
    for uri in targets:
        try:
            start_fn(uri)
            return {"ok": True, "uri": uri, "status": get_association_status(reg=reg)}
        except Exception as e:
            last_err = e
    return {"ok": False, "error": "无法打开系统默认应用设置: %s" % last_err}


def extract_media_args(argv):
    """从命令行参数提取实际存在且受支持的本地音视频绝对路径列表."""
    out = []
    seen = set()
    for raw in list(argv or ())[1:]:
        arg = str(raw or "").strip().strip('"')
        if not arg or arg.startswith("-"):
            continue
        ext = os.path.splitext(arg)[1].lower()
        if ext not in MEDIA_MIME_TYPES:
            continue
        ap = os.path.abspath(arg)
        if not os.path.isfile(ap):
            continue
        norm = os.path.normcase(ap)
        if norm in seen:
            continue
        seen.add(norm)
        out.append(ap)
    return out


class OpenFileRegistry:
    """线程安全的外部打开文件白名单(仅原生桌面进程可登记, 前端凭随机令牌取流)."""

    def __init__(self, max_items=_MAX_OPEN_FILES):
        self._lock = threading.Lock()
        self._max_items = int(max_items)
        self._by_token = {}   # token -> (path, ctype)
        self._by_path = {}    # normcase(path) -> token
        self._pending = []    # [song_dict, ...]

    def enqueue(self, paths):
        items = []
        with self._lock:
            for raw in paths or ():
                if not isinstance(raw, str):
                    continue
                ap = os.path.abspath(raw)
                ext = os.path.splitext(ap)[1].lower()
                ctype = MEDIA_MIME_TYPES.get(ext)
                if not ctype or not os.path.isfile(ap):
                    continue
                norm = os.path.normcase(ap)
                tok = self._by_path.get(norm)
                if not tok:
                    tok = secrets.token_urlsafe(18)
                    self._by_token[tok] = (ap, ctype)
                    self._by_path[norm] = tok
                    while len(self._by_token) > self._max_items:
                        old_tok = next(iter(self._by_token))
                        old_path, _ = self._by_token.pop(old_tok)
                        self._by_path.pop(os.path.normcase(old_path), None)
                kind = "video" if ext in VIDEO_EXTS else "audio"
                title = os.path.splitext(os.path.basename(ap))[0] or os.path.basename(ap)
                song = {
                    "source": "local",
                    "id": "open:" + tok,
                    "title": title,
                    "artist": "本地视频" if kind == "video" else "本地音频",
                    "extra": {"open_token": tok, "kind": kind, "ext": ext},
                }
                self._pending.append(song)
                items.append(song)
        return items

    def resolve(self, token):
        tok = str(token or "").strip()
        if not tok:
            return None
        with self._lock:
            rec = self._by_token.get(tok)
        if not rec:
            return None
        fp, ctype = rec
        return (fp, ctype) if os.path.isfile(fp) else None

    def pop_pending(self):
        with self._lock:
            out = list(self._pending)
            self._pending.clear()
        return out
