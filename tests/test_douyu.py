import json
import os
import socket
import tempfile
import unittest
from unittest.mock import MagicMock, patch

from sources import watch_relay
from sources.providers.douyu.parser import DouyuParser
from sources.providers.douyu.danmaku_sender import DouyuDanmakuSender
from sources.providers.douyu import provider as P
from sources.providers.douyu import history as hist_mod
from sources.providers.douyu import stream as stream_mod
from sources.providers.douyu.ws import WsCodec


class History(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.enterContext(patch.object(P.history, "history_file", os.path.join(tmp.name, "history.json")))
        self.enterContext(patch.object(P.account, "cookie_file", os.path.join(tmp.name, "cookie.json")))

    def test_recent_rooms_are_unique_and_bounded(self):
        with patch.object(P.history, "limit", 2):
            for rid in [12, 13, 12, 15]:
                P.history.update({"room_id": rid, "cookie": "private", "live_status": 1})
        rows = P.history.watch_history()["rooms"]
        self.assertEqual([r["room_id"] for r in rows], [15, 12])
        self.assertNotIn("cookie", rows[0])
        self.assertNotIn("live_status", rows[0])
        self.assertFalse(P.history.update({"room_id": "bad"})["ok"])
        P.history.update({"clear": True})
        self.assertEqual(P.history.live_history(), [])

    def test_merge_own_account_without_saving_remote_data(self):
        P.history.update({"room_id": 1})
        P.account.save({"acf_uid": "local", "acf_auth": "test"})
        response = {"error": 0, "data": [{"rid": 1}, "bad", json.dumps({"rid": 2, "nickName": "abc"})]}
        with P.account.use_cookie({"acf_uid": "shared"}), patch.object(hist_mod, "http_get", return_value=response) as get:
            result = P.history.watch_history()
            self.assertIn("acf_uid=local", get.call_args.kwargs["headers"]["Cookie"])
        self.assertEqual([r["room_id"] for r in result["rooms"]], [1, 2])
        self.assertEqual(result["local_count"], 1)
        with patch.object(hist_mod, "http_get", side_effect=TimeoutError):
            failed = P.history.watch_history()
        self.assertEqual([r["room_id"] for r in failed["rooms"]], [1])
        self.assertIn("warning", failed)


class Danmaku(unittest.TestCase):
    def test_restrictions_and_unknown_code(self):
        for n, hint in [(6, "仅粉丝"), (290, "发言过快"), (381, "未接受")]:
            result = DouyuParser.danmaku_reply("type@=chatres/res@=%d/cd@=3/" % n)
            self.assertFalse(result["ok"])
            self.assertIn(hint, result["error"])
            self.assertIn(str(n), result["error"])
            self.assertEqual(result["cooldown"], 3)
        self.assertEqual(DouyuParser.danmaku_reply("type@=chatres/res@=0/")["ok"], True)
        self.assertFalse(DouyuParser.danmaku_reply("type@=chatres/code@=6/")["ok"])
        self.assertIsNone(DouyuParser.danmaku_reply("type@=chatres/"))
        self.assertIsNone(DouyuParser.danmaku_reply("type@=chatmsg/txt@=禁言/"))
        self.assertIn("a/b", DouyuParser.danmaku_reply("type@=error/code@=381/msg@=a@Sb/")["error"])

    def test_timeout_never_resends_or_claims_success(self):
        sender = DouyuDanmakuSender(1, "fake")
        sender.sock = MagicMock()
        with patch.object(sender, "_ensure_connected", return_value=(True, "")), \
                patch.object(sender, "_recv_frame", side_effect=socket.timeout), \
                patch.object(WsCodec, "send_frame") as send:
            result = sender.send({}, "test")
        self.assertTrue(result["unconfirmed"])
        self.assertFalse(result["ok"])
        send.assert_called_once()

    def test_restriction_is_not_lost_in_a_combined_frame(self):
        sender = DouyuDanmakuSender(1, "fake")
        sender.sock = MagicMock()
        pack = WsCodec.pack_stt
        payload = pack("type@=chatres/res@=0/") + pack("type@=error/code@=290/")
        with patch.object(sender, "_ensure_connected", return_value=(True, "")), \
                patch.object(sender, "_recv_frame", side_effect=[socket.timeout, (2, payload)]):
            reply = sender.send({}, "test")
        self.assertTrue(reply["restricted"])
        self.assertEqual(reply["code"], 290)

    def test_shared_login_cannot_send(self):
        with patch.object(P.account, "export_cookie", return_value={}), \
                P.account.use_cookie({"acf_uid": "shared", "acf_ltkid": "a", "acf_stk": "b"}), \
                patch.object(DouyuDanmakuSender, "send") as send:
            self.assertFalse(P.danmaku.send(1, "test")["ok"])
            send.assert_not_called()


class Playback(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.object(P.streams, "enc_cache", {}))
        self.enterContext(patch.object(P.streams, "flv_tokens", {}))
        self.get = self.enterContext(patch.object(stream_mod, "http_get", return_value={"error": 0, "data": {}}))
        self.result = {"error": 0, "data": {
            "rtmp_url": "https://cdn.invalid", "rtmp_live": "stream.flv", "rate": 0,
            "multirates": [{"rate": 0, "name": "原画"}, {"rate": 4, "name": "蓝光4M"}]}}
        self.post = self.enterContext(patch.object(stream_mod, "http_post", return_value=self.result))

    def test_room_cookie_and_device_reach_official_calls_only(self):
        for uid in ("alice", "bob"):
            with P.account.use_cookie({"acf_uid": uid, "dy_did": "device"}):
                out = P.streams.stream_info(123, 0)
            self.assertEqual(out["account_source"], "房间账号")
            self.assertEqual(out["current_qn"], 0)
            self.assertNotIn(uid, json.dumps(out))
            for call in (self.get.call_args, self.post.call_args):
                self.assertIn("acf_uid=" + uid, call.kwargs["headers"]["Cookie"])
            self.assertEqual(self.post.call_args.kwargs["data"]["did"], "device")
            _, headers, _ = P.streams.resolve_flv(out["stream_token"])
            self.assertNotIn("Cookie", headers)
        self.assertEqual(self.get.call_count, 2)

    def test_guest_fallback_is_visible(self):
        self.result["data"]["rate"] = 4
        self.post.side_effect = [{"error": 403}, self.result]
        with P.account.use_cookie({"acf_uid": "a"}):
            out = P.streams.stream_info(1)
        self.assertNotIn("Cookie", self.post.call_args.kwargs["headers"])
        self.assertEqual(out["current_qn"], 4)
        self.assertIn("游客", out["quality_notice"])
        self.assertIn("蓝光4M", out["quality_notice"])

    def test_expired_login_on_first_request_is_reported(self):
        self.get.side_effect = [{"error": 403, "msg": "验证失败"}, {"error": 0, "data": {}}]
        with P.account.use_cookie({"acf_uid": "a"}):
            out = P.streams.stream_info(1)
        self.assertTrue(out["ok"])
        self.assertIn("未通过斗鱼验证", out["quality_notice"])
        self.assertNotIn("Cookie", self.post.call_args.kwargs["headers"])

    def test_bad_line_reselects_without_downgrading_first(self):
        self.post.side_effect = [{"error": 0, "data": {}}, self.result]
        with P.account.use_cookie({}):
            out = P.streams.stream_info(1, 4, "bad-line")
        self.assertTrue(out["ok"])
        self.assertEqual(self.post.call_args.kwargs["data"]["rate"], "4")
        self.assertEqual(self.post.call_args.kwargs["data"]["cdn"], "")

    def test_relay_roundtrip(self):
        with tempfile.TemporaryDirectory() as temp:
            store = watch_relay.KookStore(os.path.join(temp, "room.db"))
            try:
                ck = {"douyu": {"acf_uid": "test", "dy_did": "device"}}
                sealed = store.encrypt_cookies("abc", ck)
                self.assertEqual(store.decrypt_cookies("abc", sealed), ck)
                self.assertEqual(store.decrypt_cookies("other", sealed), {})
            finally:
                store.close()


if __name__ == "__main__":
    unittest.main()
