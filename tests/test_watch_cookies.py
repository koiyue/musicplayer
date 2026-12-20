# -*- coding: utf-8 -*-
"""回归测试: 一起看 Cookie 收集/注入、局域网回退 URL、搜索历史初始化."""
import os
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from sources import server as S
from sources.providers.bilibili import account as bili_acc
from sources.providers.bilibili import provider as bilibili
from sources.providers.douyin import provider as douyin
from sources.providers.douyu import provider as douyu
from sources.providers.netease import provider as netease
from sources.providers.qq import provider as qq
from sources.routes.watch import WatchRoutes
from sources.storage import search_history
from sources.watch_bridge import bridge


class WatchCookieRegressionTests(unittest.TestCase):
    def test_collect_shareable_cookies_all_platforms(self):
        fake = {
            "bilibili": {"SESSDATA": "bili_s"},
            "netease": {"MUSIC_U": "ne_u"},
            "qq": {"uin": "12345", "qm_keyst": "qq_k"},
            "douyin": {"sessionid": "dy_s"},
            "douyu": {"acf_uid": "999", "acf_auth": "a"},
        }
        with patch.object(bilibili, "export_cookie", return_value=fake["bilibili"]), \
                patch.object(netease, "export_cookie", return_value=fake["netease"]), \
                patch.object(qq, "export_cookie", return_value=fake["qq"]), \
                patch.object(douyin, "export_cookie", return_value=fake["douyin"]), \
                patch.object(douyu, "export_cookie", return_value=fake["douyu"]):
            collected = bridge._collect_shareable_cookies()
        self.assertEqual(collected, fake)

    def test_use_kook_cookies_injects_and_restores(self):
        sid = "__test_kook_session__"
        fake = {
            "bilibili": {"SESSDATA": "room_bili"},
            "netease": {"MUSIC_U": "room_ne"},
            "qq": {"uin": "888888", "qm_keyst": "room_qq"},
            "douyin": {"sessionid": "room_dy"},
            "douyu": {"acf_uid": "77777"},
        }
        before = (
            bili_acc._cookie_str(),
            netease.account.cookie_str(),
            qq.account.uin(),
            douyin.account.cookie_str(),
            douyu.account.load(),
        )
        with bridge._watch_kook_lock:
            bridge._watch_kook_cookies[sid] = {
                "code": "test",
                "roomId": "room_test",
                "cookies": fake,
            }
        try:
            with bridge._use_kook_cookies(sid):
                self.assertEqual(bili_acc._cookie_str(), "SESSDATA=room_bili")
                self.assertEqual(netease.account.cookie_str(), "MUSIC_U=room_ne")
                self.assertEqual(qq.account.uin(), "888888")
                self.assertEqual(douyin.account.cookie_str(), "sessionid=room_dy")
                self.assertEqual(douyu.account.load(), {"acf_uid": "77777"})
        finally:
            with bridge._watch_kook_lock:
                bridge._watch_kook_cookies.pop(sid, None)

        after = (
            bili_acc._cookie_str(),
            netease.account.cookie_str(),
            qq.account.uin(),
            douyin.account.cookie_str(),
            douyu.account.load(),
        )
        self.assertEqual(after, before)

    def test_peer_fetch_chunk_lan_fallback_uses_ctx(self):
        route = WatchRoutes()
        ctx = SimpleNamespace(
            cache_key=("peer", "http://192.168.1.5:8820", "netease", "1", "", "audio", ""),
            peer_path="/proxy?id=1",
            meta_route="/api/watch/metadata",
            kind_str="audio",
            meta_kind="stream_audio",
            watch_sid="s1",
            watch_key="k1",
            source_q="netease",
            id_q="1",
            cid_q="",
            qn_q="",
            qs={},
            relayed=False,
            open_peer_conn=None,
            hostname="192.168.1.5",
            port=8820,
            target=SimpleNamespace(scheme="http"),
        )
        expected = (206, {"Content-Range": "bytes 0-3/4"}, b"test")
        with patch.object(route, "_peer_resolve_direct", return_value=None), \
                patch.object(S._UPSTREAM_POOL, "get_range", return_value=expected) as mock_get:
            result = route._peer_fetch_chunk(ctx, 0, 3)
        self.assertEqual(result, expected)
        mock_get.assert_called_once_with(
            "http://192.168.1.5:8820/proxy?id=1", {}, 0, 3, timeout=27)

    def test_open_search_history_db_uses_server_data_dir(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = os.path.join(tmpdir, "search_history.db")
            legacy_path = os.path.join(tmpdir, "search_history.json")
            orig_ready = search_history._search_hist_db_ready
            search_history._search_hist_db_ready = False
            try:
                with patch.object(S, "DATA_DIR", tmpdir), \
                        patch.object(S, "SEARCH_HISTORY_DB", db_path), \
                        patch.object(S, "SEARCH_HISTORY_LEGACY_JSON", legacy_path):
                    conn = search_history._open_search_history_db()
                    try:
                        tables = {
                            row[0]
                            for row in conn.execute(
                                "SELECT name FROM sqlite_master WHERE type='table'"
                            ).fetchall()
                        }
                        self.assertIn("search_history", tables)
                    finally:
                        conn.close()
            finally:
                search_history._search_hist_db_ready = orig_ready


if __name__ == "__main__":
    unittest.main()
