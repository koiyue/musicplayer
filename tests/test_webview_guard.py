# -*- coding: utf-8 -*-
"""单元测试: WebView2 UI 线程防阻塞/防死锁补丁."""
import json
import threading
import types
import unittest

from sources.desktop import webview_guard


class _FakeEvent:
    def __init__(self):
        self.handlers = []

    def __iadd__(self, fn):
        self.handlers.append(fn)
        return self

    def __isub__(self, fn):
        if fn in self.handlers:
            self.handlers.remove(fn)
        return self


class _FakeTask:
    def __init__(self, result=None, exc=None):
        self._result = result
        self._exc = exc

    @property
    def Result(self):
        if self._exc is not None:
            raise self._exc
        return self._result

    def ContinueWith(self, cb):
        threading.Thread(target=cb, args=(self,), daemon=True).start()


class _FakeWebView:
    def __init__(self, invoke_required=True, run_begin_invoke=True, script_task=None):
        self.InvokeRequired = invoke_required
        self.IsDisposed = False
        self.IsHandleCreated = True
        self.invoke_calls = 0
        self.begin_invoke_calls = 0
        self._run_begin_invoke = run_begin_invoke
        self._script_task = script_task or _FakeTask(json.dumps({"ok": True}))
        self.exec_scripts = []
        self.CoreWebView2 = None

    def Invoke(self, fn):
        self.invoke_calls += 1
        raise AssertionError("不得调用同步 Invoke()")

    def BeginInvoke(self, fn):
        self.begin_invoke_calls += 1
        if self._run_begin_invoke:
            threading.Thread(target=fn, daemon=True).start()

    def ExecuteScriptAsync(self, script):
        self.exec_scripts.append(script)
        return self._script_task


class _FakeCore:
    def __init__(self):
        self.WebResourceRequested = _FakeEvent()
        self.WebResourceResponseReceived = _FakeEvent()
        self.removed_filters = []
        self.exec_scripts = []

    def RemoveWebResourceRequestedFilter(self, uri, ctx):
        self.removed_filters.append((uri, ctx))

    def ExecuteScriptAsync(self, script):
        self.exec_scripts.append(script)
        return _FakeTask("null")


class WebViewGuardTests(unittest.TestCase):
    def test_ui_call_direct_and_async_and_timeout(self):
        direct = _FakeWebView(invoke_required=False)
        self.assertEqual(webview_guard.ui_call(direct, lambda: 42), 42)
        self.assertEqual(direct.begin_invoke_calls, 0)

        async_wv = _FakeWebView(invoke_required=True, run_begin_invoke=True)
        self.assertEqual(webview_guard.ui_call(async_wv, lambda: "ok", timeout=1.0), "ok")
        self.assertEqual(async_wv.begin_invoke_calls, 1)
        self.assertEqual(async_wv.invoke_calls, 0)

        def _boom():
            raise ValueError("bad")

        with self.assertRaises(ValueError):
            webview_guard.ui_call(async_wv, _boom, timeout=1.0)

        hung = _FakeWebView(invoke_required=True, run_begin_invoke=False)
        with self.assertRaises(TimeoutError):
            webview_guard.ui_call(hung, lambda: 1, timeout=0.05)

        disposed = _FakeWebView(invoke_required=True)
        disposed.IsDisposed = True
        with self.assertRaises(RuntimeError):
            webview_guard.ui_call(disposed, lambda: 1)

    def test_ui_begin_invoke_and_fire_and_forget_js(self):
        wv = _FakeWebView(invoke_required=True, run_begin_invoke=True)
        core = _FakeCore()
        wv.CoreWebView2 = core
        win = types.SimpleNamespace(native=types.SimpleNamespace(webview=wv))

        done = threading.Event()
        self.assertTrue(webview_guard.ui_begin_invoke(wv, done.set))
        self.assertTrue(done.wait(1.0))
        self.assertEqual(wv.invoke_calls, 0)

        self.assertTrue(webview_guard.fire_and_forget_js(win, "window.ping()"))
        threading.Event().wait(0.05)
        self.assertEqual(core.exec_scripts, ["window.ping()"])

        wv.IsDisposed = True
        self.assertFalse(webview_guard.ui_begin_invoke(wv, lambda: None))
        self.assertFalse(webview_guard.fire_and_forget_js(win, "window.ping()"))

    def test_install_edgechromium_guards(self):
        class _FakeCtx:
            All = 99

        class _FakeEdgeChrome:
            def __init__(self, wv):
                self.webview = wv

            def on_web_resource_request(self, sender, args):
                pass

            def on_web_resource_response(self, sender, args):
                pass

            def on_webview_ready(self, sender, args):
                sender.CoreWebView2.WebResourceRequested += self.on_web_resource_request
                sender.CoreWebView2.WebResourceResponseReceived += self.on_web_resource_response

            def evaluate_js(self, script, parse_json=True):
                raise AssertionError("original evaluate_js should be patched")

        fake_mod = types.SimpleNamespace(
            EdgeChrome=_FakeEdgeChrome,
            CoreWebView2WebResourceContext=_FakeCtx,
        )
        self.assertTrue(webview_guard.install_edgechromium_guards(edge_mod=fake_mod))
        # 幂等性
        self.assertTrue(webview_guard.install_edgechromium_guards(edge_mod=fake_mod))

        wv_ok = _FakeWebView(
            invoke_required=True,
            script_task=_FakeTask(json.dumps(json.dumps({"hello": "world"}))),
        )
        browser = _FakeEdgeChrome(wv_ok)
        self.assertEqual(browser.evaluate_js("1", True), {"hello": "world"})
        self.assertEqual(wv_ok.begin_invoke_calls, 1)
        self.assertEqual(wv_ok.invoke_calls, 0)

        # 任务抛异常时不得永久阻塞
        wv_err = _FakeWebView(
            invoke_required=True,
            script_task=_FakeTask(exc=RuntimeError("script boom")),
        )
        browser_err = _FakeEdgeChrome(wv_err)
        self.assertIsNone(browser_err.evaluate_js("bad()", True))

        # on_webview_ready 后必须解绑未使用的 WebResource '*' 过滤器
        core = _FakeCore()
        sender = types.SimpleNamespace(CoreWebView2=core)
        args = types.SimpleNamespace(IsSuccess=True)
        browser.on_webview_ready(sender, args)
        self.assertEqual(core.WebResourceRequested.handlers, [])
        self.assertEqual(core.WebResourceResponseReceived.handlers, [])
        self.assertEqual(core.removed_filters, [("*", _FakeCtx.All)])

    def test_guarded_evaluate_js_times_out_when_task_never_completes(self):
        class _NeverTask:
            def ContinueWith(self, cb):
                pass

        class _FakeEdgeChrome:
            def __init__(self, wv):
                self.webview = wv

        wv = _FakeWebView(invoke_required=True, script_task=_NeverTask())
        patched = webview_guard._make_guarded_evaluate_js(timeout=0.05)
        self.assertIsNone(patched(_FakeEdgeChrome(wv), "1+1", True))


if __name__ == "__main__":
    unittest.main()
