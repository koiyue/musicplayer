# -*- coding: utf-8 -*-
"""Windows 默认音视频应用关联、打开方式菜单注册、UAC 机器级注册与外部打开文件白名单."""
import os
import secrets
import subprocess
import sys
import threading

APP_NAME = "Galaxveil"
APP_DESC = "Galaxveil 音视频播放器"
AUDIO_PROG_ID = "Galaxveil.Audio"
VIDEO_PROG_ID = "Galaxveil.Video"
CAPABILITIES_KEY = r"Software\Galaxveil\Capabilities"
REGISTERED_APPS_KEY = r"Software\RegisteredApplications"

ELEVATED_REGISTER_FLAG = "--register-file-assoc-elevated"
ELEVATED_UNREGISTER_FLAG = "--unregister-file-assoc-elevated"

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
_SEE_MASK_NOCLOSEPROCESS = 0x00000040
_SEE_MASK_NO_CONSOLE = 0x00008000
_SW_HIDE = 0
_ERROR_CANCELLED = 1223
_WAIT_OBJECT_0 = 0x00000000
_WAIT_TIMEOUT = 0x00000102


def _repo_root():
    return os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def _default_winreg(reg):
    if reg is not None:
        return reg
    import winreg
    return winreg


def _resolve_root(reg, scope):
    key = str(scope or "hkcu").strip().lower()
    if key == "hkcu":
        return reg.HKEY_CURRENT_USER
    if key == "hklm":
        return reg.HKEY_LOCAL_MACHINE
    raise ValueError("不支持的注册表作用域: %s" % scope)


def _prefer_pythonw(exe):
    if exe.lower().endswith("python.exe"):
        candidate = exe[:-10] + "pythonw.exe"
        if os.path.isfile(candidate):
            return candidate
        return candidate
    return exe


def build_launch_command(frozen=None, executable=None, main_py=None, icon_path=None):
    """构建 (open_command, icon_spec, is_frozen, exe_basename)."""
    is_frozen = bool(getattr(sys, "frozen", False)) if frozen is None else bool(frozen)
    exe = executable or sys.executable
    if is_frozen:
        exe_abs = os.path.abspath(exe)
        ico = os.path.abspath(icon_path) if icon_path else exe_abs
        return '"%s" "%%1"' % exe_abs, "%s,0" % ico, True, os.path.basename(exe_abs)
    root = _repo_root()
    py_exe = _prefer_pythonw(exe)
    py_abs = os.path.abspath(py_exe)
    script = os.path.abspath(main_py or os.path.join(root, "main.py"))
    ico_file = os.path.abspath(icon_path or os.path.join(root, "assets", "app.ico"))
    ico_spec = ("%s,0" % ico_file) if os.path.isfile(ico_file) else ("%s,0" % py_abs)
    return '"%s" "%s" "%%1"' % (py_abs, script), ico_spec, False, ""


def build_elevated_exec_spec(flag, frozen=None, executable=None, main_py=None):
    """构建 UAC 提权执行用的 (file_path, parameters)."""
    is_frozen = bool(getattr(sys, "frozen", False)) if frozen is None else bool(frozen)
    exe = executable or sys.executable
    if is_frozen:
        return os.path.abspath(exe), subprocess.list2cmdline([flag])
    root = _repo_root()
    py_exe = exe
    if exe.lower().endswith("python.exe"):
        sibling = exe[:-10] + "pythonw.exe"
        if os.path.isfile(sibling):
            py_exe = sibling
    py_abs = os.path.abspath(py_exe)
    script = os.path.abspath(main_py or os.path.join(root, "main.py"))
    return py_abs, subprocess.list2cmdline([script, flag])


def is_user_admin():
    """检查当前进程是否具备管理员权限."""
    if sys.platform != "win32":
        return False
    try:
        import ctypes
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:
        return False


def request_uac_action(flag, timeout_ms=30000, frozen=None, executable=None, main_py=None):
    """通过 documented ShellExecuteExW('runas') 请求 UAC 提权执行关联辅助命令."""
    if sys.platform != "win32":
        return {"ok": False, "error": "仅支持 Windows"}
    import ctypes
    import ctypes.wintypes as wt

    class _SHELLEXECUTEINFOW(ctypes.Structure):
        _fields_ = [
            ("cbSize", wt.DWORD),
            ("fMask", wt.ULONG),
            ("hwnd", wt.HWND),
            ("lpVerb", wt.LPCWSTR),
            ("lpFile", wt.LPCWSTR),
            ("lpParameters", wt.LPCWSTR),
            ("lpDirectory", wt.LPCWSTR),
            ("nShow", ctypes.c_int),
            ("hInstApp", wt.HINSTANCE),
            ("lpIDList", ctypes.c_void_p),
            ("lpClass", wt.LPCWSTR),
            ("hkeyClass", wt.HKEY),
            ("dwHotKey", wt.DWORD),
            ("hIconOrMonitor", wt.HANDLE),
            ("hProcess", wt.HANDLE),
        ]

    file_path, params = build_elevated_exec_spec(
        flag, frozen=frozen, executable=executable, main_py=main_py,
    )
    sei = _SHELLEXECUTEINFOW()
    sei.cbSize = ctypes.sizeof(_SHELLEXECUTEINFOW)
    sei.fMask = _SEE_MASK_NOCLOSEPROCESS | _SEE_MASK_NO_CONSOLE
    sei.lpVerb = "runas"
    sei.lpFile = file_path
    sei.lpParameters = params
    sei.nShow = _SW_HIDE

    shell32 = ctypes.WinDLL("shell32", use_last_error=True)
    shell32.ShellExecuteExW.argtypes = [ctypes.POINTER(_SHELLEXECUTEINFOW)]
    shell32.ShellExecuteExW.restype = wt.BOOL
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.WaitForSingleObject.argtypes = [wt.HANDLE, wt.DWORD]
    kernel32.WaitForSingleObject.restype = wt.DWORD
    kernel32.GetExitCodeProcess.argtypes = [wt.HANDLE, ctypes.POINTER(wt.DWORD)]
    kernel32.GetExitCodeProcess.restype = wt.BOOL
    kernel32.CloseHandle.argtypes = [wt.HANDLE]
    kernel32.CloseHandle.restype = wt.BOOL

    if not shell32.ShellExecuteExW(ctypes.byref(sei)):
        err = ctypes.get_last_error()
        if err == _ERROR_CANCELLED:
            return {"ok": False, "cancelled": True, "error": "已取消管理员授权"}
        return {"ok": False, "error": "请求管理员权限失败 (错误码 %d)" % err}

    hproc = sei.hProcess
    if not hproc:
        return {"ok": True, "exit_code": 0}
    try:
        wait_res = kernel32.WaitForSingleObject(hproc, int(timeout_ms))
        if wait_res == _WAIT_TIMEOUT:
            return {"ok": False, "error": "等待管理员操作超时"}
        if wait_res != _WAIT_OBJECT_0:
            return {"ok": False, "error": "等待管理员操作失败 (0x%X)" % wait_res}
        code = wt.DWORD(0)
        if not kernel32.GetExitCodeProcess(hproc, ctypes.byref(code)):
            return {"ok": False, "error": "无法读取管理员操作退出码"}
        exit_code = int(code.value)
        if exit_code == 0:
            return {"ok": True, "exit_code": 0}
        return {"ok": False, "exit_code": exit_code, "error": "管理员注册失败 (退出码 %d)" % exit_code}
    finally:
        kernel32.CloseHandle(hproc)


def notify_shell_assoc_changed():
    """通知资源管理器刷新文件关联缓存."""
    if sys.platform != "win32":
        return
    try:
        import ctypes
        ctypes.windll.shell32.SHChangeNotify(_SHCNE_ASSOCCHANGED, _SHCNF_IDLIST, None, None)
    except Exception:
        pass


def _write_str_value(reg, root, subkey, name, value):
    with reg.CreateKeyEx(root, subkey, 0, reg.KEY_WRITE) as k:
        reg.SetValueEx(k, name, 0, reg.REG_SZ, str(value))


def _write_none_value(reg, root, subkey, name):
    with reg.CreateKeyEx(root, subkey, 0, reg.KEY_WRITE) as k:
        reg.SetValueEx(k, name, 0, reg.REG_NONE, b"")


def _read_value(reg, root, subkey, name=""):
    try:
        with reg.OpenKey(root, subkey, 0, reg.KEY_READ) as k:
            val, _ = reg.QueryValueEx(k, name)
            return val
    except OSError:
        return None


def _delete_value_if_exists(reg, root, subkey, name):
    try:
        with reg.OpenKey(root, subkey, 0, reg.KEY_SET_VALUE) as k:
            reg.DeleteValue(k, name)
    except OSError:
        pass


def _delete_key_tree(reg, root, subkey):
    """递归删除指定根键下的子键树; 不存在则静默忽略."""
    try:
        with reg.OpenKey(root, subkey, 0, reg.KEY_READ) as k:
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
        _delete_key_tree(reg, root, subkey + "\\" + child)
    try:
        reg.DeleteKey(root, subkey)
    except OSError:
        pass


def _write_prog_id(reg, root, prog_id, label, command, icon_spec):
    base = r"Software\Classes\%s" % prog_id
    _write_str_value(reg, root, base, "", label)
    _write_str_value(reg, root, base, "FriendlyTypeName", label)
    _write_str_value(reg, root, base + r"\DefaultIcon", "", icon_spec)
    app_key = base + r"\Application"
    _write_str_value(reg, root, app_key, "ApplicationName", APP_NAME)
    _write_str_value(reg, root, app_key, "ApplicationDescription", APP_DESC)
    _write_str_value(reg, root, app_key, "ApplicationIcon", icon_spec)
    open_key = base + r"\shell\open"
    _write_str_value(reg, root, open_key, "", "使用 %s 播放" % APP_NAME)
    _write_str_value(reg, root, open_key, "Icon", icon_spec)
    _write_str_value(reg, root, open_key + r"\command", "", command)


def _write_frozen_application(reg, root, exe_basename, command, icon_spec):
    if not exe_basename:
        return
    app_key = r"Software\Classes\Applications\%s" % exe_basename
    _write_str_value(reg, root, app_key, "FriendlyAppName", APP_NAME)
    _write_str_value(reg, root, app_key + r"\DefaultIcon", "", icon_spec)
    _write_str_value(reg, root, app_key + r"\shell\open\command", "", command)
    st_key = app_key + r"\SupportedTypes"
    for ext in ALL_MEDIA_EXTS:
        _write_str_value(reg, root, st_key, ext, "")


def _get_user_choice_prog_id(reg, ext):
    """只读读取 Windows UserChoiceLatest/UserChoice 锁定的 ProgId."""
    base = r"Software\Microsoft\Windows\CurrentVersion\Explorer\FileExts\%s" % ext
    for suffix in (r"\UserChoiceLatest\ProgId", r"\UserChoice"):
        val = _read_value(reg, reg.HKEY_CURRENT_USER, base + suffix, "ProgId")
        if isinstance(val, str) and val:
            return val
    return ""


def _is_default_for_ext(reg, ext, prog_id):
    chosen = _get_user_choice_prog_id(reg, ext)
    if chosen:
        return chosen == prog_id
    hkcu_val = _read_value(reg, reg.HKEY_CURRENT_USER, r"Software\Classes\%s" % ext, "")
    if isinstance(hkcu_val, str) and hkcu_val:
        return hkcu_val == prog_id
    hklm_val = _read_value(reg, reg.HKEY_LOCAL_MACHINE, r"Software\Classes\%s" % ext, "")
    if isinstance(hklm_val, str) and hklm_val:
        return hklm_val == prog_id
    return False


def _is_locked_by_other_user_choice(reg, ext, prog_id):
    chosen = _get_user_choice_prog_id(reg, ext)
    return bool(chosen and chosen != prog_id)


def _register_ext_group(reg, root, exts, prog_id, fa_key, scope, claim_unclaimed):
    for ext in exts:
        ext_key = r"Software\Classes\%s" % ext
        _write_none_value(reg, root, ext_key + r"\OpenWithProgids", prog_id)
        _write_str_value(reg, root, fa_key, ext, prog_id)
        if claim_unclaimed:
            if scope == "hklm" or not _get_user_choice_prog_id(reg, ext):
                _write_str_value(reg, root, ext_key, "", prog_id)


def register_file_associations(reg=None, notify=True, frozen=None,
                               executable=None, main_py=None, icon_path=None,
                               scope="hkcu", claim_unclaimed=False):
    """在 HKCU 或 HKLM 注册 Galaxveil 音视频 ProgID、打开方式与默认应用 Capabilities.

    绝不写入或伪造 Windows UserChoice/UserChoiceLatest; claim_unclaimed=True 时仅写入
    标准的 Software\\Classes\\<ext> 默认值(HKCU 仅在无 UserChoice 时写入)。
    """
    if sys.platform != "win32" and reg is None:
        return {"ok": False, "error": "仅支持 Windows"}
    scope_norm = str(scope or "hkcu").strip().lower()
    try:
        r = _default_winreg(reg)
        root = _resolve_root(r, scope_norm)
        cmd, icon_spec, is_frozen, exe_name = build_launch_command(
            frozen=frozen, executable=executable, main_py=main_py, icon_path=icon_path,
        )
        _write_prog_id(r, root, AUDIO_PROG_ID, "Galaxveil 音频文件", cmd, icon_spec)
        _write_prog_id(r, root, VIDEO_PROG_ID, "Galaxveil 视频文件", cmd, icon_spec)

        fa_key = CAPABILITIES_KEY + r"\FileAssociations"
        _write_str_value(r, root, CAPABILITIES_KEY, "ApplicationName", APP_NAME)
        _write_str_value(r, root, CAPABILITIES_KEY, "ApplicationDescription", APP_DESC)
        _write_str_value(r, root, CAPABILITIES_KEY, "ApplicationIcon", icon_spec)
        _register_ext_group(r, root, AUDIO_EXTS, AUDIO_PROG_ID, fa_key, scope_norm, claim_unclaimed)
        _register_ext_group(r, root, VIDEO_EXTS, VIDEO_PROG_ID, fa_key, scope_norm, claim_unclaimed)

        _write_str_value(r, root, REGISTERED_APPS_KEY, APP_NAME, CAPABILITIES_KEY)
        if is_frozen:
            _write_frozen_application(r, root, exe_name, cmd, icon_spec)
        if notify:
            notify_shell_assoc_changed()
        return {"ok": True, "command": cmd, "frozen": is_frozen, "scope": scope_norm}
    except Exception as e:
        return {"ok": False, "error": str(e), "scope": scope_norm}


def _unregister_ext_group(reg, root, exts, prog_id):
    for ext in exts:
        ext_key = r"Software\Classes\%s" % ext
        _delete_value_if_exists(reg, root, ext_key + r"\OpenWithProgids", prog_id)
        cur_default = _read_value(reg, root, ext_key, "")
        if cur_default == prog_id:
            _delete_value_if_exists(reg, root, ext_key, "")


def unregister_file_associations(reg=None, notify=True, frozen=None,
                                 executable=None, scope="hkcu"):
    """移除指定作用域(HKCU/HKLM)中的 Galaxveil 文件关联与默认应用注册(不删除其他应用关联)."""
    if sys.platform != "win32" and reg is None:
        return {"ok": False, "error": "仅支持 Windows"}
    scope_norm = str(scope or "hkcu").strip().lower()
    try:
        r = _default_winreg(reg)
        root = _resolve_root(r, scope_norm)
        _unregister_ext_group(r, root, AUDIO_EXTS, AUDIO_PROG_ID)
        _unregister_ext_group(r, root, VIDEO_EXTS, VIDEO_PROG_ID)
        _delete_key_tree(r, root, r"Software\Classes\%s" % AUDIO_PROG_ID)
        _delete_key_tree(r, root, r"Software\Classes\%s" % VIDEO_PROG_ID)
        _delete_key_tree(r, root, r"Software\Galaxveil")
        _delete_value_if_exists(r, root, REGISTERED_APPS_KEY, APP_NAME)
        is_frozen = bool(getattr(sys, "frozen", False)) if frozen is None else bool(frozen)
        if is_frozen:
            exe_name = os.path.basename(os.path.abspath(executable or sys.executable))
            if exe_name:
                _delete_key_tree(r, root, r"Software\Classes\Applications\%s" % exe_name)
        if notify:
            notify_shell_assoc_changed()
        return {"ok": True, "scope": scope_norm}
    except Exception as e:
        return {"ok": False, "error": str(e), "scope": scope_norm}


def _read_hive_registration(reg, root, expected_cmd):
    cap_val = _read_value(reg, root, REGISTERED_APPS_KEY, APP_NAME)
    audio_cmd = _read_value(reg, root, r"Software\Classes\%s\shell\open\command" % AUDIO_PROG_ID, "")
    video_cmd = _read_value(reg, root, r"Software\Classes\%s\shell\open\command" % VIDEO_PROG_ID, "")
    registered = bool(cap_val == CAPABILITIES_KEY and audio_cmd and video_cmd)
    matched = bool(registered and audio_cmd == expected_cmd and video_cmd == expected_cmd)
    return registered, matched


def get_association_status(reg=None, frozen=None, executable=None, main_py=None, icon_path=None):
    """只读查询 HKCU/HKLM 注册状态、启动命令匹配、默认格式数与被 UserChoice 锁定的格式."""
    if sys.platform != "win32" and reg is None:
        return {"ok": False, "supported": False, "registered": False}
    try:
        r = _default_winreg(reg)
        expected_cmd, _, _, _ = build_launch_command(
            frozen=frozen, executable=executable, main_py=main_py, icon_path=icon_path,
        )
        hkcu_reg, hkcu_match = _read_hive_registration(r, r.HKEY_CURRENT_USER, expected_cmd)
        hklm_reg, hklm_match = _read_hive_registration(r, r.HKEY_LOCAL_MACHINE, expected_cmd)
        registered = hkcu_reg or hklm_reg
        command_match = bool(
            registered
            and (not hkcu_reg or hkcu_match)
            and (not hklm_reg or hklm_match)
        )
        audio_default = sum(1 for ext in AUDIO_EXTS if _is_default_for_ext(r, ext, AUDIO_PROG_ID))
        video_default = sum(1 for ext in VIDEO_EXTS if _is_default_for_ext(r, ext, VIDEO_PROG_ID))
        locked_exts = [
            ext for ext in AUDIO_EXTS if _is_locked_by_other_user_choice(r, ext, AUDIO_PROG_ID)
        ] + [
            ext for ext in VIDEO_EXTS if _is_locked_by_other_user_choice(r, ext, VIDEO_PROG_ID)
        ]
        return {
            "ok": True,
            "supported": True,
            "registered": registered,
            "hkcu_registered": hkcu_reg,
            "hklm_registered": hklm_reg,
            "command_match": command_match,
            "audio_default": audio_default,
            "audio_total": len(AUDIO_EXTS),
            "video_default": video_default,
            "video_total": len(VIDEO_EXTS),
            "locked_exts": locked_exts,
            "locked_count": len(locked_exts),
        }
    except Exception as e:
        return {"ok": False, "supported": True, "registered": False, "error": str(e)}


def ensure_registered_if_needed(reg=None, frozen=None, executable=None, main_py=None, icon_path=None):
    """启动时按需静默注册: 仅在未注册或程序路径变更时写入 HKCU 注册表."""
    st = get_association_status(
        reg=reg, frozen=frozen, executable=executable, main_py=main_py, icon_path=icon_path,
    )
    if st.get("ok") and st.get("command_match"):
        return st
    return register_file_associations(
        reg=reg, frozen=frozen, executable=executable, main_py=main_py, icon_path=icon_path,
        scope="hkcu",
    )


def _is_win11():
    try:
        return sys.platform == "win32" and sys.getwindowsversion().build >= 22000
    except Exception:
        return False


def open_default_apps_settings(reg=None, starter=None, prefer_machine=None):
    """先确保已注册, 再打开 Windows 默认应用设置页(绝不伪造 UserChoice 哈希)."""
    if sys.platform != "win32" and reg is None:
        return {"ok": False, "error": "仅支持 Windows"}
    st = get_association_status(reg=reg)
    if not st.get("hkcu_registered"):
        res = register_file_associations(reg=reg, scope="hkcu")
        if not res.get("ok"):
            return res
        st = get_association_status(reg=reg)
    start_fn = starter or os.startfile
    targets = ["ms-settings:defaultapps"]
    if _is_win11():
        use_machine = st.get("hklm_registered") if prefer_machine is None else bool(prefer_machine)
        targets.insert(0, "ms-settings:defaultapps?registeredAppUser=%s" % APP_NAME)
        if use_machine:
            targets.insert(0, "ms-settings:defaultapps?registeredAppMachine=%s" % APP_NAME)
    last_err = None
    for uri in targets:
        try:
            start_fn(uri)
            return {"ok": True, "uri": uri, "status": st}
        except Exception as e:
            last_err = e
    return {"ok": False, "error": "无法打开系统默认应用设置: %s" % last_err}


def run_elevated_cli(argv, reg=None):
    """供提权子进程调用的最小 CLI 入口; 返回进程退出码."""
    args = list(argv or ())
    if ELEVATED_REGISTER_FLAG in args:
        res = register_file_associations(
            reg=reg, scope="hklm", claim_unclaimed=True, notify=True,
        )
        return 0 if res.get("ok") else 1
    if ELEVATED_UNREGISTER_FLAG in args:
        res = unregister_file_associations(reg=reg, scope="hklm", notify=True)
        return 0 if res.get("ok") else 1
    return 2


def set_default_media_app(reg=None, starter=None, elevator=None, is_admin=None):
    """通过 UAC 提权执行机器级 HKLM 注册与未锁定格式自动关联; 剩余锁定格式引导至系统设置页."""
    if sys.platform != "win32" and reg is None:
        return {"ok": False, "error": "仅支持 Windows"}
    hkcu_res = register_file_associations(
        reg=reg, scope="hkcu", claim_unclaimed=True, notify=False,
    )
    if not hkcu_res.get("ok"):
        return hkcu_res

    admin = is_user_admin() if is_admin is None else bool(is_admin)
    if admin:
        hklm_res = register_file_associations(
            reg=reg, scope="hklm", claim_unclaimed=True, notify=True,
        )
    else:
        elevate_fn = elevator or request_uac_action
        hklm_res = elevate_fn(ELEVATED_REGISTER_FLAG)
        if hklm_res.get("ok"):
            notify_shell_assoc_changed()

    if not hklm_res.get("ok"):
        notify_shell_assoc_changed()
        out = {
            "ok": False,
            "error": hklm_res.get("error") or "管理员注册失败",
            "status": get_association_status(reg=reg),
        }
        if hklm_res.get("cancelled"):
            out["cancelled"] = True
        return out

    st = get_association_status(reg=reg)
    total = int(st.get("audio_total") or 0) + int(st.get("video_total") or 0)
    bound = int(st.get("audio_default") or 0) + int(st.get("video_default") or 0)
    if total > 0 and bound >= total:
        return {
            "ok": True,
            "elevated": True,
            "all_bound": True,
            "opened_settings": False,
            "status": st,
        }

    open_res = open_default_apps_settings(reg=reg, starter=starter, prefer_machine=True)
    if not open_res.get("ok"):
        return {
            "ok": False,
            "elevated": True,
            "all_bound": False,
            "opened_settings": False,
            "error": open_res.get("error") or "无法打开系统默认应用设置",
            "status": st,
        }
    return {
        "ok": True,
        "elevated": True,
        "all_bound": False,
        "opened_settings": True,
        "uri": open_res.get("uri", ""),
        "status": st,
    }


def unregister_all_file_associations(reg=None, elevator=None, is_admin=None):
    """移除 HKCU 关联; 若存在 HKLM 注册则同步提权清理."""
    if sys.platform != "win32" and reg is None:
        return {"ok": False, "error": "仅支持 Windows"}
    st_before = get_association_status(reg=reg)
    need_hklm = bool(st_before.get("hklm_registered"))
    hkcu_res = unregister_file_associations(reg=reg, scope="hkcu", notify=not need_hklm)
    if not hkcu_res.get("ok"):
        hkcu_res.update(get_association_status(reg=reg))
        return hkcu_res

    if need_hklm:
        admin = is_user_admin() if is_admin is None else bool(is_admin)
        if admin:
            hklm_res = unregister_file_associations(reg=reg, scope="hklm", notify=True)
        else:
            elevate_fn = elevator or request_uac_action
            hklm_res = elevate_fn(ELEVATED_UNREGISTER_FLAG)
            notify_shell_assoc_changed()
        if not hklm_res.get("ok"):
            out = {
                "ok": False,
                "error": hklm_res.get("error") or "移除系统级关联失败",
            }
            if hklm_res.get("cancelled"):
                out["cancelled"] = True
            out.update(get_association_status(reg=reg))
            return out

    out = {"ok": True}
    out.update(get_association_status(reg=reg))
    return out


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
