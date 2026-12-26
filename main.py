# -*- coding: utf-8 -*-
"""MusicHub 入口: 起本地服务 + pywebview(Edge WebView2) 窗口.

窗口约定: 无边框(frameless) + 前端自绘米哈游风格标题栏; 居中窗口化启动, 支持拖动、缩放与最大化/还原.
WebView2 原生继承 Edge 的 Windows 触控支持(惯性滚动、Pointer Events).
"""
import base64
import json
import os
import queue
import sys

if __name__ == "__main__" and any(
    _a in ("--register-file-assoc-elevated", "--unregister-file-assoc-elevated")
    for _a in sys.argv[1:]
):
    from sources.desktop import file_assoc as _fa_cli
    sys.exit(_fa_cli.run_elevated_cli(sys.argv[1:]))
if __name__ == "__main__" and "--com-activator" in sys.argv[1:]:
    from sources.desktop import com_activator as _com_act
    _idx = sys.argv.index("--com-activator")
    _clsid = sys.argv[_idx + 1] if _idx + 1 < len(sys.argv) else ""
    sys.exit(_com_act.run(_clsid))
import tempfile
import threading
import time
import urllib.parse
import urllib.request
import webbrowser

# pywebview 的 WebView2 后端依赖 pythonnet/.NET: 默认服务器 GC 会按 CPU 数量
# 预留大块私有内存(实测进程私有占用可达 800MB+)。切换为工作站 GC 并启用
# 并发回收, 显著降低常驻占用, 必须在导入 webview/clr 之前设置。
for _gc_env in ("COMPlus_gcServer", "DOTNET_gcServer"):
    os.environ.setdefault(_gc_env, "0")
for _gc_env in ("COMPlus_GCConcurrent", "DOTNET_GCConcurrent"):
    os.environ.setdefault(_gc_env, "1")


def _set_dpi_aware():
    """进程 DPI 感知必须在导入 webview 之前抢先设置为 Per-Monitor V2.

    pywebview 内部只调用 SetProcessDPIAware()(系统级感知), 而 WebView2
    Windowed hosting 在高 DPI 缩放(本机 200%)下会导致触控/指针坐标错位,
    表现为桌面程序内触控完全失效. 进程感知模式只能设置一次, 先设 PMv2 后
    pywebview 的 SetProcessDPIAware 调用会静默失败, 不再干扰.
    """
    import ctypes

    try:  # Win10 1703+
        if ctypes.windll.user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4)):
            return
    except Exception:
        pass
    try:  # Win8.1+
        ctypes.windll.shcore.SetProcessDpiAwareness(2)
    except Exception:
        pass


_set_dpi_aware()

import ctypes
import ctypes.wintypes as wt

import webview

from sources import server
from sources.providers.douyin.parser import DouyinParser
from sources.providers.douyin import provider as douyin_provider
from sources.providers.douyu.parser import DouyuParser
from sources.providers.douyu import provider as douyu_provider
from sources.desktop import file_assoc, glass as desktop_glass, smtc, webview_guard, window_size as win_size
smtc.set_log_dir(server.DATA_DIR)

try:
    # 系统媒体卡片显示 MusicHub 而非"未知应用"; 必须在窗口创建前设置。
    smtc.register_app_identity()
    ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(smtc.AUMID)
except Exception:
    pass

try:
    from sources.desktop.lyrics import DesktopLyrics
except Exception as _desktop_lyrics_import_error:
    # The browser fallback and headless API mode must remain usable even when
    # the optional native desktop-lyrics window cannot be imported.
    DesktopLyrics = None

PORT = server.free_port(8787)
URL = server.entry_url(PORT)
URL_SAFE_LOG = "http://127.0.0.1:%d/app/<random>/" % PORT
TITLE = "Galaxveil"

_user32 = ctypes.windll.user32
_hwnd_cache = {}
_main_window = {}
_desktop_lyrics = None

# 显式 64 位原型: HWND/HICON 走 ctypes 默认 c_int 会被截断
_user32.ShowWindow.argtypes = [wt.HWND, ctypes.c_int]
_user32.ShowWindow.restype = wt.BOOL
_user32.SetForegroundWindow.argtypes = [wt.HWND]
_user32.SetForegroundWindow.restype = wt.BOOL
_user32.PostMessageW.argtypes = [wt.HWND, wt.UINT, ctypes.c_size_t, ctypes.c_ssize_t]
_user32.PostMessageW.restype = wt.BOOL
_user32.SendMessageW.argtypes = [wt.HWND, wt.UINT, ctypes.c_size_t, ctypes.c_ssize_t]
_user32.SendMessageW.restype = ctypes.c_ssize_t
_user32.GetCursorPos.argtypes = [ctypes.POINTER(wt.POINT)]
_user32.GetCursorPos.restype = wt.BOOL
_user32.CreatePopupMenu.restype = wt.HMENU
_user32.AppendMenuW.argtypes = [wt.HMENU, wt.UINT, ctypes.c_size_t, wt.LPCWSTR]
_user32.AppendMenuW.restype = wt.BOOL
_user32.TrackPopupMenu.argtypes = [wt.HMENU, ctypes.c_uint, ctypes.c_int, ctypes.c_int,
                                   ctypes.c_uint, wt.HWND, ctypes.c_void_p]
_user32.TrackPopupMenu.restype = ctypes.c_uint
_user32.DestroyMenu.argtypes = [wt.HMENU]
_user32.DestroyMenu.restype = wt.BOOL
_user32.IsWindow.argtypes = [wt.HWND]
_user32.IsWindow.restype = wt.BOOL
_user32.IsZoomed.argtypes = [wt.HWND]
_user32.IsZoomed.restype = wt.BOOL
_user32.GetWindowRect.argtypes = [wt.HWND, ctypes.POINTER(wt.RECT)]
_user32.GetWindowRect.restype = wt.BOOL
_user32.SetWindowPos.argtypes = [wt.HWND, wt.HWND, ctypes.c_int, ctypes.c_int,
                                 ctypes.c_int, ctypes.c_int, wt.UINT]
_user32.SetWindowPos.restype = wt.BOOL
_user32.SystemParametersInfoW.argtypes = [wt.UINT, wt.UINT, ctypes.c_void_p, wt.UINT]
_user32.SystemParametersInfoW.restype = wt.BOOL
if hasattr(_user32, "GetDpiForWindow"):
    _user32.GetDpiForWindow.argtypes = [wt.HWND]
    _user32.GetDpiForWindow.restype = wt.UINT
if hasattr(_user32, "GetDpiForSystem"):
    _user32.GetDpiForSystem.argtypes = []
    _user32.GetDpiForSystem.restype = wt.UINT


def _shutdown_desktop_lyrics():
    """Stop the native lyrics thread without changing its saved preference."""
    global _desktop_lyrics
    obj = _desktop_lyrics
    _desktop_lyrics = None
    if obj is not None:
        try:
            obj.close()
        except Exception as e:
            _log("桌面歌词关闭失败: %s" % e)


def _find_hwnd():
    """按标题查找本进程的窗口句柄(缓存).

    必须校验窗口所属 PID: 否则资源管理器打开 MusicHub 文件夹时,
    其窗口标题也是 "MusicHub", 会被误匹配并被 SetWindowPos 最大化.
    """
    if _hwnd_cache.get("h"):
        h = _hwnd_cache["h"]
        ok = bool(_user32.IsWindow(h))
        if ok:
            n = _user32.GetWindowTextLengthW(h)
            buf = ctypes.create_unicode_buffer(n + 1)
            _user32.GetWindowTextW(h, buf, n + 1)
            ok = buf.value == TITLE
        if ok:
            return h
        _hwnd_cache.clear()

    found = []
    exact = []
    mypid = os.getpid()
    EnumProc = ctypes.WINFUNCTYPE(ctypes.c_bool, wt.HWND, wt.LPARAM)

    def cb(hwnd, lp):
        if _user32.IsWindow(hwnd):
            # 托盘辅助窗口标题是 "MusicHubTray", 同样以 TITLE 开头且属于本进程,
            # 若不排除会被当成主窗口缓存, 导致铺满/最小化/关闭全部作用在隐藏窗口上.
            if hwnd == _tray.get("hwnd"):
                return True
            pid = wt.DWORD()
            _user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
            if pid.value != mypid:
                return True
            n = _user32.GetWindowTextLengthW(hwnd)
            if n:
                buf = ctypes.create_unicode_buffer(n + 1)
                _user32.GetWindowTextW(hwnd, buf, n + 1)
                if buf.value == TITLE:
                    exact.append(hwnd)
                elif buf.value.startswith(TITLE):
                    found.append(hwnd)
        return True

    _user32.EnumWindows(EnumProc(cb), 0)
    if exact:
        _hwnd_cache["h"] = exact[0]
    elif found:
        _hwnd_cache["h"] = found[0]
    return _hwnd_cache.get("h")


_WIN_STATE = {"maximized": False, "restore_rect": None}


def _window_dpi_scale(hwnd=None):
    if hwnd and hasattr(_user32, "GetDpiForWindow"):
        try:
            dpi = int(_user32.GetDpiForWindow(hwnd) or 0)
            if dpi > 0:
                return dpi / 96.0
        except Exception:
            pass
    if hasattr(_user32, "GetDpiForSystem"):
        try:
            dpi = int(_user32.GetDpiForSystem() or 0)
            if dpi > 0:
                return dpi / 96.0
        except Exception:
            pass
    return 1.0


def _normalize_window_size(cfg):
    return win_size.normalize_window_size(cfg)


def _saved_window_size():
    try:
        st = server._load_settings()
        return _normalize_window_size(st.get("windowSize") if isinstance(st, dict) else None)
    except Exception:
        return _normalize_window_size(None)


def _calc_window_rect(hwnd=None, window_size=None):
    """计算居中窗口尺寸(物理像素, 按当前显示器工作区与 DPI 适配)."""
    work_area = _window_work_area(hwnd) if hwnd else _work_area()
    scale = _window_dpi_scale(hwnd)
    cfg = window_size if window_size is not None else _saved_window_size()
    return win_size.calc_window_rect(work_area, scale, cfg)


def _sync_form_min_size(min_w, min_h):
    """同步 WinForms 主窗口 MinimumSize(物理像素), 避免跨屏 DPI 变化或旧值卡住 SetWindowPos."""
    form = _find_main_form()
    if form is None:
        return

    def _apply():
        from System.Drawing import Size
        form.MinimumSize = Size(int(min_w), int(min_h))

    try:
        _ui_call(_apply, timeout=2.0)
    except Exception:
        pass


class _MONITORINFO(ctypes.Structure):
    _fields_ = [
        ("cbSize", wt.DWORD),
        ("rcMonitor", wt.RECT),
        ("rcWork", wt.RECT),
        ("dwFlags", wt.DWORD),
    ]


def _work_area():
    rect = wt.RECT()
    _user32.SystemParametersInfoW(0x0030, 0, ctypes.byref(rect), 0)  # SPI_GETWORKAREA
    return rect.left, rect.top, rect.right - rect.left, rect.bottom - rect.top


def _window_work_area(hwnd):
    """获取窗口所在显示器的可用工作区(避开任务栏, 支持多显示器)."""
    try:
        _user32.MonitorFromWindow.argtypes = [wt.HWND, wt.DWORD]
        _user32.MonitorFromWindow.restype = wt.HANDLE
        _user32.GetMonitorInfoW.argtypes = [wt.HANDLE, ctypes.POINTER(_MONITORINFO)]
        _user32.GetMonitorInfoW.restype = wt.BOOL
        mon = _user32.MonitorFromWindow(hwnd, 2)  # MONITOR_DEFAULTTONEAREST
        if mon:
            mi = _MONITORINFO()
            mi.cbSize = ctypes.sizeof(_MONITORINFO)
            if _user32.GetMonitorInfoW(mon, ctypes.byref(mi)):
                r = mi.rcWork
                return r.left, r.top, r.right - r.left, r.bottom - r.top
    except Exception:
        pass
    return _work_area()


def _default_window_rect(hwnd=None):
    """计算居中窗口化默认尺寸(物理像素, 按当前 DPI 适配, 不铺满全屏)."""
    return _calc_window_rect(hwnd, _saved_window_size())


def _apply_window_corner(hwnd, rounded=True):
    """Win11 下给无边框窗口开启原生圆角与阴影; 最大化时切回直角."""
    try:
        dwmapi = ctypes.windll.dwmapi
        pref = ctypes.c_int(2 if rounded else 1)  # DWMWCP_ROUND=2, DWMWCP_DONOTROUND=1
        dwmapi.DwmSetWindowAttribute(wt.HWND(hwnd), 33, ctypes.byref(pref), ctypes.sizeof(pref))
    except Exception:
        pass


def _enable_taskbar_minimize(hwnd):
    """为无边框(FormBorderStyle.None)主窗口补齐 WS_MINIMIZEBOX | WS_SYSMENU.

    Windows 任务栏在前台点击应用图标时, 仅对具备 WS_MINIMIZEBOX 的窗口发送 SC_MINIMIZE;
    不附加 WS_CAPTION/WS_BORDER, 保持纯无边框外观与圆角不变.
    """
    if not hwnd or sys.platform != "win32":
        return
    try:
        GWL_STYLE = -16
        WS_MINIMIZEBOX = 0x00020000
        WS_THICKFRAME = 0x00040000
        WS_SYSMENU = 0x00080000
        SWP_FLAGS = 0x0001 | 0x0002 | 0x0004 | 0x0010 | 0x0020
        get_long = getattr(_user32, "GetWindowLongPtrW", None) or _user32.GetWindowLongW
        set_long = getattr(_user32, "SetWindowLongPtrW", None) or _user32.SetWindowLongW
        get_long.argtypes = (wt.HWND, ctypes.c_int)
        get_long.restype = ctypes.c_ssize_t
        set_long.argtypes = (wt.HWND, ctypes.c_int, ctypes.c_ssize_t)
        set_long.restype = ctypes.c_ssize_t
        style = int(get_long(hwnd, GWL_STYLE))
        # 同时移除 WS_THICKFRAME 防止原生边框拖拽无级缩放
        want = (style | WS_MINIMIZEBOX | WS_SYSMENU) & ~WS_THICKFRAME
        if want != style:
            set_long(hwnd, GWL_STYLE, want)
            _user32.SetWindowPos(hwnd, 0, 0, 0, 0, 0, SWP_FLAGS)
    except Exception as e:
        _log("启用任务栏点击最小化样式失败: %s" % e)


def _find_main_form():
    """获取主窗口 WinForms Form 对象, 供 UI 线程调度 Win32 拖拽/缩放消息."""
    try:
        from webview.platforms.winforms import BrowserView
        w = _main_window.get("win")
        uid = getattr(w, "uid", None)
        form = BrowserView.instances.get(uid) if uid is not None else None
        if form is None and BrowserView.instances:
            form = next(iter(BrowserView.instances.values()))
        return form
    except Exception:
        return None


def _ui_begin_invoke(fn):
    """在 WinForms UI 线程异步执行 Win32 窗口操作(绝不阻塞调用线程)."""
    return webview_guard.ui_begin_invoke(_find_main_form(), fn)


def _ui_call(fn, timeout=2.0):
    """在 WinForms UI 线程带超时执行 fn(底层 BeginInvoke + Event)."""
    return webview_guard.ui_call(_find_main_form(), fn, timeout=timeout)


# ---------------- 任务托盘 ----------------
WM_TRAY = 0x8001
WM_SHOW_APP = 0x8002  # 二次启动(点媒体卡片)唤醒主窗口
WM_COPYDATA = 0x004A  # 二次启动传递待打开的音视频文件路径
_WM_COPYDATA_OPEN_TAG = 0x47564F50  # "GVOP"
WM_DESTROY = 0x0002


class _COPYDATASTRUCT(ctypes.Structure):
    _fields_ = [
        ("dwData", ctypes.c_size_t),
        ("cbData", wt.DWORD),
        ("lpData", ctypes.c_void_p),
    ]
SW_HIDE, SW_SHOW, SW_MINIMIZE, SW_RESTORE = 0, 5, 6, 9
IDI_APPLICATION = 32512
LR_LOADFROMFILE = 0x0010
IMAGE_ICON = 1

_shell32 = ctypes.windll.shell32


def _icon_path():
    base = os.path.dirname(os.path.abspath(__file__))
    dirs = [base]
    if getattr(sys, "frozen", False):
        dirs += [os.path.dirname(sys.executable), getattr(sys, "_MEIPASS", base)]
    for d in dirs:
        p = os.path.join(d, "assets", "app.ico")
        if os.path.exists(p):
            return p
    return None


def _load_app_icon(cx=0, cy=0):
    """从 assets/app.ico 加载 HICON, 失败返回 None.

    cx/cy 为 0 时由系统按大图标尺寸取帧; 托盘这类小尺寸调用必须显式传
    SM_CXSMICON/SM_CYSMICON, 否则会拿大帧再被系统缩一次, 显示发糊.
    """
    p = _icon_path()
    if not p:
        return None
    _user32.LoadImageW.restype = wt.HICON
    _user32.LoadImageW.argtypes = [wt.HINSTANCE, ctypes.c_wchar_p, ctypes.c_uint,
                                   ctypes.c_int, ctypes.c_int, ctypes.c_uint]
    return _user32.LoadImageW(0, p, IMAGE_ICON, int(cx), int(cy), LR_LOADFROMFILE) or None


class _NID(ctypes.Structure):
    """NOTIFYICONDATAW(完整布局, 与 shellapi.h 一致: szTip 为 128 WCHAR)."""

    _fields_ = [
        ("cbSize", wt.DWORD),
        ("hWnd", wt.HWND),
        ("uID", wt.UINT),
        ("uFlags", wt.UINT),
        ("uCallbackMessage", wt.UINT),
        ("hIcon", wt.HICON),
        ("szTip", wt.WCHAR * 128),
        ("dwState", wt.DWORD),
        ("dwStateMask", wt.DWORD),
        ("szInfo", wt.WCHAR * 256),
        ("uTimeoutOrVersion", wt.UINT),
        ("szInfoTitle", wt.WCHAR * 64),
        ("dwInfoFlags", wt.DWORD),
        ("guidItem", ctypes.c_char * 16),
        ("hBalloonIcon", wt.HICON),
    ]


_tray = {"nid": None, "hwnd": None, "ready": False, "thread_id": 0, "menu_ts": 0.0}
_TRAY_CLASS = "MusicHubTrayWindow"
_TRAY_PROC_REF = None
_TRAY_CLASS_READY = False


class _WNDCLASSEXW(ctypes.Structure):
    _fields_ = [("cbSize", wt.UINT), ("style", wt.UINT),
                ("lpfnWndProc", ctypes.WINFUNCTYPE(ctypes.c_ssize_t, wt.HWND, wt.UINT,
                                                   ctypes.c_size_t, ctypes.c_ssize_t)),
                ("cbClsExtra", ctypes.c_int), ("cbWndExtra", ctypes.c_int),
                ("hInstance", wt.HINSTANCE), ("hIcon", wt.HICON), ("hCursor", wt.HANDLE),
                ("hbrBackground", wt.HBRUSH), ("lpszMenuName", wt.LPCWSTR),
                ("lpszClassName", wt.LPCWSTR), ("hIconSm", wt.HICON)]


# 托盘专用 user32 实例. ctypes 的 argtypes 挂在 DLL 对象上, 与 desktop_lyrics
# 共用 ctypes.windll.user32 会让双方的 RegisterClassExW 原型互相覆盖, 传入
# byref(另一个同名结构体)就会报 "expected LP__WNDCLASSEXW ..."; 单独加载一份
# 互不干扰(同一进程, 句柄通用).
_tray_u32 = ctypes.WinDLL("user32", use_last_error=True)
_tray_u32.RegisterClassExW.argtypes = [ctypes.POINTER(_WNDCLASSEXW)]
_tray_u32.RegisterClassExW.restype = wt.ATOM
_tray_u32.CreateWindowExW.argtypes = [wt.DWORD, wt.LPCWSTR, wt.LPCWSTR, wt.DWORD,
                                      wt.INT, wt.INT, wt.INT, wt.INT, wt.HWND, wt.HMENU,
                                      wt.HINSTANCE, wt.LPVOID]
_tray_u32.CreateWindowExW.restype = wt.HWND
_tray_u32.DefWindowProcW.argtypes = [wt.HWND, wt.UINT, ctypes.c_size_t, ctypes.c_ssize_t]
_tray_u32.DefWindowProcW.restype = ctypes.c_ssize_t
_tray_u32.GetMessageW.argtypes = [ctypes.POINTER(wt.MSG), wt.HWND, wt.UINT, wt.UINT]
_tray_u32.GetMessageW.restype = wt.BOOL
_tray_u32.TranslateMessage.argtypes = [ctypes.POINTER(wt.MSG)]
_tray_u32.DispatchMessageW.argtypes = [ctypes.POINTER(wt.MSG)]
_tray_u32.DispatchMessageW.restype = ctypes.c_ssize_t
_tray_u32.PostQuitMessage.argtypes = [ctypes.c_int]
_tray_u32.PostQuitMessage.restype = None

ctypes.windll.kernel32.GetModuleHandleW.argtypes = [wt.LPCWSTR]
ctypes.windll.kernel32.GetModuleHandleW.restype = wt.HINSTANCE
ctypes.windll.kernel32.GetCurrentThreadId.restype = wt.DWORD

# 托盘菜单必须先让 owner 成为前台窗口, 否则菜单能弹出来但鼠标点击会被当成"取消":
# 表现就是菜单一闪而过、命令不下发(应用就表现为"点了没反应")。
_user32.GetForegroundWindow.restype = wt.HWND
_user32.GetWindowThreadProcessId.argtypes = [wt.HWND, ctypes.POINTER(wt.DWORD)]
_user32.GetWindowThreadProcessId.restype = wt.DWORD
_user32.AttachThreadInput.argtypes = [wt.DWORD, wt.DWORD, wt.BOOL]
_user32.AttachThreadInput.restype = wt.BOOL
_user32.BringWindowToTop.argtypes = [wt.HWND]
_user32.BringWindowToTop.restype = wt.BOOL

_shell32.Shell_NotifyIconW.argtypes = [wt.DWORD, ctypes.POINTER(_NID)]
_shell32.Shell_NotifyIconW.restype = wt.BOOL


def _force_foreground(hwnd):
    """把 hwnd 抢到前台.

    跨进程直接 SetForegroundWindow 会被系统忽略(调用方不是前台进程),
    必须先 AttachThreadInput 到当前前台窗口所在线程, 借用它的输入状态。
    """
    fg = _user32.GetForegroundWindow()
    if fg == hwnd:
        return True
    tid_self = ctypes.windll.kernel32.GetCurrentThreadId()
    tid_fg = 0
    if fg:
        tid_fg = _user32.GetWindowThreadProcessId(fg, None)
    attached = False
    if tid_fg and tid_fg != tid_self:
        attached = bool(_user32.AttachThreadInput(tid_fg, tid_self, True))
    try:
        _user32.BringWindowToTop(hwnd)
        ok = bool(_user32.SetForegroundWindow(hwnd))
    finally:
        if attached:
            _user32.AttachThreadInput(tid_fg, tid_self, False)
    return ok


def _tray_remove():
    if _tray["nid"] is not None:
        _shell32.Shell_NotifyIconW(2, ctypes.byref(_tray["nid"]))  # NIM_DELETE
        _tray["nid"] = None


# ---------------- 任务栏按钮控制(ITaskbarList) ----------------
# 关闭窗口时要"缩到托盘"但仍保持窗口存在(最小化而非隐藏): 隐藏窗口无法被
# Windows 媒体卡片激活唤醒, 最小化可以。用 ITaskbarList 去掉任务栏按钮,
# 视觉上等价于收进托盘。
_CLSID_TASKBAR = "56FDF344-FD6D-11d0-958A-006097C9A090"
_IID_ITASKBAR = "56FDF342-FD6D-11d0-958A-006097C9A090"
_taskbar = {"obj": None, "tried": False}
_ole32 = ctypes.windll.ole32


def _taskbar_obj():
    """懒加载 ITaskbarList 实例, 失败返回 None."""
    if _taskbar["tried"]:
        return _taskbar["obj"]
    _taskbar["tried"] = True
    try:
        import uuid

        def gbuf(s):
            return ctypes.cast(
                ctypes.create_string_buffer(uuid.UUID(s).bytes_le, 16),
                ctypes.c_void_p)

        def vfn(ptr, i, restype, *argtypes):
            vtbl = ctypes.cast(ptr, ctypes.POINTER(ctypes.c_void_p))[0]
            fn = ctypes.cast(vtbl, ctypes.POINTER(ctypes.c_void_p))[i]
            return ctypes.cast(fn, ctypes.WINFUNCTYPE(restype, ctypes.c_void_p,
                                                      *argtypes))

        _ole32.CoInitializeEx.argtypes = [ctypes.c_void_p, wt.DWORD]
        _ole32.CoInitializeEx.restype = ctypes.c_long
        _ole32.CoInitializeEx(None, 2)
        _ole32.CoCreateInstance.argtypes = [ctypes.c_void_p, ctypes.c_void_p,
                                            wt.DWORD, ctypes.c_void_p,
                                            ctypes.POINTER(ctypes.c_void_p)]
        _ole32.CoCreateInstance.restype = ctypes.c_long
        obj = ctypes.c_void_p()
        hr = _ole32.CoCreateInstance(gbuf(_CLSID_TASKBAR), None, 1,
                                     gbuf(_IID_ITASKBAR), ctypes.byref(obj))
        if hr < 0 or not obj:
            return None
        init = vfn(obj, 3, ctypes.c_long)
        if init(obj) < 0:
            return None
        _taskbar["obj"] = obj
        return obj
    except Exception as e:
        _log("ITaskbarList 初始化失败: %s" % e)
        return None


def _taskbar_tab(hwnd, show):
    """显示/隐藏任务栏按钮 (show=True 为添加)."""
    obj = _taskbar_obj()
    if not obj:
        return
    try:
        def vfn(i, restype, *argtypes):
            vtbl = ctypes.cast(obj, ctypes.POINTER(ctypes.c_void_p))[0]
            fn = ctypes.cast(vtbl, ctypes.POINTER(ctypes.c_void_p))[i]
            return ctypes.cast(fn, ctypes.WINFUNCTYPE(restype, ctypes.c_void_p,
                                                      *argtypes))

        # vtable: HrInit=3, AddTab=4, DeleteTab=5
        (vfn(4, ctypes.c_long, wt.HWND) if show else vfn(5, ctypes.c_long, wt.HWND))(obj, hwnd)
    except Exception as e:
        _log("任务栏按钮切换失败: %s" % e)


def _tray_hide_window(hwnd):
    """关闭到托盘: 去掉任务栏按钮并最小化(保持窗口存在, 可被卡片激活唤醒)."""
    _taskbar_tab(hwnd, False)
    _user32.ShowWindow(hwnd, SW_MINIMIZE)
    # 卡片激活恢复窗口时不经过 _tray_show, 用轻量轮询补回任务栏按钮
    if not _tray.get("restore_watch"):
        _tray["restore_watch"] = True
        threading.Thread(target=_tray_restore_watch, daemon=True).start()


def _tray_restore_watch():
    """等待窗口被外部(媒体卡片/任务栏)恢复后, 补回任务栏按钮并结束监听."""
    for _ in range(240):  # 最多监听 2 分钟
        time.sleep(0.5)
        h = _find_hwnd()
        if not h:
            continue
        if not _user32.IsIconic(h) and _user32.IsWindowVisible(h):
            _taskbar_tab(h, True)
            _enable_taskbar_minimize(h)
            break
    _tray["restore_watch"] = False


def _tray_show():
    if _main_window.get("browser_fallback"):
        try:
            webbrowser.open(URL)
        except Exception as e:
            _log("浏览器回退打开失败: %s" % e)
        return
    # 所有 WinForms/Win32 恢复操作异步投递到 UI 线程, 避免托盘线程被同步 Invoke 卡死
    def _do():
        w = _main_window.get("win")
        if w is not None:
            try:
                form = _find_main_form()
                if form is not None:
                    import System.Windows.Forms as WinForms
                    form.WindowState = WinForms.FormWindowState.Normal
                    form.Show()
                    form.Activate()
                else:
                    w.restore()
                    w.show()
            except Exception as e:
                _log("托盘恢复(pywebview)失败: %s" % e)
        h = _find_hwnd()
        if not h:
            _log("托盘恢复失败: 未找到主窗口")
            return
        _log("托盘恢复: hwnd=%s iconic=%s visible=%s" % (
            h, bool(_user32.IsIconic(h)), bool(_user32.IsWindowVisible(h))))
        _user32.ShowWindow(h, SW_RESTORE)
        _user32.ShowWindow(h, SW_SHOW)
        _taskbar_tab(h, True)  # 恢复任务栏按钮
        _enable_taskbar_minimize(h)
        _user32.SetForegroundWindow(h)
        _user32.BringWindowToTop(h)

    _ui_begin_invoke(_do)


def _tray_menu():
    """在托盘窗口上弹出菜单. 托盘窗口仅作 owner, 不影响主窗口激活."""
    owner = _tray["hwnd"]
    menu = _user32.CreatePopupMenu()
    _user32.AppendMenuW(menu, 0, 1001, "显示 Galaxveil")
    _user32.AppendMenuW(menu, 0x400, 0, None)  # MF_SEPARATOR
    _user32.AppendMenuW(menu, 0, 1002, "退出")
    pt = wt.POINT()
    _user32.GetCursorPos(ctypes.byref(pt))
    # TrackPopupMenu 要求 owner 是前台窗口, 否则点菜单项只会被当作"取消"(返回 0)
    prev_fg = _user32.GetForegroundWindow()
    _force_foreground(owner)
    cmd = _user32.TrackPopupMenu(menu, 0x0000 | 0x0020 | 0x0100, pt.x, pt.y, 0, owner,
                                 None)  # LEFTALIGN|TOPALIGN|RETURNCMD
    _user32.PostMessageW(owner, 0x0000, 0, 0)  # WM_NULL: 让菜单立即收起
    _user32.DestroyMenu(menu)
    _log("托盘菜单命令: %s" % cmd)
    if cmd == 1001:
        _tray_show()
    elif cmd == 1002:
        _tray_quit()
    else:
        # 取消菜单: 把前台还给用户原来的窗口(托盘 owner 是不可见的辅助窗口)
        if prev_fg and prev_fg != owner and _user32.IsWindow(prev_fg):
            _force_foreground(prev_fg)


def _tray_quit():
    """托盘菜单「退出」: 真正结束整个程序.

    只给主窗口发 WM_CLOSE 只会关掉窗口, 后台的 HTTP 服务/托盘消息循环还在,
    进程不会退出, 表现就是"点了退出但托盘图标还在、程序没关掉"。
    这里先移除托盘图标、关窗口, 再直接结束进程(避免残留后台服务与 WebView2 子进程)。
    """
    _log("托盘退出: 结束进程")
    _tray_remove()
    h = _find_hwnd()
    if h:
        try:
            _user32.PostMessageW(h, 0x0010, 0, 0)  # WM_CLOSE: 先让窗口正常关闭
        except Exception:
            pass

    def _bye():
        time.sleep(0.6)
        os._exit(0)

    threading.Thread(target=_bye, daemon=True).start()


def _tray_wnd_proc(hwnd, msg, wparam, lparam):
    if msg == WM_COPYDATA and lparam:
        try:
            cds = ctypes.cast(lparam, ctypes.POINTER(_COPYDATASTRUCT)).contents
            if cds.dwData == _WM_COPYDATA_OPEN_TAG and 0 < cds.cbData <= 65536 and cds.lpData:
                raw = ctypes.string_at(cds.lpData, cds.cbData)
                paths = json.loads(raw.decode("utf-8"))
                if isinstance(paths, list) and paths:
                    added = server.enqueue_open_files(paths)
                    _log("收到外部打开文件请求: %d 个" % len(added))
                    _tray_show()
                    if added:
                        _dispatch_open_files_to_ui()
                return 1
        except Exception as e:
            _log("处理外部打开文件消息失败: %s" % e)
        return 0
    if msg == WM_SHOW_APP:
        # 二次启动(媒体卡片/开始菜单)请求: 唤醒主窗口
        _log("收到二次启动唤醒消息")
        _tray_show()
        return 0
    if msg == WM_TRAY:
        ev = lparam & 0xFFFF
        # 兼容传统 shell(WM_LBUTTONUP/DBLCLK) 与 Win11 24H2+ 新版通知区域
        # (左键=NIN_SELECT 0x0400, 右键=WM_CONTEXTMENU 0x007B)
        if ev in (0x0202, 0x0203, 0x0400):  # 左键抬起/双击/选择 -> 恢复窗口
            _log("托盘左键 0x%04X" % ev)
            _tray_show()
        elif ev in (0x0205, 0x007B):  # 右键抬起/上下文菜单 -> 弹菜单
            # 只认抬起: 若在按下(0x0204)时弹菜单, 松开后的 0x0205 会再弹一次
            now = time.monotonic()
            if now - _tray["menu_ts"] > 0.35:  # 两种事件码同时到达时去重
                _tray["menu_ts"] = now
                _log("托盘右键 0x%04X" % ev)
                _tray_menu()
        return 0
    if msg == WM_DESTROY:
        _tray_remove()
        _tray_u32.PostQuitMessage(0)
        return 0
    return _tray_u32.DefWindowProcW(hwnd, msg, wparam, lparam)


def _tray_thread_main():
    """托盘专属线程: 创建隐藏窗口 + 消息循环, 与 pywebview 的 WinForms 窗口完全解耦.

    旧实现子类化主窗口过程接收回调, 但 WinForms 会重置 wndproc, 导致托盘消息丢失。
    窗口类只注册一次, 重复启用时复用已有类。
    """
    global _TRAY_PROC_REF, _TRAY_CLASS_READY
    hinst = ctypes.windll.kernel32.GetModuleHandleW(None)
    _tray["thread_id"] = ctypes.windll.kernel32.GetCurrentThreadId()
    if not _TRAY_CLASS_READY:
        try:
            _TRAY_PROC_REF = ctypes.WINFUNCTYPE(
                ctypes.c_ssize_t, wt.HWND, wt.UINT, ctypes.c_size_t, ctypes.c_ssize_t)(
                _tray_wnd_proc)
            wc = _WNDCLASSEXW()
            wc.cbSize = ctypes.sizeof(_WNDCLASSEXW)
            wc.style = 0
            wc.lpfnWndProc = _TRAY_PROC_REF
            wc.cbClsExtra = wc.cbWndExtra = 0
            wc.hInstance = hinst
            wc.lpszClassName = _TRAY_CLASS
            atom = _tray_u32.RegisterClassExW(ctypes.byref(wc))
            if not atom and ctypes.get_last_error() != 1410:  # ERROR_CLASS_ALREADY_EXISTS
                _log("托盘窗口类注册失败(0x%X)" % ctypes.get_last_error())
                return
            _TRAY_CLASS_READY = True
        except Exception as e:
            _log("托盘窗口类注册异常: %s" % e)
            return
    hwnd = _tray_u32.CreateWindowExW(0x00000080, _TRAY_CLASS, "MusicHubTray", 0x80000000,
                                     0, 0, 0, 0, None, None, hinst, None)  # WS_EX_TOOLWINDOW|WS_POPUP
    if not hwnd:
        _log("托盘窗口创建失败(0x%X)" % ctypes.get_last_error())
        return
    # 管理员身份运行时放行低完整性进程发来的单实例唤醒/打开文件消息(UIPI)
    try:
        _user32.ChangeWindowMessageFilterEx.argtypes = [
            wt.HWND, wt.UINT, wt.DWORD, ctypes.c_void_p,
        ]
        _user32.ChangeWindowMessageFilterEx.restype = wt.BOOL
        _user32.ChangeWindowMessageFilterEx(hwnd, WM_COPYDATA, 1, None)  # MSGFLT_ALLOW
        _user32.ChangeWindowMessageFilterEx(hwnd, WM_SHOW_APP, 1, None)  # MSGFLT_ALLOW
    except Exception:
        pass
    _tray["hwnd"] = hwnd
    # 0 尺寸但必须保持「可见」: 不可见窗口无法成为前台窗口, 托盘菜单就会出现
    # "能弹出来、但点菜单项没反应"(点击被当成取消)
    _user32.ShowWindow(hwnd, 8)  # SW_SHOWNA: 显示但不激活

    # 托盘取系统小图标尺寸的帧, 避免大帧被系统二次缩放导致发糊
    sm_cx = _user32.GetSystemMetrics(49)  # SM_CXSMICON
    sm_cy = _user32.GetSystemMetrics(50)  # SM_CYSMICON
    hicon = _load_app_icon(sm_cx, sm_cy) or _load_app_icon()
    if not hicon:
        _user32.LoadIconW.restype = wt.HICON
        _user32.LoadIconW.argtypes = [wt.HINSTANCE, ctypes.c_void_p]
        hicon = _user32.LoadIconW(0, IDI_APPLICATION)
    nid = _NID()
    nid.cbSize = ctypes.sizeof(_NID)
    nid.hWnd = hwnd
    nid.uID = 1
    nid.uFlags = 0x1 | 0x2 | 0x4  # NIF_MESSAGE|NIF_ICON|NIF_TIP
    nid.uCallbackMessage = WM_TRAY
    nid.hIcon = hicon
    nid.szTip = "Galaxveil"
    if not _shell32.Shell_NotifyIconW(0, ctypes.byref(nid)):  # NIM_ADD
        _log("托盘图标注册失败(0x%X)" % ctypes.get_last_error())
        return
    _tray["nid"] = nid
    _tray["ready"] = True
    _log("托盘图标已就绪")
    # 应用图标同步给主窗口(任务栏显示), 稍后主窗口才存在
    def _sync_icon():
        big = _load_app_icon(_user32.GetSystemMetrics(11), _user32.GetSystemMetrics(12))
        small = _load_app_icon(sm_cx, sm_cy)
        for _ in range(20):
            time.sleep(0.3)
            h = _find_hwnd()
            if h and (big or small):
                # 大/小图标各用对应尺寸的帧, 任务栏与标题栏都不会被缩放糊掉
                if big:
                    _user32.SendMessageW(h, 0x007F, 1, big)  # WM_SETICON, ICON_BIG
                if small:
                    _user32.SendMessageW(h, 0x007F, 0, small)  # ICON_SMALL
                break
    threading.Thread(target=_sync_icon, daemon=True).start()

    msg = wt.MSG()
    while _user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
        _user32.TranslateMessage(ctypes.byref(msg))
        _user32.DispatchMessageW(ctypes.byref(msg))


def _setup_tray():
    if _tray["ready"]:
        return
    threading.Thread(target=_tray_thread_main, name="MusicHubTray", daemon=True).start()


# 应用内登录配置: 官方页面跑在真实 WebView2 里, 自行完成验证码/设备校验,
# 登录态落在 WebView2 Cookie 中, 回收后交给后端保存(绕开纯接口风控)。
_QQ_KEY_KEYS = ("qqmusic_key", "qm_keyst", "music_key", "skey", "qm36")
# 微信登录 y.qq.com 时不一定会写 uin, 只写 wxuin/p_uin/luin, 这些同样视为账号标识
_QQ_UIN_KEYS = ("uin", "p_uin", "luin", "wxuin")
_INAPP_LOGIN = {
    # 网易云: 官方登录页在后台预加载, 就绪后只显示对应的登录卡片
    "netease_qr": {
        "title": "网易云扫码登录",
        "url": "https://music.163.com/",
        "size": (620, 560),
        "hide_until_ready": ".mrc-modal-container",
        "ready": lambda f: bool(f.get("MUSIC_U")),
        "cookie": lambda f: "MUSIC_U=%s; NMTID=%s" % (f.get("MUSIC_U", ""),
                                                      f.get("NMTID", "")),
        "api": "/api/netease/manual",
    },
    "netease_phone": {
        "title": "网易云手机号登录",
        "url": "https://music.163.com/",
        "size": (620, 540),
        "hide_until_ready": "#captcha-login-box",
        "ready": lambda f: bool(f.get("MUSIC_U")),
        "cookie": lambda f: "MUSIC_U=%s; NMTID=%s" % (f.get("MUSIC_U", ""),
                                                      f.get("NMTID", "")),
        "api": "/api/netease/manual",
    },
    "qq": {
        "title": "QQ音乐登录",
        "url": "https://y.qq.com/",
        "ready": lambda f: any(f.get(k) for k in _QQ_UIN_KEYS) and any(
            f.get(k) for k in _QQ_KEY_KEYS),
        "cookie": lambda f: "; ".join("%s=%s" % (k, v) for k, v in f.items() if v),
        "api": "/api/qq/manual",
    },
    "douyin": {
        "title": "抖音登录",
        "url": "https://www.douyin.com/",
        "ready": lambda f: bool(f.get("sessionid") or f.get("sid_tt")),
        "cookie": lambda f: "; ".join("%s=%s" % (k, v) for k, v in f.items() if v),
        "api": "/api/douyin/manual",
    },
    "douyu": {
        "title": "斗鱼登录",
        # 直接开 passport.douyu.com/index/login 会提示「参数错误」(缺 OAuth 参数),
        # 改为进主站后点「登录」按钮弹官方登录框, Cookie 也落在 www.douyu.com 域。
        "url": "https://www.douyu.com/",
        "ready": lambda f: bool(f.get("acf_uid") and (f.get("acf_auth") or f.get("acf_ltkid") or f.get("acf_stk"))),
        "cookie": lambda f: "; ".join("%s=%s" % (k, v) for k, v in f.items() if v),
        "api": "/api/douyu/manual",
    },
}
_inapp_busy = {name: threading.Event() for name in _INAPP_LOGIN}
_inapp_login_seq = [0]
_inapp_login_token = {}
# 预加载状态: ready=官方登录卡片已就绪, shown=窗口已显示
_inapp_state = {name: {"ready": False, "shown": False} for name in _INAPP_LOGIN}
_inapp_auto_show = {name: True for name in _INAPP_LOGIN}


_DOUYIN_LOGIN_SCRIPT = r"""
(function () {
  var nodes = document.querySelectorAll("p, span, div, li");
  for (var i = 0; i < nodes.length; i++) {
    if (((nodes[i].textContent) || "").trim() === "登录" && nodes[i].children.length === 0) {
      nodes[i].click();
      return "clicked";
    }
  }
  return "no_button";
})()
"""
_DOUYIN_QR_TAB_SCRIPT = r"""
(function () {
  var nodes = document.querySelectorAll("p, span, div, li");
  for (var i = 0; i < nodes.length; i++) {
    var t = ((nodes[i].textContent) || "").trim();
    if ((t === "扫码登录" || t === "二维码登录") && nodes[i].children.length === 0) {
      nodes[i].click();
      return "clicked";
    }
  }
  return "no_qr_tab";
})()
"""
# 斗鱼: 进主站后点顶部「登录」，弹出官方登录框（passport 直连会报参数错误）
_DOUYU_LOGIN_SCRIPT = r"""
(function () {
  if (window.__MH_DY_LOGIN__) return;
  window.__MH_DY_LOGIN__ = true;
  var tries = 0;
  var timer = setInterval(function () {
    if (++tries > 40) { clearInterval(timer); return; }
    var nodes = document.querySelectorAll("a, span, div, button, li");
    for (var i = 0; i < nodes.length; i++) {
      var t = ((nodes[i].textContent) || "").trim();
      if ((t === "登录" || t === "登录/注册" || t === "登录 / 注册") &&
          nodes[i].children.length === 0) {
        nodes[i].click();
        clearInterval(timer);
        return;
      }
    }
  }, 600);
})()
"""
_inapp_windows = {}       # source -> (Window, queue.Queue)
_inapp_win_lock = threading.Lock()
_douyin_qr_lock = threading.Lock()
_douyin_qr = {"png": b"", "busy": False, "error": "", "ts": 0.0, "cancel": False}
_douyin_search_lock = threading.Lock()
_douyin_favorites_lock = threading.Lock()

# 搜索接口需要页面 JS 生成 a_bogus/msToken 签名；纯 HTTP 会返回 verify_check。
# 这里在真实页面内挂 XHR/fetch 钩子，由抖音自己的脚本签名，Python 只回收响应 JSON。
_DOUYIN_SEARCH_HOOK = r"""
(function () {
  if (window.__MH_SEARCH_HOOK__) return;
  window.__MH_SEARCH_HOOK__ = true;
  window.__MH_SEARCH__ = [];
  function keep(u, t) {
    try {
      if (/general\/search|search\/single|search\/item/.test(u || "")) {
        window.__MH_SEARCH__.push({ u: u, b: String(t).slice(0, 800000) });
      }
    } catch (e) {}
  }
  try {
    var of = window.fetch;
    window.fetch = function (input, init) {
      return of.apply(this, arguments).then(function (res) {
        try {
          res.clone().text().then(function (t) {
            keep(typeof input === "string" ? input : (input && input.url) || "", t);
          });
        } catch (e) {}
        return res;
      });
    };
  } catch (e) {}
  try {
    var oo = XMLHttpRequest.prototype.open, os = XMLHttpRequest.prototype.send;
    XMLHttpRequest.prototype.open = function (m, u) {
      this.__mh_url = u;
      return oo.apply(this, arguments);
    };
    XMLHttpRequest.prototype.send = function () {
      var self = this;
      this.addEventListener("load", function () {
        keep(self.__mh_url, self.responseText);
      });
      return os.apply(this, arguments);
    };
  } catch (e) {}
})()
"""
_DOUYIN_SEARCH_READ = r"""
(function () {
  var arr = window.__MH_SEARCH__ || [];
  return JSON.stringify(arr.slice(-8));
})()
"""

_DOUYIN_FAVORITES_HOOK = r"""
(function () {
  if (window.__MH_FAV_HOOK__) return;
  window.__MH_FAV_HOOK__ = true;
  window.__MH_FAV__ = [];
  function keep(u, t) {
    try {
      u = String(u || ""); t = String(t || "");
      if (!/collect|favorite|aweme\/post|user\/self/.test(u)) return;
      if (!t || t.charAt(0) !== "{") return;
      window.__MH_FAV__.push({ u: u, b: t.slice(0, 1200000) });
      if (window.__MH_FAV__.length > 40) window.__MH_FAV__.shift();
    } catch (e) {}
  }
  try {
    var of = window.fetch;
    window.fetch = function (input, init) {
      return of.apply(this, arguments).then(function (res) {
        try {
          res.clone().text().then(function (t) {
            keep(typeof input === "string" ? input : (input && input.url) || "", t);
          });
        } catch (e) {}
        return res;
      });
    };
  } catch (e) {}
  try {
    var oo = XMLHttpRequest.prototype.open, os = XMLHttpRequest.prototype.send;
    XMLHttpRequest.prototype.open = function (m, u) {
      this.__mh_url = u;
      return oo.apply(this, arguments);
    };
    XMLHttpRequest.prototype.send = function () {
      var self = this;
      this.addEventListener("load", function () {
        keep(self.__mh_url, self.responseText);
      });
      return os.apply(this, arguments);
    };
  } catch (e) {}
  function scan() {
    try {
      var nodes = document.querySelectorAll('a[href*="/video/"]');
      var out = [];
      for (var i = 0; i < nodes.length; i++) {
        var m = (nodes[i].getAttribute("href") || "").match(/\/video\/(\d{6,24})/);
        if (m && out.indexOf(m[1]) === -1) out.push(m[1]);
      }
      if (out.length) window.__MH_FAV_IDS__ = out;
    } catch (e) {}
  }
  document.addEventListener("DOMContentLoaded", scan);
  [800, 2000, 4000, 7000].forEach(function (ms) { setTimeout(scan, ms); });
})()
"""
_DOUYIN_FAVORITES_READ = r"""
(function () {
  return JSON.stringify({ responses: window.__MH_FAV__ || [], ids: window.__MH_FAV_IDS__ || [] });
})()
"""

_DOUYIN_FAVORITES_SCROLL = r"""
(function () {
  var sels = [".scroll-y", "[class*=scroll]", "main", "body"];
  for (var i = 0; i < sels.length; i++) {
    var el = document.querySelector(sels[i]);
    if (el && (el.scrollHeight > el.clientHeight + 50 || i === sels.length - 1)) {
      el.scrollTop = el.scrollHeight;
      window.scrollTo(0, document.body.scrollHeight);
      break;
    }
  }
  try {
    var tabs = document.querySelectorAll("div, span, li, a");
    for (var j = 0; j < tabs.length; j++) {
      var t = (tabs[j].textContent || "").trim();
      if ((t === "收藏" || t === "我的收藏") && tabs[j].children.length === 0) {
        tabs[j].click();
        return "tab";
      }
    }
  } catch (e) {}
  return "scroll";
})()
"""


_DOUYIN_SEARCH_TAB_SCRIPT = r"""
(function () {
  var nodes = document.querySelectorAll("div, span, li, a");
  for (var i = 0; i < nodes.length; i++) {
    var t = ((nodes[i].textContent) || "").trim();
    if (t === "视频" && nodes[i].children.length === 0) {
      nodes[i].click();
      return "clicked";
    }
  }
  return "no_tab";
})()
"""

# 登录成功后页面顶栏的"登录"按钮会消失; 用它校验真实登录, 避免把匿名 session 当成登录成功
_DOUYIN_LOGIN_CHECK_JS = r"""
(function () {
  if (document.readyState !== 'complete') { window.__MH_LOGIN_CHECK__ = ''; return 1; }
  var btns = document.querySelectorAll('button');
  var hasLogin = false;
  for (var i = 0; i < btns.length; i++) {
    var t = (btns[i].textContent || '').trim();
    if (t === '登录' || t === '登录/注册') {
      var r = btns[i].getBoundingClientRect();
      if (r.width > 0 && r.height > 0) { hasLogin = true; break; }
    }
  }
  window.__MH_LOGIN_CHECK__ = JSON.stringify({
    logged: !hasLogin, href: location.href
  });
  return 1;
})()
"""


def _douyin_collected_awemes(j, out, seen):
    """递归收集收藏接口响应里的 aweme 对象。"""
    if isinstance(j, dict):
        aid = j.get("aweme_id") or j.get("item_id") or j.get("id")
        music = j.get("music")
        title = j.get("desc") or (music.get("title") if isinstance(music, dict) else "")
        if str(aid or "").isdigit() and (title or j.get("video") or music):
            k = str(aid)
            if k not in seen:
                seen.add(k)
                out.append(j)
        for v in j.values():
            if isinstance(v, (dict, list)):
                _douyin_collected_awemes(v, out, seen)
    elif isinstance(j, list):
        for v in j:
            _douyin_collected_awemes(v, out, seen)


def _douyin_favorites_from_payload(payloads, limit):
    awemes, seen = [], set()
    for p in payloads or []:
        try:
            j = json.loads((p or {}).get("b") or "{}")
        except Exception:
            continue
        _douyin_collected_awemes(j, awemes, seen)
    return DouyinParser.songs_from_awemes(awemes, limit)


def _douyin_search_submit_script(keyword):
    """页面内提交搜索词，触发带签名的搜索请求。"""
    return r"""
(function () {
  var input = document.querySelector('input[data-e2e="searchbar-input"]');
  if (!input) return "no_input";
  var setter = Object.getOwnPropertyDescriptor(window.HTMLInputElement.prototype, "value").set;
  setter.call(input, %s);
  input.dispatchEvent(new Event("input", {bubbles: true}));
  input.dispatchEvent(new Event("change", {bubbles: true}));
  ["keydown", "keypress", "keyup"].forEach(function (t) {
    input.dispatchEvent(new KeyboardEvent(t, {key: "Enter", code: "Enter",
      keyCode: 13, which: 13, bubbles: true}));
  });
  return "submitted";
})()
""" % json.dumps(keyword)


def _douyin_search_tracks(payloads):
    """从捕获的搜索响应中提取音乐卡片里的曲目(带 mp3 play_url)。"""
    out = []
    for p in payloads or []:
        body = (p or {}).get("b") or ""
        if not body:
            continue
        for line in body.split("\n"):
            s = line.strip()
            if not s.startswith("{"):
                continue
            try:
                j = json.loads(s)
            except Exception:
                continue
            for row in j.get("data") or []:
                if not isinstance(row, dict):
                    continue
                groups = (row.get("music") or {}).get("music_list") or []
                for grp in groups:
                    for track in (grp or {}).get("music") or []:
                        if isinstance(track, dict) and track.get("title"):
                            out.append(track)
    return out


def _douyin_search_items(payloads):
    """从捕获的搜索响应 JSON 中提取 aweme 列表。"""
    out = []
    for p in payloads or []:
        try:
            j = json.loads((p or {}).get("b") or "{}")
        except Exception:
            continue
        rows = j.get("data") or j.get("aweme_list") or []
        if not isinstance(rows, list):
            continue
        for row in rows:
            if not isinstance(row, dict):
                continue
            aw = row.get("aweme_info") or row.get("aweme_detail")
            if not isinstance(aw, dict) and row.get("aweme_id"):
                aw = row
            if isinstance(aw, dict) and aw.get("aweme_id"):
                out.append(aw)
    return out


def _webview_cookies_for(win, urls):
    """按指定站点读取 WebView2 Cookie(不依赖窗口当前 URL).

    pywebview 的 win.get_cookies() 底层是 CookieManager.GetCookiesAsync(self.url),
    只返回「当前 URL 所属域」的 Cookie。微信登录 QQ 音乐时会先跳到
    open.weixin.qq.com, 此时 y.qq.com 的 uin/qm_keyst 取不到, 表现为
    「扫码登录成功但无法自动提取」。这里改为主动查询登录相关站点。
    """
    wv = getattr(getattr(win, "native", None), "webview", None)
    urls = [u for u in (urls or []) if u]
    if wv is None or not urls:
        return {}
    try:
        from System import Action
        from System.Collections.Generic import List
        from System.Threading import ManualResetEvent
        from System.Threading.Tasks import Task
        from Microsoft.Web.WebView2.Core import CoreWebView2Cookie
    except Exception:
        return {}

    out = {}
    done = ManualResetEvent(False)
    pending = {"n": len(urls)}

    def _finish():
        pending["n"] -= 1
        if pending["n"] <= 0:
            done.Set()

    def _collect(cookies):
        try:
            for c in cookies or []:
                name = getattr(c, "Name", "")
                value = getattr(c, "Value", "")
                if name and value:
                    out[str(name)] = str(value)
        except Exception:
            pass
        _finish()

    def _on_task(task):
        try:
            cookies = list(task.Result)
        except Exception:
            cookies = []
        # CoreWebView2Cookie 的属性只能在 UI 线程读取(异步投递, 避免同步 Invoke 死锁)
        try:
            if not webview_guard.ui_begin_invoke(wv, lambda: _collect(cookies)):
                _finish()
        except Exception:
            _finish()

    def _start():
        try:
            manager = wv.CoreWebView2.CookieManager
            for u in urls:
                manager.GetCookiesAsync(u).ContinueWith(
                    Action[Task[List[CoreWebView2Cookie]]](_on_task))
        except Exception:
            done.Set()

    try:
        if not webview_guard.ui_begin_invoke(wv, _start):
            return {}
    except Exception:
        return {}
    done.WaitOne(3000)
    return out


_login_popup_state = {"count": 0, "prev": True}
_login_popup_lock = threading.Lock()


# 官方登录窗口的「离屏渲染」状态: 隐藏窗口截不到帧, 需要挪到屏幕外并显示
_NE_RENDER = {"hwnd": None}
SWP_NOSIZE = 0x0001
SWP_NOZORDER = 0x0004
SWP_NOACTIVATE = 0x0010
SW_SHOWNOACTIVATE = 4


def _window_hwnd(win):
    """取 pywebview 窗口对应的 WinForms 窗体句柄."""
    try:
        from webview.platforms.winforms import BrowserView
        form = BrowserView.instances.get(getattr(win, "uid", None))
        if form is None:
            return None
        return int(form.Handle.ToInt64())
    except Exception:
        return None


def _ne_show_offscreen(win):
    """把隐藏的官方登录窗口挪到屏幕外显示(不激活), 让它真正渲染.

    隐藏窗口没有可见的 WebView2 表面, CDP 的 Page.captureScreenshot 拿不到帧,
    也就没法把官方「安全验证」画到应用弹窗里。窗口只平移不改尺寸(改尺寸会让
    页面布局错乱), 放在屏幕外用户看不到, 不激活、也不占任务栏。
    """
    hwnd = _window_hwnd(win)
    if not hwnd:
        return False
    if _NE_RENDER.get("hwnd") == hwnd:
        return True
    try:
        _user32.SetWindowPos.argtypes = [wt.HWND, wt.HWND, ctypes.c_int, ctypes.c_int,
                                         ctypes.c_int, ctypes.c_int, ctypes.c_uint]
        _user32.SetWindowPos.restype = wt.BOOL
        _user32.SetWindowPos(wt.HWND(hwnd), None, -4000, -4000, 0, 0,
                             SWP_NOSIZE | SWP_NOZORDER | SWP_NOACTIVATE)
        _user32.ShowWindow(wt.HWND(hwnd), SW_SHOWNOACTIVATE)
        _taskbar_tab(hwnd, False)
        _NE_RENDER["hwnd"] = hwnd
        return True
    except Exception as e:
        _log("登录窗口离屏渲染失败: %s" % e)
        return False


def _login_popup_guard(enable):
    """登录期间禁止把弹窗导航交给系统浏览器.

    pywebview 默认 OPEN_EXTERNAL_LINKS_IN_BROWSER=True: 登录页里 window.open /
    target=_blank 会在系统浏览器打开。微信登录正好走这种弹窗, 扫码完成后 Cookie
    落在外部浏览器, WebView2 配置里什么都没有, 于是「登录成功却无法自动提取」。
    登录期间临时关闭该开关(可重入计数), 结束后恢复。
    """
    with _login_popup_lock:
        if enable:
            if _login_popup_state["count"] == 0:
                _login_popup_state["prev"] = webview.settings.get(
                    "OPEN_EXTERNAL_LINKS_IN_BROWSER", True)
                webview.settings["OPEN_EXTERNAL_LINKS_IN_BROWSER"] = False
            _login_popup_state["count"] += 1
        else:
            _login_popup_state["count"] = max(0, _login_popup_state["count"] - 1)
            if _login_popup_state["count"] == 0:
                webview.settings["OPEN_EXTERNAL_LINKS_IN_BROWSER"] = \
                    _login_popup_state["prev"]


def _cdp_call(win, method, params=None, timeout=15):
    """在主窗口 WebView2 上执行一条 CDP 命令, 返回解析后的 dict(None 表示失败)."""
    wv = getattr(getattr(win, "native", None), "webview", None)
    if wv is None:
        return None
    try:
        from System import Action
        from System.Threading import ManualResetEvent
    except Exception:
        return None
    done = ManualResetEvent(False)
    box = {}

    def _start():
        try:
            task = wv.CoreWebView2.CallDevToolsProtocolMethodAsync(
                method, json.dumps(params or {}))
        except Exception as e:
            box["e"] = e
            done.Set()
            return

        def _cont(t):
            try:
                box["r"] = t.Result
            except Exception as e:
                box["e"] = e
            done.Set()

        try:
            task.ContinueWith(Action[type(task)](_cont))
        except Exception as e:
            box["e"] = e
            done.Set()

    try:
        if not webview_guard.ui_begin_invoke(wv, _start):
            return None
    except Exception:
        return None
    done.WaitOne(int(timeout * 1000))
    raw = box.get("r")
    if isinstance(raw, str):
        try:
            return json.loads(raw)
        except Exception:
            return None
    return None


def _cdp_eval(win, expression, timeout=15):
    """在窗口主文档里执行脚本并取回结果, 不经过 pywebview 的事件门控.

    pywebview 的 win.evaluate_js() 会先等窗口的 _pywebviewready 事件, 而 load_url()
    会把它清掉; 隐藏的预加载窗口不一定能重新置位, 于是每次调用都要等满 20 秒再抛
    "Main window failed to start"。直接走 CDP Runtime.evaluate 可以完全绕开这套机制。
    """
    res = _cdp_call(win, "Runtime.evaluate", {
        "expression": expression, "returnByValue": True, "userGesture": True}, timeout)
    if not isinstance(res, dict) or res.get("exceptionDetails"):
        return None
    return (res.get("result") or {}).get("value")


def _cdp_run(win, expression, timeout=15):
    """执行脚本并只关心是否成功(脚本本身不需要返回值时用)."""
    res = _cdp_call(win, "Runtime.evaluate", {
        "expression": expression, "returnByValue": True, "userGesture": True}, timeout)
    return isinstance(res, dict) and not res.get("exceptionDetails")


def _cdp_all_cookies(win, needle="douyu"):
    """用 CDP 读取全部 Cookie(含 httpOnly 与各子域).

    CookieManager.GetCookiesAsync(url) 只返回与该 URL 匹配的部分, 斗鱼登录后
    acf_did / acf_jwt_token 等会落在别的子域, 漏掉后取流和发弹幕都会被拒。
    """
    res = _cdp_call(win, "Network.getAllCookies", {}, 10)
    out = {}
    for c in (res or {}).get("cookies") or []:
        try:
            host = str(c.get("domain") or "")
            if needle and needle not in host:
                continue
            name = str(c.get("name") or "")
            val = str(c.get("value") or "")
        except Exception:
            continue
        if name and val:
            out[name] = val
    return out


# 斗鱼弹幕: ws 长连接会被服务端按会话风控拒绝(chatres res=288), 但官方页面
# 里真实输入+回车可以正常发出。这里用一个常驻隐藏窗口复用, 只在直连失败时回退。
_douyu_page = {"win": None, "room": 0, "at": 0.0}
_douyu_page_lock = threading.RLock()
_douyu_page_boot = {"rid": 0}


def _start_douyu_page_async(rid):
    """后台建页面窗口, 避免轮询请求被 15 秒的页面加载卡住."""
    if _douyu_page_boot.get("rid") == rid:
        return

    def _run():
        _douyu_page_boot["rid"] = rid
        try:
            _douyu_page_ensure(rid)
        except Exception:
            pass
        finally:
            _douyu_page_boot["rid"] = 0

    threading.Thread(target=_run, name="douyu-page-boot", daemon=True).start()


def _destroy_window_async(win):
    if win is None:
        return
    threading.Thread(target=lambda: _safe_destroy_win(win), daemon=True).start()


def _safe_destroy_win(win):
    try:
        win.destroy()
    except Exception:
        pass


def _douyu_page_keep(rid):
    """仅在已创建斗鱼弹幕回退页面时刷新存活时间(不在每次轮询时主动拉起隐藏 WebView2)."""
    try:
        rid = int(rid or 0)
    except Exception:
        rid = 0
    if rid <= 0:
        return False
    win = _douyu_page.get("win")
    if win is None:
        return False
    if _douyu_page.get("room") == rid:
        _douyu_page["at"] = time.time()
        return True
    _douyu_page.update({"win": None, "room": 0, "at": 0.0})
    _destroy_window_async(win)
    return False


def _douyu_page_release(rid=0):
    """关闭直播间时异步释放回退页面窗口(不阻塞 HTTP 线程)."""
    win = _douyu_page.get("win")
    _douyu_page.update({"win": None, "room": 0, "at": 0.0})
    _destroy_window_async(win)
    return True


def _douyu_page_idle_loop():
    """离开直播间后前端不再轮询, 90 秒后自动释放页面, 避免常驻占内存."""
    while True:
        time.sleep(30)
        try:
            win = _douyu_page.get("win")
            at = _douyu_page.get("at") or 0.0
            if win is not None and at and (time.time() - at > 90.0):
                _log("斗鱼弹幕页面闲置, 自动释放")
                _douyu_page_release()
        except Exception:
            pass

# 在页面加载前挂 WebSocket 钩子: 收集官方页面收到的弹幕, 同时让发送走页面 UI。
# 这样实时弹幕和发送共用同一个会话, 不会再互相顶掉。
_DOUYU_DM_HOOK = r"""
(function () {
  try {
    if (window.__MH_DM_HOOK__) return;
    window.__MH_DM_HOOK__ = true;
    window.__MH_DM__ = [];
    window.__MH_DM_SEQ__ = 0;
    var OW = window.WebSocket;
    function WS(u, p) {
      var w = new OW(u, p);
      try {
        w.addEventListener('message', function (e) {
          try {
            var s = (typeof e.data === 'string') ? e.data :
              new TextDecoder('utf-8', {fatal: false}).decode(new Uint8Array(e.data));
            if (s && s.indexOf('type@=chatmsg') >= 0) {
              window.__MH_DM_SEQ__ += 1;
              window.__MH_DM__.push({id: window.__MH_DM_SEQ__, t: String(s).slice(0, 1500)});
              if (window.__MH_DM__.length > 300) window.__MH_DM__.splice(0, 150);
            }
          } catch (x) {}
        });
      } catch (x) {}
      return w;
    }
    WS.prototype = OW.prototype;
    WS.CONNECTING = 0; WS.OPEN = 1; WS.CLOSING = 2; WS.CLOSED = 3;
    window.WebSocket = WS;
  } catch (e) {}
})();
"""


def _parse_douyu_dm(frame):
    """把页面 ws 收到的 chatmsg 帧转成前端用的弹幕条目."""
    try:
        fields = {}
        for seg in str(frame).replace("\x00", "").split("/"):
            if "@=" in seg:
                k, v = seg.split("@=", 1)
                fields[k] = v
        if fields.get("type") != "chatmsg":
            return None
        un = DouyuParser.stt_unescape
        col = str(fields.get("col") or "0")
        return {"type": "dm",
                "text": un(fields.get("txt") or ""),
                "user": un(fields.get("nn") or ""),
                "color": int(col) if col.isdigit() else 0,
                "ts": time.time()}
    except Exception:
        return None


def _douyu_page_ready(win):
    res = _cdp_call(win, "Runtime.evaluate", {
        "expression": "document.querySelector('.ChatSend-txt')?'y':'n'",
        "returnByValue": True}, 6)
    return bool(res) and (res.get("result") or {}).get("value") == "y"


def _cdp_wait_ready(win, timeout=8.0):
    """等窗口的 CDP 真正可用(刚创建的窗口 native 还没就绪, 直接调用会等到超时)."""
    deadline = time.time() + timeout
    while time.time() < deadline:
        if _cdp_call(win, "Runtime.evaluate", {
                "expression": "1", "returnByValue": True}, 2):
            return True
        time.sleep(0.15)
    return False


def _cdp_set_cookies(win, cookies):
    """批量注入 Cookie: 逐个 setCookie 要 22 次往返, 批量只要 1 次."""
    items = []
    for k, v in (cookies or {}).items():
        if not k or not v:
            continue
        items.append({"name": str(k), "value": str(v), "domain": ".douyu.com",
                      "path": "/", "secure": True, "httpOnly": False})
    if not items:
        return False
    return bool(_cdp_call(win, "Network.setCookies", {"cookies": items}, 8))


# 隐藏页只用来发弹幕: 页面自带的直播播放器一旦真播起来, 就会和主播放器双路拉流,
# 还会在系统里抢音频会话、压低其它应用的媒体音量. 这里从两处掐死:
# 1) CDP 阻断 HTTP-FLV/HLS 流请求, 页面根本拿不到流数据;
# 2) 注入脚本把 play() 置空, 并把所有 media 元素静音暂停.
_DOUYU_PAGE_SILENCE_JS = """
(function(){
  var mute=function(el){try{el.muted=true;el.volume=0;el.autoplay=false;if(!el.paused)el.pause();}catch(e){}};
  var scan=function(){try{var l=document.querySelectorAll('video,audio');for(var i=0;i<l.length;i++)mute(l[i]);}catch(e){}};
  try{
    var p=HTMLMediaElement.prototype;
    p.play=function(){mute(this);return Promise.resolve();};
    Object.defineProperty(p,'volume',{configurable:true,get:function(){return 0;},set:function(){}});
    Object.defineProperty(p,'muted',{configurable:true,get:function(){return true;},set:function(){}});
  }catch(e){}
  scan();
  if(document.readyState==='loading'){document.addEventListener('DOMContentLoaded',scan,true);}
  setInterval(scan,800);
  try{new MutationObserver(scan).observe(document.documentElement,{childList:true,subtree:true});}catch(e){}
})();
"""


def _cdp_silence_media(win):
    """让隐藏的斗鱼页面彻底不出声、不拉流, 只保留聊天与发送能力."""
    _cdp_call(win, "Page.addScriptToEvaluateOnNewDocument",
              {"source": _DOUYU_PAGE_SILENCE_JS}, 8)
    _cdp_call(win, "Runtime.evaluate",
              {"expression": _DOUYU_PAGE_SILENCE_JS, "returnByValue": True}, 8)
    _cdp_call(win, "Network.enable", {}, 8)
    _cdp_call(win, "Network.setBlockedURLs", {"urls": ["*.flv*", "*.m3u8*"]}, 8)


def _douyu_page_ensure(rid):
    """准备页面窗口并加载房间页, 返回可用窗口或 None."""
    win = _douyu_page.get("win")
    if win is not None and _douyu_page.get("room") == rid:
        if _cdp_call(win, "Runtime.evaluate", {
                "expression": "1", "returnByValue": True}, 3):
            return win
        _douyu_page["win"] = None
    if win is not None:
        try:
            win.destroy()
        except Exception:
            pass
        _douyu_page["win"] = None

    # 直接导航到房间页(页面自己先加载), 随后再补 Cookie 并 reload, 省掉空白页等待
    win = webview.create_window(
        "斗鱼弹幕", "https://www.douyu.com/%d" % rid,
        width=1080, height=760, hidden=True, focus=False)
    if win is None:
        return None
    if not _cdp_wait_ready(win, 8.0):
        _log("斗鱼弹幕页面 CDP 未就绪, 放弃")
        try:
            win.destroy()
        except Exception:
            pass
        return None
    # 先掐掉页面自己的播放能力(流请求 + play()), 再补 Cookie 与 reload
    _cdp_silence_media(win)
    try:
        cookies = douyu_provider.account.export_cookie() or {}
    except Exception:
        cookies = {}
    if _cdp_set_cookies(win, cookies):
        _cdp_call(win, "Page.reload", {"ignoreCache": False}, 6)
    for _ in range(50):
        time.sleep(0.25)
        if _douyu_page_ready(win):
            _douyu_page.update({"win": win, "room": rid, "at": time.time()})
            _log("斗鱼弹幕页面已就绪: room=%s" % rid)
            return win
    try:
        win.destroy()
    except Exception:
        pass
    return None


def _douyu_page_send(room_id, text):
    """在官方页面里真实输入并回车发送弹幕(绕过 ws 会话风控)."""
    try:
        rid = int(room_id or 0)
    except Exception:
        rid = 0
    text = str(text or "").strip()
    if rid <= 0 or not text:
        return {"ok": False, "error": "房间号或弹幕内容无效"}
    with _douyu_page_lock:
        win = _douyu_page_ensure(rid)
        if win is None:
            return {"ok": False, "error": "无法打开斗鱼房间页发送弹幕"}
        _cdp_call(win, "Runtime.evaluate", {
            "expression": "(function(){var e=document.querySelector('.ChatSend-txt');"
                          "if(!e)return 'no';e.focus();return 'ok';})()",
            "returnByValue": True}, 8)
        time.sleep(0.3)
        _cdp_call(win, "Input.insertText", {"text": text}, 8)
        time.sleep(0.4)
        _cdp_call(win, "Input.dispatchKeyEvent", {
            "type": "keyDown", "windowsVirtualKeyCode": 13, "nativeVirtualKeyCode": 13,
            "key": "Enter", "code": "Enter", "text": "\r", "unmodifiedText": "\r"}, 8)
        _cdp_call(win, "Input.dispatchKeyEvent", {
            "type": "keyUp", "windowsVirtualKeyCode": 13, "nativeVirtualKeyCode": 13,
            "key": "Enter", "code": "Enter"}, 8)
        for _ in range(7):
            time.sleep(0.8)
            res = _cdp_call(win, "Runtime.evaluate", {
                "expression": "(document.body.innerText||'').indexOf(%s)>=0?'y':'n'"
                              % json.dumps(text),
                "returnByValue": True}, 6)
            done = bool(res) and (res.get("result") or {}).get("value") == "y"
            if done:
                break
        # 页面保持常驻: 复用后发送约 0.4 秒; 实时弹幕仍走原有 ws, 两者互不影响
        _douyu_page["at"] = time.time()
        if done:
            return {"ok": True, "via": "page"}
        return {"ok": False, "error": "斗鱼页面未确认弹幕发送成功"}


def _douyu_page_poll(room_id, since=0):
    """从常驻页面窗口取实时弹幕(与该页面的发送共用同一个会话)."""
    try:
        rid = int(room_id or 0)
    except Exception:
        rid = 0
    try:
        since_i = int(since or 0)
    except Exception:
        since_i = 0
    if rid <= 0:
        return None
    win = _douyu_page.get("win")
    if win is None or _douyu_page.get("room") != rid:
        # 首次进入该房间: 后台准备页面, 本次先返回"连接中", 不阻塞轮询
        _start_douyu_page_async(rid)
        return {"ok": True, "room_id": rid, "seq": since_i, "items": [],
                "connected": False, "state": "connecting"}
    with _douyu_page_lock:
        res = _cdp_call(win, "Runtime.evaluate", {
            "expression": "JSON.stringify(window.__MH_DM__||[])",
            "returnByValue": True}, 8)
    if not res:
        return {"ok": True, "room_id": rid, "seq": since_i, "items": [],
                "connected": False, "state": "reconnecting"}
    raw = (res.get("result") or {}).get("value")
    try:
        rows = json.loads(raw) if isinstance(raw, str) else []
    except Exception:
        rows = []
    items = []
    last_id = since_i
    for row in rows:
        try:
            mid = int(row.get("id") or 0)
        except Exception:
            continue
        if mid > last_id:
            last_id = mid
        if mid <= since_i:
            continue
        item = _parse_douyu_dm(row.get("t") or "")
        if item:
            item["seq"] = mid
            items.append(item)
    return {"ok": True, "room_id": rid, "seq": last_id, "items": items[-80:],
            "connected": True, "state": "connected"}


def _ne_frame_eval(win, expression):
    """在网易云官方登录组件(跨域 iframe)里执行脚本并取回结果.

    表单在 dl.reg.163.com 的 iframe 里, 页面 JS 无法跨域操作; 这里通过
    WebView2 的 CDP 创建一个隔离世界, 由宿主直接驱动官方表单。
    """
    tree = _cdp_call(win, "Page.getFrameTree")
    if not tree:
        return None
    frames = []

    def rec(node):
        frame = node.get("frame") or {}
        if frame.get("id"):
            frames.append((frame["id"], frame.get("url") or ""))
        for child in node.get("childFrames") or []:
            rec(child)

    rec(tree.get("frameTree") or {})
    # 优先官方登录组件所在域; 其次尝试其它子帧(iframe 重建时 url 可能短暂是 about:blank)
    ordered = [i for i, u in frames if "dl.reg.163.com" in u]
    ordered += [i for i, u in frames
                if i not in ordered and "music.163.com" not in u]
    for fid in ordered:
        world = _cdp_call(win, "Page.createIsolatedWorld",
                          {"frameId": fid, "worldName": "mh"})
        ctx = (world or {}).get("executionContextId")
        if not ctx:
            continue
        # 用手机号输入框确认这是登录组件所在的帧
        probe = _cdp_call(win, "Runtime.evaluate", {
            "expression": "!!document.querySelector('#phoneipt')",
            "contextId": ctx,
            "returnByValue": True,
        })
        if not ((probe or {}).get("result") or {}).get("value"):
            continue
        res = _cdp_call(win, "Runtime.evaluate", {
            "expression": expression,
            "contextId": ctx,
            "returnByValue": True,
        })
        value = ((res or {}).get("result") or {}).get("value")
        if isinstance(value, str):
            try:
                return json.loads(value)
            except Exception:
                return None
        return value
    return None


_NE_FORM_STATUS_JS = """(function () {
  var err = "";
  var e = document.querySelector(".ferrorhead,.u-error,.j-error");
  if (e) {
    var r = e.getBoundingClientRect();
    if (r.width && r.height) err = (e.textContent || "").trim().slice(0, 80);
  }
  var cap = !!document.querySelector(".yidun,[class*=captcha],[id*=captcha]");
  return JSON.stringify({error: err, captcha: cap});
})()"""

# URS 的「同意条款」状态只体现在 span.u-zc-agree 的 u-zc-agree-select 类上
# (模板: on-click={this.doCheckBox()} + uniteLogin.clause), input 的 checked 不参与判定。
# 点 input 会冒泡到 span 的 doCheckBox() 再切换一次, 已勾选时反而会取消, 所以只能读类名、
# 缺类名时点 span。
_NE_AGREE_JS = """(function () {
  var s = document.querySelector("span.u-zc-agree");
  var cb = document.querySelector("input.zc-un-login");
  if (!s && !cb) return JSON.stringify({noconsent: true});
  if (!s) {
    if (!cb.checked) cb.click();
    return JSON.stringify({ok: true, agreed: !!cb.checked, clicked: true});
  }
  var agreed = (" " + s.className + " ").indexOf(" u-zc-agree-select ") !== -1;
  if (agreed) return JSON.stringify({ok: true, agreed: true, clicked: false});
  s.click();
  return JSON.stringify({ok: true, agreed: false, clicked: true});
})()"""

_NE_AGREE_CHECK_JS = """(function () {
  var s = document.querySelector("span.u-zc-agree");
  if (s) {
    return JSON.stringify({
      ok: true,
      agreed: (" " + s.className + " ").indexOf(" u-zc-agree-select ") !== -1
    });
  }
  var cb = document.querySelector("input.zc-un-login");
  if (cb) return JSON.stringify({ok: true, agreed: !!cb.checked});
  return JSON.stringify({noconsent: true});
})()"""


class _InappLoginApi:
    """登录窗口里的最小桥: 页面状态变化推给 Python, 不暴露主窗口功能。"""

    def __init__(self, q):
        self._q = q

    def report_login(self, qr, logged_in):
        try:
            self._q.put({"qr": qr or "", "logged_in": bool(logged_in)})
        except Exception:
            pass


def _inapp_js(source):
    return r"""
(function () {
  if (window.__MH_LOGIN_READY__) return;
  window.__MH_LOGIN_READY__ = true;
  var source = %s;
  var qr = "", logged = false, timer = null;
  // 网易云官方登录页: 后台预加载, 就绪后只显示对应卡片(扫码/手机号表单)
  var neMode = source === "netease_qr" ? "qr" : (source === "netease_phone" ? "phone" : "");
  var neStep = 0, neTries = 0, neAt = 0;
  if (neMode) {
    try {
      if (document.body && !document.getElementById("__mh_ne_cover__")) {
        var nCover = document.createElement("div");
        nCover.id = "__mh_ne_cover__";
        nCover.textContent = "正在准备官方登录…";
        nCover.style.cssText = "position:fixed;inset:0;background:#fff;color:#8a8a8a;" +
          "display:flex;align-items:center;justify-content:center;" +
          "font:14px/1.6 sans-serif;z-index:2147483647";
        document.body.appendChild(nCover);
      }
    } catch (e) {}
  }
  var neClick = function (txt) {
    var els = document.querySelectorAll("a,span,div,button,p,li");
    for (var i = 0; i < els.length; i++) {
      if (((els[i].textContent) || "").trim() === txt && els[i].children.length === 0) {
        els[i].click();
        return true;
      }
    }
    return false;
  };
  var neConsent = function () {
    // 官方登录卡片要求先勾选「同意《服务条款》」
    var scope = document.querySelector("[class*=mrc-modal-container]") || document;
    var cb = scope.querySelector("input[type=checkbox]");
    if (!cb) return false;
    if (!cb.checked) cb.click();
    return true;
  };
  var neCropTo = function (node) {
    var keep = [], el = node;
    while (el) { keep.push(el); el = el.parentElement; }
    var kids = document.body.children;
    for (var j = 0; j < kids.length; j++) {
      if (keep.indexOf(kids[j]) === -1) kids[j].style.display = "none";
    }
    if (!document.getElementById("__mh_ne_style__")) {
      var st = document.createElement("style");
      st.id = "__mh_ne_style__";
      st.textContent = "html,body{background:#fff!important;overflow:hidden!important;height:100vh!important}";
      (document.head || document.documentElement).appendChild(st);
    }
    var cover = document.getElementById("__mh_ne_cover__");
    if (cover) cover.remove();
  };
  var cropNetease = function () {
    try {
      var t = Date.now();
      if (neMode === "qr") {
        var modal = document.querySelector("[class*=mrc-modal-container]");
        if (modal) {
          neCropTo(modal);
          // 弹窗容器出现后内部二维码可能还在渲染, 再裁一次即可
          return;
        }
        if (t - neAt > 500) { neAt = t; neClick("登录"); }
        return;
      }
      var box = document.getElementById("captcha-login-box");
      var urs = document.querySelector("iframe[id^=x-URS-iframe]");
      if (box && urs) { neCropTo(box); return; }
      if (neStep === 0) {
        if (neClick("登录")) { neStep = 1; neAt = t; }
      } else if (neStep === 1 && t - neAt > 400) {
        if (neClick("选择其他登录模式")) { neStep = 2; neAt = t; }
      } else if (neStep === 2 && t - neAt > 400) {
        if (neConsent()) { neStep = 3; neAt = t; }
      } else if (neStep === 3 && t - neAt > 300) {
        if (neClick("手机号登录/注册")) { neStep = 4; neAt = t; neTries = 0; }
      } else if (neStep === 4) {
        if (!box && t - neAt > 12000) {
          neTries++;
          neAt = t;
          if (neTries > 4) { neStep = 0; neTries = 0; }
          else { neClick("手机号登录/注册"); }
        }
      }
      window.__MH_NE_STEP__ = neStep;
      window.__MH_NE_TRIES__ = neTries;
    } catch (e) {}
  };
  var snapshot = function () {
    var out = {qr: "", logged_in: false};
    try {
      var ck = document.cookie || "";
      out.logged_in = ck.indexOf("sessionid=") !== -1 || ck.indexOf("sid_tt=") !== -1;
    } catch (e) {}
    try {
      if (!out.logged_in && window.localStorage && window.localStorage.getItem("HasUserLogin") === "1") {
        out.logged_in = true;
      }
    } catch (e) {}
    var imgs = document.querySelectorAll("#animate_qrcode_container img, img[src^='data:image']");
    for (var i = 0; i < imgs.length; i++) {
      var src = imgs[i].getAttribute("src") || "";
      if (src.indexOf("data:image") === 0 && src.indexOf("base64,") !== -1 && src.length > 100) {
        out.qr = src;
        break;
      }
    }
    return out;
  };
  var send = function (force) {
    var now = snapshot();
    var changed = force || now.qr !== qr || now.logged_in !== logged;
    if (!changed) return;
    qr = now.qr; logged = now.logged_in;
    if (window.pywebview && window.pywebview.api && window.pywebview.api.report_login) {
      try { window.pywebview.api.report_login(qr, logged); } catch (e) {}
    }
  };
  var tick = function () {
    if (source === "douyin" && !qr) {
      try {
        var nodes = document.querySelectorAll("p, span, div, li");
        for (var i = 0; i < nodes.length; i++) {
          var t = ((nodes[i].textContent) || "").trim();
          if (t === "登录" && nodes[i].children.length === 0) { nodes[i].click(); break; }
        }
      } catch (e) {}
    }
    if (source === "douyin" && !qr) {
      try {
        var tabs = document.querySelectorAll("p, span, div, li");
        for (var j = 0; j < tabs.length; j++) {
          var tab = ((tabs[j].textContent) || "").trim();
          if ((tab === "扫码登录" || tab === "二维码登录") && tabs[j].children.length === 0) {
            tabs[j].click(); break;
          }
        }
      } catch (e) {}
    }
    if (neMode) cropNetease();
    send(false);
  };
  send(true);
  timer = setInterval(tick, neMode ? 300 : 1000);
  document.addEventListener("click", function () { setTimeout(function () { send(false); }, 300); }, true);
})()
""" % json.dumps(source)


class Api:
    """暴露给前端标题栏按钮/拖拽的原生接口."""

    def minimize(self):
        """正常最小化到任务栏."""
        h = _find_hwnd()
        if h:
            _ui_begin_invoke(lambda _h=h: _user32.ShowWindow(_h, SW_MINIMIZE))

    def set_window_glass(self, enabled, dark=True):
        try:
            active = desktop_glass.set_window_glass(_main_window.get("win"), enabled, dark)
        except Exception as e:
            _log("窗口磨砂材质切换失败: %s" % e)
            active = False
        return {"active": active}

    def close(self):
        """点 X: 缩到任务托盘后台运行, 彻底退出走托盘菜单.

        这里用"最小化 + 移除任务栏按钮"而不是隐藏: 隐藏窗口无法被 Windows
        媒体卡片点击激活(系统只能切前台/还原窗口, 唤不出已隐藏的窗口)。
        """
        h = _find_hwnd()
        if not h:
            return
        if _tray["ready"]:
            _ui_begin_invoke(lambda _h=h: _tray_hide_window(_h))
        else:
            _ui_begin_invoke(lambda _h=h: _user32.ShowWindow(_h, SW_MINIMIZE))

    def start_drag(self):
        """触发 Windows 原生标题栏拖拽循环(UI 线程接管, 零延迟跟手, 支持从最大化拖出还原)."""
        h = _find_hwnd()
        if not h:
            return
        pt = wt.POINT()
        _user32.GetCursorPos(ctypes.byref(pt))
        if _WIN_STATE.get("maximized"):
            # 从最大化状态开始拖拽: 先还原到正常尺寸并按光标横向比例挂在鼠标下方
            r = wt.RECT()
            _user32.GetWindowRect(h, ctypes.byref(r))
            cur_w = max(1, r.right - r.left)
            ratio = max(0.15, min(0.85, (pt.x - r.left) / float(cur_w)))
            saved = _WIN_STATE.get("restore_rect")
            if saved and len(saved) == 4:
                _, _, nw, nh = saved
            else:
                _, _, nw, nh = _default_window_rect(h)
            nx = int(pt.x - nw * ratio)
            ny = max(0, int(pt.y - 18))
            _WIN_STATE["maximized"] = False
            _user32.SetWindowPos(h, 0, nx, ny, nw, nh, 0x0004)  # NOZORDER
            _apply_window_corner(h, True)

        lparam = ((pt.y & 0xFFFF) << 16) | (pt.x & 0xFFFF)

        def _do():
            try:
                _user32.ReleaseCapture()
                _user32.SendMessageW(h, 0x00A1, 2, lparam)  # WM_NCLBUTTONDOWN, HTCAPTION
            except Exception:
                pass

        _ui_begin_invoke(_do)
        return {"maximized": False}

    def start_resize(self, hit):
        """已禁止主窗口无级调节尺寸."""
        return

    def toggle_maximize(self):
        """切换窗口最大化(铺满当前显示器工作区, 避开任务栏)与还原."""
        h = _find_hwnd()
        if not h:
            return {"maximized": False}
        if not _WIN_STATE.get("maximized"):
            r = wt.RECT()
            if _user32.GetWindowRect(h, ctypes.byref(r)):
                _WIN_STATE["restore_rect"] = (r.left, r.top, r.right - r.left, r.bottom - r.top)
            wx, wy, ww, wh = _window_work_area(h)
            _WIN_STATE["maximized"] = True

            def _max():
                _user32.SetWindowPos(h, 0, wx, wy, ww, wh, 0x0004)  # NOZORDER
                _apply_window_corner(h, False)

            _ui_begin_invoke(_max)
        else:
            saved = _WIN_STATE.get("restore_rect")
            if saved and len(saved) == 4:
                nx, ny, nw, nh = saved
            else:
                nx, ny, nw, nh = _default_window_rect(h)
            _WIN_STATE["maximized"] = False

            def _res():
                _user32.SetWindowPos(h, 0, nx, ny, nw, nh, 0x0004)  # NOZORDER
                _apply_window_corner(h, True)

            _ui_begin_invoke(_res)
        return {"maximized": bool(_WIN_STATE["maximized"])}

    def apply_window_size(self, cfg=None):
        """按设置应用主窗口物理分辨率(支持预设与自定义宽高)并居中显示."""
        h = _find_hwnd()
        if not h:
            return {"ok": False}
        scale = _window_dpi_scale(h)
        _, _, ww, wh = _window_work_area(h)
        min_w, min_h = win_size.window_min_physical(ww, wh, scale)
        x, y, w, hh = _calc_window_rect(h, cfg)

        def _apply_on_ui():
            if _user32.IsZoomed(h):
                _user32.ShowWindow(h, SW_RESTORE)
            form = _find_main_form()
            if form is not None:
                try:
                    from System.Drawing import Size
                    form.MinimumSize = Size(int(min_w), int(min_h))
                except Exception:
                    pass
            _user32.SetWindowPos(h, 0, x, y, w, hh, 0x0004)  # NOZORDER
            _apply_window_corner(h, True)
            aw, ah = w, hh
            r = wt.RECT()
            if _user32.GetWindowRect(h, ctypes.byref(r)):
                rw, rh = r.right - r.left, r.bottom - r.top
                if rw > 0 and rh > 0:
                    aw, ah = rw, rh
            return aw, ah

        try:
            actual_w, actual_h = _ui_call(_apply_on_ui, timeout=2.0)
        except TimeoutError as e:
            return {"ok": False, "error": str(e)}
        _WIN_STATE["maximized"] = False
        _WIN_STATE["restore_rect"] = (x, y, actual_w, actual_h)
        return {
            "ok": True,
            "maximized": False,
            "width": int(actual_w),
            "height": int(actual_h),
            "work_width": int(ww),
            "work_height": int(wh),
            "min_width": int(min_w),
            "min_height": int(min_h),
            "scale": round(scale, 2),
        }

    def window_size_info(self):
        """返回当前主窗口物理像素尺寸与屏幕可用物理工作区范围."""
        h = _find_hwnd()
        scale = _window_dpi_scale(h)
        _, _, ww, wh = _window_work_area(h) if h else _work_area()
        min_w, min_h = win_size.window_min_physical(ww, wh, scale)
        cur_w = cur_h = 0
        if h:
            r = wt.RECT()
            if _user32.GetWindowRect(h, ctypes.byref(r)):
                cur_w = r.right - r.left
                cur_h = r.bottom - r.top
        if cur_w <= 0 or cur_h <= 0:
            _, _, cur_w, cur_h = _calc_window_rect(h)
        return {
            "ok": True,
            "width": int(cur_w),
            "height": int(cur_h),
            "work_width": int(ww),
            "work_height": int(wh),
            "min_width": int(min_w),
            "min_height": int(min_h),
            "scale": round(scale, 2),
            "maximized": bool(_WIN_STATE.get("maximized")),
        }

    def reclaim_memory(self, force=False, gentle=False):
        """前端主动请求回收; force=True 时执行与 60 秒定时相同的完整清理(gentle=True 避免清掉正在播放的媒体管线)."""
        if not force:
            return _reclaim_memory(False)
        # WebView2 释放要等 3 秒(强模式), 放后台线程, 避免阻塞前端调用
        threading.Thread(target=_reclaim_full,
                         kwargs={"force": True, "gentle": bool(gentle)},
                         daemon=True).start()
        return {"ok": True, "async": True}

    def set_video_active(self, active):
        """前端同步当前是否正在前台播放视频/一起看, 供后台 60s 内存回收分级决策."""
        _MEM["video_active"] = bool(active)
        return {"ok": True}

    def file_assoc_status(self):
        """查询 Windows 文件关联与默认音视频应用状态."""
        return file_assoc.get_association_status()

    def register_file_assoc(self):
        """手动注册 Galaxveil 到 Windows 打开方式菜单与默认应用列表."""
        res = file_assoc.register_file_associations()
        st = file_assoc.get_association_status()
        res.update(st)
        return res

    def unregister_file_assoc(self):
        """移除 Galaxveil 的 Windows 文件关联与默认应用注册(含提权清理 HKLM)."""
        return file_assoc.unregister_all_file_associations()

    def set_default_media_app(self):
        """请求 UAC 提权注册机器级关联与未锁定格式, 剩余锁定格式打开默认应用设置."""
        return file_assoc.set_default_media_app()

    def memory_stats(self):
        """返回内存占用: 主进程 + 整棵进程树(含 WebView2 子进程)合计."""
        private_mb, ws_mb = _process_memory_mb()
        tree_private, tree_ws, tree_private_ws, count = _process_tree_memory_mb()
        return {"private_mb": round(private_mb, 1),
                "working_set_mb": round(ws_mb, 1),
                "tree_private_mb": round(tree_private, 1),
                "tree_working_set_mb": round(tree_ws, 1),
                "tree_private_ws_mb": round(tree_private_ws, 1),
                "process_count": count,
                "reclaims": _MEM["count"]}

    def open_downloads(self):
        """在资源管理器中打开下载文件夹."""
        from sources import server
        d = server.DL_DIR
        os.makedirs(d, exist_ok=True)
        os.startfile(d)

    def update_media(self, info=None, state="none", position=None):
        """前端推送当前播放内容到 Windows 原生系统媒体控件."""
        return smtc.update_media(info, state, position)

    def clear_media(self):
        """清空 Windows 原生系统媒体控件."""
        return smtc.clear_media()

    def media_status(self):
        return smtc.status()

    def open_external(self, url):
        """用系统默认浏览器打开链接(分享用)."""
        url = str(url or "").strip()
        if not url.startswith(("http://", "https://")):
            return {"ok": False, "error": "无效链接"}
        webbrowser.open(url)
        return {"ok": True}

    def open_douyin_browser(self, url):
        """用应用内浏览器打开抖音链接, 并注入已保存的 Cookie, 便于验证登录态."""
        url = str(url or "").strip()
        if not url.startswith(("https://www.douyin.com/", "https://www.iesdouyin.com/")):
            return {"ok": False, "error": "仅支持抖音链接"}
        win = webview.create_window(
            "抖音 - Galaxveil",
            html=("<html><head><meta charset='utf-8'></head><body style='background:#111;"
                  "color:#bbb;font-family:sans-serif;padding:24px'>正在加载抖音…</body></html>"),
            width=1100,
            height=860,
        )
        if win is None:
            return {"ok": False, "error": "无法创建窗口"}
        if not win.events.shown.wait(15) or not win.events.loaded.wait(15):
            try:
                win.destroy()
            except Exception:
                pass
            return {"ok": False, "error": "窗口启动失败"}
        self._prep_douyin_window(win, "(function(){})()", "抖音浏览器")
        win.load_url(url)
        return {"ok": True}

    def copy_text(self, text):
        """写入系统剪贴板. WebView2 内 navigator.clipboard 在部分环境不可用, 改走 Win32 API."""
        text = str(text or "")
        if not text:
            return {"ok": False, "error": "内容为空"}
        try:
            kernel32 = ctypes.windll.kernel32
            user32 = ctypes.windll.user32
            kernel32.GlobalAlloc.restype = wt.HGLOBAL
            kernel32.GlobalAlloc.argtypes = [wt.UINT, ctypes.c_size_t]
            kernel32.GlobalLock.restype = wt.LPVOID
            kernel32.GlobalLock.argtypes = [wt.HGLOBAL]
            kernel32.GlobalUnlock.argtypes = [wt.HGLOBAL]
            kernel32.GlobalFree.argtypes = [wt.HGLOBAL]
            user32.SetClipboardData.argtypes = [wt.UINT, wt.HANDLE]
            user32.SetClipboardData.restype = wt.HANDLE
            if not user32.OpenClipboard(None):
                return {"ok": False, "error": "无法打开剪贴板"}
            try:
                user32.EmptyClipboard()
                size = (len(text) + 1) * 2
                h = kernel32.GlobalAlloc(0x0002, size)  # GMEM_MOVEABLE
                if not h:
                    return {"ok": False, "error": "内存分配失败"}
                ptr = kernel32.GlobalLock(h)
                if not ptr:
                    kernel32.GlobalFree(h)
                    return {"ok": False, "error": "锁定内存失败"}
                ctypes.memmove(ptr, text.encode("utf-16-le") + b"\x00\x00", size)
                kernel32.GlobalUnlock(h)
                if not user32.SetClipboardData(13, h):  # CF_UNICODETEXT
                    kernel32.GlobalFree(h)
                    return {"ok": False, "error": "写入剪贴板失败"}
            finally:
                user32.CloseClipboard()
            return {"ok": True}
        except Exception as e:
            return {"ok": False, "error": str(e)}

    def drag(self, dx, dy):
        """触控拖拽回退: dx/dy 为 CSS 像素增量, 换算物理像素后平移窗口."""
        h = _find_hwnd()
        if not h:
            return
        dpi = _user32.GetDpiForWindow(h) or 96
        scale = dpi / 96.0
        r = wt.RECT()
        _user32.GetWindowRect(h, ctypes.byref(r))
        nx = int(r.left + dx * scale)
        ny = int(r.top + dy * scale)
        _ui_begin_invoke(lambda _h=h, _x=nx, _y=ny: _user32.SetWindowPos(_h, 0, _x, _y, 0, 0, 0x0001 | 0x0004))

    # ---------- 桌面歌词(可选的原生置顶窗口) ----------

    @staticmethod
    def _desktop():
        return _desktop_lyrics

    def desktop_lyrics_state(self):
        """返回桌面歌词窗口状态；浏览器模式下返回 unavailable。"""
        obj = self._desktop()
        if obj is None:
            return {"available": False, "enabled": False, "locked": False}
        try:
            state = obj.get_state()
            state["available"] = True
            return state
        except Exception as e:
            _log("读取桌面歌词状态失败: %s" % e)
            return {"available": False, "enabled": False, "locked": False}

    def desktop_lyrics_enable(self, enabled):
        """显示/隐藏桌面歌词窗口并返回最新状态。"""
        obj = self._desktop()
        if obj is None:
            return {"available": False, "enabled": False, "locked": False}
        try:
            state = obj.set_enabled(bool(enabled))
            state["available"] = True
            return state
        except Exception as e:
            _log("切换桌面歌词失败: %s" % e)
            return {"available": False, "enabled": False, "locked": False,
                    "error": str(e)}

    def desktop_lyrics_lock(self):
        """切换桌面歌词窗口的鼠标穿透锁定状态。"""
        obj = self._desktop()
        if obj is None:
            return {"available": False, "enabled": False, "locked": False}
        try:
            state = obj.toggle_lock()
            state["available"] = True
            return state
        except Exception as e:
            _log("切换桌面歌词锁定失败: %s" % e)
            return {"available": False, "enabled": False, "locked": False,
                    "error": str(e)}

    def desktop_lyrics_update(self, payload):
        """把当前歌曲、歌词和播放进度交给桌面歌词窗口。"""
        obj = self._desktop()
        if obj is None:
            return {"available": False}
        try:
            obj.update(payload)
            return {"available": True}
        except Exception as e:
            _log("更新桌面歌词失败: %s" % e)
            return {"available": False, "error": str(e)}

    def desktop_lyrics_color(self, value):
        """自定义桌面歌词已唱文字颜色: "#rrggbb"。"""
        obj = self._desktop()
        if obj is None:
            return {"available": False}
        try:
            st = obj.set_color(value)
            st["available"] = True
            return st
        except Exception as e:
            _log("设置桌面歌词颜色失败: %s" % e)
            return {"available": False, "error": str(e)}

    def desktop_lyrics_font(self, family, size):
        """设置桌面歌词字体与字号, 返回最新状态."""
        obj = self._desktop()
        if obj is None:
            return {"available": False}
        try:
            st = obj.set_font(family, size)
            st["available"] = True
            return st
        except Exception as e:
            _log("设置桌面歌词字体失败: %s" % e)
            return {"available": False, "error": str(e)}

    # ---------- 应用内登录(网易云/QQ, 绕开接口风控) ----------

    def netease_login(self, mode="phone"):
        """显示网易云官方登录卡片: mode=phone 手机号验证码 / qr 扫码.

        窗口在后台预加载(只显示官方卡片), 就绪后弹出, 登录完成自动回收 MUSIC_U。
        """
        source = "netease_qr" if str(mode or "").lower() == "qr" else "netease_phone"
        with _inapp_win_lock:
            exists = source in _inapp_windows
        if exists:
            _inapp_auto_show[source] = True
            return {"started": True,
                    "shown": _inapp_state[source]["shown"]}
        return self._start_inapp_login(source, True, True)

    def _ne_login_window(self):
        """取(必要时启动)隐藏的网易云手机号登录窗口."""
        with _inapp_win_lock:
            item = _inapp_windows.get("netease_phone")
        if item:
            return item[0]
        if not _inapp_busy["netease_phone"].is_set():
            self._start_inapp_login("netease_phone", False, False)
        return None

    def _ne_consent(self, win):
        """确保官方表单里的「同意服务条款」处于勾选状态.

        以 span.u-zc-agree 的 u-zc-agree-select 类为准: 已有该类说明官方已经视为同意,
        此时再点任何东西都会把它取消(点 input 会冒泡触发 span 的 doCheckBox 再切换一次)。
        返回 True=已同意, False=点了但没能生效, None=表单还没就绪。
        """
        res = _ne_frame_eval(win, _NE_AGREE_JS)
        if not isinstance(res, dict):
            return None
        if res.get("noconsent"):
            return True
        if res.get("agreed"):
            return True
        # 刚点完是异步重渲染, 稍等再读一次状态确认
        time.sleep(0.35)
        res = _ne_frame_eval(win, _NE_AGREE_CHECK_JS)
        if not isinstance(res, dict):
            return None
        return True if res.get("noconsent") else bool(res.get("agreed"))

    def netease_sms_send(self, phone):
        """在后台官方登录组件里填手机号并点「获取验证码」, 不显示任何窗口."""
        digits = "".join(ch for ch in str(phone or "") if ch.isdigit())
        if len(digits) != 11 or not digits.startswith("1"):
            return {"error": "请输入 11 位手机号"}
        win = self._ne_login_window()
        if win is None:
            return {"pending": True, "stage": "window"}
        # 页面还没加载完时 CDP 调用会一直等到导航结束(单次最长 15 秒),
        # 前端逐次重试就会"卡在发送中"; 用加载线程维护的就绪标记先挡住。
        if not _inapp_state["netease_phone"]["ready"]:
            return {"pending": True, "stage": "page"}
        script = """(function () {
          function setVal(el, v) {
            try {
              var d = Object.getOwnPropertyDescriptor(window.HTMLInputElement.prototype, "value");
              if (d && d.set) d.set.call(el, v); else el.value = v;
            } catch (e) { el.value = v; }
            el.dispatchEvent(new Event("input", {bubbles: true}));
            el.dispatchEvent(new Event("change", {bubbles: true}));
          }
          var p = document.querySelector("#phoneipt");
          if (!p) return JSON.stringify({pending: true});
          setVal(p, %s);
          return JSON.stringify({ok: true});
        })()""" % json.dumps(digits)
        res = _ne_frame_eval(win, script)
        if not isinstance(res, dict) or not res.get("ok"):
            return {"pending": True, "stage": "form"}
        # 勾选条款与点击「获取验证码」必须分两次执行: 官方组件是异步更新同意状态,
        # 同一次脚本里连点会报「您需要同意相关条款才能获取」
        agreed = self._ne_consent(win)
        if agreed is None:
            return {"pending": True, "stage": "form"}
        if not agreed:
            return {"error": "官方登录组件未接受服务条款，请点下方「打开官方登录窗口」"}
        time.sleep(0.45)
        click = """(function () {
          var btn = document.querySelector("a.getsmscode") || document.querySelector(".getsmscode");
          if (!btn) {
            var links = document.querySelectorAll("a");
            for (var i = 0; i < links.length; i++) {
              if (((links[i].textContent) || "").trim().indexOf("获取验证码") !== -1) { btn = links[i]; break; }
            }
          }
          if (!btn) return JSON.stringify({pending: true});
          btn.click();
          return JSON.stringify({ok: true});
        })()"""
        res = _ne_frame_eval(win, click)
        if not isinstance(res, dict) or not res.get("ok"):
            return {"pending": True, "stage": "form"}
        # 官方组件可能要求滑动验证 / 提示发送过于频繁, 这里回传给前端
        time.sleep(1.2)
        st = _ne_frame_eval(win, _NE_FORM_STATUS_JS) or {}
        if st.get("captcha"):
            return {"captcha": True}
        if st.get("error"):
            return {"error": st["error"]}
        return res

    def netease_sms_login(self, phone, code):
        """在后台官方登录组件里填验证码并点「登录」; 成功后由 Cookie 轮询自动保存."""
        digits = "".join(ch for ch in str(phone or "") if ch.isdigit())
        code = "".join(ch for ch in str(code or "") if ch.isdigit())
        if len(digits) != 11:
            return {"error": "请输入 11 位手机号"}
        if len(code) < 4:
            return {"error": "请输入短信验证码"}
        win = self._ne_login_window()
        if win is None:
            return {"pending": True, "stage": "window"}
        if not _inapp_state["netease_phone"]["ready"]:
            return {"pending": True, "stage": "page"}
        script = """(function () {
          function setVal(el, v) {
            try {
              var d = Object.getOwnPropertyDescriptor(window.HTMLInputElement.prototype, "value");
              if (d && d.set) d.set.call(el, v); else el.value = v;
            } catch (e) { el.value = v; }
            el.dispatchEvent(new Event("input", {bubbles: true}));
            el.dispatchEvent(new Event("change", {bubbles: true}));
          }
          var p = document.querySelector("#phoneipt");
          var c = document.querySelector("input[name=phonecode]");
          if (!p || !c) return JSON.stringify({pending: true});
          setVal(p, %s);
          setVal(c, %s);
          return JSON.stringify({ok: true});
        })()""" % (json.dumps(digits), json.dumps(code))
        res = _ne_frame_eval(win, script)
        if not isinstance(res, dict) or not res.get("ok"):
            return {"pending": True, "stage": "form"}
        # 登录同样受条款勾选约束, 且同意状态异步生效: 先确认勾选, 稍等再点登录
        agreed = self._ne_consent(win)
        if agreed is None:
            return {"pending": True, "stage": "form"}
        if not agreed:
            return {"error": "官方登录组件未接受服务条款，请点下方「打开官方登录窗口」"}
        time.sleep(0.4)
        click = """(function () {
          var btn = document.querySelector("a.u-loginbtn");
          if (!btn) return JSON.stringify({pending: true});
          btn.click();
          return JSON.stringify({ok: true});
        })()"""
        res = _ne_frame_eval(win, click)
        if not isinstance(res, dict) or not res.get("ok"):
            return {"pending": True, "stage": "form"}
        # 验证码错误等提示直接回传给前端
        time.sleep(1.5)
        st = _ne_frame_eval(win, _NE_FORM_STATUS_JS) or {}
        if st.get("error"):
            return {"error": st["error"]}
        if st.get("captcha"):
            return {"captcha": True}
        return res

    def netease_captcha_frame(self):
        """把官方登录窗口当前的画面(含安全验证弹窗)取成图片给前端显示.

        隐藏窗口截不到帧, 所以第一次调用时会把窗口挪到屏幕外并显示(不激活、无任务栏按钮),
        由前端把这张图当作"验证窗口", 用户在上面拖动滑块后, 通过 netease_captcha_input
        把鼠标动作原样转发回官方页面。
        """
        with _inapp_win_lock:
            item = _inapp_windows.get("netease_phone")
        if not item:
            return {"ready": False}
        win = item[0]
        if not _inapp_state["netease_phone"]["ready"]:
            return {"ready": False}
        metrics = _cdp_call(win, "Page.getLayoutMetrics", timeout=8) or {}
        view = metrics.get("cssLayoutViewport") or {}
        w = float(view.get("clientWidth") or 620)
        h = float(view.get("clientHeight") or 540)
        # 隐藏窗口也能出帧(实测 1.9~4 秒), 取不到时返回空, 前端下一轮会再要
        shot = _cdp_call(win, "Page.captureScreenshot", {"format": "png"}, timeout=8) or {}
        data = shot.get("data") or ""
        st = _ne_frame_eval(win, _NE_FORM_STATUS_JS) or {}
        return {"ready": True,
                "data": ("data:image/png;base64," + data) if data else "",
                "w": w, "h": h,
                "captcha": bool(st.get("captcha")),
                "error": st.get("error") or ""}

    def netease_captcha_input(self, kind, x, y):
        """把应用里的鼠标动作转发到官方登录窗口(坐标是页面 CSS 像素)."""
        with _inapp_win_lock:
            item = _inapp_windows.get("netease_phone")
        if not item:
            return {"ok": False}
        win = item[0]
        mtype = {"down": "mousePressed", "move": "mouseMoved",
                 "up": "mouseReleased"}.get(str(kind or "").lower())
        if not mtype:
            return {"ok": False}
        try:
            px, py = float(x), float(y)
        except Exception:
            return {"ok": False}
        params = {"type": mtype, "x": px, "y": py, "button": "left",
                  "buttons": 0 if mtype == "mouseReleased" else 1,
                  "clickCount": 0 if mtype == "mouseMoved" else 1}
        res = _cdp_call(win, "Input.dispatchMouseEvent", params, timeout=8)
        return {"ok": isinstance(res, dict)}

    def netease_qr_image(self):
        """从后台官方登录卡片里取出二维码(canvas → dataURL), 供前端直接显示。

        二维码窗口始终隐藏, 前端只拿图片, 用户不会看到任何网页窗口。
        """
        with _inapp_win_lock:
            item = _inapp_windows.get("netease_qr")
        if not item:
            # 还没预加载就顺手启动(隐藏), 下次轮询即可拿到图片
            if not _inapp_busy["netease_qr"].is_set():
                self._start_inapp_login("netease_qr", False, False)
            return {"data": "", "ready": False}
        win = item[0]
        # 页面还在加载时不要碰 evaluate_js: 它会阻塞到导航结束(实测 7 秒),
        # 前端每 1.2 秒轮询一次会被卡住。登录卡片就绪标记由加载线程维护。
        if not _inapp_state["netease_qr"]["ready"]:
            return {"data": "", "ready": False}
        data = self._ne_qr_data(win)
        return {"data": data, "ready": bool(data)}

    @staticmethod
    def _ne_qr_data(win):
        """读取官方登录卡片里的二维码(优先 canvas, 回退 data URL 图片)."""
        script = r"""
(function () {
  try {
    var cs = document.querySelectorAll(".mrc-modal-container canvas");
    for (var i = 0; i < cs.length; i++) {
      if (cs[i].width >= 120) {
        var d = cs[i].toDataURL("image/png");
        if (d && d.length > 1000) return d;
      }
    }
    var imgs = document.querySelectorAll(".mrc-modal-container img");
    for (var j = 0; j < imgs.length; j++) {
      var s = imgs[j].src || "";
      if (s.indexOf("data:image") === 0 && s.length > 2000) return s;
    }
  } catch (e) {}
  return "";
})()
"""
        data = _cdp_eval(win, script, timeout=8)
        return data if isinstance(data, str) else ""

    def netease_qr_refresh(self):
        """重新生成一张官方二维码: 官方卡片没有刷新按钮, 但点一次「登录」入口
        会重建卡片并换新码(实测约 1~2 秒出图, 不会叠加多个弹窗)。
        """
        with _inapp_win_lock:
            item = _inapp_windows.get("netease_qr")
        if not item:
            if not _inapp_busy["netease_qr"].is_set():
                self._start_inapp_login("netease_qr", False, False)
            return {"data": "", "ready": False, "refreshed": False}
        win = item[0]
        if not _inapp_state["netease_qr"]["ready"]:
            return {"data": "", "ready": False, "refreshed": False}
        old = self._ne_qr_data(win)
        script = r"""
(function () {
  var els = document.querySelectorAll("a,span,div,button,p,li");
  for (var i = 0; i < els.length; i++) {
    if (((els[i].textContent) || "").trim() === "登录" && els[i].children.length === 0) {
      els[i].click();
      return "clicked";
    }
  }
  return "missing";
})()
"""
        clicked = _cdp_eval(win, script, timeout=8)
        if clicked != "clicked":
            return {"data": old, "ready": bool(old), "refreshed": False}
        # 等官方组件重建二维码, 拿到与旧图不同的内容即可返回
        deadline = time.time() + 6
        while time.time() < deadline:
            time.sleep(0.3)
            data = self._ne_qr_data(win)
            if data and data != old:
                return {"data": data, "ready": True, "refreshed": True}
        # 兜底: 点「登录」没能换出新码时, 重载隐藏页让官方重新生成(约 10 秒)
        try:
            win.load_url(_INAPP_LOGIN["netease_qr"]["url"])
        except Exception:
            return {"data": old, "ready": bool(old), "refreshed": False}
        # 重载后是新文档, 需要重新注入监控脚本(否则官方卡片不会自动打开)
        self._on_inapp_loaded("netease_qr", win, False)
        deadline = time.time() + 30
        while time.time() < deadline:
            time.sleep(0.5)
            data = self._ne_qr_data(win)
            if data and data != old:
                return {"data": data, "ready": True, "refreshed": True}
        return {"data": old, "ready": bool(old), "refreshed": False}

    def netease_preload(self):
        """后台预加载扫码/手机号两个官方登录卡片, 用户点击时秒开."""
        def _start_later(src, delay):
            if delay:
                time.sleep(delay)
            with _inapp_win_lock:
                exists = src in _inapp_windows
            if not exists and not _inapp_busy[src].is_set():
                self._start_inapp_login(src, False, False)

        # 扫码卡片是登录弹窗的默认页签, 优先加载(用户最先看到);
        # 手机号卡片延后 2 秒错峰, 避免两个页面同时抢带宽把二维码拖到 20 秒后
        threading.Thread(target=_start_later,
                         args=("netease_qr", 0), daemon=True).start()
        threading.Thread(target=_start_later,
                         args=("netease_phone", 2), daemon=True).start()
        return {"ok": True}

    def qq_login(self):
        """在应用内打开 QQ 音乐官方页面，登录完成后自动回收 uin+取流密钥。"""
        return self._start_inapp_login("qq")

    def douyu_login(self):
        """在应用内打开斗鱼官方登录页面，登录完成后自动回收 acf_uid/acf_auth 等 Cookie。"""
        return self._start_inapp_login("douyu")

    def douyin_login(self):
        """在应用内打开抖音官方页面，登录完成后自动回收 sessionid 等 Cookie。"""
        self.douyin_qr_cancel()
        deadline = time.time() + 5
        while _inapp_busy["douyin"].is_set() and time.time() < deadline:
            time.sleep(0.05)
        if _inapp_busy["douyin"].is_set():
            return {"started": False, "message": "登录窗口正在关闭，请重试"}
        return self._start_inapp_login("douyin", True)

    def douyin_qr_login(self):
        """后台打开抖音官方登录页，提取页面二维码并回收扫码登录态。"""
        self.douyin_qr_cancel()
        deadline = time.time() + 5
        while _inapp_busy["douyin"].is_set() and time.time() < deadline:
            time.sleep(0.05)
        if _inapp_busy["douyin"].is_set():
            return {"started": False, "message": "登录窗口正在关闭，请重试"}
        with _douyin_qr_lock:
            _douyin_qr.update({"png": b"", "busy": True, "error": "", "ts": time.time(),
                               "cancel": False})
        result = self._start_inapp_login("douyin", False)
        with _douyin_qr_lock:
            if not result.get("started"):
                _douyin_qr["busy"] = False
                _douyin_qr["error"] = result.get("message") or "无法开始扫码登录"
        return result

    def douyin_qr_status(self):
        try:
            logged_in = bool(douyin_provider.account.status().get("logged_in"))
        except Exception:
            logged_in = False
        with _douyin_qr_lock:
            png = _douyin_qr["png"]
            busy = _douyin_qr["busy"] and not logged_in
            error = "" if logged_in else _douyin_qr["error"]
            ts = _douyin_qr["ts"]
        return {"png": base64.b64encode(png).decode("ascii") if png else "",
                "busy": busy, "error": error, "ts": ts, "logged_in": logged_in}

    def douyin_qr_cancel(self):
        with _douyin_qr_lock:
            _douyin_qr.update({"png": b"", "busy": False, "error": "", "ts": time.time(),
                               "cancel": True})
        with _inapp_win_lock:
            item = _inapp_windows.get("douyin")
        if item:
            self._cancel_inapp_login("douyin")
        return {"ok": True}

    # ---------- 抖音搜索(在真实页面内由官方脚本签名, 绕开 verify_check) ----------

    def douyin_search(self, keyword, limit=30, page=1):
        keyword = (keyword or "").strip()
        limit = max(1, min(int(limit or 30), 50))
        page = max(1, int(page or 1))
        if not keyword:
            return {"songs": [], "page": page, "total": 0, "page_size": limit, "has_more": False}
        if not _douyin_search_lock.acquire(blocking=False):
            return {"songs": [], "page": page, "total": 0, "page_size": limit,
                    "has_more": False, "error": "抖音搜索仍在进行，请稍候"}
        try:
            return self._douyin_search_inner(keyword, limit, page)
        finally:
            _douyin_search_lock.release()

    def _douyin_search_inner(self, keyword, limit, page):
        empty = {"songs": [], "page": page, "total": 0, "page_size": limit, "has_more": False}
        url = "https://www.douyin.com/search/" + urllib.parse.quote(keyword) + "?type=general"
        # 搜索必须由抖音页面脚本签名(a_bogus/msToken); 直接接口会返回 verify_check。
        # 这里后台隐藏打开官方页面并注入已保存 Cookie, 由页面自己完成签名请求。
        win = webview.create_window(
            "抖音搜索",
            html="<html><head><meta charset='utf-8'></head><body></body></html>",
            width=1040,
            height=860,
            hidden=True,
            focus=False,
        )
        if win is None:
            return dict(empty, error="无法创建搜索窗口")
        try:
            if not win.events.shown.wait(15) or not win.events.loaded.wait(15):
                return dict(empty, error="搜索窗口启动失败")
            self._prep_douyin_window(win, _DOUYIN_SEARCH_HOOK, "抖音搜索")
            win.load_url(url)
            deadline = time.time() + 24
            payloads = []
            fired = set()
            while time.time() < deadline:
                time.sleep(1.0)
                try:
                    raw = win.evaluate_js(_DOUYIN_SEARCH_READ)
                    if isinstance(raw, str) and raw.strip():
                        payloads = json.loads(raw)
                except Exception:
                    payloads = []
                if _douyin_search_items(payloads) or _douyin_search_tracks(payloads):
                    break
                elapsed = 24 - int(deadline - time.time())
                if elapsed >= 5 and "tab" not in fired:
                    fired.add("tab")
                    try:
                        win.evaluate_js(_DOUYIN_SEARCH_TAB_SCRIPT)
                    except Exception:
                        pass
                if elapsed >= 9 and "submit" not in fired:
                    fired.add("submit")
                    try:
                        win.evaluate_js(_douyin_search_submit_script(keyword))
                    except Exception:
                        pass
            songs = DouyinParser.songs_from_awemes(_douyin_search_items(payloads), limit)
            if len(songs) < limit:
                songs += DouyinParser.songs_from_music_tracks(
                    _douyin_search_tracks(payloads), limit - len(songs))
            if not songs:
                return dict(empty, error="抖音搜索被风控拦截，请稍后重试或粘贴分享链接")
            return {"songs": songs, "page": page, "total": len(songs),
                    "page_size": limit, "has_more": len(songs) >= limit, "via": "webview"}
        finally:
            try:
                win.destroy()
            except Exception:
                pass

    # ---------- 抖音账号收藏(官方个人页由页面脚本签名) ----------

    def douyin_favorites(self, limit=60):
        try:
            if not douyin_provider.account.status().get("logged_in"):
                return {"songs": [], "error": "请先在应用内登录抖音"}
        except Exception:
            return {"songs": [], "error": "无法读取抖音登录态"}
        limit = max(1, min(int(limit or 60), 100))
        if not _douyin_favorites_lock.acquire(blocking=False):
            return {"songs": [], "error": "抖音收藏仍加载中，请稍候"}
        try:
            return self._douyin_favorites_inner(limit)
        finally:
            _douyin_favorites_lock.release()

    def _douyin_favorites_inner(self, limit):
        win = webview.create_window(
            "抖音收藏",
            html="<html><head><meta charset='utf-8'></head><body></body></html>",
            width=1100,
            height=900,
            hidden=True,
            focus=False,
        )
        if win is None:
            return {"songs": [], "error": "无法创建抖音收藏窗口"}
        try:
            if not win.events.shown.wait(15) or not win.events.loaded.wait(15):
                return {"songs": [], "error": "抖音收藏窗口启动失败"}
            if not self._prep_douyin_window(win, _DOUYIN_FAVORITES_HOOK, "抖音收藏"):
                return {"songs": [], "error": "抖音收藏页初始化失败"}
            win.load_url("https://www.douyin.com/user/self?showTab=collect")
            payloads, ids = [], []
            deadline = time.time() + 24
            scrolled = False
            while time.time() < deadline:
                time.sleep(1.0)
                try:
                    raw = win.evaluate_js(_DOUYIN_FAVORITES_READ)
                    j = json.loads(raw) if isinstance(raw, str) and raw.strip() else {}
                    payloads = j.get("responses") or []
                    ids = j.get("ids") or []
                except Exception:
                    payloads, ids = [], []
                songs = _douyin_favorites_from_payload(payloads, limit)
                if len(songs) >= limit:
                    return {"songs": songs[:limit], "via": "webview"}
                if not scrolled and time.time() > deadline - 16:
                    scrolled = True
                    try:
                        win.evaluate_js(_DOUYIN_FAVORITES_SCROLL)
                    except Exception:
                        pass
            songs = _douyin_favorites_from_payload(payloads, limit)
            if len(songs) < limit:
                for aid in ids:
                    if len(songs) >= limit:
                        break
                    k = str(aid or "")
                    if not k.isdigit() or any(str(x.get("id")) == k for x in songs):
                        continue
                    detail = douyin_provider.client.fetch_detail(k)
                    s = DouyinParser.aweme_to_song(detail)
                    if s:
                        songs.append(s)
            if songs:
                return {"songs": songs[:limit], "via": "webview"}
            return {"songs": [], "error": "未读取到抖音账号收藏；请确认已登录且收藏列表可见"}
        finally:
            try:
                win.destroy()
            except Exception:
                pass

    @staticmethod
    def _prep_douyin_window(win, hook_script, tag):
        """给隐藏窗口注入已保存 Cookie, 并在文档创建时安装响应钩子。"""
        try:
            import clr  # noqa: F401
            from System import Func, Type
            form = win.native
            cookies = douyin_provider.account.login_cookies()

            def _prep():
                cm = form.webview.CoreWebView2.CookieManager
                for name, value in cookies.items():
                    try:
                        c = cm.CreateCookie(str(name), str(value), ".douyin.com", "/")
                        c.IsSecure = True
                        c.IsHttpOnly = name in ("sessionid", "sessionid_ss", "sid_tt",
                                                "uid_tt_ss", "passport_csrf_token")
                        cm.AddOrUpdateCookie(c)
                    except Exception:
                        pass
                try:
                    form.webview.CoreWebView2.AddScriptToExecuteOnDocumentCreatedAsync(hook_script)
                except Exception as e:
                    _log("%s: 安装页面钩子失败: %s" % (tag, e))

            webview_guard.ui_call(form, _prep, timeout=3.0)
            time.sleep(0.3)
            return True
        except Exception as e:
            _log("%s: 初始化页面钩子/Cookie 失败: %s" % (tag, e))
            return False

    @staticmethod
    def _cancel_inapp_login(source):
        with _inapp_win_lock:
            item = _inapp_windows.get(source)
        if not item:
            return False
        win, _ = item
        try:
            win.destroy()
        except Exception as e:
            _log("%s: 关闭登录窗口失败: %s" % (_INAPP_LOGIN[source]["title"], e))
        return True

    @staticmethod
    def _update_douyin_qr(data):
        if not data or not isinstance(data, dict):
            return
        src = data.get("qr") or ""
        png = b""
        if src and "base64," in src:
            try:
                png = base64.b64decode(src.split("base64,", 1)[1], validate=True)
                if not png.startswith(b"\x89PNG"):
                    png = b""
            except Exception:
                png = b""
        with _douyin_qr_lock:
            if png:
                _douyin_qr["png"] = png
                _douyin_qr["error"] = ""
            if data.get("logged_in"):
                _douyin_qr["busy"] = False
                _douyin_qr["error"] = ""
            elif not png and not _douyin_qr["png"] and not _douyin_qr["error"]:
                _douyin_qr["error"] = "正在拉取抖音官方登录二维码…"
            _douyin_qr["ts"] = time.time()

    def _start_inapp_login(self, source, visible=True, auto_show=True):
        _inapp_auto_show[source] = bool(auto_show)
        with _inapp_win_lock:
            if _inapp_busy[source].is_set():
                # 已在预加载: 只把「就绪后自动显示」的开关打开, 由加载线程负责显示
                return {"started": True, "queued": True,
                        "shown": _inapp_state[source]["shown"]}
            _inapp_busy[source].set()
            token = _inapp_login_seq[0] + 1
            _inapp_login_seq[0] = token
            _inapp_login_token[source] = token
        threading.Thread(target=self._inapp_login_flow,
                         args=(source, bool(visible), token), daemon=True).start()
        return {"started": True, "visible": bool(visible)}

    def _inapp_login_flow(self, source, visible, token):
        _login_popup_guard(True)
        try:
            self._inapp_login_flow_inner(source, visible, token)
        finally:
            _login_popup_guard(False)
            with _inapp_win_lock:
                if _inapp_login_token.get(source) == token:
                    _inapp_busy[source].clear()
            if source == "douyin" and not visible:
                with _douyin_qr_lock:
                    _douyin_qr["busy"] = False

    @staticmethod
    def _create_inapp_window(source, visible):
        cfg = _INAPP_LOGIN[source]
        q = queue.Queue()
        width, height = cfg.get("size") or (520, 760)
        # hide_until_ready: 先隐藏窗口加载, 等官方登录卡片就绪后再显示
        hidden = (not visible) or bool(cfg.get("hide_until_ready"))
        win = webview.create_window(
            cfg["title"],
            html="<html><head><meta charset='utf-8'></head><body>登录窗口准备中…</body></html>",
            width=width,
            height=height,
            resizable=True,
            hidden=hidden,
            on_top=True,
            focus=bool(visible) and not hidden,
            js_api=_InappLoginApi(q),
        )
        if win is None:
            raise RuntimeError("create_window 返回 None")
        with _inapp_win_lock:
            _inapp_windows[source] = (win, q)
        return win, q

    @staticmethod
    def _on_inapp_loaded(source, win, visible):
        """给登录页注入监控脚本.

        用 CDP + 重试: 隐藏窗口的 pywebview 事件(loaded/_pywebviewready)不一定置位,
        evaluate_js 会一直等到 20 秒超时, 注入就永远失败。_inapp_js 自带幂等保护,
        重复注入没有副作用。
        """
        scripts = [_inapp_js(source)]
        if source == "douyin":
            scripts.append(_DOUYIN_LOGIN_SCRIPT)
            if not visible:
                scripts.append(_DOUYIN_QR_TAB_SCRIPT)
        elif source == "douyu" and visible:
            scripts.append(_DOUYU_LOGIN_SCRIPT)

        def _fire():
            deadline = time.time() + (40 if source.startswith("netease") else 20)
            ok_once = False
            while time.time() < deadline:
                if _cdp_run(win, scripts[0], timeout=6):
                    ok_once = True
                    for extra in scripts[1:]:
                        _cdp_run(win, extra, timeout=6)
                    # 网易云: 注入后页面还可能被导航替换(load_url), 持续补注; 
                    # _inapp_js 自带 __MH_LOGIN_READY__ 幂等保护, 重复注入没有副作用。
                    if not source.startswith("netease"):
                        return
                time.sleep(1.5 if ok_once else 1.0)
            if not ok_once:
                _log("%s: 注入登录页监控失败(CDP 重试未成功)" % _INAPP_LOGIN[source]["title"])
        threading.Thread(target=_fire, daemon=True).start()

    def _inapp_login_flow_inner(self, source, visible, token):
        cfg = _INAPP_LOGIN[source]
        try:
            win, q = self._create_inapp_window(source, visible)
        except Exception as e:
            _log("%s窗口创建失败: %s" % (cfg["title"], e))
            return
        # hide_until_ready 的窗口本来就不显示, 不等待 shown 事件
        if cfg.get("hide_until_ready"):
            started_ok = win.events.loaded.wait(30)
        else:
            started_ok = win.events.shown.wait(20) and win.events.loaded.wait(20)
        if not started_ok:
            _log("%s: 登录窗口启动失败" % cfg["title"])
            return

        # 所有 WebView2 窗口共享用户数据目录，clear_cookies() 会连带清掉
        # 其它音源和已写入的抖音登录态；这里不再全局清空。
        try:
            win.load_url(cfg["url"])
        except Exception as e:
            _log("%s: 打开登录页失败: %s" % (cfg["title"], e))
            return
        # load_url 会清掉 loaded/_pywebviewready, 所以注入放到跳转之后注册;
        # 事件不一定可靠, 再主动从一开始就尝试注入(内部带幂等保护与重试)。
        win.events.loaded += lambda: self._on_inapp_loaded(source, win, visible)
        self._on_inapp_loaded(source, win, visible)

        # 预加载窗口长时间保持热态, 用户随时打开登录都能秒开
        deadline = time.time() + (1800 if cfg.get("hide_until_ready") else 300)
        started = time.time()
        closed = threading.Event()
        cancelled = threading.Event()

        def _on_closed():
            closed.set()
            cancelled.set()

        win.events.closed += _on_closed
        seen_qr = False
        st = _inapp_state[source]
        st["ready"] = False
        st["shown"] = bool(visible) and not bool(cfg.get("hide_until_ready"))
        try:
            while time.time() < deadline and not closed.is_set():
                with _inapp_win_lock:
                    active = _inapp_login_token.get(source) == token
                if not active:
                    cancelled.set()
                    break
                if not st["shown"]:
                    # 后台加载完成(官方登录卡片出现)且用户已请求显示时才弹出
                    if not st["ready"]:
                        st["ready"] = bool(_cdp_eval(
                            win, "!!document.querySelector(%s)"
                            % json.dumps(cfg["hide_until_ready"]), timeout=6))
                        if not st["ready"] and time.time() - started > 60:
                            st["ready"] = True
                    if st["ready"] and _inapp_auto_show.get(source, True):
                        try:
                            win.show()
                        except Exception:
                            pass
                        st["shown"] = True
                if source == "douyin" and not visible:
                    with _douyin_qr_lock:
                        if _douyin_qr.get("cancel"):
                            cancelled.set()
                            break
                try:
                    # 预加载窗口需要更密地轮询就绪状态, 让卡片出现后立刻弹出
                    data = q.get(timeout=0.4 if cfg.get("hide_until_ready") else 1.0)
                except queue.Empty:
                    data = None
                    elapsed = time.time() - started
                    if source == "douyin" and elapsed > 25:
                        with _douyin_qr_lock:
                            if not _douyin_qr["png"]:
                                _douyin_qr["error"] = "未取到官方二维码，请改用应用内登录或粘贴 Cookie"
                if source == "douyin":
                    self._update_douyin_qr(data)
                    if data and data.get("qr"):
                        seen_qr = True
                # 隐藏预加载窗口不会触发/已被 load_url 清掉 pywebview 的 loaded 事件,
                # win.get_cookies() 会等满 20 秒再抛错, 把整个检测循环拖成 20 秒一轮;
                # 隐藏窗口一律走原生 CookieManager 按站点读取。
                if st["shown"]:
                    try:
                        cookies = win.get_cookies() or []
                    except Exception as e:
                        _log("%s: 读取 Cookie 失败(重试中): %s" % (cfg["title"], e))
                        continue  # 窗口还没就绪或已被关闭
                else:
                    cookies = []
                found = {}
                for c in cookies:
                    # pywebview 返回 list[SimpleCookie]: 每项是 {cookie名: Morsel} 的 dict 子类,
                    # 不是 {"name":..,"value":..} 结构, 必须按 items() 遍历取 Morsel.value
                    if hasattr(c, "items"):
                        for name, morsel in c.items():
                            value = getattr(morsel, "value", morsel)
                            if name and value:
                                found[name] = str(value)
                    else:
                        name = getattr(c, "name", None)
                        value = getattr(c, "value", None)
                        if name and value:
                            found[name] = value
                if source in ("qq", "netease_qr", "netease_phone", "douyu") or not st["shown"]:
                    # 登录页可能跳到别的域名(微信/授权页), 当前域取不到主站登录
                    # Cookie; 主动按站点读取(当前页 Cookie 优先)
                    if source == "qq":
                        urls = ("https://y.qq.com/", "https://music.qq.com/",
                                "https://c.y.qq.com/", "https://u.y.qq.com/",
                                "https://open.weixin.qq.com/")
                    elif source in ("netease_qr", "netease_phone"):
                        urls = ("https://music.163.com/",)
                    elif source == "douyu":
                        # 斗鱼登录页在 passport.douyu.com, 会另写一份同名的临时
                        # acf_auth; 取流接口只认 www.douyu.com 域下的正式 Cookie,
                        # 拿临时值去请求会直接 403(表现为"已登录却未通过验证")。
                        urls = ("https://www.douyu.com/",)
                    else:
                        urls = (cfg["url"],)
                    extra = _webview_cookies_for(win, urls)
                    if source == "douyu":
                        # 用 CDP 取全量 Cookie: acf_did 等落在子域/httpOnly 上的字段
                        # 用 CookieManager 按 URL 取会漏, 缺它们取流会 403、弹幕会 391。
                        all_ck = _cdp_all_cookies(win)
                        if all_ck:
                            extra = dict(extra or {})
                            extra.update(all_ck)
                    elif source == "qq":
                        # 补充抓取 .qq.com 域下可能为 httpOnly 的自动续期凭证(wxrefresh_token / psrf_qqrefresh_token 等)
                        all_qq = _cdp_all_cookies(win, needle="qq.com")
                        if all_qq:
                            merged = dict(all_qq)
                            if extra:
                                merged.update(extra)
                            extra = merged
                    if extra:
                        if source == "douyu":
                            found.update(extra)  # 主站正式 Cookie 覆盖登录页临时值
                        else:
                            extra.update(found)
                            found = extra
                if cfg["ready"](found):
                    # WebView2 里可能残留旧的 sessionid: 必须用页面请求验证真的登录成功
                    if source == "douyin" and not self._douyin_login_verified(win):
                        continue
                    if source == "douyin":
                        ms = _cdp_eval(
                            win, "(localStorage.getItem('xmst') || localStorage.getItem('msToken') || '')")
                        if isinstance(ms, str) and ms.strip():
                            found["msToken"] = ms.strip().strip('"')
                        _log("抖音登录 Cookie 名称: %s" % ",".join(sorted(found.keys())))
                    if source == "qq":
                        _log("QQ音乐登录 Cookie 名称: %s" % ",".join(sorted(found.keys())))
                    self._store_inapp_cookie(source, found)
                    _log("%s登录成功，登录态已写入" % cfg["title"])
                    if source in ("netease_qr", "netease_phone"):
                        # 另一个预加载窗口已无意义, 顺手关掉
                        other = ("netease_phone" if source == "netease_qr"
                                 else "netease_qr")
                        self._cancel_inapp_login(other)
                    break
            else:
                _log("%s窗口已关闭或超时，未取到登录 Cookie" % cfg["title"])
        finally:
            with _inapp_win_lock:
                item = _inapp_windows.get(source)
                if item and item[0] is win:
                    _inapp_windows.pop(source, None)
            if cancelled.is_set() or not visible or source != "douyin" or seen_qr:
                try:
                    win.destroy()
                except Exception:
                    pass
            elif not closed.is_set():
                _log("%s: 未取到官方二维码，保留隐藏窗口以便刷新重试" % cfg["title"])

    @staticmethod
    def _douyin_login_verified(win):
        """页面顶栏不再有可见的"登录"按钮时, 才认为真的登录成功."""
        try:
            win.evaluate_js(_DOUYIN_LOGIN_CHECK_JS)
        except Exception:
            return False
        for _ in range(8):
            time.sleep(0.6)
            try:
                raw = win.evaluate_js("window.__MH_LOGIN_CHECK__ || ''")
            except Exception:
                return False
            if not raw:
                continue
            try:
                j = json.loads(raw)
            except Exception:
                return False
            return bool(j.get("logged"))
        return False

    @staticmethod
    def _store_inapp_cookie(source, found):
        """把 WebView2 里的登录态交给后端，复用已有的校验与缓存重置逻辑。"""
        cfg = _INAPP_LOGIN[source]
        cookie = cfg["cookie"](found)
        body = json.dumps({"cookie": cookie}).encode("utf-8")
        req = urllib.request.Request(
            "http://127.0.0.1:%d%s" % (PORT, cfg["api"]),
            data=body,
            headers={"Content-Type": "application/json", "X-MH-Token": server.TOKEN},
        )
        try:
            with _loopback_opener().open(req, timeout=10) as resp:
                _log("%s登录态写入: HTTP %s %s" % (
                    cfg["title"], resp.status, resp.read().decode("utf-8", "replace")[:200]))
        except Exception as e:
            _log("%s登录态写入失败: %s" % (cfg["title"], e))


def _log(message):
    try:
        print(message, flush=True)
    except Exception:
        pass
    try:  # pythonw 无控制台, 同步写一份到日志文件便于排查
        line = "[%s] %s\n" % (time.strftime("%H:%M:%S"), message)
        with open(os.path.join(server.DATA_DIR, "musichub.log"), "a", encoding="utf-8") as f:
            f.write(line)
    except Exception:
        pass


# ---------------- 主动内存回收 ----------------
_MEM = {"private_mb": 0.0, "last_reclaim": 0.0, "last_empty_ws": 0.0, "count": 0, "video_active": False}


class _PROCESS_MEMORY_COUNTERS_EX(ctypes.Structure):
    _fields_ = [
        ("cb", wt.DWORD),
        ("PageFaultCount", wt.DWORD),
        ("PeakWorkingSetSize", ctypes.c_size_t),
        ("WorkingSetSize", ctypes.c_size_t),
        ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
        ("QuotaPagedPoolUsage", ctypes.c_size_t),
        ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
        ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
        ("PagefileUsage", ctypes.c_size_t),
        ("PeakPagefileUsage", ctypes.c_size_t),
        ("PrivateUsage", ctypes.c_size_t),
    ]


def _process_memory_mb():
    """返回当前进程私有提交内存(MB)与工作集(MB)."""
    try:
        psapi = ctypes.windll.psapi
        kernel32 = ctypes.windll.kernel32
        psapi.GetProcessMemoryInfo.argtypes = [
            wt.HANDLE, ctypes.POINTER(_PROCESS_MEMORY_COUNTERS_EX), wt.DWORD]
        psapi.GetProcessMemoryInfo.restype = wt.BOOL
        c = _PROCESS_MEMORY_COUNTERS_EX()
        c.cb = ctypes.sizeof(c)
        if not psapi.GetProcessMemoryInfo(kernel32.GetCurrentProcess(),
                                          ctypes.byref(c), c.cb):
            return 0.0, 0.0
        return c.PrivateUsage / 1048576.0, c.WorkingSetSize / 1048576.0
    except Exception:
        return 0.0, 0.0


class _PROCESSENTRY32W(ctypes.Structure):
    _fields_ = [
        ("dwSize", wt.DWORD),
        ("cntUsage", wt.DWORD),
        ("th32ProcessID", wt.DWORD),
        ("th32DefaultHeapID", ctypes.c_void_p),  # ULONG_PTR
        ("th32ModuleID", wt.DWORD),
        ("cntThreads", wt.DWORD),
        ("th32ParentProcessID", wt.DWORD),
        ("pcPriClassBase", ctypes.c_long),
        ("dwFlags", wt.DWORD),
        ("szExeFile", wt.WCHAR * 260),
    ]


def _process_tree_pids(root_pid=None):
    """枚举当前进程及其所有子孙进程 PID(WebView2 的 browser/GPU/渲染进程都是子进程)."""
    root_pid = root_pid or os.getpid()
    try:
        kernel32 = ctypes.windll.kernel32
        TH32CS_SNAPPROCESS = 0x00000002
        kernel32.CreateToolhelp32Snapshot.argtypes = [wt.DWORD, wt.DWORD]
        kernel32.CreateToolhelp32Snapshot.restype = wt.HANDLE
        kernel32.Process32FirstW.argtypes = [wt.HANDLE, ctypes.POINTER(_PROCESSENTRY32W)]
        kernel32.Process32FirstW.restype = wt.BOOL
        kernel32.Process32NextW.argtypes = [wt.HANDLE, ctypes.POINTER(_PROCESSENTRY32W)]
        kernel32.Process32NextW.restype = wt.BOOL
        snap = kernel32.CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0)
        if not snap or snap == wt.HANDLE(-1).value:
            return [root_pid]
        children = {}
        e = _PROCESSENTRY32W()
        e.dwSize = ctypes.sizeof(e)
        try:
            ok = kernel32.Process32FirstW(snap, ctypes.byref(e))
            while ok:
                children.setdefault(int(e.th32ParentProcessID), []).append(
                    int(e.th32ProcessID))
                ok = kernel32.Process32NextW(snap, ctypes.byref(e))
        finally:
            kernel32.CloseHandle(snap)
    except Exception:
        return [root_pid]
    out, stack = [], [root_pid]
    while stack:
        pid = stack.pop()
        out.append(pid)
        stack.extend(children.get(pid, []))
    return out


class _WORKING_SET_EX_INFO(ctypes.Structure):
    _fields_ = [("VirtualAddress", ctypes.c_void_p),
                ("Attributes", ctypes.c_size_t)]


def _pid_memory_mb(pid):
    """返回指定进程 (私有提交MB, 工作集MB)."""
    try:
        kernel32 = ctypes.windll.kernel32
        psapi = ctypes.windll.psapi
        psapi.GetProcessMemoryInfo.argtypes = [
            wt.HANDLE, ctypes.POINTER(_PROCESS_MEMORY_COUNTERS_EX), wt.DWORD]
        psapi.GetProcessMemoryInfo.restype = wt.BOOL
        kernel32.OpenProcess.argtypes = [wt.DWORD, wt.BOOL, wt.DWORD]
        kernel32.OpenProcess.restype = wt.HANDLE
        # PROCESS_QUERY_INFORMATION | PROCESS_VM_READ
        h = kernel32.OpenProcess(0x0400 | 0x0010, False, pid)
        if not h:
            return 0.0, 0.0
        try:
            c = _PROCESS_MEMORY_COUNTERS_EX()
            c.cb = ctypes.sizeof(c)
            if not psapi.GetProcessMemoryInfo(h, ctypes.byref(c), c.cb):
                return 0.0, 0.0
            return c.PrivateUsage / 1048576.0, c.WorkingSetSize / 1048576.0
        finally:
            kernel32.CloseHandle(h)
    except Exception:
        return 0.0, 0.0


class _PROCESS_MEMORY_COUNTERS_EX2(ctypes.Structure):
    _fields_ = [
        ("cb", wt.DWORD),
        ("PageFaultCount", wt.DWORD),
        ("PeakWorkingSetSize", ctypes.c_size_t),
        ("WorkingSetSize", ctypes.c_size_t),
        ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
        ("QuotaPagedPoolUsage", ctypes.c_size_t),
        ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
        ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
        ("PagefileUsage", ctypes.c_size_t),
        ("PeakPagefileUsage", ctypes.c_size_t),
        ("PrivateUsage", ctypes.c_size_t),
        ("PrivateWorkingSetSize", ctypes.c_size_t),
        ("SharedCommitUsage", ctypes.c_uint64),
    ]


def _pid_private_ws_mb(pid):
    """返回进程私有工作集(MB): 优先单次调用 PROCESS_MEMORY_COUNTERS_EX2(微秒级, 不争抢 GIL)."""
    try:
        kernel32 = ctypes.windll.kernel32
        psapi = ctypes.windll.psapi
        kernel32.OpenProcess.argtypes = [wt.DWORD, wt.BOOL, wt.DWORD]
        kernel32.OpenProcess.restype = wt.HANDLE
        psapi.GetProcessMemoryInfo.argtypes = [wt.HANDLE, ctypes.c_void_p, wt.DWORD]
        psapi.GetProcessMemoryInfo.restype = wt.BOOL
        h = kernel32.OpenProcess(0x0400 | 0x0010, False, pid)
        if not h:
            return 0.0
        try:
            c2 = _PROCESS_MEMORY_COUNTERS_EX2()
            c2.cb = ctypes.sizeof(c2)
            if psapi.GetProcessMemoryInfo(h, ctypes.byref(c2), c2.cb):
                return c2.PrivateWorkingSetSize / 1048576.0
            c1 = _PROCESS_MEMORY_COUNTERS_EX()
            c1.cb = ctypes.sizeof(c1)
            if psapi.GetProcessMemoryInfo(h, ctypes.byref(c1), c1.cb):
                return c1.WorkingSetSize / 1048576.0
            return 0.0
        finally:
            kernel32.CloseHandle(h)
    except Exception:
        return 0.0


def _process_tree_memory_mb():
    """返回整棵进程树 (私有提交MB, 工作集MB, 私有工作集MB, 进程数)."""
    pids = _process_tree_pids()
    total_private = 0.0
    total_ws = 0.0
    total_private_ws = 0.0
    for pid in pids:
        priv, ws = _pid_memory_mb(pid)
        total_private += priv
        total_ws += ws
        total_private_ws += _pid_private_ws_mb(pid)
    return total_private, total_ws, total_private_ws, len(pids)


def _reclaim_memory(force=False, aggressive=False):
    """主动内存回收: 清理后端过期缓存 + 落盘一起看状态 + GC + 按需释放工作集.

    只回收 Python 侧(过期缓存/循环引用/临时大对象); WebView2 的 V8 堆由前端
    window.gc() 配合 --js-flags=--expose-gc 回收。
    force=True 时才 EmptyWorkingSet(会短暂把页面换出, 恢复时略卡),
    温和回收只做缓存清理与 gc, 避免频繁抖动。
    """
    import gc
    before_private, before_ws = _process_memory_mb()
    try:
        server.reclaim_backend_caches(aggressive=bool(aggressive))
    except Exception:
        pass
    try:
        gc.collect()
    except Exception:
        pass
    now_mono = time.monotonic()
    can_empty_ws = (
        bool(force)
        and (not _is_window_visible())
        and (now_mono - float(_MEM.get("last_empty_ws") or 0.0) >= 180.0)
    )
    if can_empty_ws:
        try:
            # EmptyWorkingSet 仅在隐藏/最小化且距上次 ≥180s 时执行, 避免前台交互卡顿
            kernel32 = ctypes.windll.kernel32
            psapi = ctypes.windll.psapi
            psapi.EmptyWorkingSet.argtypes = [wt.HANDLE]
            psapi.EmptyWorkingSet.restype = wt.BOOL
            psapi.EmptyWorkingSet(kernel32.GetCurrentProcess())
            _MEM["last_empty_ws"] = now_mono
        except Exception:
            pass
    after_private, after_ws = _process_memory_mb()
    _MEM["private_mb"] = after_private
    _MEM["last_reclaim"] = time.time()
    _MEM["count"] += 1
    if before_ws - after_ws > 10:
        _log("内存回收: 工作集 %.0fMB -> %.0fMB, 私有 %.0fMB"
             % (before_ws, after_ws, after_private))
    return {"ok": True, "private_mb": round(after_private, 1),
            "working_set_mb": round(after_ws, 1),
            "released_mb": round(max(0.0, before_ws - after_ws), 1)}


def _is_window_visible():
    """主窗口是否在前台可见(未最小化/未收进托盘)."""
    try:
        h = _find_hwnd()
        if not h:
            return False
        if not _user32.IsWindowVisible(h):
            return False
        if _user32.IsIconic(h):
            return False
        return True
    except Exception:
        return True


def _should_gentle_reclaim():
    """正在播放视频或一起看房间活跃时采用温和回收(仅 JS/Python GC, 不发 Chromium 内存压力通知).

    注意: 一起看房主即使把窗口切到后台/托盘, 房间音视频时钟仍在驱动全房同步,
    因此优先保护活跃的一起看会话, 不再因最小化而误发 critical/Lv.Low 破坏 seek 索引。
    """
    if _MEM.get("video_active"):
        return True
    try:
        room = getattr(server.WATCH, "room", None)
        if isinstance(room, dict):
            st = room.get("state") or {}
            if st.get("song") and (st.get("isPlaying") or getattr(server.WATCH, "host_id", "")):
                return True
    except Exception:
        pass
    if _is_window_visible():
        return True
    return False


_GENTLE_HIGH_WATER_MB = 520.0   # 一起看/视频活跃期间进程树内存超过 520MB 时触发安全降压(Level 2)


def _reclaim_webview_memory(gentle=False, soft_trim=False):
    """释放 WebView2 渲染/GPU 进程内存 (三级分层策略).

    Level 3 (gentle=False, 空闲/暂停且无活跃一起看):
      1) MemoryUsageTargetLevel=Low (3s 后恢复 Normal)
      2) CDP HeapProfiler.collectGarbage + Memory.simulatePressureNotification("critical")
    Level 2 (gentle=True, soft_trim=True, 一起看/视频活跃但内存超 520MB 高水位):
      1) 提前通知一起看同步层授予 6s 缓冲宽限期
      2) 短暂切换 MemoryUsageTargetLevel=Low (1.5s 后恢复 Normal) + HeapProfiler.collectGarbage
      3) 绝不发送 Memory.simulatePressureNotification("critical"), 配合本地磁盘分块缓存
         保护首尾 moov/sidx 索引, 压低 GPU/DOM 内存而不破坏 seek 与一起看同步。
    Level 1 (gentle=True, soft_trim=False, 常规一起看/视频播放):
      仅执行 HeapProfiler.collectGarbage (V8 JS 堆回收)。
    """
    wins = list(getattr(webview, "windows", []) or [])
    if not wins:
        _MEM["wv2_last"] = "no-window"
        return False
    # pywebview 的实际控件保存在 winforms.BrowserView.instances[uid] (EdgeChrome)
    ctrl = None
    try:
        from webview.platforms.winforms import BrowserView
        uid = getattr(wins[0], "uid", None)
        browser = BrowserView.instances.get(uid) if uid is not None else None
        if browser is None and BrowserView.instances:
            browser = next(iter(BrowserView.instances.values()))
        ctrl = getattr(browser, "webview", None)
    except Exception as e:
        _MEM["wv2_last"] = "import-fail:%s" % e
        return False
    if ctrl is None:
        _MEM["wv2_last"] = "no-webview"
        return False

    # 回收前非阻塞通知一起看同步层续一段宽限期, 吸收 GC / Low 切换微抖动
    try:
        grace_ms = 6000 if soft_trim else 4000
        webview_guard.fire_and_forget_js(
            wins[0],
            "window.WatchRoom && window.WatchRoom.grantBufferGrace && window.WatchRoom.grantBufferGrace(%d)"
            % grace_ms,
        )
    except Exception:
        pass

    use_low = (not gentle) or soft_trim
    cdp_calls = (("HeapProfiler.collectGarbage", "{}"),) if gentle else (
        ("HeapProfiler.collectGarbage", "{}"),
        ("Memory.simulatePressureNotification", '{"level":"critical"}'),
    )

    # CoreWebView2 只能在 UI 线程访问: 所有读写都放进 Invoke 的闭包里
    def _low():
        notes = []
        try:
            core = ctrl.CoreWebView2
        except Exception as e:
            _MEM["wv2_last"] = "core-fail:%s" % e
            return
        if core is None:
            _MEM["wv2_last"] = "core-null"
            return
        if use_low:
            try:
                from Microsoft.Web.WebView2.Core import CoreWebView2MemoryUsageTargetLevel as Lv
                core.MemoryUsageTargetLevel = Lv.Low
                notes.append("level=soft-low" if soft_trim else "level=low")
            except Exception as e:
                notes.append("level-fail:%s" % e)
        else:
            notes.append("level=gentle-gc-only")
        for method, params in cdp_calls:
            try:
                core.CallDevToolsProtocolMethodAsync(method, params)
                notes.append(method.split(".")[-1] + "=sent")
            except Exception as e:
                notes.append(method.split(".")[-1] + "-fail:%s" % e)
        _MEM["wv2_last"] = ",".join(notes)

    def _normal():
        try:
            core = ctrl.CoreWebView2
            if core is None:
                return
            from Microsoft.Web.WebView2.Core import CoreWebView2MemoryUsageTargetLevel as Lv
            core.MemoryUsageTargetLevel = Lv.Normal
        except Exception:
            pass

    try:
        # 全部异步投递到 UI 线程, 绝不因内存回收反向阻塞/死锁 UI
        if not webview_guard.ui_begin_invoke(ctrl, _low):
            _MEM["wv2_last"] = "ui-unavailable"
            return False
        if use_low:
            time.sleep(1.5 if soft_trim else 3.0)
            webview_guard.ui_begin_invoke(ctrl, _normal)
        return True
    except Exception as e:
        _MEM["wv2_last"] = "invoke-fail:%s" % e
        return False


_RECLAIM_LOCK = threading.Lock()


def _reclaim_full(force=True, gentle=False):
    """完整清理: 主进程过期缓存+gc + 分层释放工作集 + WebView2 子进程释放.

    切换/打开播放器触发的前端回收与 60 秒定时回收走同一套逻辑, 保证效果一致。
    非阻塞: 上一次还没结束直接跳过, 避免连续切歌时堆积。
    """
    if not _RECLAIM_LOCK.acquire(blocking=False):
        return {"ok": False, "busy": True}
    try:
        soft_trim = False
        if gentle:
            try:
                _, _, tree_pws, _ = _process_tree_memory_mb()
                soft_trim = tree_pws >= _GENTLE_HIGH_WATER_MB
            except Exception:
                soft_trim = False
        # Level 1 仅做后端缓存清理与 Python gc; Level 2 (高水位) 与 Level 3 释放工作集
        do_empty_ws = (bool(force) and not bool(gentle)) or soft_trim
        result = _reclaim_memory(force=do_empty_ws, aggressive=not bool(gentle))
        result["webview_ok"] = _reclaim_webview_memory(gentle=bool(gentle), soft_trim=soft_trim)
        result["gentle"] = bool(gentle)
        result["soft_trim"] = bool(soft_trim)
        return result
    finally:
        _RECLAIM_LOCK.release()


def _start_memory_reclaimer(interval=60):
    """后台主动释放: 每 60 秒回收 Python 与 WebView2 两侧内存."""
    def loop():
        first = True
        while True:
            try:
                time.sleep(interval)
                result = _reclaim_full(force=True, gentle=_should_gentle_reclaim())
                # 首次执行后记录一次结果(成功/失败), 便于确认链路是否通
                if first:
                    first = False
                    _log("WebView2 内存释放: %s %s"
                         % (result.get("webview_ok"), _MEM.get("wv2_last", "")))
            except Exception as e:
                if first:
                    first = False
                    _log("内存回收循环异常: %r" % e)
                continue

    threading.Thread(target=loop, daemon=True).start()


def _writable_storage_path():
    """选择可写的 WebView2 用户数据目录，优先使用用户 LocalAppData。"""
    candidates = []
    local_app_data = os.environ.get("LOCALAPPDATA")
    if local_app_data:
        candidates.append(os.path.join(local_app_data, "MusicHub", "WebView2"))
    candidates.append(os.path.join(server.DATA_DIR, "webview-profile"))

    errors = []
    for path in candidates:
        probe = None
        try:
            os.makedirs(path, exist_ok=True)
            fd, probe = tempfile.mkstemp(prefix=".write-test-", dir=path)
            os.close(fd)
            os.remove(probe)
            _log("WebView2 storage: " + path)
            return path
        except Exception as e:
            errors.append("%s: %s" % (path, e))
            if probe:
                try:
                    os.remove(probe)
                except OSError:
                    pass
    raise OSError("没有可写的 WebView2 用户数据目录: " + " | ".join(errors))


def _loopback_opener():
    """访问 127.0.0.1 用的 opener: 显式禁用代理。

    urllib 的默认 opener 会读取 HTTP_PROXY/HTTPS_PROXY。一旦终端里带了代理
    变量，连本机回环请求也会被转发出去而失败（表现为首页自检 502、写入登录态
    失败）。这里固定走直连。
    """
    return urllib.request.build_opener(urllib.request.ProxyHandler({}))


def _check_local_page():
    """在启动 WebView 前验证本进程能通过回环读取本地首页。"""
    with _loopback_opener().open(URL, timeout=3) as response:
        sample = response.read(512).decode("utf-8", "replace")
        if response.status != 200 or "<html" not in sample.lower():
            raise RuntimeError("首页探测返回异常 (HTTP %s)" % response.status)
        _log("Local page self-check: HTTP %s, %s" % (response.status, URL_SAFE_LOG))


_LOAD_HINT = (
    "排查方向: (1) 进程是否被沙箱/Job Object 限制, 导致 WebView2 子进程连不上 127.0.0.1; "
    "(2) WebView2 Runtime 是否安装(系统级或随包分发); "
    "(3) 用户数据目录是否可写; "
    "(4) 用 --debug 启动看 DevTools 的加载错误码。"
)


def _acquire_single_instance():
    """单实例: 命名互斥体标记首实例, 二次启动只唤醒已有窗口后退出.

    点击 Windows 媒体卡片/开始菜单会按 RelaunchCommand 再次启动本程序;
    没有单实例保护时会开出第二个后台实例, 而隐藏在托盘的主窗口不会被唤起。
    """
    kernel32 = ctypes.windll.kernel32
    kernel32.CreateMutexW.argtypes = [ctypes.c_void_p, wt.BOOL, wt.LPCWSTR]
    kernel32.CreateMutexW.restype = wt.HANDLE
    kernel32.CloseHandle.argtypes = [wt.HANDLE]
    kernel32.CloseHandle.restype = wt.BOOL
    kernel32.GetLastError.restype = wt.DWORD
    h = kernel32.CreateMutexW(None, False, "Local\\MusicHubSingleInstance")
    if h and kernel32.GetLastError() == 183:  # ERROR_ALREADY_EXISTS
        kernel32.CloseHandle(h)
        return False
    return True


def _activate_existing_instance():
    """唤醒已在托盘/最小化的主窗口, 供媒体卡片/开始菜单二次启动调用.

    二次启动是独立进程, 不能用 _find_hwnd()(它只认本进程 PID);
    跨进程找托盘辅助窗口(类名 MusicHubTrayWindow), 发 WM_SHOW_APP 让它自己恢复主窗口。
    """
    user32 = ctypes.windll.user32
    user32.FindWindowW.argtypes = [wt.LPCWSTR, wt.LPCWSTR]
    user32.FindWindowW.restype = wt.HWND
    tray_hwnd = user32.FindWindowW(_TRAY_CLASS, None)
    if tray_hwnd:
        _user32.PostMessageW(tray_hwnd, WM_SHOW_APP, 0, 0)
        _log("唤醒首实例托盘窗口: hwnd=%s" % tray_hwnd)
        return
    # 托盘窗口未就绪(启动早期), 退而求其次按标题找主窗口(可能属其他进程)
    user32.FindWindowW.argtypes = [wt.LPCWSTR, wt.LPCWSTR]
    h = user32.FindWindowW(None, TITLE)
    if h:
        _user32.ShowWindow(h, SW_RESTORE)
        _user32.ShowWindow(h, SW_SHOW)
        _user32.SetForegroundWindow(h)
        _log("跨进程唤醒主窗口: hwnd=%s" % h)
        return
    _log("激活失败: 未找到 MusicHub 托盘窗口或主窗口")


def _dispatch_open_files_to_ui():
    """通知前端立即消费待播放的外部音视频文件列表(非阻塞)."""
    win = _main_window.get("win")
    if win is None:
        return
    webview_guard.fire_and_forget_js(
        win, "window.MusicHubOpenFiles && window.MusicHubOpenFiles.consume();"
    )


def _handoff_open_files(argv):
    """二次启动时通过 WM_COPYDATA 将命令行音视频路径安全传给已运行实例."""
    paths = file_assoc.extract_media_args(argv)
    if not paths:
        return False
    payload = json.dumps(paths, ensure_ascii=False).encode("utf-8")
    if len(payload) > 65536:
        return False
    user32 = ctypes.windll.user32
    user32.FindWindowW.argtypes = [wt.LPCWSTR, wt.LPCWSTR]
    user32.FindWindowW.restype = wt.HWND
    user32.SendMessageTimeoutW.argtypes = [
        wt.HWND, wt.UINT, ctypes.c_size_t, ctypes.c_void_p,
        wt.UINT, wt.UINT, ctypes.POINTER(ctypes.c_size_t),
    ]
    user32.SendMessageTimeoutW.restype = ctypes.c_ssize_t
    tray_hwnd = user32.FindWindowW(_TRAY_CLASS, None)
    if not tray_hwnd:
        return False
    buf = ctypes.create_string_buffer(payload, len(payload))
    cds = _COPYDATASTRUCT()
    cds.dwData = _WM_COPYDATA_OPEN_TAG
    cds.cbData = len(payload)
    cds.lpData = ctypes.cast(buf, ctypes.c_void_p).value
    result = ctypes.c_size_t(0)
    ok = user32.SendMessageTimeoutW(
        tray_hwnd, WM_COPYDATA, 0, ctypes.byref(cds),
        0x0002, 3000, ctypes.byref(result),
    )
    _log("向首实例转发外部打开文件: %d 个 (ok=%s)" % (len(paths), bool(ok)))
    return bool(ok)


def main():
    if not _acquire_single_instance():
        # 二次启动(点媒体卡片/开始菜单/打开方式): 转发文件并唤醒已有主窗口
        _log("检测到已有 MusicHub 实例, 唤醒主窗口")
        if not _handoff_open_files(sys.argv):
            _activate_existing_instance()
        return
    if sys.stdout is None or sys.stderr is None:
        sink = open(os.devnull, "w", encoding="utf-8")
        if sys.stdout is None:
            sys.stdout = sink
        if sys.stderr is None:
            sys.stderr = sink

    headless = "--headless" in sys.argv or "--no-window" in sys.argv
    if not headless and sys.platform == "win32":
        try:
            _fa_res = file_assoc.ensure_registered_if_needed()
            if not _fa_res.get("ok"):
                _log("文件关联按需注册失败: %s" % _fa_res.get("error"))
        except Exception as _fa_err:
            _log("文件关联按需注册异常: %s" % _fa_err)
    _boot_open = file_assoc.extract_media_args(sys.argv)
    if _boot_open:
        _queued = server.enqueue_open_files(_boot_open)
        _log("冷启动待播放外部文件: %d 个" % len(_queued))
    # 斗鱼弹幕: ws 直连被风控拒绝时, 回退到官方页面内真实输入发送
    # 页面窗口只在打开直播间(轮询弹幕)期间保活, 离开后自动释放
    server.douyu_page_sender = _douyu_page_send
    server.douyu_page_keep = _douyu_page_keep
    server.douyu_page_release = _douyu_page_release
    threading.Thread(target=_douyu_page_idle_loop, name="douyu-page-idle",
                     daemon=True).start()
    server.desktop_exit_hook = _tray_quit
    server.serve(PORT)
    _log("MusicHub server on " + URL_SAFE_LOG)
    _start_memory_reclaimer()

    if headless:
        # 无界面模式: 仅起服务, 便于 API 测试
        try:
            while True:
                threading.Event().wait(3600)
        except KeyboardInterrupt:
            return

    global _desktop_lyrics
    if DesktopLyrics is not None:
        try:
            lyrics_path = os.path.join(server.DATA_DIR, "desktop_lyrics.json")
            _desktop_lyrics = DesktopLyrics(lyrics_path)
            if _desktop_lyrics.get_state().get("enabled"):
                # The constructor only reads preferences. Recreate a previously
                # enabled window once the desktop client is about to start.
                _desktop_lyrics.set_enabled(True)
        except Exception as e:
            _desktop_lyrics = None
            _log("桌面歌词初始化失败，已禁用: %s" % e)

    try:
        _check_local_page()
    except Exception as e:
        _log("本地页面自检失败(%s)，打开系统浏览器: %s" % (e, URL_SAFE_LOG))
        _shutdown_desktop_lyrics()
        try:
            webbrowser.open(URL)
        except Exception as open_error:
            _log("系统浏览器打开失败: %s" % open_error)
        try:
            while True:
                threading.Event().wait(3600)
        except KeyboardInterrupt:
            return

    try:
        _boot_proxy = (server._load_settings() or {}).get("proxy")
        _log("WebView2 启动参数: " + smtc.configure_browser_flags(_boot_proxy))
        webview_guard.install_edgechromium_guards(_log)
        ix, iy, iw, ih = _default_window_rect()
        lx, ly, lw, lh = win_size.physical_to_logical_rect(
            (ix, iy, iw, ih), _window_dpi_scale(None))
        window = webview.create_window(
            TITLE,
            URL,
            width=lw,
            height=lh,
            x=lx,
            y=ly,
            min_size=(win_size.WIN_MIN_LOGICAL_W, win_size.WIN_MIN_LOGICAL_H),
            frameless=True,
            resizable=False,
            easy_drag=False,
            hidden=False,
            background_color="#12121a",
            js_api=Api(),
        )
        _main_window["win"] = window

        page_loaded = threading.Event()

        def _on_loaded():
            page_loaded.set()
            _log("WebView 页面加载完成: " + URL_SAFE_LOG)

            # 窗口就绪后按当前显示器 DPI 居中定位(非全屏), 并初始化 SMTC 与图标
            def _init_window():
                import time
                positioned = False
                for _ in range(20):
                    time.sleep(0.25)
                    h = _find_hwnd()
                    if not h:
                        continue
                    if not positioned:
                        x, y, w, hh = _default_window_rect(h)
                        _WIN_STATE["maximized"] = False
                        _WIN_STATE["restore_rect"] = (x, y, w, hh)
                        _user32.SetWindowPos(h, 0, x, y, w, hh, 0x0004)  # NOZORDER
                        _apply_window_corner(h, True)
                        _ui_begin_invoke(lambda _h=h: _enable_taskbar_minimize(_h))
                        positioned = True
                    if not smtc.status().get("started"):
                        ok = smtc.init_window(h, window)
                        _log("原生 SMTC 初始化: %s %s" % (ok, smtc.status()))
                    try:
                        smtc.set_window_icon(h, _load_app_icon())
                    except Exception:
                        pass
                    if positioned and smtc.status().get("started"):
                        break

            threading.Thread(target=_init_window, daemon=True).start()

        window.events.loaded += _on_loaded
        _setup_tray()
        storage_path = _writable_storage_path()

        def _fallback_if_not_loaded():
            # WebView2 冷启动(首次创建用户数据目录)可能要 4-8 秒, 阈值放宽到 20 秒,
            # 避免把"启动慢"误判成"加载失败"而多弹一个浏览器窗口.
            if not page_loaded.wait(20):
                _log("WebView 页面 20 秒内未触发 loaded，改用系统浏览器: " + URL_SAFE_LOG)
                _log(_LOAD_HINT)
                try:
                    webbrowser.open(URL)
                except Exception as e:
                    _log("系统浏览器打开失败: %s" % e)

        threading.Thread(target=_fallback_if_not_loaded, daemon=True).start()
        try:
            webview.start(
                gui="edgechromium",
                debug="--debug" in sys.argv,
                storage_path=storage_path,
            )
        finally:
            _shutdown_desktop_lyrics()
    except Exception as e:
        page_loaded.set()
        _main_window["browser_fallback"] = True
        _log("桌面窗口启动失败(%s)，回退到浏览器模式" % e)
        _shutdown_desktop_lyrics()
        try:
            webbrowser.open(URL)
        except Exception as open_error:
            _log("系统浏览器打开失败: %s" % open_error)
        try:
            while True:
                threading.Event().wait(3600)
        except KeyboardInterrupt:
            return


if __name__ == "__main__":
    main()
