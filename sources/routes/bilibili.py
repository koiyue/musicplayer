# -*- coding: utf-8 -*-
"""哔哩哔哩相关路由"""
from sources.providers.bilibili.bangumi import bangumi_episodes as bili_bangumi_episodes
from sources.providers.bilibili.bangumi import bangumi_list as bili_bangumi_list
from sources.providers.bilibili.history import clear_history as bili_clear_history
from sources.providers.bilibili.meta import coin_video as bili_coin_video
from sources.providers.bilibili.comments import delete_comment as bili_delete_comment
from sources.providers.bilibili.history import delete_history as bili_delete_history
from sources.providers.bilibili.emote import emote_packages as bili_emote_packages
from sources.providers.bilibili.up import follow_up as bili_follow_up
from sources.providers.bilibili.comments import get_comment_replies as bili_get_comment_replies
from sources.providers.bilibili.comments import get_comments as bili_get_comments
from sources.providers.bilibili.video import get_danmaku as bili_get_danmaku
from sources.providers.bilibili.meta import get_stats as bili_get_stats
from sources.providers.bilibili.video import get_video as bili_get_video
from sources.providers.bilibili.history import history as bili_history
from sources.providers.bilibili.history import history_shadow_status as bili_history_shadow_status
from sources.providers.bilibili.comments import like_comment as bili_like_comment
from sources.providers.bilibili.meta import like_video as bili_like_video
from sources.providers.bilibili.live_catalog import live_areas as bili_live_areas
from sources.providers.bilibili.live_danmaku import live_danmaku_close as bili_live_danmaku_close
from sources.providers.bilibili.live_danmaku import live_danmaku_poll as bili_live_danmaku_poll
from sources.providers.bilibili.live_stream import live_fetch_segment as bili_live_fetch_segment
from sources.providers.bilibili.live_catalog import live_list as bili_live_list
from sources.providers.bilibili.live_stream import live_play_manifest as bili_live_play_manifest
from sources.providers.bilibili.live_catalog import live_room_info as bili_live_room_info
from sources.providers.bilibili.live_catalog import live_search as bili_live_search
from sources.providers.bilibili.live_danmaku import live_send_danmaku as bili_live_send_danmaku
from sources.providers.bilibili.account import logout as bili_logout
from sources.providers.bilibili.account import manual_cookie as bili_manual_cookie
from sources.providers.bilibili.auth import new_qr as bili_new_qr
from sources.providers.bilibili.auth import poll_qr as bili_poll_qr
from sources.providers.bilibili.comments import post_comment as bili_post_comment
from sources.providers.bilibili.recommend import recommend as bili_recommend
from sources.providers.bilibili.meta import report_history as bili_report_history
from sources.providers.bilibili.emote import resolve_emotes as bili_resolve_emotes
from sources.providers.bilibili.bangumi import search_bangumi as bili_search_bangumi
from sources.providers.bilibili.video import send_danmaku as bili_send_danmaku
from sources.providers.bilibili.history import set_history_shadow as bili_set_history_shadow
from sources.providers.bilibili.meta import share_url as bili_share_url
from sources.providers.bilibili.account import status as bili_status
from sources.providers.bilibili.up import up_profile as bili_up_profile
from sources.providers.bilibili.up import up_videos as bili_up_videos
from sources.providers.bilibili.account import use_cookie as bili_use_cookie
import json
from ._core import S


class BilibiliRoutes:
    """哔哩哔哩相关路由(Handler 的 mixin)"""

    def _get_api_bili_status(self, path, parsed, qs, g):
        return self._send(200, bili_status())

    def _get_api_bili_history(self, path, parsed, qs, g):
        try:
            return self._send(200, bili_history(
                int(g("limit", "30") or 30),
                max_id=int(g("max", "0") or 0),
                view_at=int(g("view_at", "0") or 0),
                business=g("business") or ""))
        except Exception as e:
            return self._send(200, {"songs": [], "has_more": False, "cursor": {}, "error": str(e)})

    def _get_api_bili_history_shadow(self, path, parsed, qs, g):
        try:
            return self._send(200, bili_history_shadow_status())
        except Exception as e:
            return self._send(200, {"ok": False, "paused": False, "error": str(e)})

    def _get_api_bili_qr(self, path, parsed, qs, g):
        try:
            png, link = bili_new_qr()
            if png:
                return self._send(200, png, "image/png", {"X-QR-Link": link})
            return self._send(200, {"image_error": True, "link": link})
        except Exception as e:
            return self._send(200, {"error": str(e)})

    def _get_api_bili_poll(self, path, parsed, qs, g):
        try:
            return self._send(200, bili_poll_qr())
        except Exception as e:
            return self._send(200, {"error": str(e)})

    def _get_api_bili_emotes(self, path, parsed, qs, g):
        out = bili_emote_packages()
        return self._send(200 if "packages" in out else 502, out)

    def _get_api_bili_bangumi_list(self, path, parsed, qs, g):
        try:
            if path.endswith("/list"):
                page = max(1, min(int(g("page") or 1), 100))
                ps = max(1, min(int(g("pagesize") or 20), 30))
                return self._send(200, bili_bangumi_list(page, ps))
            if path.endswith("/search"):
                page = max(1, min(int(g("page") or 1), 100))
                return self._send(200, bili_search_bangumi(g("keyword"), page))
            season_id = int(g("season") or 0)
            ep_id = int(g("ep_id") or 0)
            if season_id <= 0 and ep_id <= 0:
                return self._send(400, {"error": "番剧编号无效"})
            return self._send(200, bili_bangumi_episodes(
                season_id=season_id if season_id > 0 else None,
                ep_id=ep_id if ep_id > 0 else None))
        except (ValueError, OSError) as error:
            return self._send(200, {"error": str(error)})

    def _get_api_bili_playinfo(self, path, parsed, qs, g):
        try:
            s = {"id": g("id"), "extra": json.loads(g("extra", "{}") or "{}")}
            info = bili_get_video(s, qn=g("qn") or None)
            return self._send(200, {"qualities": info.get("qualities") or [],
                                    "picked": info.get("picked"),
                                    "error": info.get("error")})
        except Exception as e:
            return self._send(200, {"error": str(e)})

    def _get_api_bili_danmaku(self, path, parsed, qs, g):
        try:
            s = {"id": g("id"), "extra": json.loads(g("extra", "{}") or "{}")}
            return self._send(200, bili_get_danmaku(s))
        except Exception as e:
            return self._send(200, {"danmaku": [], "error": str(e)})

    def _get_api_bili_recommend(self, path, parsed, qs, g):
        try:
            return self._send(200, bili_recommend(
                g("bvid") or None, int(g("limit", "30") or 30),
                int(g("pn", "1") or 1), mode=g("mode") or None))
        except Exception as e:
            return self._send(200, {"songs": [], "error": str(e)})

    def _get_api_bili_stats(self, path, parsed, qs, g):
        try:
            s = {"id": g("id"), "extra": json.loads(g("extra", "{}") or "{}")}
            return self._send(200, bili_get_stats(s))
        except Exception as e:
            return self._send(200, {"error": str(e)})

    def _get_api_bili_comments(self, path, parsed, qs, g):
        try:
            s = {"id": g("id"), "extra": json.loads(g("extra", "{}") or "{}")}
            return self._send(200, bili_get_comments(
                s, page=int(g("page", "1") or 1), size=int(g("size", "20") or 20),
                sort=int(g("sort", "2") or 2), next_cursor=g("next") or None))
        except Exception as e:
            return self._send(200, {"comments": [], "error": str(e)})

    def _get_api_bili_cmt_replies(self, path, parsed, qs, g):
        try:
            s = {"id": g("id"), "extra": json.loads(g("extra", "{}") or "{}")}
            return self._send(200, bili_get_comment_replies(
                s, root=int(g("root", "0") or 0),
                page=int(g("page", "1") or 1), size=int(g("size", "10") or 10)))
        except Exception as e:
            return self._send(200, {"replies": [], "total": 0, "has_more": False, "error": str(e)})

    def _get_api_bili_up_profile(self, path, parsed, qs, g):
        try:
            return self._send(200, bili_up_profile(
                bvid=g("bvid") or None,
                mid=g("mid") or None))
        except Exception as e:
            return self._send(200, {"error": str(e)})

    def _get_api_bili_up_videos(self, path, parsed, qs, g):
        try:
            return self._send(200, bili_up_videos(
                bvid=g("bvid") or None,
                mid=g("mid") or None,
                page=int(g("page", "1") or 1),
                size=int(g("size", "20") or 20),
                order=g("order") or "pubdate"))
        except Exception as e:
            return self._send(200, {"songs": [], "error": str(e)})

    def _get_api_bili_live_areas(self, path, parsed, qs, g):
        try:
            return self._send(200, bili_live_areas())
        except Exception as e:
            return self._send(200, {"areas": [], "error": str(e)})

    def _get_api_bili_live_list(self, path, parsed, qs, g):
        try:
            return self._send(200, bili_live_list(
                area_id=int(g("area", "0") or 0),
                page=int(g("page", "1") or 1),
                page_size=int(g("size", "24") or 24)))
        except Exception as e:
            return self._send(200, {"rooms": [], "has_more": False, "error": str(e)})

    def _get_api_bili_live_search(self, path, parsed, qs, g):
        try:
            return self._send(200, bili_live_search(
                g("keyword") or "", page=int(g("page", "1") or 1)))
        except Exception as e:
            return self._send(200, {"rooms": [], "has_more": False, "error": str(e)})

    def _get_api_bili_live_info(self, path, parsed, qs, g):
        try:
            kook_ck = None
            ksid = g("watch_room_session")
            if ksid:
                with S._watch_kook_lock:
                    rec = S._watch_kook_cookies.get(ksid)
                    if rec:
                        kook_ck = (rec.get("cookies") or {}).get("bilibili")
            if kook_ck:
                with bili_use_cookie(kook_ck):
                    return self._send(200, bili_live_room_info(g("room_id") or g("id") or ""))
            return self._send(200, bili_live_room_info(g("room_id") or g("id") or ""))
        except Exception as e:
            return self._send(200, {"ok": False, "error": str(e)})

    def _get_api_bili_live_manifest(self, path, parsed, qs, g):
        try:
            kook_ck = None
            ksid = g("watch_room_session")
            if ksid:
                with S._watch_kook_lock:
                    rec = S._watch_kook_cookies.get(ksid)
                    if rec:
                        kook_ck = (rec.get("cookies") or {}).get("bilibili")
            if kook_ck:
                with bili_use_cookie(kook_ck):
                    res = bili_live_play_manifest(
                        g("room_id") or g("id") or "",
                        qn=int(g("qn", "10000") or 10000),
                        line=int(g("line", "0") or 0),
                        force_refresh=g("refresh") == "1")
            else:
                res = bili_live_play_manifest(
                    g("room_id") or g("id") or "",
                    qn=int(g("qn", "10000") or 10000),
                    line=int(g("line", "0") or 0),
                    force_refresh=g("refresh") == "1")
            return self._send(200, res, extra={"Cache-Control": "no-store"})
        except Exception as e:
            return self._send(200, {"ok": False, "error": str(e)})

    def _get_api_bili_live_seg(self, path, parsed, qs, g):
        data, err = bili_live_fetch_segment(g("k") or g("token") or "")
        if data is None:
            return self._send(404 if err == "segment expired" else 502,
                              {"error": err or "分片拉取失败"})
        return self._send(200, data, "video/mp4", {"Cache-Control": "no-store"})

    def _get_api_bili_live_danmaku(self, path, parsed, qs, g):
        try:
            return self._send(200, bili_live_danmaku_poll(
                g("room_id") or g("id") or "",
                since=int(g("since", "0") or 0)),
                extra={"Cache-Control": "no-store"})
        except Exception as e:
            return self._send(200, {"ok": False, "items": [], "seq": 0, "error": str(e)})

    def _get_api_bili_live_danmaku_close(self, path, parsed, qs, g):
        try:
            return self._send(200, bili_live_danmaku_close(g("room_id") or g("id") or ""))
        except Exception as e:
            return self._send(200, {"ok": False, "error": str(e)})

    def _post_api_bili_logout(self, path, parsed, body):
        return self._send(200, bili_logout())

    def _post_api_bili_manual(self, path, parsed, body):
        return self._send(200, bili_manual_cookie(body.get("cookie", "")))

    def _post_api_bili_send_dm(self, path, parsed, body):
        try:
            s = {"id": body.get("id"), "extra": body.get("extra") or {}}
            return self._send(200, bili_send_danmaku(
                s, body.get("text", ""), body.get("mode", 1),
                body.get("color", 16777215), body.get("fontsize", 25),
                body.get("progress", 0), body.get("length", 0)))
        except Exception as e:
            return self._send(200, {"ok": False, "error": str(e)})

    def _post_api_bili_share(self, path, parsed, body):
        try:
            s = {"id": body.get("id"), "extra": body.get("extra") or {}}
            return self._send(200, bili_share_url(s))
        except Exception as e:
            return self._send(200, {"ok": False, "error": str(e)})

    def _post_api_bili_like(self, path, parsed, body):
        try:
            s = {"id": body.get("id"), "extra": body.get("extra") or {}}
            return self._send(200, bili_like_video(s, body.get("like", 1)))
        except Exception as e:
            return self._send(200, {"ok": False, "error": str(e)})

    def _post_api_bili_coin(self, path, parsed, body):
        try:
            s = {"id": body.get("id"), "extra": body.get("extra") or {}}
            return self._send(200, bili_coin_video(
                s, body.get("multiply", 1), body.get("select_like", 0)))
        except Exception as e:
            return self._send(200, {"ok": False, "error": str(e)})

    def _post_api_bili_cmt_like(self, path, parsed, body):
        try:
            s = {"id": body.get("id"), "extra": body.get("extra") or {}}
            return self._send(200, bili_like_comment(
                s, body.get("rpid"), body.get("like", 1)))
        except Exception as e:
            return self._send(200, {"ok": False, "error": str(e)})

    def _post_api_bili_cmt_post(self, path, parsed, body):
        try:
            s = {"id": body.get("id"), "extra": body.get("extra") or {}}
            return self._send(200, bili_post_comment(
                s, body.get("text", ""), body.get("root", 0), body.get("parent", 0)))
        except Exception as e:
            return self._send(200, {"ok": False, "error": str(e)})

    def _post_api_bili_cmt_del(self, path, parsed, body):
        try:
            s = {"id": body.get("id"), "extra": body.get("extra") or {}}
            return self._send(200, bili_delete_comment(
                s, body.get("rpid")))
        except Exception as e:
            return self._send(200, {"ok": False, "error": str(e)})

    def _post_api_bili_follow(self, path, parsed, body):
        try:
            return self._send(200, bili_follow_up(
                mid=body.get("mid"),
                bvid=body.get("bvid"),
                follow=body.get("follow", 1)))
        except Exception as e:
            return self._send(200, {"ok": False, "error": str(e)})

    def _post_api_bili_live_send_dm(self, path, parsed, body):
        try:
            return self._send(200, bili_live_send_danmaku(
                body.get("room_id") or body.get("id") or 0,
                body.get("text") or body.get("msg") or "",
                color=body.get("color", 16777215)))
        except Exception as e:
            return self._send(200, {"ok": False, "error": str(e)})

    def _post_api_bili_history_report(self, path, parsed, body):
        if bool(S._load_settings().get("biliAnonymous", False)):
            return self._send(200, {"ok": True, "skipped": True, "anonymous": True})
        try:
            s = {"id": body.get("id"), "extra": body.get("extra") or {}}
            return self._send(200, bili_report_history(
                s, progress=body.get("progress", 0),
                finished=bool(body.get("finished")),
                started=bool(body.get("started"))))
        except Exception as e:
            return self._send(200, {"ok": False, "error": str(e)})

    def _post_api_bili_history_delete(self, path, parsed, body):
        try:
            return self._send(200, bili_delete_history(
                kid=body.get("kid") or "",
                aid=body.get("aid") or 0,
                bvid=body.get("bvid") or body.get("id") or "",
                business=body.get("business") or "archive"))
        except Exception as e:
            return self._send(200, {"ok": False, "error": str(e)})

    def _post_api_bili_history_clear(self, path, parsed, body):
        try:
            return self._send(200, bili_clear_history())
        except Exception as e:
            return self._send(200, {"ok": False, "error": str(e)})

    def _post_api_bili_history_shadow(self, path, parsed, body):
        try:
            return self._send(200, bili_set_history_shadow(bool(body.get("paused"))))
        except Exception as e:
            return self._send(200, {"ok": False, "error": str(e)})

    def _get_api_bili_emotes_resolve(self, path, parsed, qs, g):
        raw_ids = [x.strip() for x in g("ids").split(",") if x.strip()]
        return self._send(200, bili_resolve_emotes(raw_ids))
