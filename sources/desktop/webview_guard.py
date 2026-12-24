# -*- coding: utf-8 -*-
"""WebView2 / WinForms UI 线程防护: 异步投递、带超时调用、禁用冗余请求拦截与 evaluate_js 死锁保护."""
import json
import sys
import threading


def _wrap_action(fn):
    try:
        from System import Action
        return Action(fn)
    except Exception:
        return fn


def _is_control_usable(ctrl):
    if ctrl is None:
        return False
    if getattr(ctrl, "IsDisposed", False):
        return False
    if not getattr(ctrl, "IsHandleCreated", True):
        return False
    return True


def ui_begin_invoke(form, fn):
    """在 WinForms UI 线程异步执行 fn(绝不使用同步 Invoke); 不可用时安全返回."""
    if form is None:
        fn()
        return True
    if not _is_control_usable(form):
        return False
    try:
        if getattr(form, "InvokeRequired", False):
            form.BeginInvoke(_wrap_action(fn))
        else:
            fn()
        return True
    except Exception:
        return False


def ui_call(form, fn, timeout=2.0):
    """在 WinForms UI 线程执行 fn 并带超时等待结果(底层 BeginInvoke + Event, 绝不死锁)."""
    if form is None or not getattr(form, "InvokeRequired", False):
        return fn()
    if getattr(form, "IsDisposed", False):
        raise RuntimeError("window disposed")
    if not getattr(form, "IsHandleCreated", True):
        raise RuntimeError("window handle not created")

    done = threading.Event()
    box = {}

    def _run():
        try:
            box["val"] = fn()
        except Exception as e:
            box["err"] = e
        finally:
            done.set()

    form.BeginInvoke(_wrap_action(_run))
    if not done.wait(float(timeout)):
        raise TimeoutError("UI thread busy (timeout %.1fs)" % float(timeout))
    if "err" in box:
        raise box["err"]
    return box.get("val")


def _resolve_webview_control(window):
    wv = getattr(getattr(window, "native", None), "webview", None)
    if wv is not None:
        return wv
    try:
        from webview.platforms.winforms import BrowserView
        uid = getattr(window, "uid", None)
        form = BrowserView.instances.get(uid) if uid is not None else None
        if form is None and BrowserView.instances:
            form = next(iter(BrowserView.instances.values()))
        return getattr(form, "webview", None)
    except Exception:
        return None


def fire_and_forget_js(window, script):
    """非阻塞向 WebView2 投递脚本(不经过 pywebview evaluate_js 的同步 Invoke / 无超时信号量)."""
    if window is None or not script:
        return False
    wv = _resolve_webview_control(window)
    if not _is_control_usable(wv):
        return False

    def _exec():
        try:
            core = getattr(wv, "CoreWebView2", None)
            if core is not None and hasattr(core, "ExecuteScriptAsync"):
                core.ExecuteScriptAsync(script)
            elif hasattr(wv, "ExecuteScriptAsync"):
                wv.ExecuteScriptAsync(script)
        except Exception:
            pass

    return ui_begin_invoke(wv, _exec)


def detach_web_resource_hooks(browser, core=None, resource_context_all=None):
    """解绑 pywebview 默认挂上的全量 WebResource 请求/响应拦截.

    项目未使用 pywebview 的 request_sent/response_received 事件; 若保留 '*' 过滤器,
    WebView2 会在每个图片/音频/FLV/API 请求上同步回调 UI 线程并争抢 Python GIL.
    """
    target_core = core
    if target_core is None:
        wv = getattr(browser, "webview", None)
        target_core = getattr(wv, "CoreWebView2", None)
    if target_core is None:
        return False
    ok = True
    try:
        target_core.WebResourceRequested -= browser.on_web_resource_request
    except Exception:
        ok = False
    try:
        target_core.WebResourceResponseReceived -= browser.on_web_resource_response
    except Exception:
        ok = False
    if resource_context_all is not None:
        try:
            target_core.RemoveWebResourceRequestedFilter("*", resource_context_all)
        except Exception:
            ok = False
    return ok


def _decode_script_result(raw, parse_json):
    val = raw
    if isinstance(raw, str):
        try:
            val = json.loads(raw)
        except Exception:
            val = raw
    if parse_json and isinstance(val, str):
        try:
            return json.loads(val)
        except Exception:
            return val
    return val


def _make_guarded_evaluate_js(action_cls=None, task_str_cls=None, timeout=10.0):
    def _guarded_evaluate_js(self, script, parse_json=True):
        wv = getattr(self, "webview", None)
        if not _is_control_usable(wv):
            return None

        done = threading.Event()
        box = {"result": None}

        def _on_task(task):
            try:
                box["result"] = _decode_script_result(task.Result, parse_json)
            except Exception:
                box["result"] = None
            finally:
                done.set()

        def _start():
            try:
                task = wv.ExecuteScriptAsync(script)
                if action_cls is not None and task_str_cls is not None:
                    cont = action_cls[task_str_cls](_on_task)
                    task.ContinueWith(cont)
                else:
                    task.ContinueWith(_on_task)
            except Exception:
                done.set()

        try:
            if getattr(wv, "InvokeRequired", False):
                act = action_cls(_start) if action_cls is not None else _start
                wv.BeginInvoke(act)
            else:
                _start()
        except Exception:
            return None

        done.wait(float(timeout))
        return box["result"]

    return _guarded_evaluate_js


def install_edgechromium_guards(log_fn=None, edge_mod=None, action_cls=None, task_str_cls=None):
    """给 pywebview 的 EdgeChrome 安装幂等防卡死补丁:

    1) evaluate_js 改为 BeginInvoke + 带超时 Event(默认 10s), 回调抛错必唤醒,
       且不强绑 syncContextTaskScheduler(减少第二次 UI 线程往返).
    2) on_webview_ready 后解绑未使用的 WebResource '*' 全量拦截, 消除 UI 线程/GIL 争抢.
    """
    if edge_mod is None:
        if sys.platform != "win32":
            return False
        try:
            from webview.platforms import edgechromium as edge_mod
        except Exception as e:
            if log_fn:
                log_fn("webview_guard 导入 edgechromium 失败: %s" % e)
            return False

    edge_cls = getattr(edge_mod, "EdgeChrome", None)
    if edge_cls is None:
        return False
    if getattr(edge_cls, "_mh_guarded", False):
        return True

    res_ctx_all = None
    if action_cls is None or task_str_cls is None:
        try:
            from System import Action, String
            from System.Threading.Tasks import Task
            from Microsoft.Web.WebView2.Core import CoreWebView2WebResourceContext
            action_cls = action_cls or Action
            task_str_cls = task_str_cls or Task[String]
            res_ctx_all = CoreWebView2WebResourceContext.All
        except Exception:
            ctx_cls = getattr(edge_mod, "CoreWebView2WebResourceContext", None)
            res_ctx_all = getattr(ctx_cls, "All", None) if ctx_cls is not None else None
    else:
        ctx_cls = getattr(edge_mod, "CoreWebView2WebResourceContext", None)
        res_ctx_all = getattr(ctx_cls, "All", None) if ctx_cls is not None else None

    orig_ready = getattr(edge_cls, "on_webview_ready", None)
    if callable(orig_ready):
        def _guarded_on_ready(self, sender, args):
            orig_ready(self, sender, args)
            if getattr(args, "IsSuccess", False):
                core = getattr(sender, "CoreWebView2", None)
                detach_web_resource_hooks(self, core=core, resource_context_all=res_ctx_all)

        edge_cls.on_webview_ready = _guarded_on_ready

    edge_cls.evaluate_js = _make_guarded_evaluate_js(
        action_cls=action_cls,
        task_str_cls=task_str_cls,
    )
    edge_cls._mh_guarded = True
    if log_fn:
        log_fn("已启用 WebView2 UI 线程防阻塞补丁")
    return True
