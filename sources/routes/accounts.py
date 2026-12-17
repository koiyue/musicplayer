# -*- coding: utf-8 -*-
"""网易云 / QQ 音乐账号路由"""
from sources import netease
from sources import qq
from ._core import S


class AccountRoutes:
    """网易云 / QQ 音乐账号路由(Handler 的 mixin)"""

    def _get_api_netease_status(self, path, parsed, qs, g):
        return self._send(200, netease.status())

    def _get_api_netease_qr(self, path, parsed, qs, g):
        try:
            png, link = netease.new_qr()
            if png:
                return self._send(200, png, "image/png", {"X-QR-Link": link})
            return self._send(200, {"image_error": True, "link": link})
        except Exception as e:
            return self._send(200, {"error": str(e)})

    def _get_api_netease_poll(self, path, parsed, qs, g):
        try:
            return self._send(200, netease.poll())
        except Exception as e:
            return self._send(200, {"error": str(e)})

    def _get_api_qq_status(self, path, parsed, qs, g):
        return self._send(200, qq.status())

    def _post_api_netease_manual(self, path, parsed, body):
        return self._send(200, netease.manual_cookie(body.get("cookie", "")))

    def _post_api_netease_sms_send(self, path, parsed, body):
        try:
            return self._send(200, netease.sms_send(
                body.get("phone", ""), body.get("ctcode", "86")))
        except Exception as e:
            return self._send(200, {"error": str(e)})

    def _post_api_netease_sms_login(self, path, parsed, body):
        try:
            return self._send(200, netease.login_cellphone(
                body.get("phone", ""), body.get("captcha", ""),
                body.get("ctcode", "86")))
        except Exception as e:
            return self._send(200, {"error": str(e)})

    def _post_api_netease_logout(self, path, parsed, body):
        return self._send(200, netease.logout())

    def _post_api_qq_manual(self, path, parsed, body):
        return self._send(200, qq.manual_cookie(body.get("cookie", "")))

    def _post_api_qq_refresh(self, path, parsed, body):
        return self._send(200, qq.refresh_cookie(force=True))

    def _post_api_qq_logout(self, path, parsed, body):
        return self._send(200, qq.logout())
