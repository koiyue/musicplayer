# -*- coding: utf-8 -*-
"""一起看相关路由"""
from sources.core import common
from sources.core import secure_store
from sources import watch
from sources import watch_relay
from sources.core.common import UA
import http.client
import ipaddress
import json
import re
import secrets
import time
import urllib.error
import urllib.parse
import urllib.request
from ._core import S


class WatchRoutes:
    """一起看相关路由(Handler 的 mixin)"""

    def _watch_cors_headers(self):
        origin = (self.headers.get("Origin") or "").strip().rstrip("/")
        if not re.match(r"^https?://(?:127\.0\.0\.1|localhost):\d+$", origin, re.I):
            return {}
        return {"Access-Control-Allow-Origin": origin, "Vary": "Origin",
                "Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"}

    def _get_api_watch_session(self, path, parsed, qs, g):
        sid = g("session")
        return self._send(200, S.WATCH.status(S._watch_private_id(sid)))

    def _get_api_watch_nickname(self, path, parsed, qs, g):
        try:
            return self._send(200, {"nickname": S._watch_client_nickname()}, extra={"Cache-Control": "no-store"})
        except OSError:
            return self._send(500, {"error": "无法读取本地昵称"})

    def _get_api_watch_last_room(self, path, parsed, qs, g):
        saved = secure_store.load_json(S.WATCH_LAST_ROOM_FILE)
        return self._send(200, {"room": saved or None}, extra={"Cache-Control": "no-store"})

    def _get_api_watch_rooms(self, path, parsed, qs, g):
        source = g("source")
        if source not in ("lan", "server"):
            return self._send(400, {"error": "房间来源无效"})
        return self._send(200, S._watch_directory(source))

    def _get_api_watch_events(self, path, parsed, qs, g):
        sid = g("session")
        try:
            since = int(g("since", "0") or 0)
        except ValueError:
            since = 0
        try:
            wait = float(g("wait", "0") or 0)
        except ValueError:
            wait = 0.0
        return self._send(200, S.WATCH.poll(S._watch_private_id(sid), since, wait, keepalive=g("keepalive") == "1"))

    def _get_api_watch_kook_metadata(self, path, parsed, qs, g):
        ksid = g("session")
        with S._watch_kook_lock:
            has_kook = ksid in S._watch_kook_cookies
        if not has_kook:
            return self._send(403, {"ok": False, "error": "持久房间会话无效"})
        source = S.SRC.get(g("source"))
        if not source:
            return self._send(400, {"ok": False, "error": "不支持的音源"})
        extra_m = {}
        if g("cid"):
            extra_m["cid"] = int(g("cid")) if g("cid").isdigit() else g("cid")
        if g("ep_id"):
            extra_m["ep_id"] = int(g("ep_id")) if g("ep_id").isdigit() else g("ep_id")
        song_m = {"source": g("source"), "id": g("id"), "extra": extra_m}
        try:
            with S._use_kook_cookies(ksid):
                kind = g("kind")
                r = S._watch_meta_basic(source, kind, song_m, g, kook=True)
                if r:
                    return self._send(*r)
        except Exception as e:
            return self._send(502, {"ok": False, "error": str(e)})
        return self._send(400, {"ok": False, "error": "不支持的元数据"})

    def _get_api_watch_media_grant(self, path, parsed, qs, g):
        sid = g("session")
        out = S._watch_grant(sid)
        if out.get("ok"):
            S._watch_public_media_key(sid, out["mediaKey"])
        return self._send(200, out)

    def _get_api_watch_search(self, path, parsed, qs, g):
        state = S.WATCH.status(S._watch_private_id(g("session")))
        if not state.get("ok"):
            return self._send(403, {"ok": False, "error": "会话无效"})
        source = S.SRC.get(g("source"))
        if S._sname(source) not in ("bilibili", "douyin"):
            return self._send(400, {"ok": False, "error": "不支持的音源"})
        try:
            out = source.search(g("keyword"), limit=min(30, int(g("limit", "20") or 20)), page=1)
            out["songs"] = [watch.public_song(s) for s in out.get("songs") or []]
            return self._send(200, out)
        except Exception as e:
            return self._send(502, {"ok": False, "error": str(e)})

    def _get_api_watch_metadata(self, path, parsed, qs, g):
        out = S.WATCH.media_song(S._watch_private_id(g("session")), g("source"), g("id"), g("cid"))
        if not out:
            return self._send(403, {"ok": False, "error": "资源不属于当前一起看房间"})
        source = S.SRC.get(g("source"))
        try:
            kind = g("kind")
            r = S._watch_meta_basic(source, kind, out, g)
            if r:
                return self._send(*r)
            if S._watch_meta_is_stream(kind, source):
                return self._send(*S._watch_meta_stream(source, kind, out, g))
        except Exception as e:
            return self._send(502, {"ok": False, "error": str(e)})
        return self._send(400, {"ok": False, "error": "不支持的元数据"})

    def _get_api_watch_parts(self, path, parsed, qs, g):
        state = S.WATCH.status(S._watch_private_id(g("session")))
        song = (state.get("state") or {}).get("song") if state.get("ok") else None
        if not song or song.get("source") != "bilibili" or str(song.get("id")) != g("id"):
            return self._send(403, {"error": "资源不属于当前一起看房间"})
        return self._send(200, S.SRC["bilibili"].get_playlist(g("id")))

    def _get_api_watch_relays_status(self, path, parsed, qs, g):
        if g("reload") == "1":
            S._reload_relays()
        return self._send(200, S._get_relays_status(probe=(g("probe") == "1")))

    def _post_api_watch_nickname(self, path, parsed, body):
        nickname = body.get("nickname")
        if not isinstance(nickname, str) or len(nickname.strip()) > 20:
            return self._send(400, {"error": "请输入不超过 20 个字符的昵称"})
        try:
            return self._send(200, {"nickname": S._watch_client_nickname(nickname.strip())})
        except OSError:
            return self._send(500, {"error": "无法保存本地昵称"})

    def _post_api_watch_last_room(self, path, parsed, body):
        # 只保存恢复所需的信息，不记录房间密码、媒体密钥或 Cookie。
        saved = {}
        if body.get("session"):
            saved = {k: str(body.get(k) or "")[:256] for k in ("session", "base", "roomId", "name")}
            saved["persistent"] = body.get("persistent") is True
        try:
            secure_store.save_json(S.WATCH_LAST_ROOM_FILE, saved)
            return self._send(200, {"ok": True})
        except OSError:
            return self._send(500, {"error": "无法保存房间连接"})

    def _post_api_watch_kook_switch_node(self, path, parsed, body):
        raw_base = str(body.get("base") or "").strip()
        parsed_opaque = watch_relay.parse_opaque_relay(raw_base)
        ksid = str(body.get("session") or "").strip()
        room_id = str(body.get("roomId") or "").strip()
        target_id = str(body.get("targetNodeId") or "").strip()
        nickname = str(body.get("nickname") or "").strip()
        if not parsed_opaque or not ksid or not room_id or not target_id:
            return self._send(400, {"ok": False, "error": "切换节点参数无效"})
        old_node_id, old_code = parsed_opaque
        old_node = S._find_relay_node(old_node_id)
        target_node = S._find_relay_node(target_id)
        if not old_node or not target_node or not target_node.get("enabled", True):
            return self._send(400, {"ok": False, "error": "目标服务器节点不可用"})
        if old_node["id"] == target_node["id"]:
            return self._send(200, {
                "ok": True, "unchanged": True,
                "relayUrl": "relay://%s/%s" % (old_node["id"], old_code),
                "nodeId": old_node["id"], "nodeName": old_node["name"],
            })
        owner_tok = S._kook_get_owner_token(room_id)
        # 1) 从原节点导出完整快照(含成员凭证哈希、聊天记录、播放状态与信道重加密 Cookie)
        try:
            st_exp, snap = S._relay_json_request(
                "POST",
                "/w/%s/api/watch/export" % old_code,
                {"session": ksid, "ownerToken": owner_tok},
                timeout=10,
                relay_url=old_node["url"],
            )
        except (OSError, http.client.HTTPException, ValueError) as e:
            return self._send(502, {"ok": False, "error": "无法从原节点导出房间：" + str(e)})
        if st_exp == 404:
            return self._send(502, {"ok": False, "error": "原服务器暂不支持迁移接口，请上传最新版 watch_relay.py 并重启"})
        if st_exp != 200 or not snap.get("ok"):
            return self._send(st_exp if st_exp >= 400 else 400, snap)
        # 2) 导入到目标节点并建立新创建者会话
        import_payload = dict(snap)
        import_payload["ownerToken"] = owner_tok
        import_payload["nickname"] = nickname or snap.get("name") or ""
        try:
            st_imp, joined = S._relay_json_request(
                "POST",
                "/api/watch/kook/import",
                import_payload,
                timeout=12,
                relay_url=target_node["url"],
            )
        except (OSError, http.client.HTTPException, ValueError) as e:
            return self._send(502, {"ok": False, "error": "无法连接目标服务器节点：" + str(e)})
        if st_imp == 404:
            return self._send(502, {"ok": False, "error": "目标服务器暂不支持迁移接口，请上传最新版 watch_relay.py 并重启"})
        if st_imp != 200 or not joined.get("ok"):
            return self._send(st_imp if st_imp >= 400 else 400, joined)
        joined = self._kook_finish_switch(ksid, room_id, owner_tok, old_code, old_node, target_node, joined)
        return self._send(200, joined)

    def _kook_finish_switch(self, ksid, room_id, owner_tok, old_code, old_node, target_node, joined):
        """节点切换收尾: 迁移本机 cookie 缓存并通知旧节点广播 room-migrated, 返回补全后的 joined."""
        new_code = str(joined.get("code") or "")
        new_sid = str(joined.get("sessionId") or "")
        new_base = "relay://%s/%s" % (target_node["id"], new_code)
        # 3) 迁移本机内存中的房间 Cookie 缓存至新会话
        with S._watch_kook_lock:
            prev_ck = S._watch_kook_cookies.pop(ksid, None)
            if new_sid:
                S._watch_kook_cookies[new_sid] = {
                    "code": new_code,
                    "roomId": str(joined.get("roomId") or room_id),
                    "relayUrl": str(target_node.get("url") or ""),
                    "cookies": (prev_ck.get("cookies") if isinstance(prev_ck, dict) else {}) or {},
                }
        if new_sid and joined.get("hasCookie") and joined.get("mediaKey"):
            if not (S._watch_kook_cookies.get(new_sid) or {}).get("cookies"):
                S._kook_fetch_and_cache_cookies(
                    new_code, new_sid, joined.get("mediaKey"), room_id, relay_url=target_node["url"])
        # 4) 通知旧节点向所有在线成员广播 room-migrated 并在 2 秒后清理旧房间
        try:
            S._relay_json_request(
                "POST",
                "/w/%s/api/watch/migrate-done" % old_code,
                {
                    "session": ksid,
                    "ownerToken": owner_tok,
                    "newBase": new_base,
                    "newNodeId": target_node["id"],
                    "newNodeName": target_node["name"],
                },
                timeout=6,
                relay_url=old_node["url"],
            )
        except Exception:
            pass
        joined["relayUrl"] = new_base
        joined["nodeId"] = target_node["id"]
        joined["nodeName"] = target_node["name"]
        return joined

    def _post_api_watch_kook_cookie_sync(self, path, parsed, body):
        raw_base = str(body.get("base") or "").strip()
        parsed_opaque = watch_relay.parse_opaque_relay(raw_base)
        ksid = str(body.get("session") or "").strip()
        room_id = str(body.get("roomId") or "").strip()
        if not parsed_opaque or not ksid or not room_id:
            return self._send(400, {"ok": False, "error": "持久房间参数无效"})
        node = S._find_relay_node(parsed_opaque[0])
        if not node:
            return self._send(400, {"ok": False, "error": "房间所属节点不在允许列表中"})
        status, out = S._kook_sync_cookies_to_room(parsed_opaque[1], ksid, room_id, relay_url=node["url"])
        return self._send(status, out)

    def _post_api_watch_kook_cookie_refresh(self, path, parsed, body):
        raw_base = str(body.get("base") or "").strip()
        parsed_opaque = watch_relay.parse_opaque_relay(raw_base)
        ksid = str(body.get("session") or "").strip()
        mkey = str(body.get("mediaKey") or "").strip()
        room_id = str(body.get("roomId") or "").strip()
        if not parsed_opaque or not ksid or not mkey:
            return self._send(400, {"ok": False, "error": "持久房间参数无效"})
        node = S._find_relay_node(parsed_opaque[0])
        if not node:
            return self._send(400, {"ok": False, "error": "房间所属节点不在允许列表中"})
        ok = S._kook_fetch_and_cache_cookies(parsed_opaque[1], ksid, mkey, room_id, relay_url=node["url"])
        return self._send(200, {"ok": True, "hasCookie": bool(ok)})

    def _post_api_watch_create(self, path, parsed, body):
        scope = body.get("scope")
        if scope == "kook":
            return self._create_kook_room(body)
        native_ips = body.get("lanIps") if S.MOBILE_UI else None
        server_room = scope == "server"
        if isinstance(native_ips, list):
            native_ips = S._watch_native_lan_ips(native_ips)
            if not native_ips and not server_room:
                return self._send(409, {"error": "手机未取得 Wi-Fi 局域网地址，请连上 Wi-Fi 后重试"})
        else:
            native_ips = None
        with S.WATCH.cond:
            previous_host = S.WATCH.host_id
            out = S.WATCH.create(body)
        if not out.get("ok"):
            return self._send(400, out)
        S._watch_stop_relay(previous_host)
        sid = out.get("sessionId")
        if sid:
            if server_room:
                with S._watch_lan_lock:
                    old_listeners = S._watch_lan_servers[:]
                    S._watch_lan_servers.clear()
                for listener in old_listeners:
                    listener.shutdown()
                    listener.server_close()
                relay = S._watch_start_relay(sid, preferred_node_id=body.get("nodeId"))
                if not relay["ok"]:
                    S.WATCH.leave(sid)
                    return self._send(502, relay)
                out.update(relay)
                out["sessionId"] = S._watch_public_id(sid, create=True)
                return self._send(200, out)
            urls = S._watch_ensure_lan() if native_ips is None else S._watch_ensure_lan(native_ips)
            if native_ips is not None and not urls:
                S.WATCH.leave(sid)
                return self._send(503, {"error": "无法在手机的 Wi-Fi 地址上启动房间，请重新连接 Wi-Fi 后重试"})
            out["sessionId"] = S._watch_public_id(sid, create=True)
            out["lanUrls"] = urls
        return self._send(200, out)

    def _create_kook_room(self, body):
        """注册持久 KOOK 房间: 选延迟最低的中继节点创建并保存房主令牌与 cookie."""
        # KOOK 持久房间: 仅在注册时选择延迟最低的允许节点创建并持久化
        payload = {
            "nickname": body.get("nickname") or "",
            "roomName": body.get("roomName") or body.get("nickname") or "",
            "roomCode": body.get("roomCode") or "",
            "password": body.get("password") or "",
            "memberLimit": body.get("memberLimit", 0),
            "mediaMode": body.get("mediaMode") or "all",
        }
        dev_owner_tok = S._device_kook_owner_token()
        if dev_owner_tok:
            payload["ownerToken"] = dev_owner_tok
        cookies = S._collect_shareable_cookies()
        cookies, cookie_meta = S._select_room_cookies(cookies, {})
        if cookies:
            nonce = secrets.token_urlsafe(16)
            try:
                payload["cookieEnvelope"] = watch_relay.seal_wire("create|" + nonce, cookies)
                payload["cookieNonce"] = nonce
            except ValueError:
                cookies = {}
        try:
            node, latency_ms = S._select_register_relay(body.get("nodeId"))
            status, out = S._relay_json_request(
                "POST", "/api/watch/kook/create", payload, timeout=10, relay_url=node["url"])
        except (ConnectionResetError, http.client.RemoteDisconnected) as e:
            return self._send(502, {
                "ok": False,
                "error": "服务器断开了持久房间创建连接（请确认已将最新 watch_relay.py 上传到服务器并重启）：" + str(e),
            })
        except (OSError, http.client.HTTPException, ValueError) as e:
            return self._send(502, {"ok": False, "error": "无法连接持久房间服务器：" + str(e)})
        if status == 404:
            return self._send(502, {
                "ok": False,
                "error": "服务器暂不支持 KOOK 持久房间接口，请将最新版 watch_relay.py 上传到服务器并重启",
            })
        if status != 200 or not out.get("ok"):
            return self._send(status if status >= 400 else 400, out)
        owner_token = out.pop("ownerToken", "")
        if owner_token and out.get("roomId"):
            S._kook_save_owner_token(out["roomId"], owner_token)
        code = out.get("code") or ""
        ksid = out.get("sessionId") or ""
        if code and ksid:
            cookies = S._kook_confirmed_cookies(out, cookies)
            with S._watch_kook_lock:
                S._watch_kook_cookies[ksid] = {
                    "code": code,
                    "roomId": str(out.get("roomId") or ""),
                    "relayUrl": str(node.get("url") or ""),
                    "cookies": cookies,
                }
            out["relayUrl"] = "relay://%s/%s" % (node["id"], code)
            out["nodeId"] = node["id"]
            out["nodeName"] = node["name"]
            out["latencyMs"] = latency_ms
            S._watch_cookie_meta_save(out.get("roomId"), cookie_meta)
        return self._send(200, out)

    def _post_api_watch_host_restore(self, path, parsed, body):
        public_sid = str(body.get("session") or "")
        private_sid = S._watch_private_id(public_sid)
        if public_sid and not private_sid:
            with S.WATCH.cond:
                if public_sid in S.WATCH.sessions:
                    private_sid = public_sid
        body = dict(body, session=private_sid)
        out = S.WATCH.reconnect_host(body)
        sid = out.get("sessionId")
        if sid:
            out["sessionId"] = S._watch_public_id(sid, create=True)
            out["lanUrls"] = S._watch_ensure_lan()
        return self._send(200 if out.get("ok") else 403, out)

    def _post_api_watch_join(self, path, parsed, body):
        out = S.WATCH.join(body)
        sid = out.get("sessionId")
        if sid:
            out["sessionId"] = S._watch_public_id(sid, create=True)
        return self._send(200, out)

    def _peer_prepare_request(self, endpoint, relayed):
        """组装转发给房主/中继的请求头与请求体; 返回 (headers, data, post_body), 请求体无效返回 None."""
        headers = {}
        data = None
        post_body = None
        if self.command == "POST":
            body = self._json_body()
            if body is None:
                return None
            post_body = body
            uses_identity = endpoint in ("join", "delete") or (endpoint == "resume" and body.get("persistent") is True)
            if relayed and uses_identity and body.get("roomId"):
                saved_owner = S._kook_get_owner_token(body.get("roomId"))
                saved_member = S._kook_get_member_token(body.get("roomId")) if endpoint != "delete" else ""
                if saved_owner or saved_member:
                    body = dict(body)
                    if saved_owner:
                        body["ownerToken"] = saved_owner
                    if saved_member:
                        body["memberToken"] = saved_member
            if relayed and endpoint in ("leave", "delete") and body.get("session"):
                S._kook_clear_session(body.get("session"))
            data = json.dumps(body).encode()
            headers["Content-Type"] = "application/json"
        elif endpoint == "proxy" and self.headers.get("Range"):
            headers["Range"] = self.headers["Range"]
        return headers, data, post_body

    def _peer_relay_response(self, connection, response, endpoint, relayed, post_body, target):
        """把房主/中继的响应转发给本地客户端(入房响应做凭证处理, 其余原样流式转发)."""
        if not relayed and endpoint in ("join", "resume") and response.status == 200:
            # 局域网房间: 直接从房主入房响应里取账号信封, 无需额外监听服务
            raw_resp = response.read(watch_relay.MAX_BODY)
            try:
                parsed_resp = json.loads(raw_resp.decode("utf-8", "replace"))
            except Exception:
                parsed_resp = None
            if isinstance(parsed_resp, dict):
                S._watch_cache_host_cookies(parsed_resp)
                raw_resp = json.dumps(parsed_resp, ensure_ascii=False).encode("utf-8")
            connection.close()
            return self._send(200, raw_resp, response.getheader("Content-Type") or "application/json",
                              {"Cache-Control": "no-store"})
        if relayed and endpoint in ("join", "resume") and response.status == 403:
            raw_error = response.read(watch_relay.MAX_BODY)
            try:
                error = json.loads(raw_error)
            except ValueError:
                error = {}
            if endpoint == "resume":
                S._kook_clear_session(post_body.get("session"))
            # 满员不影响成员身份，不能清除下一次重连所需的凭证。
            if isinstance(error, dict) and (error.get("code") == "watch-session-ended" or
                    (not post_body.get("password") and "密码" in str(error.get("error") or ""))):
                S._kook_del_member_token(post_body.get("roomId"))
            return self._send(403, raw_error)
        if relayed and endpoint in ("join", "resume", "delete") and response.status == 200:
            raw_resp = self._peer_relay_ok(endpoint, response, post_body, target)
            return self._send(200, raw_resp, response.getheader("Content-Type") or "application/json",
                              {"Cache-Control": "no-store"})
        if endpoint == "proxy":
            S._set_stream_timeout(connection, 180)
        self.send_response(response.status)
        for name in ("Content-Type", "Content-Length", "Content-Range", "Accept-Ranges"):
            value = response.getheader(name)
            if value:
                self.send_header(name, value)
        if endpoint == "proxy" and response.status in (200, 206):
            self.send_header("Cache-Control", "private, max-age=3600")
        else:
            self.send_header("Cache-Control", "no-store")
        self.end_headers()
        try:
            while chunk := response.read1(64 * 1024):
                self.wfile.write(chunk)
        except (OSError, http.client.HTTPException):
            self.close_connection = True
        return None

    def _watch_peer(self, path, qs):
        endpoint = path.removeprefix("/api/watch/peer/")
        allowed = ({"events", "media-grant", "metadata", "proxy", "search", "chat-history"} if self.command == "GET"
                   else {"join", "resume", "chat", "leave", "command", "permissions", "delete"})
        if endpoint not in allowed:
            return self._send(404, {"error": "不支持的一起看请求"})
        try:
            target, relayed, hostname, port = self._peer_parse_target(qs)
        except (TypeError, ValueError):
            return self._send(400, {"error": "请填写房主分享的完整地址"})
        query = urllib.parse.urlencode({key: value for key, value in qs.items() if key not in ("host", "t")},
                                       doseq=True)
        route = "/proxy" if endpoint == "proxy" else "/api/watch/" + endpoint
        if relayed:
            route = target.path + route
        prepared = self._peer_prepare_request(endpoint, relayed)
        if prepared is None:
            return self._send(400, {"error": "请求体无效"})
        headers, data, post_body = prepared

        def open_peer_conn(conn_timeout):
            return common.open_http_connection(target.scheme, hostname, port,
                                               timeout=conn_timeout, use_proxy=relayed)
        if endpoint == "proxy":
            res = self._watch_peer_proxy(hostname=hostname, open_peer_conn=open_peer_conn, port=port, qs=qs, query=query, relayed=relayed, route=route, target=target)
            if res is not S._PEER_FALLTHROUGH:
                return res

        timeout = 8 if endpoint in ("join", "resume", "media-grant", "chat", "leave", "command", "permissions", "delete") else 27
        connection = open_peer_conn(timeout)
        try:
            try:
                connection.request(self.command, route + ("?" + query if query else ""), body=data, headers=headers)
                response = connection.getresponse()
            except (OSError, http.client.HTTPException):
                return self._send(502, {"error": "无法连接中继服务器" if relayed else "无法连接房主，请确认在同一局域网"})
            return self._peer_relay_response(connection, response, endpoint, relayed, post_body, target)
        finally:
            connection.close()

    def _peer_parse_target(self, qs):
        """解析并校验 host 参数, 返回 (target, relayed, hostname, port); 非法时抛 ValueError/TypeError."""
        raw_host = (qs.get("host") or [""])[0].strip()
        parsed_opaque = watch_relay.parse_opaque_relay(raw_host)
        if parsed_opaque:
            # 不透明中继地址由后端内部按加密白名单映射为真实中继, 前端与网络面板不暴露服务器 IP
            node = S._find_relay_node(parsed_opaque[0])
            if not node:
                raise ValueError
            configured = urllib.parse.urlsplit(node["url"])
            target = urllib.parse.urlsplit("%s://%s/w/%s" % (configured.scheme, configured.netloc, parsed_opaque[1]))
            relayed = True
            hostname = target.hostname
            port = target.port or (443 if target.scheme == "https" else 80)
        else:
            target = urllib.parse.urlsplit(raw_host)
            relayed = bool(re.fullmatch(r"/w/[A-Za-z0-9_-]{32}", target.path))
            hostname = target.hostname
            port = target.port or (443 if target.scheme == "https" else 80)
            if (target.scheme not in ("http", "https") or not hostname or target.username is not None or
                    target.query or target.fragment or (target.path and not relayed)):
                raise ValueError
            if not relayed:
                ip = ipaddress.IPv4Address(hostname)
                if not target.port or not any(ip in network for network in S._ROOM_RFC1918):
                    raise ValueError
            else:
                if not S._is_allowed_relay_origin(target.scheme, target.netloc):
                    raise ValueError
        return target, relayed, hostname, port

    def _peer_relay_ok(self, endpoint, response, post_body, target):
        """中继返回 200 的入房/续连/删除响应: 缓存令牌与 cookie, 返回(可能改写过的)响应体字节."""
        raw_resp = response.read(watch_relay.MAX_BODY)
        try:
            parsed_resp = json.loads(raw_resp.decode("utf-8", "replace"))
        except Exception:
            parsed_resp = None
        if isinstance(parsed_resp, dict):
            if endpoint in ("join", "resume") and parsed_resp.get("persistent"):
                ksid = str(parsed_resp.get("sessionId") or "")
                if endpoint == "resume" and ksid and ksid != post_body.get("session"):
                    S._kook_clear_session(post_body.get("session"))
                mkey = str(parsed_resp.get("mediaKey") or "")
                rcode = target.path.removeprefix("/w/")
                rid = str(parsed_resp.get("roomId") or "")
                member_tok = parsed_resp.pop("memberToken", "")
                if member_tok and rid:
                    S._kook_save_member_token(rid, member_tok)
                    raw_resp = json.dumps(parsed_resp, ensure_ascii=False).encode("utf-8")
                if ksid and mkey and rcode:
                    if parsed_resp.get("hasCookie"):
                        S._kook_fetch_and_cache_cookies(
                            rcode, ksid, mkey, rid,
                            relay_url="%s://%s" % (target.scheme, target.netloc))
                    else:
                        with S._watch_kook_lock:
                            S._watch_kook_cookies[ksid] = {
                                "code": rcode,
                                "roomId": rid,
                                "relayUrl": "%s://%s" % (target.scheme, target.netloc),
                                "cookies": {},
                            }
            elif endpoint in ("join", "resume"):
                # 即时服务器房间(非持久): 房主把账号信封随入房响应带回来, 解开后本机取流
                S._watch_cache_host_cookies(parsed_resp)
                raw_resp = json.dumps(parsed_resp, ensure_ascii=False).encode("utf-8")
            elif endpoint == "delete" and parsed_resp.get("ok") and isinstance(post_body, dict):
                S._kook_del_owner_token(post_body.get("roomId"))
                S._kook_del_member_token(post_body.get("roomId"))
        return raw_resp

    def _watch_peer_proxy(self, hostname, open_peer_conn, port, qs, query, relayed, route, target):
        """一起看成员侧媒体流: 优先直连公网 CDN, 其次本机解析, 仅局域网房间才回退房主 /proxy.

        已处理(含错误响应)返回非 _PEER_FALLTHROUGH; 返回 _PEER_FALLTHROUGH 表示交给通用转发.
        """
        cache_key = (
            "peer",
            "%s://%s%s" % (target.scheme, target.netloc, target.path),
            (qs.get("source") or [""])[0],
            (qs.get("id") or [""])[0],
            (qs.get("cid") or [""])[0],
            (qs.get("kind") or ["audio"])[0],
            (qs.get("qn") or [""])[0],
        )
        peer_path = route + ("?" + query if query else "")
        meta_route = (target.path if relayed else "") + "/api/watch/metadata"
        kind_str = (qs.get("kind") or ["audio"])[0]
        meta_kind = "stream_video" if kind_str == "video" else "stream_audio"
        watch_sid = (qs.get("watch_session") or [""])[0]
        watch_key = (qs.get("watch_key") or [""])[0]
        source_q = (qs.get("source") or [""])[0]
        id_q = (qs.get("id") or [""])[0]
        cid_q = (qs.get("cid") or [""])[0]
        ep_id_q = (qs.get("ep_id") or [""])[0]
        qn_q = (qs.get("qn") or [""])[0]
        from types import SimpleNamespace
        ctx = SimpleNamespace(cache_key=cache_key, peer_path=peer_path, meta_route=meta_route, kind_str=kind_str, meta_kind=meta_kind, watch_sid=watch_sid, watch_key=watch_key, source_q=source_q, id_q=id_q, cid_q=cid_q, qn_q=qn_q, qs=qs, relayed=relayed, open_peer_conn=open_peer_conn, hostname=hostname, port=port, target=target)

        # 多分片旧版流直接由成员本机直连 CDN 接力, 不走磁盘分块缓存也不走中继
        refresh = S._new_watch_retry((qs.get("watch_retry") or [""])[0], cache_key)
        direct_meta = self._peer_resolve_direct(ctx, refresh)
        if direct_meta and direct_meta.get("segments"):
            return self._peer_stream_direct(direct_meta)

        if S.MEDIA_CACHE.serve(self, cache_key, self.headers.get("Range"),
                             lambda s, e: self._peer_fetch_chunk(ctx, s, e), cache_control="private, max-age=3600",
                             prefetch=True):
            return
        if relayed:
            direct_meta = self._peer_resolve_direct(ctx, False) or self._peer_resolve_direct(ctx, force_local=True)
            if direct_meta:
                return self._peer_stream_direct(direct_meta)
            return self._send(502, {"error": "无法直连视频源（中继服务器不转发音视频流）"})
        return S._PEER_FALLTHROUGH

    def _peer_resolve_direct(self, ctx, refresh=False, force_local=False):
        """解析成员侧可直连的公网流地址(房主直链或本机解析), 带短期缓存."""
        cache_key = ctx.cache_key
        peer_path = ctx.peer_path
        meta_route = ctx.meta_route
        kind_str = ctx.kind_str
        meta_kind = ctx.meta_kind
        watch_sid = ctx.watch_sid
        watch_key = ctx.watch_key
        source_q = ctx.source_q
        id_q = ctx.id_q
        cid_q = ctx.cid_q
        qn_q = ctx.qn_q
        qs = ctx.qs
        relayed = ctx.relayed
        open_peer_conn = ctx.open_peer_conn
        hostname = ctx.hostname
        port = ctx.port
        target = ctx.target
        allowed_srcs = ("bilibili", "douyin") if kind_str == "video" else ("netease", "qq", "migu", "bilibili", "douyin")
        if not watch_sid or not watch_key or source_q not in allowed_srcs:
            return None
        now = time.monotonic()
        if not refresh and not force_local:
            with S._PEER_DIRECT_LOCK:
                rec = S._PEER_DIRECT_CACHE.get(cache_key)
            if rec:
                ttl = S._PEER_DIRECT_FAIL_TTL if rec[1].get("failed") else S._PEER_DIRECT_TTL
                if now - rec[0] < ttl:
                    return None if rec[1].get("failed") else rec[1]
        entry_val = None
        if force_local:
            entry_val = self._peer_resolve_local(qs, refresh)
        else:
            params = {
                "session": watch_sid,
                "watch_key": watch_key,
                "kind": meta_kind,
                "source": source_q,
                "id": id_q,
                "cid": cid_q,
                "qn": qn_q,
            }
            if refresh:
                params["refresh"] = "1"
            info = None
            host_unsupported = False
            for attempt in range(2):
                conn = open_peer_conn(8)
                try:
                    conn.request("GET", meta_route + "?" + urllib.parse.urlencode(params))
                    resp = conn.getresponse()
                    raw = resp.read(256 * 1024)
                    if resp.status == 200:
                        info = json.loads(raw.decode("utf-8", "replace"))
                        break
                    if resp.status in (400, 404):
                        host_unsupported = True
                        break
                except Exception:
                    if attempt == 0:
                        time.sleep(0.2)
                        continue
                finally:
                    conn.close()

            if isinstance(info, dict) and info.get("direct") and info.get("url"):
                cands = [info["url"]] + [u for u in (info.get("backup_urls") or [])
                                         if isinstance(u, str) and u != info["url"]]
                segs = [u for u in (info.get("segments") or [])
                        if isinstance(u, str) and u and u != info["url"]]
                safe_urls = [u for u in cands if S._is_safe_public_url(u)]
                safe_segs = [u for u in segs if S._is_safe_public_url(u)]
                if safe_urls:
                    safe_hdrs = {"User-Agent": UA}
                    for hk in ("Referer", "User-Agent", "Origin"):
                        hv = (info.get("headers") or {}).get(hk)
                        if isinstance(hv, str) and hv and "\r" not in hv and "\n" not in hv:
                            safe_hdrs[hk] = hv
                    entry_val = {"urls": safe_urls, "segments": safe_segs, "headers": safe_hdrs,
                                 "source": "host", "failed": False, "fails": 0}
            if entry_val is None and (relayed or host_unsupported or
                                      (isinstance(info, dict) and info.get("direct") is False)):
                # 服务器开房或旧版/安卓房主无法给出直链时, 用成员本机音源解析直连 CDN(不消耗中继流量)
                entry_val = self._peer_resolve_local(qs, refresh)
        if entry_val is None:
            with S._PEER_DIRECT_LOCK:
                S._PEER_DIRECT_CACHE[cache_key] = (now, {"failed": True, "fails": 2})
            return None
        with S._PEER_DIRECT_LOCK:
            if len(S._PEER_DIRECT_CACHE) >= 128:
                oldest = min(S._PEER_DIRECT_CACHE.items(), key=lambda kv: kv[1][0])[0]
                S._PEER_DIRECT_CACHE.pop(oldest, None)
            S._PEER_DIRECT_CACHE[cache_key] = (now, entry_val)
        return entry_val

    def _peer_fetch_chunk(self, ctx, start, end):
        """分块缓存的回源函数: 优先直连 CDN, 失败再按房间类型回退."""
        cache_key = ctx.cache_key
        peer_path = ctx.peer_path
        meta_route = ctx.meta_route
        kind_str = ctx.kind_str
        meta_kind = ctx.meta_kind
        watch_sid = ctx.watch_sid
        watch_key = ctx.watch_key
        source_q = ctx.source_q
        id_q = ctx.id_q
        cid_q = ctx.cid_q
        qn_q = ctx.qn_q
        qs = ctx.qs
        relayed = ctx.relayed
        open_peer_conn = ctx.open_peer_conn
        hostname = ctx.hostname
        port = ctx.port
        target = ctx.target
        # 1) 优先直连公网 CDN 拉取 512KB 分块(Keep-Alive 复用, 零房主上行/零中继流量)
        direct = self._peer_resolve_direct(ctx, False)
        if direct:
            code, hdrs, body_bytes = S._http_fetch_range(
                direct["urls"], direct["headers"], start, end, timeout=15)
            if code in (200, 206) and body_bytes:
                return code, hdrs, body_bytes
            if code in (403, 410):
                refreshed = self._peer_resolve_direct(ctx, True)
                if refreshed:
                    code2, hdrs2, body2 = S._http_fetch_range(
                        refreshed["urls"], refreshed["headers"], start, end, timeout=15)
                    if code2 in (200, 206) and body2:
                        return code2, hdrs2, body2
            # 若房主直链受 IP 校验/网络限制, 在走代理前先尝试成员本机解析直连 CDN
            if direct.get("source") != "local":
                local_direct = self._peer_resolve_direct(ctx, force_local=True)
                if local_direct:
                    code3, hdrs3, body3 = S._http_fetch_range(
                        local_direct["urls"], local_direct["headers"], start, end, timeout=15)
                    if code3 in (200, 206) and body3:
                        return code3, hdrs3, body3
            if not relayed:
                with S._PEER_DIRECT_LOCK:
                    fails = int(direct.get("fails", 0)) + 1
                    if fails >= 2:
                        S._PEER_DIRECT_CACHE[cache_key] = (time.monotonic(), {"failed": True, "fails": fails})
                    else:
                        direct["fails"] = fails

        # 服务器开房严禁回退走中继服务器转发音视频流(避免产生服务器大流量)
        if relayed:
            return (502, {"Content-Type": "application/json; charset=utf-8"},
                    json.dumps({"error": "直连视频源失败（中继服务器不转发音视频流）"},
                               ensure_ascii=False).encode("utf-8"))

        # 2) 纯局域网房间才允许回退走房主内网 /proxy (零公网服务器流量)
        peer_url_full = "%s://%s:%d%s" % (target.scheme, hostname, port, peer_path)
        last = (502, {"Content-Type": "application/json; charset=utf-8"},
                json.dumps({"error": "无法连接房主，请确认在同一局域网"},
                           ensure_ascii=False).encode("utf-8"))
        for attempt in range(2):
            try:
                code, hdrs, body_bytes = S._UPSTREAM_POOL.get_range(
                    peer_url_full, {}, start, end, timeout=27)
                if code in (429, 502, 503, 504) and attempt == 0:
                    last = (code, hdrs, body_bytes)
                    time.sleep(0.25)
                    continue
                return code, hdrs, body_bytes
            except (OSError, http.client.HTTPException):
                if attempt == 0:
                    time.sleep(0.25)
                    continue
                return last
        return last

    def _peer_resolve_local(self, qs, refresh=False):
        kind_str = (qs.get("kind") or ["audio"])[0]
        source_q = (qs.get("source") or [""])[0]
        id_q = (qs.get("id") or [""])[0]
        cid_q = (qs.get("cid") or [""])[0]
        ep_id_q = (qs.get("ep_id") or [""])[0]
        qn_q = (qs.get("qn") or [""])[0]
        """当房主无法给出直链时, 尝试由成员本机音源直接解析公网流."""
        src_mod = S.SRC.get(source_q)
        allowed_names = ("bilibili", "douyin") if kind_str == "video" else ("netease", "qq", "migu", "bilibili", "douyin")
        if src_mod is None or getattr(src_mod, "name", "") not in allowed_names or not id_q:
            return None
        extra_local = {}
        extra_raw = (qs.get("extra") or [""])[0]
        if extra_raw:
            try:
                parsed_extra = json.loads(extra_raw)
                if isinstance(parsed_extra, dict):
                    extra_local.update(parsed_extra)
            except Exception:
                pass
        if cid_q:
            extra_local["cid"] = int(cid_q) if cid_q.isdigit() else cid_q
        if ep_id_q:
            extra_local["ep_id"] = int(ep_id_q) if ep_id_q.isdigit() else ep_id_q
        song_local = {"id": id_q, "extra": extra_local}
        try:
            if refresh and hasattr(src_mod, "invalidate_stream_cache"):
                src_mod.invalidate_stream_cache(id_q)
            if kind_str == "video":
                info = src_mod.get_video(song_local, qn=qn_q or 127)
            else:
                info = S._call_get_stream(src_mod, song_local)
        except Exception:
            return None
        if not isinstance(info, dict) or info.get("error") or not info.get("url"):
            return None
        segs = [u for u in (info.get("segments") or []) if isinstance(u, str) and u and u != info["url"]]
        cands = [info["url"]] + [u for u in (info.get("backup_urls") or [])
                                 if isinstance(u, str) and u != info["url"]]
        safe_urls = [u for u in cands if S._is_safe_public_url(u)]
        safe_segs = [u for u in segs if S._is_safe_public_url(u)]
        if not safe_urls:
            return None
        safe_hdrs = {"User-Agent": UA}
        for hk in ("Referer", "User-Agent", "Origin"):
            hv = (info.get("headers") or {}).get(hk)
            if isinstance(hv, str) and hv and "\r" not in hv and "\n" not in hv:
                safe_hdrs[hk] = hv
        return {"urls": safe_urls, "segments": safe_segs, "headers": safe_hdrs,
                "source": "local", "failed": False, "fails": 0}

    def _peer_stream_direct(self, direct):
        """直连 CDN 非分块/多分片流式转发(成员本机直连公网 CDN, 零中继服务器流量)."""
        rng = self.headers.get("Range")
        segs = list(direct.get("segments") or [])
        m = re.match(r"bytes=(\d+)-", rng or "")
        multi = bool(segs) and (not rng or (m and int(m.group(1)) == 0))
        req_headers = dict(direct["headers"])
        if rng and not multi:
            req_headers["Range"] = rng
        resp = None
        last_exc = None
        for u_cand in S._order_cdn_urls(direct["urls"]):
            try:
                resp = urllib.request.urlopen(
                    urllib.request.Request(u_cand, headers=req_headers), timeout=20)
                break
            except Exception as e:
                last_exc = e
        if resp is None:
            return self._send(502, {"error": "直连视频源失败: %s" % last_exc})
        S._set_stream_timeout(resp, 180)
        code = resp.getcode()
        self.send_response(code if not multi else 200)
        if not multi:
            self.send_header("Accept-Ranges", "bytes")
            self.send_header("Cache-Control", "private, max-age=3600")
            for h in ("Content-Type", "Content-Length", "Content-Range"):
                v = resp.headers.get(h)
                if v:
                    self.send_header(h, v)
        else:
            ctype = resp.headers.get("Content-Type")
            if ctype:
                self.send_header("Content-Type", ctype)
            self.send_header("Accept-Ranges", "none")
            self.send_header("Connection", "close")
            self.close_connection = True
        self.end_headers()

        def _pump_direct(r):
            try:
                while True:
                    chunk = r.read(64 * 1024)
                    if not chunk:
                        return True
                    self.wfile.write(chunk)
            except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, OSError):
                self.close_connection = True
                return False
            finally:
                try:
                    r.close()
                except Exception:
                    pass

        if not _pump_direct(resp):
            return
        if multi:
            seg_headers = dict(direct["headers"])
            for u in segs:
                try:
                    r2 = urllib.request.urlopen(
                        urllib.request.Request(u, headers=seg_headers), timeout=20)
                    S._set_stream_timeout(r2, 180)
                except Exception:
                    break
                if not _pump_direct(r2):
                    break

    def _watch_lan_get(self):
        """一起看 LAN 只读接口: 不注入主服务 TOKEN, 不开放其他 /api 或静态资源."""
        parsed = urllib.parse.urlparse(self.path)
        qs = urllib.parse.parse_qs(parsed.query)
        g = lambda k, d="": (qs.get(k) or [d])[0]
        path = parsed.path
        expected = {"%s:%d" % (ip, self.server.server_address[1])
                    for ip in getattr(self.server, "watch_bound_ips", ())}
        origin = (self.headers.get("Origin") or "").strip().lower().rstrip("/")
        if ((self.headers.get("Host") or "").lower() not in expected or
                self.headers.get("X-MH-Token") or g("t") or
                (origin and not re.match(r"^https?://(?:127\.0\.0\.1|localhost):\d+$", origin))):
            return self._send(403, {"error": "forbidden"})
        if path == "/api/watch/session":
            out = S.WATCH.status(S._watch_private_id(g("session")))
            if out.get("ok"):
                out["mediaKey"] = S._watch_grant(g("session")).get("mediaKey", "")
                if out["mediaKey"]:
                    S._watch_public_media_key(g("session"), out["mediaKey"])
            return self._send(200, out)
        if path == "/api/watch/events":
            try:
                since = int(g("since", "0") or 0)
                wait = min(20.0, max(0.0, float(g("wait", "0") or 0)))
            except ValueError:
                return self._send(400, {"ok": False, "error": "轮询参数无效"})
            return self._send(200, S.WATCH.poll(S._watch_private_id(g("session")), since, wait, keepalive=g("keepalive") == "1"))
        if path == "/api/watch/media-grant":
            out = S._watch_grant(g("session"))
            if out.get("ok"):
                S._watch_public_media_key(g("session"), out["mediaKey"])
            return self._send(200, out)
        if path == "/api/watch/search":
            if not S.WATCH.can_control(S._watch_private_id(g("session"))):
                return self._send(403, {"ok": False, "error": "当前没有房间操作权限"})
            source = S.SRC.get(g("source"))
            if S._sname(source) not in ("bilibili", "douyin"):
                return self._send(400, {"ok": False, "error": "不支持的音源"})
            try:
                out = source.search(g("keyword"), limit=min(30, int(g("limit", "20") or 20)), page=1)
                out["songs"] = [watch.public_song(s) for s in out.get("songs") or []]
                return self._send(200, out)
            except Exception as e:
                return self._send(502, {"ok": False, "error": str(e)})
        if path == "/api/watch/metadata":
            out = S.WATCH.media_song(S._watch_private_id(g("session")), g("source"), g("id"), g("cid"))
            if not out:
                return self._send(403, {"ok": False, "error": "资源不属于当前一起看房间"})
            source = S.SRC.get(g("source"))
            try:
                kind = g("kind")
                r = S._watch_meta_basic(source, kind, out, g)
                if r:
                    return self._send(*r)
                if S._watch_meta_is_stream(kind, source):
                    return self._send(*S._watch_meta_stream(source, kind, out, g))
            except Exception as e:
                return self._send(502, {"ok": False, "error": str(e)})
            return self._send(400, {"ok": False, "error": "不支持的元数据"})
        if path == "/proxy" and g("watch_session") and g("watch_key"):
            code, info = S._watch_proxy(g, {})
            if code != 200:
                return self._send(code, info)
            return self._proxy(g, resolved=info)
        return self._send(403, {"error": "forbidden"})

    def _watch_lan_post(self):
        parsed = urllib.parse.urlparse(self.path)
        if parsed.path not in ("/api/watch/join", "/api/watch/resume", "/api/watch/chat", "/api/watch/leave", "/api/watch/command"):
            return self._send(403, {"error": "forbidden"})
        body = self._json_body()
        if body is None:
            return self._send(400, {"error": "请求体无效或过大"})
        if parsed.path == "/api/watch/chat":
            out = S.WATCH.chat(S._watch_private_id(str(body.get("session") or "")), body.get("text"), body.get("image"))
            return self._send(200 if out.get("ok") else 403, out)
        if parsed.path == "/api/watch/command":
            out = S.WATCH.command(S._watch_private_id(str(body.get("session") or "")), body)
            return self._send(200 if out.get("ok") else 403, out)
        if parsed.path == "/api/watch/leave":
            sid = S._watch_private_id(str(body.get("session") or ""))
            with S.WATCH.cond:
                if sid == S.WATCH.host_id:
                    return self._send(403, {"error": "只能从本机关闭房间"})
                out = S.WATCH.leave(sid)
            return self._send(200, out)
        if parsed.path == "/api/watch/resume":
            sid = S._watch_private_id(str(body.get("session") or ""))
            out = S.WATCH.resume(sid, body.get("roomId"))
        else:
            out = S.WATCH.join(body)
        sid = out.get("sessionId")
        if sid:
            out["sessionId"] = S._watch_public_id(sid, create=True)
            # 局域网/即时服务器房间没有中继落盘, 入房时直接把房主账号信封交给成员本机
            S._watch_attach_host_cookies(out)
        return self._send(200, out)
