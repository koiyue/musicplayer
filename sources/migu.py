# -*- coding: utf-8 -*-
"""咪咕音乐音源: 免登录搜索、推荐首页、歌单与排行榜浏览, 播放地址解密 listen-url token."""
import gzip
import json
import random
import re
import threading
import time
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor

from . import song
from .common import http_get, UA

HEADERS = {"Accept": "application/json", "Referer": "https://y.migu.cn/"}
APP_HEADERS = {
    "Accept": "application/json",
    "Accept-Encoding": "gzip",
    "Referer": "https://music.migu.cn/v3/",
    "channel": "014X031",
}
_APP_BASE = "https://app.c.nf.migu.cn"
_HOME_TTL = 300.0
_HOME_CACHE = {}
_HOME_CACHE_LOCK = threading.Lock()
_DEFAULT_PLAYLISTS = (
    ("148328706", "当周杰伦遇上林俊杰：双J合并，青春再临", "https://d.musicapp.migu.cn/data/oss/service66/00/2a/h1/a6_m.webp"),
    ("107026152", "那些年我们一起抄过的歌词", "https://d.musicapp.migu.cn/prod/playlist-service/playListimg/6e9a4cae-46bc-4798-8586-8fadb95ee779.jpg"),
    ("168959376", "粤语经典｜抒情满分，百听不腻", "https://d.musicapp.migu.cn/data/oss/service98/00/1w/pj/dc2c1a71792c4c66bd8135ffa51a3531.jpeg"),
    ("170532025", "调大音量，抛开压力与烦恼", "https://d.musicapp.migu.cn/data/oss/service66/00/2a/lh/zs_m.webp"),
    ("171676501", "五月就要听五月天", "https://d.musicapp.migu.cn/prod/playlist-service/playListimg/3b0f3949-3210-4597-8e5c-a3967689bbe4.jpg"),
    ("107177920", "属于90后的回忆金曲", "https://d.musicapp.migu.cn/data/oss/service66/00/2a/fn/65_m.webp"),
    ("170668352", "最流行｜当下超火抖音热歌", "https://d.musicapp.migu.cn/data/oss/service66/00/2a/lj/bs_m.webp"),
    ("121814483", "【华语经典】重返乐坛黄金年代", "https://d.musicapp.migu.cn/data/oss/service66/00/2a/fx/6z_m.webp"),
    ("180980508", "那些经典的欧美音乐", "https://d.musicapp.migu.cn/data/oss/service66/00/2a/nv/bo_m.webp"),
    ("126128025", "经典老歌，历久弥新", "https://d.musicapp.migu.cn/data/oss/service66/00/2a/fz/qm_m.webp"),
    ("161765830", "论经典，还是得老歌", "https://d.musicapp.migu.cn/data/oss/service66/00/2a/iq/p9_m.webp"),
    ("161057931", "安静的钢琴曲，萦绕书房中", "https://d.musicapp.migu.cn/data/oss/service66/00/2a/im/zn_m.webp"),
)
_DEFAULT_CHARTS = (
    ("27186466", "尖叫热歌榜", "https://d.musicapp.migu.cn/data/oss/resource/00/41/zf/65057d42f5f247cf9fc8879cf0ec677c.webp"),
    ("27553319", "尖叫新歌榜", "https://d.musicapp.migu.cn/data/oss/resource/00/64/hl/16a8585870864ef4a9a813d8c61e7048.webp"),
    ("27553408", "尖叫原创榜", "https://d.musicapp.migu.cn/data/oss/resource/00/62/vq/15e91b925fab4eefa015ddf924a514e6.webp"),
    ("23189399", "内地榜", "https://d.musicapp.migu.cn/data/oss/column/00/1v/i9/51.webp"),
    ("23189800", "港台榜", "https://d.musicapp.migu.cn/data/oss/column/00/1v/i9/qv.webp"),
)


def _cover(item):
    """从 imgItems / albumImgs / imgItem 提取封面 URL."""
    for key in ("imgItems", "albumImgs"):
        for it in item.get(key) or []:
            if isinstance(it, dict):
                url = it.get("imgUrl") or it.get("img") or it.get("url")
                if url:
                    return url
    img_item = item.get("imgItem")
    if isinstance(img_item, dict):
        url = img_item.get("img") or img_item.get("webpImg") or img_item.get("imgOri")
        if url:
            return url
    for key in ("originalImgUrl", "imgUrl", "picUrl", "cover"):
        if item.get(key):
            return str(item[key])
    return ""


def _parse_duration(item):
    raw_len = item.get("length")
    if isinstance(raw_len, (int, float)) and raw_len > 0:
        return int(raw_len)
    if isinstance(raw_len, str):
        m = re.match(r"^(?:(\d+):)?(\d+):(\d+)$", raw_len.strip())
        if m:
            h = int(m.group(1) or 0)
            return h * 3600 + int(m.group(2)) * 60 + int(m.group(3))
        if raw_len.strip().isdigit():
            return int(raw_len.strip())
    for rf in item.get("rateFormats") or item.get("newRateFormats") or []:
        if isinstance(rf, dict) and rf.get("formatType") == "LQ" and rf.get("size"):
            try:
                return int(int(rf["size"]) * 8 / 64000)
            except Exception:
                pass
            break
    return 0


def _song_from_item(t):
    if not isinstance(t, dict):
        return None
    cid = str(t.get("contentId") or "").strip()
    crid = str(t.get("copyrightId") or "").strip()
    sid = cid or str(t.get("songId") or t.get("id") or "").strip()
    title = str(t.get("songName") or t.get("name") or "").strip()
    if not sid or not title:
        return None
    if t.get("singers") and isinstance(t["singers"], list):
        artists = " / ".join((a.get("name") or "") for a in t["singers"] if isinstance(a, dict))
    elif t.get("artists") and isinstance(t["artists"], list):
        artists = " / ".join((a.get("name") or "") for a in t["artists"] if isinstance(a, dict))
    else:
        artists = str(t.get("singer") or "").replace("|", " / ")
    album = str(t.get("album") or "")
    if not album:
        albums = t.get("albums") or []
        if albums and isinstance(albums[0], dict):
            album = str(albums[0].get("name") or "")
    lrc = str(t.get("lyricUrl") or t.get("lrcUrl") or "")
    return song("migu", sid, title, artists, album, _parse_duration(t), _cover(t),
                extra={"contentId": cid or sid, "copyrightId": crid, "lyricUrl": lrc})


def search(keyword, limit=20, page=1):
    page = max(1, int(page))
    limit = min(max(1, int(limit)), 20)  # 接口单页上限 20
    sw = json.dumps({"song": 1, "album": 0, "singer": 0,
                     "tagSong": 1, "mvSong": 0, "bestShow": 1},
                    separators=(",", ":"))
    url = ("https://c.musicapp.migu.cn/v1.0/content/search_all.do"
           "?text=%s&pageNo=%d&pageSize=%d&isCopyright=1&sort=1&searchSwitch=%s"
           % (urllib.parse.quote(keyword), page, limit, urllib.parse.quote(sw)))
    j = http_get(url, headers=HEADERS)
    if j.get("code") != "000000":
        return {"songs": [], "error": "咪咕搜索返回异常: %s" % j.get("message")}
    song_data = j.get("songResultData") or {}
    out = []
    for t in song_data.get("result") or []:
        s = _song_from_item(t)
        if s:
            out.append(s)
    total = (song_data.get("totalCount") or song_data.get("totalRecord")
             or song_data.get("recordCount") or song_data.get("total") or None)
    total = int(total) if total else None
    has_more = (page * limit < total) if total else (len(out) >= limit)
    return {"songs": out, "page": page, "total": total, "page_size": limit, "has_more": has_more}


def _app_get_json(url, timeout=12):
    req = urllib.request.Request(url, headers={**APP_HEADERS, "User-Agent": UA})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read()
            if "gzip" in (resp.headers.get("Content-Encoding") or "").lower():
                raw = gzip.decompress(raw)
            return json.loads(raw.decode("utf-8", "replace"))
    except Exception:
        return {}


def _fetch_column_playlists(column_id):
    url = "%s/MIGUM2.0/v1.0/content/querycontentbyId.do?columnId=%s" % (_APP_BASE, urllib.parse.quote(str(column_id)))
    j = _app_get_json(url, timeout=12)
    contents = ((j.get("columnInfo") or {}).get("contents") or []) if isinstance(j, dict) else []
    out, seen = [], set()
    for it in contents:
        oi = it.get("objectInfo") if isinstance(it, dict) else None
        if not isinstance(oi, dict):
            continue
        pid = str(oi.get("musicListId") or "").strip()
        title = str(oi.get("title") or "").strip()
        if not pid or not title or pid in seen:
            continue
        seen.add(pid)
        op = oi.get("opNumItem") if isinstance(oi.get("opNumItem"), dict) else {}
        play_desc = str(op.get("playNumDesc") or "").strip()
        num = oi.get("musicNum")
        sub = (play_desc + "次播放") if play_desc and play_desc != "0" else (("%s 首" % num) if num else "咪咕歌单")
        out.append({
            "id": pid,
            "ref": pid,
            "title": title,
            "cover": _cover(oi),
            "sub": sub,
            "tag": "推荐歌单",
            "action": "playlist",
        })
    return out


def _fetch_charts():
    url = "%s/MIGUM3.0/v1.0/template/rank-list/release?templateVersion=9" % _APP_BASE
    j = _app_get_json(url, timeout=10)
    out, seen = [], set()

    def _walk(obj):
        if isinstance(obj, dict):
            dl = (obj.get("displayLogId") or {}).get("param") if isinstance(obj.get("displayLogId"), dict) else None
            if isinstance(dl, dict) and dl.get("rankId") and dl.get("rankName"):
                rid = str(dl["rankId"]).strip()
                rname = str(dl["rankName"]).strip()
                if rid and rid not in seen:
                    seen.add(rid)
                    cov = str(obj.get("imageUrl") or obj.get("imgUrl") or obj.get("picUrl") or "")
                    out.append({
                        "id": rid,
                        "topid": rid,
                        "title": rname,
                        "cover": cov,
                        "sub": "咪咕音乐 · 排行榜",
                        "tag": "排行榜",
                        "action": "toplist",
                    })
            for v in obj.values():
                _walk(v)
        elif isinstance(obj, list):
            for x in obj:
                _walk(x)

    if isinstance(j, dict) and j.get("code") == "000000":
        _walk(j.get("data"))
    if not out:
        for rid, rname, cov in _DEFAULT_CHARTS:
            out.append({
                "id": rid,
                "topid": rid,
                "title": rname,
                "cover": cov,
                "sub": "咪咕音乐 · 排行榜",
                "tag": "排行榜",
                "action": "toplist",
            })
    return out


def home(limit=30, nocache=False):
    """咪咕推荐首页: 快捷入口 + 推荐歌单 + 官方排行榜(均免登录)."""
    now = time.monotonic()
    with _HOME_CACHE_LOCK:
        pl_hit = _HOME_CACHE.get("playlists")
        ch_hit = _HOME_CACHE.get("charts")
    all_pls = pl_hit[1] if (pl_hit and pl_hit[0] > now and pl_hit[1]) else None
    charts = ch_hit[1] if (ch_hit and ch_hit[0] > now and ch_hit[1]) else None

    if all_pls is None or charts is None:
        with ThreadPoolExecutor(max_workers=2) as pool:
            f_pl = pool.submit(lambda: _fetch_column_playlists("15127315") or _fetch_column_playlists("15127272")) if all_pls is None else None
            f_ch = pool.submit(_fetch_charts) if charts is None else None
            if f_pl is not None:
                try:
                    all_pls = f_pl.result() or []
                except Exception:
                    all_pls = []
                if all_pls:
                    with _HOME_CACHE_LOCK:
                        _HOME_CACHE["playlists"] = (now + _HOME_TTL, all_pls)
            if f_ch is not None:
                try:
                    charts = f_ch.result() or []
                except Exception:
                    charts = []
                if charts:
                    with _HOME_CACHE_LOCK:
                        _HOME_CACHE["charts"] = (now + _HOME_TTL, charts)

    all_pls = all_pls or [
        {"id": pid, "ref": pid, "title": title, "cover": cov,
         "sub": "咪咕精选歌单", "tag": "推荐歌单", "action": "playlist"}
        for pid, title, cov in _DEFAULT_PLAYLISTS
    ]
    charts = charts or [
        {"id": rid, "topid": rid, "title": rname, "cover": cov,
         "sub": "咪咕音乐 · 排行榜", "tag": "排行榜", "action": "toplist"}
        for rid, rname, cov in _DEFAULT_CHARTS
    ]
    pl_count = min(max(6, int(limit or 12)), 18)
    if nocache and len(all_pls) > pl_count:
        playlists = random.sample(all_pls, pl_count)
    else:
        playlists = all_pls[:pl_count]

    def _pl_cov(i):
        if playlists:
            return playlists[i % len(playlists)].get("cover") or ""
        if charts:
            return charts[i % len(charts)].get("cover") or ""
        return ""

    quick = [
        {"title": "每日推荐", "sub": "咪咕尖叫热歌精选", "cover": _pl_cov(0), "tag": "每日更新",
         "action": "songs", "mode": "hot"},
        {"title": "新歌速递", "sub": "尖叫新歌实时榜", "cover": _pl_cov(1), "tag": "新歌",
         "action": "toplist", "topid": "27553319"},
        {"title": "尖叫热歌榜", "sub": "全站热门单曲",
         "cover": charts[0].get("cover") if charts else _pl_cov(2), "tag": "榜单",
         "action": "toplist", "topid": "27186466"},
        {"title": "精选歌单", "sub": playlists[0].get("title") if playlists else "编辑精选",
         "cover": _pl_cov(0), "tag": "歌单",
         "action": "playlist", "ref": playlists[0].get("ref") if playlists else ""},
        {"title": "华语经典", "sub": "热门怀旧金曲", "cover": _pl_cov(2), "tag": "精选",
         "action": "search", "keyword": "经典老歌"},
        {"title": "听·周杰伦", "sub": "咪咕高人气艺人", "cover": _pl_cov(3), "tag": "艺人",
         "action": "search", "keyword": "周杰伦"},
    ]
    return {
        "quick": quick,
        "playlists": playlists,
        "charts": charts,
        "activities": [],
        "songs": [],
        "source": "migu",
    }


def recommend(limit=30, mode=None, topid=None, albumid=None):
    """咪咕推荐 / 排行榜歌曲列表."""
    try:
        limit = max(1, min(int(limit or 30), 200))
    except (TypeError, ValueError):
        limit = 30
    cid = str(topid or "").strip()
    if not cid:
        cid = "27553319" if str(mode or "").strip().lower() == "new" else "27186466"
    url = "%s/MIGUM2.0/v1.0/content/querycontentbyId.do?columnId=%s" % (_APP_BASE, urllib.parse.quote(cid))
    try:
        j = _app_get_json(url, timeout=10)
    except Exception as e:
        return {"songs": [], "error": "获取咪咕推荐失败: %s" % e}
    ci = j.get("columnInfo") if isinstance(j, dict) else None
    contents = (ci or {}).get("contents") or []
    out, seen = [], set()
    for it in contents:
        oi = it.get("objectInfo") if isinstance(it, dict) else None
        s = _song_from_item(oi)
        if s and s["id"] not in seen:
            seen.add(s["id"])
            out.append(s)
            if len(out) >= limit:
                break
    return {"songs": out, "title": (ci or {}).get("columnTitle") or "咪咕推荐", "has_more": False}


def _extract_playlist_id(ref):
    s = str(ref or "").strip()
    if not s:
        return ""
    if s.isdigit():
        return s
    m = re.search(r"(?:playlist/|musicListId=|playListId=|id=)(\d{5,20})", s)
    if m:
        return m.group(1)
    m = re.search(r"(\d{6,20})", s)
    return m.group(1) if m else ""


def get_playlist(ref):
    """咪咕歌单歌曲列表: 支持直接传入歌单 ID 或分享链接."""
    pid = _extract_playlist_id(ref)
    if not pid:
        return {"songs": [], "error": "无效的咪咕歌单 ID"}
    out, seen = [], set()
    try:
        for page_no in (1, 2):
            url = ("%s/MIGUM3.0/v1.0/user/queryMusicListSongs.do"
                   "?musicListId=%s&pageNo=%d&pageSize=100"
                   % (_APP_BASE, urllib.parse.quote(pid), page_no))
            j = _app_get_json(url, timeout=10)
            if not isinstance(j, dict) or j.get("code") != "000000":
                if page_no == 1:
                    return {"songs": [], "error": "获取咪咕歌单失败: %s" % ((j or {}).get("info") or "接口异常")}
                break
            rows = j.get("list") or []
            for t in rows:
                s = _song_from_item(t)
                if s and s["id"] not in seen:
                    seen.add(s["id"])
                    out.append(s)
            total = int(j.get("totalCount") or 0)
            if len(rows) < 100 or (total and len(out) >= total):
                break
    except Exception as e:
        return {"songs": [], "error": "获取咪咕歌单失败: %s" % e}
    if not out:
        return {"songs": [], "error": "歌单为空或无权限"}
    return {"songs": out}


def get_stream(s, quality="exhigh"):
    extra = s.get("extra") or {}
    cid = extra.get("contentId") or s.get("id")
    crid = extra.get("copyrightId")
    if not cid or not crid:
        return {"error": "咪咕缺少播放参数"}
    q = str(quality or "exhigh").strip().lower()
    # 注意: 正确路径无 /v2.0 前缀; 响应为二进制密文
    url = ("https://c.musicapp.migu.cn/strategy/listen-url/h5/v2.4"
           "?contentId=%s&copyrightId=%s&resourceType=2&netType=01"
           "&toneFlag=PQ&scene=&lowerQualityContentId=%s" % (cid, crid, cid))
    hdr = dict(HEADERS)
    hdr.update({"birth": "h5page", "channel": "014X031", "subchannel": "014X031"})
    try:
        raw = http_get(url, headers=hdr, raw=True)
    except Exception as e:
        return {"error": "咪咕取播放地址失败: %s" % e}
    real = _decrypt_token(raw)
    if not real:
        return {"error": "咪咕该曲目无免费音源"}
    if q in ("standard", "higher"):
        return {"url": real, "headers": {"Referer": "https://y.migu.cn/"}, "quality": "standard"}
    # 极高/无损尝试升级到 320k(路径替换 + HEAD 探测), 失败保持 128k
    hq = _upgrade_quality(real)
    return {"url": hq or real, "headers": {"Referer": "https://y.migu.cn/"},
            "quality": "exhigh" if hq else "standard"}


def get_lyrics(s):
    """搜索接口返回的 lyricUrl 直接指向 LRC 文本文件."""
    extra = s.get("extra") or {}
    lu = extra.get("lyricUrl")
    if not lu:
        return {"error": "该曲目无歌词地址(请从搜索/歌单重新加入)"}
    try:
        raw = http_get(lu, headers={"Referer": "https://y.migu.cn/"}, raw=True)
        ly = raw.decode("utf-8", "replace") if isinstance(raw, bytes) else str(raw)
        if not ly.strip():
            return {"error": "暂无歌词"}
        return {"lyric": ly}
    except Exception as e:
        return {"error": "获取歌词失败: %s" % e}


# 固定密钥滚动异或(非 AES): plain[j] = (cipher[j] + seed - key[j % 32]) mod 256
_XOR_KEY = b"Jk8qzuePiJ1qE3mDYhLQ3T73DtDoAhLP"


def _decrypt_token(raw):
    """解密 listen-url 二进制响应 -> 播放 URL 字符串; 失败返回 None."""
    try:
        if len(raw) < 5 or raw[:3] != bytes.fromhex("abcd01"):
            return None
        seed = raw[3]
        out = bytearray((raw[i] + seed - _XOR_KEY[(i - 4) % len(_XOR_KEY)]) & 0xFF
                        for i in range(4, len(raw)))
        j = json.loads(out.decode("utf-8"))
        if j.get("code") != "000000":
            return None
        return ((j.get("data") or {}).get("url")) or None
    except Exception:
        return None


_TONE_PQ = urllib.parse.quote("标清高清/MP3_128_16_Stero")
_TONE_HQ = urllib.parse.quote("标清高清/MP3_320_16_Stero")


def _upgrade_quality(url128):
    """128k -> 320k: 替换 CDN 路径段, HEAD 探测可用才返回."""
    try:
        base = url128.split("?")[0]
        if _TONE_PQ not in base:
            return None
        hq = base.replace(_TONE_PQ, _TONE_HQ)
        req = urllib.request.Request(hq, method="HEAD",
                                     headers={"User-Agent": UA,
                                              "Referer": "https://y.migu.cn/"})
        with urllib.request.urlopen(req, timeout=8) as r:
            if r.status == 200:
                return hq
    except Exception:
        pass
    return None
