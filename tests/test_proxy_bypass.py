# -*- coding: utf-8 -*-
"""回归测试: 代理模式(none/custom/system)屏蔽系统代理、open_url(context=...) 与 WebView2 参数."""
import http.client
import os
import ssl
import unittest
import urllib.request
from unittest.mock import patch

from sources.core import common
from sources.desktop import smtc


SYS_PROXIES = {
    "http": "http://127.0.0.1:16959",
    "https": "http://127.0.0.1:16959",
}


class _Intercepted(RuntimeError):
    pass


def _capture_targets(fn):
    """拦截 http.client 连接创建, 记录实际连向的 (host, port)."""
    seen = []

    def fake_http_init(self, host, port=None, *a, **kw):
        seen.append((host, port))
        raise _Intercepted("http")

    def fake_https_init(self, host, port=None, *a, **kw):
        seen.append((host, port))
        raise _Intercepted("https")

    with patch.object(urllib.request, "getproxies", return_value=dict(SYS_PROXIES)), \
            patch.object(http.client.HTTPConnection, "__init__", fake_http_init), \
            patch.object(http.client.HTTPSConnection, "__init__", fake_https_init):
        try:
            fn()
        except _Intercepted:
            pass
    return seen


class ProxyBypassTests(unittest.TestCase):
    def setUp(self):
        self._orig_cfg = dict(common._PROXY_CFG)
        self._orig_opener = urllib.request._opener
        self._orig_env = os.environ.get("WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS")
        self._orig_env_mh = os.environ.get("WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS_MUSICHUB")

    def tearDown(self):
        common.configure_proxy(self._orig_cfg)
        urllib.request.install_opener(self._orig_opener)
        for key, val in (
            ("WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS", self._orig_env),
            ("WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS_MUSICHUB", self._orig_env_mh),
        ):
            if val is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = val

    def test_mode_none_bypasses_system_proxy(self):
        common.configure_proxy({"mode": "none"})
        with patch.object(urllib.request, "getproxies", return_value=dict(SYS_PROXIES)):
            self.assertEqual(common.resolve_proxy("https", "example.com"), "")
            self.assertTrue(common.use_direct_pool("https"))
        seen_plain = _capture_targets(
            lambda: urllib.request.urlopen("https://example.com/a", timeout=1)
        )
        self.assertEqual(seen_plain, [("example.com", None)])
        seen_ctx = _capture_targets(
            lambda: common.open_url(
                urllib.request.Request("https://example.com/b"),
                timeout=1,
                context=ssl.create_default_context(),
            )
        )
        self.assertEqual(seen_ctx, [("example.com", None)])

    def test_mode_custom_proxies_public_and_bypasses_local(self):
        common.configure_proxy({"mode": "custom", "http": "http://127.0.0.1:7890", "https": ""})
        seen_pub = _capture_targets(
            lambda: common.open_url(
                urllib.request.Request("https://example.com/a"),
                timeout=1,
                context=ssl.create_default_context(),
            )
        )
        self.assertEqual(seen_pub, [("127.0.0.1:7890", None)])

        seen_loopback = _capture_targets(
            lambda: urllib.request.urlopen("http://127.0.0.1:8787/ping", timeout=1)
        )
        self.assertEqual(seen_loopback, [("127.0.0.1:8787", None)])

        seen_lan = _capture_targets(
            lambda: urllib.request.urlopen("http://192.168.1.2:8820/ping", timeout=1)
        )
        self.assertEqual(seen_lan, [("192.168.1.2:8820", None)])

    def test_mode_system_follows_system_proxy_and_bypasses_local(self):
        common.configure_proxy({"mode": "system"})
        seen_pub = _capture_targets(
            lambda: urllib.request.urlopen("https://example.com/a", timeout=1)
        )
        self.assertEqual(seen_pub, [("127.0.0.1:16959", None)])

        seen_local = _capture_targets(
            lambda: urllib.request.urlopen("http://127.0.0.1:8787/ping", timeout=1)
        )
        self.assertEqual(seen_local, [("127.0.0.1:8787", None)])

    def test_browser_flags_follow_proxy_cfg(self):
        os.environ.pop("WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS", None)
        os.environ.pop("WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS_MUSICHUB", None)

        flags_none = smtc.configure_browser_flags({"mode": "none"})
        self.assertIn("--no-proxy-server", flags_none)
        self.assertNotIn("--proxy-server=", flags_none)
        self.assertIn("--disable-features=", flags_none)
        self.assertIn("--js-flags=--expose-gc", flags_none)

        flags_custom = smtc.configure_browser_flags(
            {"mode": "custom", "http": "http://127.0.0.1:7890", "https": ""}
        )
        self.assertNotIn("--no-proxy-server", flags_custom)
        self.assertIn("--proxy-server=http://127.0.0.1:7890", flags_custom)
        self.assertIn("--proxy-bypass-list=", flags_custom)

        flags_auth = smtc.configure_browser_flags(
            {"mode": "custom", "http": "http://user:secretpass@127.0.0.1:7890", "https": ""}
        )
        self.assertNotIn("secretpass", flags_auth)
        self.assertNotIn("--proxy-server=", flags_auth)

        flags_sys = smtc.configure_browser_flags({"mode": "system"})
        self.assertNotIn("--no-proxy-server", flags_sys)
        self.assertNotIn("--proxy-server=", flags_sys)
        self.assertNotIn("--proxy-bypass-list=", flags_sys)
        self.assertIn("--disable-features=", flags_sys)
        self.assertIn("--js-flags=--expose-gc", flags_sys)


if __name__ == "__main__":
    unittest.main()
