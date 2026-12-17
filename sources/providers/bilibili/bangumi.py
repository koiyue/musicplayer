# -*- coding: utf-8 -*-
"""番剧 / 影视"""
from ... import song
from sources.core.common import http_get
import html
import re
import urllib.request
from .client import _ensure_buvid, _headers, _wbi_sign
from .constants import API
from .parsers import _norm_img, _parse_dur


def _bangumi_result(path, params, signed=False):
    query = _wbi_sign(params) if signed else urllib.parse.urlencode(params)
    response = http_get(API + path + "?" + query, headers=_headers())
    if response.get("code") != 0:
        raise ValueError(response.get("message") or response.get("error") or "B站番剧接口暂时不可用")
    return response.get("result") or response.get("data") or {}


def bangumi_list(page=1, pagesize=20):
    """热门番剧索引列表(按追番/热度排序, 支持分页)."""
    _ensure_buvid()
    page = max(1, min(int(page or 1), 100))
    ps = max(1, min(int(pagesize or 20), 30))
    params = {
        "st": 1, "order": 3, "season_version": -1, "spoken_language_type": -1,
        "area": -1, "is_finish": -1, "copyright": -1, "season_status": -1,
        "season_month": -1, "year": -1, "style_id": -1, "sort": 0,
        "page": page, "season_type": 1, "pagesize": ps, "type": 1,
    }
    data = _bangumi_result("/pgc/season/index/result", params)
    seasons = []
    for item in data.get("list") or []:
        season_id = item.get("season_id")
        if not season_id:
            continue
        cover = _norm_img(item.get("cover"))
        seasons.append({
            "id": season_id,
            "title": html.unescape(str(item.get("title") or "番剧")),
            "cover": cover,
            "progress": item.get("index_show") or item.get("order") or "",
            "badge": item.get("badge") or "",
        })
    total = int(data.get("total") or 0)
    pages = max(1, (total + ps - 1) // ps) if total else (page + (1 if data.get("has_next") else 0))
    return {"seasons": seasons, "page": page, "pages": pages, "has_more": bool(data.get("has_next"))}


def search_bangumi(keyword, page=1):
    keyword = keyword.strip()[:100]
    if not keyword:
        return {"seasons": [], "pages": 0}
    _ensure_buvid()
    data = _bangumi_result("/x/web-interface/wbi/search/type", {
        "search_type": "media_bangumi", "keyword": keyword, "page": page}, signed=True)
    seasons = []
    for item in data.get("result") or []:
        season_id = item.get("season_id")
        if not season_id:
            continue
        seasons.append({"id": season_id, "title": html.unescape(re.sub(r"<[^>]+>", "", item.get("title") or "")),
                        "cover": _norm_img(item.get("cover")), "progress": item.get("index_show") or ""})
    return {"seasons": seasons, "pages": int(data.get("numPages") or 0)}


def bangumi_episodes(season_id=None, ep_id=None):
    params = {}
    if season_id:
        params["season_id"] = int(season_id)
    elif ep_id:
        params["ep_id"] = int(ep_id)
    else:
        raise ValueError("番剧编号无效")
    season = _bangumi_result("/pgc/view/web/season", params)
    sid = int(season.get("season_id") or season_id or 0)
    name = season.get("title") or season.get("season_title") or "番剧"
    cover = _norm_img(season.get("cover"))
    rating = season.get("rating") or {}
    stat = season.get("stat") or {}
    new_ep = season.get("new_ep") or {}
    publish = season.get("publish") or {}
    user_prog = ((season.get("user_status") or {}).get("progress") or {})
    areas = [str(a.get("name") or "").strip() for a in (season.get("areas") or [])
             if isinstance(a, dict) and a.get("name")]
    styles = [str(x).strip() for x in (season.get("styles") or []) if str(x).strip()]
    episodes = []
    for episode in season.get("episodes") or []:
        episode_id, cid = episode.get("id"), episode.get("cid")
        if not episode_id or not cid:
            continue
        label = str(episode.get("title") or "").strip()
        if label.isdigit():
            label = "第%s话" % label
        long_title = str(episode.get("long_title") or "").strip()
        title = " · ".join(filter(None, (label, long_title))) or name
        badge = str(episode.get("badge") or "").strip()
        ep_cover = _norm_img(episode.get("cover") or cover)
        episodes.append(song("bilibili", episode.get("bvid") or "ep%s" % episode_id, title,
                             name, "", _parse_dur(episode.get("duration")) // 1000,
                             ep_cover,
                             extra={
                                 "cid": cid,
                                 "aid": episode.get("aid"),
                                 "ep_id": episode_id,
                                 "season_id": sid,
                                 "is_bangumi": True,
                                 "ep_label": label or title,
                                 "ep_long_title": long_title,
                                 "badge": badge,
                                 "season_title": name,
                                 "season_cover": cover,
                             }))
    season_info = {
        "season_id": sid,
        "title": name,
        "cover": cover,
        "evaluate": str(season.get("evaluate") or "").strip(),
        "score": rating.get("score"),
        "score_count": int(rating.get("count") or 0),
        "status": str(new_ep.get("desc") or "").strip(),
        "pub_time": str(publish.get("pub_time_show") or "").strip(),
        "styles": styles,
        "areas": areas,
        "actors": str(season.get("actors") or "").strip(),
        "staff": str(season.get("staff") or "").strip(),
        "views": int(stat.get("views") or 0),
        "favorites": int(stat.get("favorites") or 0),
        "coins": int(stat.get("coins") or 0),
        "danmakus": int(stat.get("danmakus") or 0),
        "last_ep_id": int(user_prog.get("last_ep_id") or 0),
        "last_time": int(user_prog.get("last_time") or 0),
        "total": len(episodes),
    }
    return {"title": name, "season": season_info, "songs": episodes}
