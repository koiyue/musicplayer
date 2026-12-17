# -*- coding: utf-8 -*-
"""房间(局域网)相关路由"""
from sources.room import discovery
from ._core import S


class RoomRoutes:
    """房间(局域网)相关路由(Handler 的 mixin)"""

    def _get_api_room_local(self, path, parsed, qs, g):
        try:
            out = S._room_local(g("reset", "0") == "1")
        except Exception as e:
            return self._send(500, {"ok": False, "error": str(e)})
        return self._send(200 if out.get("ok") else 500, out)

    def _get_api_room_status(self, path, parsed, qs, g):
        return self._send(200, S._room_status())

    def _get_api_room_grant(self, path, parsed, qs, g):
        try:
            slot = int(g("slot", "1") or 1)
        except ValueError:
            slot = 0
        out = S._room_grant_slot(slot)
        return self._send(200 if out.get("ok") else 400, out)

    def _get_api_room_proposals(self, path, parsed, qs, g):
        try:
            since = int(g("since", "0") or 0)
        except ValueError:
            since = 0
        return self._send(200, S._room_proposals(since, g("wait", "0")))

    def _get_api_room_state(self, path, parsed, qs, g):
        return self._send(200, S._room_debug_state())

    def _get_api_room_discovery(self, path, parsed, qs, g):
        try:
            since = int(g("since", "0") or 0)
        except ValueError:
            since = 0
        return self._send(200, discovery.events(since))

    def _get_api_room_discovery_status(self, path, parsed, qs, g):
        return self._send(200, discovery.status())

    def _post_api_room_commit(self, path, parsed, body):
        out = S._room_commit(body)
        return self._send(200 if out.get("ok") else 400, out)

    def _post_api_room_discovery(self, path, parsed, body):
        if body.get("t") not in ("join", "offer", "answer", "bye"):
            return self._send(400, {"ok": False, "error": "类型无效"})
        return self._send(200, {"ok": discovery.send(body)})
