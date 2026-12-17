# -*- coding: utf-8 -*-
"""抖音相关路由"""
from sources.providers.douyin import provider as douyin
from ._core import S


class DouyinRoutes:
    """抖音相关路由(Handler 的 mixin)"""

    def _get_api_douyin_resolve(self, path, parsed, qs, g):
        return self._send(200, douyin.catalog.resolve_share(g("text") or g("url") or ""))

    def _get_api_douyin_status(self, path, parsed, qs, g):
        return self._send(200, douyin.account.status())

    def _get_api_douyin_history(self, path, parsed, qs, g):
        try:
            return self._send(200, douyin.catalog.history(int(g("limit", "30") or 30)))
        except Exception as e:
            return self._send(200, {"songs": [], "error": str(e)})

    def _get_api_douyin_feed(self, path, parsed, qs, g):
        try:
            return self._send(200, douyin.feed.feed_page(
                int(g("limit", "20") or 20), int(g("index", "1") or 1)))
        except Exception as e:
            return self._send(200, {"songs": [], "has_more": False, "error": str(e)})

    def _get_api_douyin_comments(self, path, parsed, qs, g):
        try:
            return self._send(200, douyin.comments(
                g("id") or "", g("cursor") or 0, g("count") or 20))
        except Exception as e:
            return self._send(200, {"comments": [], "cursor": 0,
                                    "has_more": False, "total": 0, "error": str(e)})

    def _get_api_douyin_qr(self, path, parsed, qs, g):
        return self._send(200, {"code": 0, "message": "扫码登录在桌面客户端内运行；浏览器模式请使用应用内登录或粘贴 Cookie"})

    def _get_api_douyin_poll(self, path, parsed, qs, g):
        return self._send(200, {"code": 0, "message": "扫码状态由桌面客户端监控"})

    def _post_api_douyin_manual(self, path, parsed, body):
        return self._send(200, douyin.account.manual_cookie(body.get("cookie", "")))

    def _post_api_douyin_logout(self, path, parsed, body):
        return self._send(200, douyin.logout())
