# -*- coding: utf-8 -*-
"""斗鱼相关路由"""
from sources.providers.douyu import provider as douyu
from sources.providers.douyu.parser import DouyuParser
from sources.core.common import UA
import ssl
import urllib.error
import urllib.parse
import urllib.request
from ._core import S


class DouyuRoutes:
    """斗鱼相关路由(Handler 的 mixin)"""

    def _get_api_douyu_status(self, path, parsed, qs, g):
        return self._send(200, douyu.account.status())

    def _get_api_douyu_live_history(self, path, parsed, qs, g):
        return self._send(200, douyu.history.watch_history(), extra={"Cache-Control": "no-store"})

    def _get_api_douyu_live_areas(self, path, parsed, qs, g):
        try:
            return self._send(200, douyu.catalog.live_areas())
        except Exception as e:
            return self._send(200, {"areas": [], "error": str(e)})

    def _get_api_douyu_live_list(self, path, parsed, qs, g):
        try:
            return self._send(200, douyu.catalog.live_list(
                area_id=int(g("area", "0") or 0),
                page=int(g("page", "1") or 1),
                page_size=int(g("size", "24") or 24)))
        except Exception as e:
            return self._send(200, {"rooms": [], "has_more": False, "error": str(e)})

    def _get_api_douyu_live_search(self, path, parsed, qs, g):
        try:
            return self._send(200, douyu.catalog.live_search(
                g("keyword") or "", page=int(g("page", "1") or 1)))
        except Exception as e:
            return self._send(200, {"rooms": [], "has_more": False, "error": str(e)})

    def _get_api_douyu_live_info(self, path, parsed, qs, g):
        try:
            kook_ck = None
            ksid = g("watch_room_session")
            if ksid:
                with S._watch_kook_lock:
                    rec = S._watch_kook_cookies.get(ksid)
                    if rec:
                        kook_ck = (rec.get("cookies") or {}).get("douyu")
            if kook_ck:
                with douyu.account.use_cookie(kook_ck):
                    return self._send(200, douyu.catalog.live_room_info(g("room_id") or g("id") or ""))
            return self._send(200, douyu.catalog.live_room_info(g("room_id") or g("id") or ""))
        except Exception as e:
            return self._send(200, {"ok": False, "error": str(e)})

    def _get_api_douyu_live_stream(self, path, parsed, qs, g):
        try:
            kook_ck = None
            ksid = g("watch_room_session")
            if ksid:
                with S._watch_kook_lock:
                    rec = S._watch_kook_cookies.get(ksid)
                    if rec:
                        kook_ck = (rec.get("cookies") or {}).get("douyu")
            if ksid:
                S._watch_log("斗鱼取流 session=%s 房间账号=%s" % (ksid, "有" if kook_ck else "无"))
            if kook_ck:
                with douyu.account.use_cookie(kook_ck):
                    res = douyu.streams.stream_info(
                        g("room_id") or g("id") or "",
                        rate=int(g("qn", g("rate", "0")) or 0),
                        cdn=g("cdn") or "")
            else:
                res = douyu.streams.stream_info(
                    g("room_id") or g("id") or "",
                    rate=int(g("qn", g("rate", "0")) or 0),
                    cdn=g("cdn") or "")
                if ksid and res.get("ok") and res.get("quality_notice"):
                    res["quality_notice"] = ("未取到房间的斗鱼登录信息，当前使用%s。%s" %
                                             (res["account_source"], res["quality_notice"]))
            return self._send(200, res, extra={"Cache-Control": "no-store"})
        except Exception as e:
            return self._send(200, {"ok": False, "error": str(e)})

    def _get_api_douyu_live_flv(self, path, parsed, qs, g):
        return self._proxy_douyu_flv(g("k") or g("token") or "")

    def _get_api_douyu_live_danmaku(self, path, parsed, qs, g):
        try:
            # 打开直播间期间保活发送用页面(切房间会重建)
            keep = globals().get("douyu_page_keep")
            if keep:
                try:
                    keep(g("room_id") or g("id") or "")
                except Exception:
                    pass
            return self._send(200, douyu.danmaku.poll(
                g("room_id") or g("id") or "",
                since=int(g("since", "0") or 0)),
                extra={"Cache-Control": "no-store"})
        except Exception as e:
            return self._send(200, {"ok": False, "items": [], "seq": 0, "error": str(e)})

    def _get_api_douyu_live_danmaku_close(self, path, parsed, qs, g):
        try:
            release = globals().get("douyu_page_release")
            if release:
                try:
                    release()
                except Exception:
                    pass
            return self._send(200, douyu.danmaku.close_room(g("room_id") or g("id") or ""))
        except Exception as e:
            return self._send(200, {"ok": False, "error": str(e)})

    def _post_api_douyu_manual(self, path, parsed, body):
        return self._send(200, douyu.account.manual_cookie(body.get("cookie", "")))

    def _post_api_douyu_logout(self, path, parsed, body):
        return self._send(200, douyu.account.logout())

    def _post_api_douyu_live_history(self, path, parsed, body):
        try:
            return self._send(200, douyu.history.update(body))
        except OSError:
            return self._send(500, {"ok": False, "error": "无法保存斗鱼观看历史"})

    def _post_api_douyu_live_send_dm(self, path, parsed, body):
        try:
            room = body.get("room_id") or body.get("id") or 0
            text = body.get("text") or body.get("msg") or ""
            res = douyu.danmaku.send(room, text, color=body.get("color", 0))
            if not res.get("ok"):
                # ws 直连会被斗鱼按会话风控拒绝(288), 回退到官方页面内真实输入发送
                hook = globals().get("douyu_page_sender")
                if hook:
                    alt = hook(room, text)
                    if alt and alt.get("ok"):
                        res = alt
            if res.get("ok"):
                # 自己发的弹幕立即本地回显, 不必等服务端广播回来
                try:
                    ck = douyu.account.export_cookie() or {}
                    nick = DouyuParser.decode_name(
                        ck.get("acf_nickname") or ck.get("acf_username") or "") or "我"
                    douyu.danmaku.queue_local(room, text, nick)
                except Exception:
                    pass
            return self._send(200, res)
        except Exception as e:
            return self._send(200, {"ok": False, "error": str(e)})

    def _proxy_douyu_flv(self, token):
        """流式转发斗鱼 HTTP-FLV 直播流(补齐 Referer/UA 与兼容 TLS 套件, 供前端 mpegts.js 低延迟播放)."""
        url, hdrs, err = douyu.streams.resolve_flv(token)
        if not url:
            return self._send(404 if err == "stream expired" else 400, {"error": err or "无效直播流令牌"})
        if not S._is_safe_public_url(url):
            return self._send(403, {"error": "不允许的上游地址"})
        req = urllib.request.Request(url, headers=hdrs or {"User-Agent": UA, "Referer": "https://www.douyu.com/"})

        def _open_flv():
            ctx = ssl.create_default_context()
            try:
                ctx.set_ciphers("DEFAULT:@SECLEVEL=0")
            except Exception:
                pass
            try:
                return urllib.request.urlopen(req, timeout=15, context=ctx)
            except Exception:
                # 兜底兼容部分省级斗鱼 CDN 证书/套件异常
                ctx2 = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
                ctx2.check_hostname = False
                ctx2.verify_mode = ssl.CERT_NONE
                try:
                    ctx2.set_ciphers("DEFAULT:@SECLEVEL=0")
                except Exception:
                    pass
                return urllib.request.urlopen(req, timeout=15, context=ctx2)

        streaming = False
        try:
            with _open_flv() as resp:
                S._set_stream_timeout(resp, 90)
                self.close_connection = True
                self.send_response(200)
                self.send_header("Content-Type", resp.headers.get("Content-Type") or "video/x-flv")
                self.send_header("Cache-Control", "no-store")
                self.send_header("Connection", "close")
                self.end_headers()
                streaming = True
                read_fn = getattr(resp, "read1", None) or resp.read
                while True:
                    chunk = read_fn(16384)
                    if not chunk:
                        break
                    try:
                        self.wfile.write(chunk)
                        self.wfile.flush()
                    except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, OSError):
                        break
        except Exception as e:
            if streaming:
                # FLV 响应已开始，只能断开，让播放器重连。再写 HTTP 错误页会污染音视频流。
                return
            try:
                self._send(502, {"error": "拉取斗鱼直播流失败: %s" % e})
            except Exception:
                pass
