# -*- coding: utf-8 -*-
"""请求参数与设置项的校验、归一化."""
import os
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from sources.update import updater
from sources.routes._core import S


def _is_number(v):
    """int/float 且排除 bool(Python 里 isinstance(True, int) 为 True)."""
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def _validate_queue(obj):
    """校验 POST /api/queue 请求体. 合法返回 None, 非法返回 "<字段>:<原因码>".
    只做校验、不改数据; 未知字段(如 vip)原样保留, 不做白名单裁剪."""
    songs = obj.get("songs")
    if not isinstance(songs, list):
        return "songs:songs_not_array"
    if len(songs) > S._MAX_QUEUE_SONGS:
        return "songs:songs_too_many"
    for i, s in enumerate(songs):
        if not isinstance(s, dict):
            return "song[%d]:song_not_object" % i
        src = s.get("source")
        if not isinstance(src, str) or src not in S._QUEUE_SOURCES:
            return "song[%d].source:song_source" % i
        sid = s.get("id")
        if isinstance(sid, bool) or not isinstance(sid, (str, int)):
            return "song[%d].id:song_id" % i
        sid = str(sid)
        if not sid or len(sid) > S._MAX_SONG_ID_LEN:
            return "song[%d].id:song_id" % i
        if "extra" in s and s["extra"] is not None:
            ex = s["extra"]
            if isinstance(ex, bool) or not isinstance(ex, dict):
                return "song[%d].extra:song_extra" % i
        for k in ("title", "artist", "cover"):
            if k in s and not isinstance(s[k], str):
                return "song[%d].%s:song_field_type" % (i, k)
        if "duration" in s:
            d = s["duration"]
            if not _is_number(d) or d < 0:
                return "song[%d].duration:song_field_type" % i
        if "file" in s:
            f = s["file"]
            if not isinstance(f, str):
                return "song[%d].file:song_field_type" % i
            # 与 _local_file 的 basename 口径一致, 拒绝路径穿越
            if os.path.basename(f) != f:
                return "song[%d].file:song_file_path" % i
    idx = obj.get("index", -1)
    if isinstance(idx, bool) or not isinstance(idx, int):
        return "index:index_type"
    if not songs:
        if idx != -1:
            return "index:index_on_empty_queue" if idx > -1 else "index:index_range"
    if idx < -1 or idx > len(songs) - 1:
        return "index:index_range"
    return None


def _validate_proxy(v):
    """代理配置: 只接受 http/https 代理地址(本机回环不受代理影响)."""
    if not isinstance(v, dict):
        return "proxy:proxy_shape"
    if v.get("mode") not in ("system", "none", "custom"):
        return "proxy:proxy_mode"
    for key in ("http", "https"):
        s = v.get(key, "")
        if s is None:
            s = ""
        if not isinstance(s, str) or len(s) > 300:
            return "proxy:%s_length" % key
        s = s.strip()
        if s:
            u = urllib.parse.urlparse(s)
            if u.scheme not in ("http", "https") or not u.hostname or " " in s:
                return "proxy:%s_url" % key
    if v.get("mode") == "custom" and not (v.get("http") or "").strip():
        return "proxy:proxy_missing"
    return None


def _normalize_proxy_out(v):
    if not isinstance(v, dict):
        return {"mode": "system", "http": "", "https": ""}
    mode = v.get("mode") if v.get("mode") in ("system", "none", "custom") else "system"
    return {
        "mode": mode,
        "http": str(v.get("http") or "").strip(),
        "https": str(v.get("https") or "").strip(),
    }


def _proxy_error_text(err):
    mapping = {
        "proxy:proxy_missing": "自定义代理须填写 HTTP 代理地址",
        "proxy:http_url": "HTTP 代理地址格式无效（例：http://127.0.0.1:7890）",
        "proxy:https_url": "HTTPS 代理地址格式无效（例：http://127.0.0.1:7890）",
        "proxy:http_length": "HTTP 代理地址过长",
        "proxy:https_length": "HTTPS 代理地址过长",
        "proxy:proxy_mode": "代理模式无效",
    }
    return mapping.get(err, "代理配置无效: " + str(err))


def _validate_github_accel(v):
    """GitHub 加速配置: mode ∈ {auto, cn, direct, custom}, 可选自定义加速前缀."""
    if not isinstance(v, dict):
        return "githubAccel:shape"
    mode = v.get("mode")
    if mode not in updater.GITHUB_ACCEL_MODES:
        return "githubAccel:mode"
    s = v.get("mirror", "")
    if s is None:
        s = ""
    if not isinstance(s, str) or len(s) > 300:
        return "githubAccel:mirror_length"
    s = s.strip()
    if s:
        u = urllib.parse.urlparse(s if "://" in s else ("https://" + s))
        if u.scheme not in ("http", "https") or not u.hostname or " " in s:
            return "githubAccel:mirror_url"
    if mode == "custom" and not s:
        return "githubAccel:mirror_missing"
    return None


def _normalize_github_accel_out(v):
    return updater.normalize_github_accel(v)


def _github_accel_error_text(err):
    mapping = {
        "githubAccel:mirror_missing": "自定义 GitHub 加速须填写加速地址前缀",
        "githubAccel:mirror_url": "GitHub 加速地址格式无效（例：https://gh-proxy.org/）",
        "githubAccel:mirror_length": "GitHub 加速地址过长",
        "githubAccel:mode": "GitHub 加速模式无效",
    }
    return mapping.get(err, "GitHub 加速配置无效: " + str(err))


def _validate_font(v):
    if not isinstance(v, dict):
        return "font:font_shape"
    for key in ("ui_family", "lyrics_family"):
        s = v.get(key)
        if not isinstance(s, str) or not s.strip() or len(s.strip()) > 60:
            return "font:%s_length" % key
        if any(c in s for c in "\"'{};<>\\\n\r"):
            return "font:%s_chars" % key
        if key == "lyrics_family" and len(s.strip()) >= 32:  # LOGFONT.lfFaceName
            return "font:%s_length" % key
    scale = v.get("ui_scale")
    if not _is_number(scale) or not 0.8 <= scale <= 1.5:
        return "font:ui_scale_range"
    size = v.get("lyrics_size")
    if isinstance(size, bool) or not isinstance(size, int) or not 16 <= size <= 72:
        return "font:lyrics_size_range"
    return None


def _validate_skin(v):
    """校验皮肤元数据；媒体本体通过 /api/skin 原始二进制接口上传。"""
    if not isinstance(v, dict):
        return "skin:skin_shape"
    if "enabled" in v and not isinstance(v.get("enabled"), bool):
        return "skin:skin_enabled"
    typ = v.get("type", "")
    if typ not in ("", "image", "video"):
        return "skin:skin_type"
    fit = v.get("fit", "cover")
    if fit not in ("fill", "contain", "cover"):
        return "skin:skin_fit"
    name = v.get("name", "")
    if not isinstance(name, str) or len(name) > 180:
        return "skin:skin_name"
    data = v.get("data", "")
    if not isinstance(data, str) or len(data) > 512:
        # 旧版 Data URL 仍允许在 16MB JSON 上限内使用，避免拒绝升级前的设置。
        if not (isinstance(data, str) and len(data) <= 16 * 1024 * 1024):
            return "skin:skin_data"
    if data:
        if data.startswith("/skin"):
            parsed = None
            try:
                parsed = urllib.parse.urlparse(data)
                stored = (urllib.parse.parse_qs(parsed.query).get("name") or [""])[0]
            except Exception:
                stored = ""
            if (not parsed or parsed.scheme or parsed.netloc or parsed.fragment or
                    parsed.path != "/skin" or
                    not stored or
                    os.path.basename(stored) != stored):
                return "skin:skin_path"
        elif not re.match(r"^data:(?:image|video)/[a-z0-9.+-]+(?:;[^,]*)?,", data, re.I):
            return "skin:skin_data"
    url = v.get("url", "")
    if not isinstance(url, str) or len(url) > 512:
        return "skin:skin_url"
    if url:
        try:
            parsed_url = urllib.parse.urlparse(url)
            stored = (urllib.parse.parse_qs(parsed_url.query).get("name") or [""])[0]
        except Exception:
            stored = ""
            parsed_url = None
        if (not parsed_url or parsed_url.scheme or parsed_url.netloc or
                parsed_url.fragment or
                parsed_url.path != "/skin" or
                os.path.basename(stored) != stored or not stored):
            return "skin:skin_url"
    size = v.get("size", 0)
    if isinstance(size, bool) or not isinstance(size, (int, float)) or size < 0 or size > S.SKIN_MAX:
        return "skin:skin_size"
    return None


def _normalize_appearance(v):
    """已移除黑色胶囊玻璃(capsule)及独立白色玻璃(glass-light); 历史配置自动迁移."""
    if v == "glass-light":
        return "capsule-light"
    return v if v in S._APPEARANCE_STYLES else "classic"


def _normalize_audio_quality(v):
    s = str(v or "").strip().lower()
    return s if s in S._AUDIO_QUALITIES else "exhigh"


def _validate_window_size(ws):
    if not isinstance(ws, dict):
        return "windowSize:invalid_type"
    if "preset" in ws:
        preset = ws["preset"]
        if not isinstance(preset, str) or preset not in S._WINDOW_SIZE_PRESETS:
            return "windowSize:invalid_preset"
    if "width" in ws:
        w = ws["width"]
        if isinstance(w, bool) or not isinstance(w, int) or not (S._WINDOW_MIN_W <= w <= S._WINDOW_MAX_W):
            return "windowSize:invalid_width"
    if "height" in ws:
        h = ws["height"]
        if isinstance(h, bool) or not isinstance(h, int) or not (S._WINDOW_MIN_H <= h <= S._WINDOW_MAX_H):
            return "windowSize:invalid_height"
    return None


def _validate_settings(obj):
    """校验 POST /api/settings 请求体(JSON 对象已由 _json_body 保证).
    合法返回 None, 非法返回 "<字段>:<原因码>"; 未知字段原样保留."""
    if "proxy" in obj:
        err = _validate_proxy(obj["proxy"])
        if err:
            return err
    if "githubAccel" in obj:
        err = _validate_github_accel(obj["githubAccel"])
        if err:
            return err
    if "font" in obj:
        err = _validate_font(obj["font"])
        if err:
            return err
    if "skin" in obj:
        err = _validate_skin(obj["skin"])
        if err:
            return err
    if "appearance" in obj and obj["appearance"] not in S._APPEARANCE_STYLES and obj["appearance"] not in ("capsule", "glass-light"):
        return "appearance:invalid_style"
    if "windowSize" in obj:
        err = _validate_window_size(obj["windowSize"])
        if err:
            return err
    if "audioQuality" in obj and str(obj["audioQuality"] or "").strip().lower() not in S._AUDIO_QUALITIES:
        return "audioQuality:invalid_value"
    if "biliAnonymous" in obj and not isinstance(obj["biliAnonymous"], bool):
        return "biliAnonymous:invalid_type"
    if "biliFeedCols" in obj:
        cols = obj["biliFeedCols"]
        if isinstance(cols, bool) or not isinstance(cols, int) or cols not in (1, 2, 3, 4, 5):
            return "biliFeedCols:invalid_value"
    if "volume" in obj:
        v = obj["volume"]
        if not _is_number(v):
            return "volume:volume_type"
        if not 0 <= v <= 1:
            return "volume:volume_range"
    if "rate" in obj:
        v = obj["rate"]
        if not _is_number(v):
            return "rate:rate_type"
        if not 0.5 <= v <= 2:
            return "rate:rate_range"
    if "qn" in obj:
        v = obj["qn"]
        if isinstance(v, bool) or not isinstance(v, int):
            return "qn:qn_type"
        if v < 16:
            return "qn:qn_range"
    if "pos" in obj and obj["pos"] is not None:
        p = obj["pos"]
        if not isinstance(p, dict):
            return "pos:pos_shape"
        if "key" in p:
            k = p["key"]
            if not isinstance(k, str) or not k:
                return "pos:pos_key"
        if "time" in p:
            t = p["time"]
            if not _is_number(t) or t < 0:
                return "pos:pos_time"
    return None


def _validate_pl_name(raw):
    """歌单名: 非 str(且非 None) = 类型违规(HTTP 400); str 但空白 = 既有业务错误(200), 保持不变.
    返回 (name, http_status, error); http_status 为 None 表示合法."""
    if raw is None:
        return "", None, None
    if not isinstance(raw, str):
        return None, 400, "name:name_type"
    name = raw.strip()
    if not name:
        return "", None, None
    if len(name) > S._MAX_PL_NAME_LEN:
        return None, 400, "name:name_type"
    return name, None, None


def _pl_id_ok(raw):
    """歌单 id: 缺失保持既有语义(查不到歌单), 传了非 str 则类型违规."""
    return raw is None or isinstance(raw, str)


def _validate_icon(raw):
    """seticon 的 icon: 缺失/None 视为清空; 非空必须是 http:/https:/data:image/ 开头."""
    if raw is None:
        return "", None, None
    if not isinstance(raw, str):
        return None, 400, "icon:icon_type"
    if raw and not raw.startswith(("http:", "https:", "data:image/")):
        return None, 400, "icon:icon_type"
    return raw, None, None


def _sanitize_search_history(items):
    if not isinstance(items, list):
        return []
    out, seen = [], set()
    for it in items:
        if not isinstance(it, dict):
            continue
        kw = str(it.get("kw") or "").strip()[:120]
        if not kw:
            continue
        src = str(it.get("source") or "").strip().lower()
        if src and src not in S._QUEUE_SOURCES:
            src = ""
        key = (kw, src)
        if key in seen:
            continue
        seen.add(key)
        ts = it.get("ts")
        ts = int(ts) if isinstance(ts, (int, float)) and not isinstance(ts, bool) else int(time.time() * 1000)
        out.append({"kw": kw, "source": src, "ts": ts})
        if len(out) >= S._MAX_SEARCH_HISTORY:
            break
    return out
