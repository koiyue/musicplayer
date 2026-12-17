import os
import tempfile
import unittest
from unittest.mock import patch

from sources import watch_relay
from sources.room import watch_state as watch


class InstantReconnect(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        with patch.object(watch.threading.Thread, "start"):
            self.room = watch.WatchService(temp.name)
        host = self.room.create({"memberLimit": 2, "password": "test"})
        self.host = host["sessionId"]
        self.rid = host["roomId"]
        self.sid = self.room.join({"password": "test"})["sessionId"]
        self.member = self.room.sessions[self.sid]

    def expire(self):
        self.member["lastSeen"] -= 60
        out = self.room.poll(self.sid, 0, 0)
        self.assertEqual(out["code"], "watch-session-expired")
        self.assertNotIn(self.sid, self.room.sessions)
        self.assertFalse(self.room.media_grant(self.sid)["ok"])

    def test_keepalive_and_explicit_resume(self):
        for _ in range(10):
            self.member["lastSeen"] -= 20
            self.assertEqual(self.room.poll(self.sid, 0, 0, keepalive=True), {"ok": True})
        self.member["lastSeen"] -= 59
        self.assertTrue(self.room.poll(self.sid, 0, 0)["ok"])
        self.expire()
        self.assertFalse(self.room.poll(self.sid, 0, 0)["ok"])
        self.assertFalse(self.room.poll(self.sid, 0, 0, keepalive=True)["ok"])
        self.assertTrue(self.room.resume(self.sid, self.rid)["ok"])
        self.assertIs(self.room.sessions[self.sid], self.member)
        self.assertTrue(self.room.resume(self.sid, self.rid)["ok"])
        self.assertEqual(len(self.room.sessions), 2)

    def test_host_background_heartbeat(self):
        self.room.sessions[self.host]["lastSync"] -= 30
        self.assertEqual(self.room.status(self.sid)["state"]["hostStatus"], "reconnecting")
        self.room.poll(self.host, 0, 0, keepalive=True)
        self.assertEqual(self.room.status(self.sid)["state"]["hostStatus"], "online")

    def test_capacity_and_kick(self):
        self.expire()
        self.assertTrue(self.room.join({"password": "test"})["ok"])
        self.assertEqual(self.room.resume(self.sid, self.rid)["code"], "watch-room-full")
        self.assertTrue(self.room.command(self.host, {"action": "kick", "memberId": self.member["id"]})["ok"])
        self.assertEqual(self.room.resume(self.sid, self.rid)["code"], "watch-session-ended")

    def test_leave_cancels_recovery(self):
        self.expire()
        self.room.leave(self.sid)
        self.assertFalse(self.room.resume(self.sid, self.rid)["ok"])

    def test_recreated_room_rejects_old_session_even_with_same_code(self):
        self.expire()
        self.room.create({"roomCode": self.rid})
        self.assertFalse(self.room.resume(self.sid, self.rid)["ok"])


class PersistentReconnect(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.store = watch_relay.KookStore(os.path.join(temp.name, "room.db"))
        self.addCleanup(self.store.close)
        self.store.create_room("testroom", "relay", "test", 2, "", "",
                               watch_relay._token_hash("owner"), watch_relay.new_state(), "")
        self.room = watch_relay.PersistentRoom(self.store, self.store.load_all_rooms()[0])
        self.host = self.room.join({"ownerToken": "owner"})["sessionId"]
        joined = self.room.join({"nickname": "test"})
        self.sid = joined["sessionId"]
        self.mid = self.room.sessions[self.sid]["id"]
        self.proof = {"session": self.sid, "memberToken": joined["memberToken"], "roomId": "testroom"}

    def expire(self):
        self.room.sessions[self.sid]["lastSeen"] -= 3600
        self.room.expire_idle()
        self.assertNotIn(self.sid, self.room.revoked)
        self.assertEqual(self.room.poll(self.sid, 0, 0)["code"], "watch-session-expired")

    def test_restore_permanent_identity_and_retry_lost_response(self):
        self.room.sessions[self.sid]["lastSeen"] -= 80
        self.assertEqual(self.room.poll(self.sid, 0, 0, keepalive=True), {"ok": True})
        self.room.sessions[self.sid]["lastSeen"] -= 20
        self.room.expire_idle()
        self.assertIn(self.sid, self.room.sessions)
        self.expire()
        restored = self.room.join(self.proof, resume=True)
        new_sid = restored["sessionId"]
        self.assertNotEqual(new_sid, self.sid)
        self.assertEqual(self.room.sessions[new_sid]["id"], self.mid)
        self.assertFalse(restored["isOwner"])
        self.assertEqual(self.room.join(self.proof, resume=True)["sessionId"], new_sid)
        self.assertEqual(len(self.room.sessions), 2)
        self.assertEqual(self.store.count_members("testroom"), 2)

    def test_restore_owner_after_relay_restart(self):
        room = watch_relay.PersistentRoom(self.store, self.store.load_all_rooms()[0])
        self.assertTrue(room.join({"ownerToken": "owner", "session": self.host}, resume=True)["isOwner"])
        self.assertTrue(room.join(self.proof, resume=True)["ok"])

    def test_kick_while_offline_does_not_silently_register_again(self):
        self.expire()
        self.assertTrue(self.room.command(self.host, {"action": "kick", "memberId": self.mid})["ok"])
        self.assertEqual(self.room.join(self.proof, resume=True)["code"], "watch-session-ended")
        self.assertEqual(self.store.count_members("testroom"), 1)

    def test_explicit_kick_does_not_trigger_resume(self):
        self.room.command(self.host, {"action": "kick", "memberId": self.mid})
        self.assertEqual(self.room.poll(self.sid, 0, 0)["code"], "watch-session-ended")
        self.assertFalse(self.room.join(self.proof, resume=True)["ok"])
