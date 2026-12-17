# -*- coding: utf-8 -*-
"""表情包"""
from sources.core.common import UA
from sources.core.common import http_get
import time
import urllib.request
from .client import _headers
from .constants import API, EMOTE_ID_RE, EMOTE_IMAGE


_emote_cache = (0, [])


def emote_image_url(value):
    if not isinstance(value, str) or len(value) > 300:
        return ""
    if value.startswith("//"):
        value = "https:" + value
    elif value.startswith("http://"):
        value = "https://" + value[7:]
    if not EMOTE_IMAGE.fullmatch(value) or set(urllib.parse.urlsplit(value).path.split("/")) & {".", ".."}:
        return ""
    return value


_emote_by_id = {}       # emote_id -> {"id": ..., "text": ..., "image": ...}
_emote_pkg_fetched = set()


def normalize_emote_id(value):
    raw = str(value or "").strip()
    if not raw or len(raw) > 40:
        return ""
    return raw if EMOTE_ID_RE.fullmatch(raw) else ""


def _register_emote_packages(packages):
    result = []
    for package in packages or []:
        pkg_id = int(package.get("id") or 0)
        items = []
        for item in package.get("emote") or []:
            image = emote_image_url(item.get("url"))
            if not image:
                continue
            em_id = int(item.get("id") or 0)
            p_id = int(item.get("package_id") or pkg_id or 0)
            eid = ("bili:%d:%d" % (p_id, em_id)) if (p_id > 0 and em_id > 0) else (("bili:%d" % em_id) if em_id > 0 else "")
            entry = {"text": str(item.get("text") or "表情")[:80], "image": image}
            if eid:
                entry["id"] = eid
                _emote_by_id[eid] = entry
                if em_id > 0:
                    _emote_by_id.setdefault("bili:%d" % em_id, entry)
            items.append(entry)
        if items:
            result.append({"id": pkg_id, "name": str(package.get("text") or "表情包")[:40], "items": items})
    return result


def emote_packages():
    global _emote_cache
    expires, cached = _emote_cache
    if time.monotonic() < expires:
        return {"packages": cached}
    headers = _headers()
    panel = http_get(API + "/x/emote/user/panel?business=reply", headers=headers, timeout=5, attempts=1)
    packages = (panel.get("data") or {}).get("packages") if isinstance(panel, dict) else None
    if not packages:
        public = http_get(API + "/x/emote/package?business=reply&ids=1,2,3,5,6,7,8,9,10,11,12",
                          headers={"User-Agent": UA, "Referer": "https://www.bilibili.com/"},
                          timeout=5, attempts=1)
        packages = (public.get("data") or {}).get("packages") if isinstance(public, dict) else None
    if not packages:
        return {"error": "暂时无法读取哔哩哔哩表情包"}
    result = _register_emote_packages(packages)
    if not result:
        return {"error": "哔哩哔哩没有返回可用的图片表情"}
    _emote_cache = (time.monotonic() + 900, result)
    return {"packages": result}


def resolve_emotes(ids):
    """按资源 ID 列表(bili:<pkg_id>:<emote_id>)解析对应的表情图片地址(带缓存与按需回源)."""
    clean = []
    seen = set()
    for raw in (ids or []):
        eid = normalize_emote_id(raw)
        if eid and eid not in seen:
            seen.add(eid)
            clean.append(eid)
        if len(clean) >= 100:
            break
    if not clean:
        return {"emotes": {}}
    if not _emote_by_id:
        try:
            emote_packages()
        except Exception:
            pass
    missing_pkgs = []
    for eid in clean:
        if eid in _emote_by_id:
            continue
        m = EMOTE_ID_RE.fullmatch(eid)
        if m and m.group(2):
            pkg_id = m.group(1)
            if pkg_id not in _emote_pkg_fetched and pkg_id not in missing_pkgs:
                missing_pkgs.append(pkg_id)
    if missing_pkgs:
        batch = missing_pkgs[:20]
        for pid in batch:
            _emote_pkg_fetched.add(pid)
        try:
            j = http_get(
                API + "/x/emote/package?business=reply&ids=" + ",".join(batch),
                headers={"User-Agent": UA, "Referer": "https://www.bilibili.com/"},
                timeout=5, attempts=1,
            )
            pkgs = (j.get("data") or {}).get("packages") if isinstance(j, dict) else None
            if pkgs:
                _register_emote_packages(pkgs)
        except Exception:
            pass
    out = {}
    for eid in clean:
        hit = _emote_by_id.get(eid)
        if hit:
            out[eid] = hit
    return {"emotes": out}
