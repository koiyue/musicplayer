"""Windows 11 backdrop for the main WebView2 window."""

import ctypes
import sys
from ctypes import wintypes


class Margins(ctypes.Structure):
    _fields_ = [(edge, ctypes.c_int) for edge in ("left", "right", "top", "bottom")]


DWMWA_USE_IMMERSIVE_DARK_MODE = 20
DWMWA_SYSTEMBACKDROP_TYPE = 38
DWMSBT_TRANSIENTWINDOW = 3


def _change_backdrop(form, enabled, dark):
    from System.Drawing import Color

    dwm = ctypes.WinDLL("dwmapi")
    dwm.DwmSetWindowAttribute.argtypes = (wintypes.HWND, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD)
    dwm.DwmSetWindowAttribute.restype = ctypes.c_long
    dwm.DwmGetWindowAttribute.argtypes = dwm.DwmSetWindowAttribute.argtypes
    dwm.DwmGetWindowAttribute.restype = ctypes.c_long
    dwm.DwmExtendFrameIntoClientArea.argtypes = (wintypes.HWND, ctypes.POINTER(Margins))
    dwm.DwmExtendFrameIntoClientArea.restype = ctypes.c_long
    hwnd = form.Handle.ToInt64()
    saved = getattr(form, "_musichub_glass", None)

    def set_option(option, number):
        value = ctypes.c_int(number)
        if dwm.DwmSetWindowAttribute(hwnd, option, ctypes.byref(value), ctypes.sizeof(value)) != 0:
            raise OSError("设置窗口材质失败")

    def extend_frame(size):
        if dwm.DwmExtendFrameIntoClientArea(hwnd, ctypes.byref(Margins(size, size, size, size))) != 0:
            raise OSError("无法将窗口材质延伸到内容区")

    def restore():
        body_color, web_color, options = saved
        form.BackColor = body_color
        form.webview.DefaultBackgroundColor = web_color
        extend_frame(1)
        for option, value in options.items():
            set_option(option, value)
        form._musichub_glass = None

    if not enabled:
        if saved is not None:
            restore()
        return False
    if saved is None:
        options = {}
        for option in (DWMWA_USE_IMMERSIVE_DARK_MODE, DWMWA_SYSTEMBACKDROP_TYPE):
            value = ctypes.c_int()
            if dwm.DwmGetWindowAttribute(hwnd, option, ctypes.byref(value), ctypes.sizeof(value)) != 0:
                raise OSError("无法读取窗口材质")
            options[option] = value.value
        saved = (form.BackColor, form.webview.DefaultBackgroundColor, options)
        form._musichub_glass = saved
    try:
        set_option(DWMWA_USE_IMMERSIVE_DARK_MODE, int(dark))
        extend_frame(-1)
        set_option(DWMWA_SYSTEMBACKDROP_TYPE, DWMSBT_TRANSIENTWINDOW)
        form.BackColor = Color.Black
        form.webview.DefaultBackgroundColor = Color.Transparent
    except Exception:
        restore()
        raise
    return True


def set_window_glass(window, enabled, dark=True):
    if (sys.platform != "win32" or sys.getwindowsversion().build < 22621 or
            not isinstance(enabled, bool) or not isinstance(dark, bool) or window is None or window.native is None):
        return False
    from System import Action

    form = window.native
    active = False

    def apply():
        nonlocal active
        active = _change_backdrop(form, enabled, dark)

    if form.InvokeRequired:
        form.Invoke(Action(apply))
    else:
        apply()
    return active
