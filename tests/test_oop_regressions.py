# -*- coding: utf-8 -*-
"""回归测试: OOP 改造遗留的 globals() 钩子、缓存回收属性名、斗鱼一起看白名单."""
import ast
import pathlib
import tempfile
import time
import unittest
from unittest.mock import patch

from sources import server
from sources.net import caches
from sources.providers.douyu import provider as douyu_provider
from sources.room.watch_state import WatchService


class _DummyDouyuHandler(server.Handler.__bases__[0]):
    pass


class OopRegressionTests(unittest.TestCase):
    def test_no_globals_lookup_in_routes(self):
        routes_dir = pathlib.Path(__file__).resolve().parent.parent / "sources" / "routes"
        bad = []
        for path in sorted(routes_dir.glob("*.py")):
            tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
            for node in ast.walk(tree):
                if (isinstance(node, ast.Call)
                        and isinstance(node.func, ast.Name)
                        and node.func.id == "globals"):
                    bad.append((path.name, node.lineno))
        self.assertEqual(bad, [], "routes/ 不应再通过 globals() 访问宿主管线钩子")

    def test_douyu_route_uses_server_page_hooks(self):
        from sources.routes.douyu import DouyuRoutes

        calls = []

        class _FakeRoute(DouyuRoutes):
            def _send(self, code, payload, extra=None):
                return (code, payload)

        route = _FakeRoute()
        fake_keep = lambda rid: calls.append(("keep", rid))
        fake_release = lambda: calls.append(("release",))
        fake_sender = lambda rid, text: (calls.append(("send", rid, text)) or {"ok": True, "via": "page"})

        with patch.object(server, "douyu_page_keep", fake_keep, create=True), \
                patch.object(server, "douyu_page_release", fake_release, create=True), \
                patch.object(server, "douyu_page_sender", fake_sender, create=True), \
                patch.object(douyu_provider.danmaku, "poll", return_value={"ok": True, "items": [], "seq": 0}), \
                patch.object(douyu_provider.danmaku, "close_room", return_value={"ok": True}), \
                patch.object(douyu_provider.danmaku, "send", return_value={"ok": False, "error": "288"}), \
                patch.object(douyu_provider.danmaku, "queue_local", return_value=True), \
                patch.object(douyu_provider.account, "export_cookie", return_value={}):
            route._get_api_douyu_live_danmaku("/api/douyu/live/danmaku", None, {}, lambda k, d="": "12345" if k == "room_id" else d)
            route._get_api_douyu_live_danmaku_close("/api/douyu/live/danmaku/close", None, {}, lambda k, d="": "12345" if k == "room_id" else d)
            code, payload = route._post_api_douyu_live_send_dm(
                "/api/douyu/live/send_dm", None, {"room_id": 12345, "text": "hello"},
            )

        self.assertEqual(code, 200)
        self.assertTrue(payload["ok"])
        self.assertEqual(payload["via"], "page")
        self.assertEqual(calls, [("keep", "12345"), ("release",), ("send", 12345, "hello")])

    def test_reclaim_backend_caches_prunes_provider_caches(self):
        ne = server.SRC["netease"]
        qq = server.SRC["qq"]
        dy = server.SRC["douyin"]

        now_mono = time.monotonic()
        now_wall = time.time()
        with ne._home._lock:
            ne._home._cache["__test_expired__"] = (now_mono - 10.0, {"x": 1})
            ne._home._cache["__test_fresh__"] = (now_mono + 60.0, {"x": 2})
        with qq.home_service._cache_lock:
            qq.home_service._cache["__test_expired__"] = (now_mono - 10.0, {"y": 1})
            qq.home_service._cache["__test_fresh__"] = (now_mono + 60.0, {"y": 2})
        orig_feed_cache = dict(dy.feed._feed_cache)
        try:
            dy.feed.home_cache["__test_expired__"] = (now_wall - 600.0, {"z": 1})
            dy.feed._feed_cache["songs"] = [{"id": "old"}]
            dy.feed._feed_cache["ts"] = now_wall - 600.0
            with patch.object(server.WATCH, "flush_to_disk"):
                cleared = caches.reclaim_backend_caches(aggressive=False)
            self.assertGreaterEqual(cleared, 4)
            self.assertNotIn("__test_expired__", ne._home._cache)
            self.assertIn("__test_fresh__", ne._home._cache)
            self.assertNotIn("__test_expired__", qq.home_service._cache)
            self.assertIn("__test_fresh__", qq.home_service._cache)
            self.assertNotIn("__test_expired__", dy.feed.home_cache)
            self.assertEqual(dy.feed._feed_cache["songs"], [])
        finally:
            with ne._home._lock:
                ne._home._cache.pop("__test_expired__", None)
                ne._home._cache.pop("__test_fresh__", None)
            with qq.home_service._cache_lock:
                qq.home_service._cache.pop("__test_expired__", None)
                qq.home_service._cache.pop("__test_fresh__", None)
            dy.feed.home_cache.pop("__test_expired__", None)
            dy.feed._feed_cache.clear()
            dy.feed._feed_cache.update(orig_feed_cache)

    def test_watch_service_accepts_douyu_sources(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            svc = WatchService(tmpdir)
            self.assertTrue(svc._validate_song({"source": "douyu", "id": "douyu_live:12345"}))
            self.assertTrue(svc._validate_song({"source": "douyu_live", "id": "12345"}))
            self.assertFalse(svc._validate_song({"source": "local", "id": "open:abc"}))


if __name__ == "__main__":
    unittest.main()
