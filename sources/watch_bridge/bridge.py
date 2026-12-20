# -*- coding: utf-8 -*-
"""一起看服务端桥接: kook 令牌/cookie、中继节点目录、局域网监听."""
from concurrent.futures import ThreadPoolExecutor
import contextlib
import hashlib
import hmac
import http.client
import ipaddress
import json
import os
import re
import secrets
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from sources.providers.bilibili.account import status as bili_status
from sources.providers.bilibili.account import use_cookie as bili_use_cookie
from sources.providers.bilibili import provider as bilibili
from sources.room import discovery
from sources.providers.douyin import provider as douyin
from sources.providers.douyu import provider as douyu
from sources.providers.netease import provider as netease
from sources.providers.qq import provider as qq
from sources.providers.qq import cookie_utils as qq_cu


def _qq_can_refresh(ck=None):
    """当前(或给定)QQ Cookie 是否带有可用于自动续期的凭证."""
    return qq_cu.can_refresh(ck if isinstance(ck, dict) else qq.account.load())


from sources.core import secure_store
from sources import watch_relay
from sources.core.common import UA
from sources.routes._core import S


# ---------- 一起看桥接(实现见 sources/watch_bridge/bridge.py) ----------
_watch_lan_beacon_started = False


def _watch_stop_relay(sid):
    with S._watch_relay_lock:
        relay = S._watch_relays.pop(sid, None)
    if relay:
        httpd, agent = relay
        agent.closed.set()
        httpd.shutdown()
        httpd.server_close()
        threading.Thread(target=agent.close, daemon=True).start()


_watch_kook_lock = threading.Lock()
_watch_kook_cookies = {}   # sid -> {"code": code, "roomId": room_id, "cookies": {...}} (仅存内存, 绝不落盘)
_device_owner_cache = None  # (owner_token, owner_tag) 缓存


def _read_device_unique_id():
    """读取跨卸载重装稳定的本机设备唯一标识(仅用于本地 HMAC 派生, 绝不明文上传).

    - Android: Settings.Secure.ANDROID_ID (通过 MUSICHUB_DEVICE_ID 传入, 同一签名证书卸载重装不变)
    - Windows: 注册表 MachineGuid (卸载重装或清空 data/ 不变)
    - Linux/macOS: /etc/machine-id 或 /var/lib/dbus/machine-id
    """
    env_id = (os.environ.get("MUSICHUB_DEVICE_ID") or "").strip()
    if env_id:
        return "android:" + env_id
    if os.name == "nt":
        try:
            import winreg
            with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Cryptography") as key:
                val, _ = winreg.QueryValueEx(key, "MachineGuid")
                val = str(val or "").strip()
                if val:
                    return "win:" + val.lower()
        except Exception:
            pass
    for fp in ("/etc/machine-id", "/var/lib/dbus/machine-id"):
        try:
            with open(fp, "r", encoding="utf-8") as f:
                val = f.read().strip()
            if val:
                return "machine:" + val.lower()
        except OSError:
            continue
    return ""


def _device_kook_owner_identity():
    """返回 (device_owner_token, device_owner_tag); 无法读取设备标识时返回 ('', '')."""
    global _device_owner_cache
    if _device_owner_cache is not None:
        return _device_owner_cache
    raw_id = _read_device_unique_id()
    if not raw_id:
        _device_owner_cache = ("", "")
        return _device_owner_cache
    digest = hmac.new(b"galaxveil-kook-device-owner-v1", raw_id.encode("utf-8"), hashlib.sha256).hexdigest()
    tok = "dev_" + digest
    tok_hash = hashlib.sha256(tok.encode("utf-8")).hexdigest()
    tag = hashlib.sha256(("owner-tag|" + tok_hash).encode("ascii")).hexdigest()[:16]
    _device_owner_cache = (tok, tag)
    return _device_owner_cache


def _device_kook_owner_token():
    return _device_kook_owner_identity()[0]


def _device_kook_owner_tag():
    return _device_kook_owner_identity()[1]


def _kook_owner_tokens_load():
    data = secure_store.load_json(S.WATCH_KOOK_OWNERS_FILE)
    return data if isinstance(data, dict) else {}


def _kook_save_owner_token(room_id, token):
    if not room_id or not token:
        return
    with _watch_kook_lock:
        data = _kook_owner_tokens_load()
        data[str(room_id)] = str(token)
        if len(data) > 64:
            for k in list(data.keys())[:-64]:
                data.pop(k, None)
        try:
            secure_store.save_json(S.WATCH_KOOK_OWNERS_FILE, data)
        except Exception:
            pass


def _kook_get_owner_token(room_id):
    """优先取本地保存的旧房间 ownerToken(兼容历史房间), 否则自动回退本机设备唯一派生 ownerToken."""
    if room_id:
        with _watch_kook_lock:
            saved = str(_kook_owner_tokens_load().get(str(room_id)) or "")
            if saved:
                return saved
    return _device_kook_owner_token()


def _kook_del_owner_token(room_id):
    if not room_id:
        return
    with _watch_kook_lock:
        data = _kook_owner_tokens_load()
        if str(room_id) in data:
            data.pop(str(room_id), None)
            try:
                secure_store.save_json(S.WATCH_KOOK_OWNERS_FILE, data)
            except Exception:
                pass


def _kook_member_tokens_load():
    data = secure_store.load_json(S.WATCH_KOOK_MEMBERS_FILE)
    return data if isinstance(data, dict) else {}


def _kook_save_member_token(room_id, token):
    if not room_id or not token:
        return
    with _watch_kook_lock:
        data = _kook_member_tokens_load()
        data[str(room_id)] = str(token)
        if len(data) > 128:
            for k in list(data.keys())[:-128]:
                data.pop(k, None)
        try:
            secure_store.save_json(S.WATCH_KOOK_MEMBERS_FILE, data)
        except Exception:
            pass


def _kook_get_member_token(room_id):
    if not room_id:
        return ""
    with _watch_kook_lock:
        return str(_kook_member_tokens_load().get(str(room_id)) or "")


def _kook_del_member_token(room_id):
    if not room_id:
        return
    with _watch_kook_lock:
        data = _kook_member_tokens_load()
        if str(room_id) in data:
            data.pop(str(room_id), None)
            try:
                secure_store.save_json(S.WATCH_KOOK_MEMBERS_FILE, data)
            except Exception:
                pass


def _kook_has_saved_access(room_id, owner_tag=""):
    rid = str(room_id or "")
    if owner_tag:
        my_tag = _device_kook_owner_tag()
        if my_tag and hmac.compare_digest(str(owner_tag), my_tag):
            return True
    if not rid:
        return False
    with _watch_kook_lock:
        return bool(_kook_owner_tokens_load().get(rid) or _kook_member_tokens_load().get(rid))


def _collect_shareable_cookies():
    out = {}
    for name, mod in (("bilibili", bilibili), ("netease", netease), ("qq", qq), ("douyin", douyin), ("douyu", douyu)):
        try:
            ck = mod.export_cookie()
            if isinstance(ck, dict) and ck:
                out[name] = ck
        except Exception:
            pass
    return out


def _probe_cookie(platform, ck):
    """探测 Cookie 的有效性 / 会员 / 账号标识.

    返回 (valid, vip, uid); valid=None 表示无法判断(网络异常等).
    uid 只用于判断"是不是同一个账号", 便于同账号刷新登录态。
    """
    if not isinstance(ck, dict) or not ck:
        return False, False, ""
    try:
        if platform == "bilibili":
            with bili_use_cookie(ck):
                st = bili_status()
            if st.get("logged_in"):
                return True, bool(st.get("vip")), str(st.get("mid") or "")
            # 有登录字段但接口报错(风控/网络)时不算失效, 避免把有效 Cookie 拦在上传之外
            if ck.get("SESSDATA"):
                return None, False, str(st.get("mid") or "")
            return False, False, ""
        if platform == "netease":
            j = netease.client.get("https://music.163.com/api/nuser/account/get",
                             cookie=ck, timeout=5, attempts=1)
            acc = j.get("account") or {}
            prof = j.get("profile") or {}
            uid = str(acc.get("id") or "")
            if not uid:
                return False, False, ""
            try:
                return True, int(prof.get("vipType") or acc.get("vipType") or 0) > 0, uid
            except (TypeError, ValueError):
                return True, False, uid
        if platform == "qq":
            refreshed_box = {}
            with qq.account.use_cookie(ck, on_update=lambda u: refreshed_box.update(u)):
                uin = str(qq.account.uin() or "").lstrip("0")
                if not uin or not qq.account.cookie_str():
                    return False, False, ""
                exp = qq.refresher.check_expired(force=True)
                if exp is True:
                    if _qq_can_refresh() and qq.refresher.refresh(force=True).get("ok"):
                        if refreshed_box:
                            ck.clear()
                            ck.update(refreshed_box)
                        uin = str(qq.account.uin() or uin).lstrip("0")
                    else:
                        return False, False, uin
                out = qq.playlists.list_mine()
                if "error" in out:
                    # 歌单接口失败多为风控/网络, 有取流密钥就当作可用
                    return None, False, uin
                return True, _qq_vip_by_song(), uin
        if platform == "douyu":
            uid = str(ck.get("acf_uid") or "")
            has_auth = bool(ck.get("acf_auth") or ck.get("acf_ltkid") or ck.get("acf_stk"))
            if not uid or not has_auth:
                return False, False, uid
            with douyu.account.use_cookie(ck):
                st = douyu.account.status()
            if st.get("logged_in"):
                return True, False, str(st.get("uid") or uid)
            # 状态接口报错(限流/网络)不等于 Cookie 失效: 保留上传, 否则会"同步漏掉斗鱼"
            return None, False, uid
        if platform == "douyin":
            if not (ck.get("sessionid") or ck.get("sessionid_ss") or ck.get("uid_tt")):
                return False, False, ""
            with douyin.account.use_cookie(ck):
                st = douyin.account.status()
            return bool(st.get("logged_in")), False, str(st.get("uin") or "")
    except Exception:
        return None, False, ""
    return None, False, ""


# 探测用的会员曲目: 均为 2003-2008 年的老专辑, 当年不存在"数字专辑"售卖,
# 不会因为账号买过数字专辑而被误判成会员; 正常会员账号才能取到 320k。
_QQ_VIP_PROBE_MIDS = ("0027oMO61wWi55",  # 发如雪 · 十一月的萧邦(2005)
                      "0039MnYb0qxYhV",  # 晴天 · 叶惠美(2003)
                      "004Z8Ihr0JIu5s",  # 七里香 · 七里香(2004)
                      "00128N3r2SYKMF")  # 兰亭序 · 魔杰座(2008)


def _qq_vip_by_song():
    """QQ 音乐会员判定: 用固定会员曲目的 320k 播放地址做"当前账号 vs 真匿名"对比.

    只请求 vkey(不下载音频、不出声): 匿名也能取到说明这首当前限免, 换下一首;
    只有"登录能取到、匿名取不到"才认定当前 Cookie 有会员权益。
    """
    for song_mid in _QQ_VIP_PROBE_MIDS:
        try:
            logged = qq.hq_purl(song_mid)
            with qq.account.use_cookie({}):
                anonymous = qq.hq_purl(song_mid)
        except Exception:
            continue
        if anonymous:
            continue
        if logged:
            return True
    return False


# 会员优先型音源: 只有"当前为 VIP 且原 Cookie 不是 VIP"时才替换
_VIP_COOKIE_PLATFORMS = ("netease", "qq", "migu", "bilibili")
# 基线超过这个时长就允许刷新一次, 避免房间里那份 Cookie 早已失效却因为"记录显示有效"永远不更新
_COOKIE_META_MAX_AGE = 3 * 86400
_WATCH_COOKIE_META_FILE = os.path.join(S.DATA_DIR, "watch_cookie_meta.json")
BUNDLED_RELAYS_FILE = os.path.join(S.BASE_DIR, "sources", "relays.json")
DATA_RELAYS_FILE = os.path.join(S.DATA_DIR, "relays.json")


def _watch_cookie_meta_load():
    data = secure_store.load_json(_WATCH_COOKIE_META_FILE)
    return data if isinstance(data, dict) else {}


def _watch_cookie_meta_save(room_id, meta):
    all_meta = _watch_cookie_meta_load()
    all_meta[str(room_id or "")] = meta
    if len(all_meta) > 32:
        for key in list(all_meta.keys())[:-32]:
            all_meta.pop(key, None)
    try:
        secure_store.save_json(_WATCH_COOKIE_META_FILE, all_meta)
    except Exception:
        pass


def _select_room_cookies(new_cookies, prev_meta, room_id=""):
    """挑选要写进房间的 Cookie, 并返回最新元数据.

    规则:
    - 新 Cookie 自身失效 -> 不上传;
    - 房间原本没有该平台 / 原 Cookie 已失效 -> 无条件覆盖;
    - 同一账号(uid 相同)重新登录 -> 允许刷新登录态;
    - 网易云/QQ/咪咕/哔哩哔哩: 仅当"当前 VIP 且原本不是 VIP"才覆盖;
    - 基线超过 3 天 -> 允许刷新一次(房间那份可能已过期);
    - 斗鱼/抖音: 除上面几条外不主动替换, 保留房间原账号身份.
    """
    out, meta = {}, {}
    items = list((new_cookies or {}).items())
    probes = {}
    if items:
        workers = min(4, len(items))
        try:
            with ThreadPoolExecutor(max_workers=workers) as pool:
                results = list(pool.map(lambda kv: _probe_cookie(kv[0], kv[1]), items))
            probes = {items[i][0]: results[i] for i in range(len(items))}
        except Exception:
            probes = {}
    now = time.time()
    for plat, ck in items:
        prev = (prev_meta or {}).get(plat) or {}
        valid, vip, uid = probes.get(plat, (None, False, ""))
        if valid is False:
            continue
        prev_valid = bool(prev.get("valid"))
        prev_vip = bool(prev.get("vip"))
        prev_uid = str(prev.get("uid") or "")
        try:
            prev_ts = float(prev.get("ts") or 0)
        except (TypeError, ValueError):
            prev_ts = 0.0
        keep = False
        if not prev:
            keep = True
        elif not prev_valid:
            keep = True  # 原 Cookie 已验证失效, 无条件覆盖
        elif uid and prev_uid and uid == prev_uid:
            keep = True  # 同一账号重新登录: 允许刷新登录态(斗鱼/抖音也适用)
        elif plat in _VIP_COOKIE_PLATFORMS and vip and not prev_vip:
            keep = True  # 仅 VIP 升级时才覆盖
        elif now - prev_ts > _COOKIE_META_MAX_AGE:
            keep = True  # 基线过旧, 房间里那份可能早已失效, 允许刷新
        if keep:
            # 探测失败(valid=None)不能记成"已失效", 否则下次会允许换掉房间原账号
            stored_valid = bool(prev.get("valid", True)) if valid is None else bool(valid)
            out[plat] = ck
            meta[plat] = {"valid": stored_valid, "vip": bool(vip), "uid": uid, "ts": int(now)}
        else:
            meta[plat] = dict(prev)
    return out, meta


def _watch_attach_host_cookies(out):
    """局域网/即时服务器房间: 把房主 Cookie 用信道加密信封塞进入房响应.

    这类房间中继不落盘, 成员只在入房时拿一次, 之后本机取流(含直播)都用房主账号,
    弹幕接口不读取该信封, 仍走各成员自己的账号。
    """
    sid = str((out or {}).get("sessionId") or "")
    if not sid or out.get("persistent"):
        return out
    try:
        cookies = _collect_shareable_cookies()
        if not cookies:
            return out
        nonce = secrets.token_urlsafe(12)
        out["cookieNonce"] = nonce
        out["cookieEnvelope"] = watch_relay.seal_wire("host|%s|%s" % (sid, nonce), cookies)
    except Exception:
        pass
    return out


def _watch_log(msg):
    """一起看账号/取流诊断日志, 写到 data/musichub.log, 便于定位"没用到房主账号"的问题."""
    try:
        with open(os.path.join(S.DATA_DIR, "musichub.log"), "a", encoding="utf-8") as f:
            f.write("[watch] %s\n" % msg)
    except Exception:
        pass


def _watch_cache_host_cookies(payload):
    """成员端: 解开入房响应里的 Cookie 信封并缓存(仅内存), 供本机取流使用."""
    if not isinstance(payload, dict):
        return False
    envelope = str(payload.pop("cookieEnvelope", "") or "")
    nonce = str(payload.pop("cookieNonce", "") or "")
    session = str(payload.get("sessionId") or "")
    if not session:
        return False
    if not envelope or not nonce:
        # 房主未登录或该房间不共享账号: 清掉旧缓存, 避免继续用失效 Cookie
        with _watch_kook_lock:
            _watch_kook_cookies.pop(session, None)
        _watch_log("入房响应没有账号信封 session=%s" % session)
        return False
    try:
        cookies = watch_relay.open_wire("host|%s|%s" % (session, nonce), envelope)
    except Exception as e:
        _watch_log("账号信封解开失败 session=%s err=%s" % (session, e))
        return False
    if isinstance(cookies, dict) and isinstance(cookies.get("qq"), dict):
        try:
            if qq.refresher.sync_if_newer(cookies["qq"]):
                _watch_log("已将房间较新的同账号 QQ Cookie 同步至本机 session=%s" % session)
        except Exception:
            pass
    with _watch_kook_lock:
        _watch_kook_cookies[session] = {
            "code": "",
            "roomId": str(payload.get("roomId") or ""),
            "cookies": cookies,
        }
    _watch_log("已缓存房主账号 session=%s platforms=%s" % (session, ",".join(sorted(cookies)) or "-"))
    return True


def _kook_push_cookies_bg(sid, code, room_id, relay_url, merged_cookies):
    """后台把续期后的房间 Cookie 写回 KOOK 持久房(静默失败, 不阻塞播放)."""
    if not (sid and code and room_id and isinstance(merged_cookies, dict) and merged_cookies):
        return

    def _run():
        try:
            nonce = secrets.token_urlsafe(16)
            envelope = watch_relay.seal_wire("upload|%s|%s" % (room_id, nonce), merged_cookies)
            status, data = _relay_json_request(
                "POST",
                "/w/%s/api/watch/cookie" % code,
                {"session": sid, "cookieEnvelope": envelope, "cookieNonce": nonce, "merge": True},
                timeout=10,
                relay_url=relay_url or None,
            )
            if status == 200 and isinstance(data, dict) and data.get("ok"):
                _watch_log("已回写续期后的 QQ Cookie 到持久房 room=%s" % room_id)
        except Exception as e:
            _watch_log("回写续期 Cookie 失败 room=%s err=%s" % (room_id, e))

    threading.Thread(target=_run, name="watch-qq-cookie-sync", daemon=True).start()


def _on_watch_qq_cookie_refreshed(sid, updated_qq):
    """一起看房间内 QQ Cookie 续期成功: 更新内存缓存、回写持久房, 若与本机同账号且更新则同步本机."""
    if not sid or not isinstance(updated_qq, dict) or not updated_qq:
        return
    push_args = None
    with _watch_kook_lock:
        rec = _watch_kook_cookies.get(str(sid))
        if isinstance(rec, dict):
            cookies = dict(rec.get("cookies") or {})
            cur_qq = cookies.get("qq")
            cur_uin = str(qq_cu.uin_of(cur_qq) or "").lstrip("0") if isinstance(cur_qq, dict) else ""
            new_uin = str(qq_cu.uin_of(updated_qq) or "").lstrip("0")
            cur_ts = qq_cu.cookie_created_ts(cur_qq) if isinstance(cur_qq, dict) else 0
            new_ts = qq_cu.cookie_created_ts(updated_qq)
            if cur_uin and new_uin and cur_uin == new_uin and cur_ts > new_ts > 0:
                return
            cookies["qq"] = dict(updated_qq)
            rec["cookies"] = cookies
            code = str(rec.get("code") or "")
            rid = str(rec.get("roomId") or "")
            rurl = str(rec.get("relayUrl") or "")
            if code and rid:
                push_args = (str(sid), code, rid, rurl, dict(cookies))
    try:
        if qq.refresher.sync_if_newer(updated_qq):
            _watch_log("一起看续期后的同账号 QQ Cookie 已同步回本机 session=%s" % sid)
    except Exception:
        pass
    _watch_log("一起看 QQ Cookie 自动续期成功 session=%s" % sid)
    if push_args:
        _kook_push_cookies_bg(*push_args)


def _on_local_qq_cookie_refreshed(updated_qq):
    """本机 QQ Cookie 自动续期后, 同步刷新当前所在一起看房间内同账号的 QQ Cookie."""
    if not isinstance(updated_qq, dict) or not updated_qq:
        return
    my_uin = str(qq_cu.uin_of(updated_qq) or "").lstrip("0")
    if not my_uin:
        return
    pushes = []
    with _watch_kook_lock:
        for sid, rec in list(_watch_kook_cookies.items()):
            if not isinstance(rec, dict):
                continue
            cookies = dict(rec.get("cookies") or {})
            cur_qq = cookies.get("qq")
            cur_uin = str(qq_cu.uin_of(cur_qq) or "").lstrip("0") if isinstance(cur_qq, dict) else ""
            if cur_uin and cur_uin == my_uin:
                cur_ts = qq_cu.cookie_created_ts(cur_qq) if isinstance(cur_qq, dict) else 0
                new_ts = qq_cu.cookie_created_ts(updated_qq)
                if cur_ts > 0 and new_ts <= cur_ts:
                    continue
                cookies["qq"] = dict(updated_qq)
                rec["cookies"] = cookies
                code = str(rec.get("code") or "")
                rid = str(rec.get("roomId") or "")
                rurl = str(rec.get("relayUrl") or "")
                if code and rid:
                    pushes.append((str(sid), code, rid, rurl, dict(cookies)))
    for args in pushes:
        _kook_push_cookies_bg(*args)


@contextlib.contextmanager
def _use_kook_cookies(sid):
    """为一起看房间的媒体/元数据请求临时注入内存解密的房间 Cookie(仅覆盖房间有提供的平台)."""
    if not sid:
        yield
        return
    with _watch_kook_lock:
        rec = _watch_kook_cookies.get(str(sid))
        cookies = dict(rec.get("cookies") or {}) if isinstance(rec, dict) else {}
    if not cookies:
        yield
        return
    mod_map = {"bilibili": bilibili, "netease": netease, "qq": qq, "douyin": douyin, "douyu": douyu}
    with contextlib.ExitStack() as stack:
        for plat, ck in cookies.items():
            mod = mod_map.get(plat)
            if mod and isinstance(ck, dict) and ck:
                if plat == "qq":
                    stack.enter_context(qq.account.use_cookie(
                        ck, on_update=lambda u, _s=str(sid): _on_watch_qq_cookie_refreshed(_s, u)))
                else:
                    stack.enter_context(mod.use_cookie(ck))
        yield


def _kook_clear_session(sid):
    if not sid:
        return
    with _watch_kook_lock:
        _watch_kook_cookies.pop(str(sid), None)


_relays_lock = threading.Lock()
_relays_state = {
    "loaded": False,
    "version": 0,
    "nodes": [],
    "probes": {},       # node_id -> {"ok": bool, "latencyMs": int|None, "at": float}
}


def _reload_relays():
    ver, nodes = watch_relay.load_local_relays(BUNDLED_RELAYS_FILE, DATA_RELAYS_FILE)
    with _relays_lock:
        _relays_state["loaded"] = True
        _relays_state["version"] = ver
        _relays_state["nodes"] = list(nodes)
    return ver, nodes


def _get_relay_pool():
    with _relays_lock:
        if _relays_state["loaded"]:
            return _relays_state["version"], list(_relays_state["nodes"])
    return _reload_relays()


def _find_relay_node(node_id):
    _, nodes = _get_relay_pool()
    nid = str(node_id or "").strip() or "default"
    for n in nodes:
        if n["id"] == nid:
            return n
    if nid == "default":
        for n in nodes:
            if n.get("enabled", True):
                return n
        if nodes:
            return nodes[0]
    return None


def _is_allowed_relay_origin(scheme, netloc):
    _, nodes = _get_relay_pool()
    for n in nodes:
        p = urllib.parse.urlsplit(n["url"])
        if p.scheme == scheme and p.netloc == netloc:
            return n
    return None


def _latency_status_level(ok, ms):
    if ok is None:
        return "unknown"
    if not ok:
        return "offline"
    if ms is None or ms < 150:
        return "good"
    if ms < 400:
        return "warn"
    return "slow"


def _get_relays_status(probe=False):
    ver, nodes = _get_relay_pool()
    if probe:
        probed = watch_relay.probe_relays(nodes, timeout=2.0)
        now = time.monotonic()
        with _relays_lock:
            for item in probed:
                _relays_state["probes"][item["id"]] = {
                    "ok": bool(item.get("ok")),
                    "latencyMs": item.get("latencyMs"),
                    "at": now,
                }
    with _relays_lock:
        probes = dict(_relays_state["probes"])
    out_nodes = []
    for n in nodes:
        if not n.get("enabled", True):
            continue
        p = probes.get(n["id"])
        ok = p["ok"] if p is not None else None
        ms = p["latencyMs"] if p is not None else None
        # 严格剥离 url/IP, 前端仅展示友好名称、区域、状态颜色与延迟
        out_nodes.append({
            "id": n["id"],
            "name": n["name"],
            "region": n.get("region") or "",
            "ok": ok,
            "latencyMs": ms,
            "status": _latency_status_level(ok, ms),
        })
    return {"ok": True, "version": ver, "nodes": out_nodes}


def _select_register_relay(preferred_node_id=None):
    """在注册/创建房间时选择节点: 指定了 nodeId 时按白名单校验直连该节点, 否则测速选延迟最低节点."""
    _, nodes = _get_relay_pool()
    enabled = [n for n in nodes if n.get("enabled", True)]
    if not enabled:
        raise ValueError("没有可用的中继服务器节点")
    pref = str(preferred_node_id or "").strip()
    if pref and pref != "auto":
        chosen = next((n for n in enabled if n["id"] == pref), None)
        if not chosen:
            raise ValueError("所选服务器节点不可用，请刷新节点列表后重试")
        with _relays_lock:
            probe = _relays_state["probes"].get(chosen["id"])
        return chosen, (probe["latencyMs"] if probe and probe.get("ok") else None)
    if len(enabled) == 1:
        return enabled[0], None
    probed = watch_relay.probe_relays(enabled, timeout=2.0)
    now = time.monotonic()
    with _relays_lock:
        for item in probed:
            _relays_state["probes"][item["id"]] = {
                "ok": bool(item.get("ok")),
                "latencyMs": item.get("latencyMs"),
                "at": now,
            }
    healthy = [n for n in probed if n.get("ok") and isinstance(n.get("latencyMs"), int)]
    if healthy:
        healthy.sort(key=lambda x: x["latencyMs"])
        return healthy[0], healthy[0]["latencyMs"]
    return enabled[0], None


def _relay_json_request(method, path, body=None, timeout=10, relay_url=None):
    target_url = relay_url
    if not target_url:
        node = _find_relay_node("default")
        target_url = node["url"] if node else watch_relay.DEFAULT_RELAY
    parsed, connect = watch_relay.endpoint(target_url)
    conn = connect()
    conn.timeout = timeout
    try:
        hdrs = {}
        payload = None
        if method == "POST":
            payload = json.dumps(body if body is not None else {}).encode("utf-8")
            hdrs["Content-Type"] = "application/json"
        conn.request(method, path, payload, hdrs)
        resp = conn.getresponse()
        raw = resp.read(watch_relay.MAX_BODY)
        try:
            data = json.loads(raw.decode("utf-8", "replace"))
        except Exception:
            data = {"ok": False, "error": "服务器返回异常 (HTTP %s)" % resp.status}
        return resp.status, data if isinstance(data, dict) else {"ok": False, "error": "服务器返回格式无效"}
    finally:
        conn.close()


def _kook_fetch_and_cache_cookies(code, sid, media_key, room_id="", relay_url=None):
    """从服务器拉取信道加密的房间 Cookie 并仅解密保存在本地内存 RAM."""
    if not code or not sid or not media_key:
        return False
    nonce = secrets.token_urlsafe(16)
    try:
        status, data = _relay_json_request(
            "POST",
            "/w/%s/api/watch/cookie-grant" % code,
            {"session": sid, "mediaKey": media_key, "nonce": nonce},
            timeout=8,
            relay_url=relay_url,
        )
    except Exception:
        return False
    if status != 200 or not data.get("ok"):
        return False
    cookies = {}
    env = data.get("cookieEnvelope") or ""
    if env:
        try:
            ctx = "grant|%s|%s|%s|%s" % (code, sid, media_key, nonce)
            cookies = watch_relay.open_wire(ctx, env)
        except Exception:
            cookies = {}
    push_cookies = None
    if isinstance(cookies, dict) and isinstance(cookies.get("qq"), dict):
        qq_ck = cookies["qq"]
        try:
            if qq.refresher.sync_if_newer(qq_ck):
                _watch_log("已将持久房较新的同账号 QQ Cookie 同步至本机 sid=%s" % sid)
        except Exception:
            pass
        try:
            local_qq = qq.account.snapshot()
        except Exception:
            local_qq = {}
        if local_qq:
            room_uin = str(qq_cu.uin_of(qq_ck) or "").lstrip("0")
            loc_uin = str(qq_cu.uin_of(local_qq) or "").lstrip("0")
            if room_uin and loc_uin and room_uin == loc_uin:
                if qq_cu.cookie_created_ts(local_qq) > qq_cu.cookie_created_ts(qq_ck):
                    cookies = dict(cookies)
                    cookies["qq"] = dict(local_qq)
                    push_cookies = dict(cookies)
    with _watch_kook_lock:
        _watch_kook_cookies[str(sid)] = {
            "code": str(code),
            "roomId": str(room_id or ""),
            "relayUrl": str(relay_url or ""),
            "cookies": cookies if isinstance(cookies, dict) else {},
        }
    _watch_log("持久房间账号缓存 sid=%s platforms=%s"
               % (sid, ",".join(sorted(cookies)) if isinstance(cookies, dict) else "-"))
    if push_cookies:
        _kook_push_cookies_bg(str(sid), str(code), str(room_id or ""), str(relay_url or ""), push_cookies)
    if isinstance(cookies, dict) and isinstance(cookies.get("qq"), dict):
        qq_ck = cookies["qq"]
        if _qq_can_refresh(qq_ck) and qq.refresher.needs_proactive(qq_ck):
            server_may_refresh = watch_relay._qq_needs_refresh(qq_ck)
            orig_ts = qq_cu.cookie_created_ts(qq_ck)

            def _bg_refresh(_sid=str(sid), _wait=server_may_refresh, _orig_ts=orig_ts):
                try:
                    if _wait:
                        time.sleep(6.0)
                        with _watch_kook_lock:
                            cur_rec = _watch_kook_cookies.get(_sid)
                            cur_qq = (cur_rec.get("cookies") or {}).get("qq") if isinstance(cur_rec, dict) else None
                        if isinstance(cur_qq, dict):
                            if qq_cu.cookie_created_ts(cur_qq) > _orig_ts or not qq.refresher.needs_proactive(cur_qq):
                                return
                    with _use_kook_cookies(_sid):
                        qq.refresher.maybe_auto_refresh(force=False)
                except Exception:
                    pass

            threading.Thread(target=_bg_refresh, name="watch-qq-proactive", daemon=True).start()
    return bool(cookies)


def _kook_confirmed_cookies(response, uploaded):
    # 老版中继只返回 hasCookie，且会过滤斗鱼。不能把本机上传列表当作服务端保存结果。
    platforms = response.get("platforms")
    if not isinstance(platforms, list):
        platforms = [k for k in uploaded if k != "douyu"] if response.get("hasCookie") else []
    saved = {k: v for k, v in uploaded.items() if k in platforms}
    response["platforms"] = list(saved)
    if "douyu" in uploaded and "douyu" not in saved:
        response["cookieWarning"] = "服务器未确认保存斗鱼登录信息，请更新房间服务器后重新同步"
    return saved


def _kook_sync_cookies_to_room(code, sid, room_id, relay_url=None):
    """将当前客户端已登录的平台 Cookie 信道加密后上传至 KOOK 持久房间.

    上传前按"仅 VIP 升级 / 原 Cookie 失效才替换"筛选, 避免把房间里的会员账号
    覆盖成普通账号, 也避免斗鱼/抖音这类身份型 Cookie 被随意换掉。
    """
    cookies = _collect_shareable_cookies()
    if not cookies:
        return 400, {"ok": False, "error": "本机尚未登录任何平台账号（如哔哩哔哩/网易云等），无法同步 Cookie"}
    prev_meta = _watch_cookie_meta_load().get(str(room_id or "")) or {}
    cookies, meta = _select_room_cookies(cookies, prev_meta, room_id)
    if not cookies:
        return 200, {"ok": False, "skipped": True,
                     "error": "本机登录信息没有需要更新的项（仅 VIP 升级或原账号失效时才替换）"}
    nonce = secrets.token_urlsafe(16)
    try:
        envelope = watch_relay.seal_wire("upload|%s|%s" % (room_id, nonce), cookies)
        status, data = _relay_json_request(
            "POST",
            "/w/%s/api/watch/cookie" % code,
            {"session": sid, "cookieEnvelope": envelope, "cookieNonce": nonce},
            timeout=10,
            relay_url=relay_url,
        )
    except (OSError, http.client.HTTPException, ValueError) as e:
        return 502, {"ok": False, "error": "上传 Cookie 失败: %s" % e}
    if status == 200 and data.get("ok"):
        cookies = _kook_confirmed_cookies(data, cookies)
        with _watch_kook_lock:
            _watch_kook_cookies[str(sid)] = {
                "code": str(code),
                "roomId": str(room_id or ""),
                "relayUrl": str(relay_url or ""),
                "cookies": cookies,
            }
        _watch_cookie_meta_save(room_id, meta)
    return status, data


def _watch_start_relay(sid, preferred_node_id=None):
    with S.WATCH.cond:
        if not sid or sid != S.WATCH.host_id:
            return {"ok": False, "error": "仅房主可以开启异地邀请"}
        info = S.WATCH.discovery_info()
        if not info:
            return {"ok": False, "error": "房主连接已中断"}
    _watch_stop_relay(sid)
    httpd = S._WatchLanServer(("127.0.0.1", 0), S._WatchRelayIngress)
    httpd.watch_bound_ips = ("127.0.0.1",)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    try:
        node, latency_ms = _select_register_relay(preferred_node_id)
        agent = watch_relay.RelayAgent(
            node["url"], httpd.server_address[1], info["roomId"], info["name"], node_id=node["id"])
    except (OSError, http.client.HTTPException, ValueError) as error:
        httpd.shutdown()
        httpd.server_close()
        return {"ok": False, "error": "无法开启异地邀请：" + str(error)}
    with S.WATCH.cond:
        with S._watch_relay_lock:
            if sid == S.WATCH.host_id:
                S._watch_relays[sid] = (httpd, agent)
                return {
                    "ok": True,
                    "relayUrl": agent.opaque_url,
                    "nodeId": node["id"],
                    "nodeName": node["name"],
                    "latencyMs": latency_ms,
                }
    httpd.shutdown()
    httpd.server_close()
    threading.Thread(target=agent.close, daemon=True).start()
    return {"ok": False, "error": "房间已关闭"}


def _watch_lan_beacon():
    while True:
        with S._watch_lan_lock:
            endpoint = S._watch_lan_servers[0].server_address if S._watch_lan_servers else None
        if endpoint:
            info = S.WATCH.discovery_info()
            if info:
                try:
                    discovery.watch_beacon(dict(info, port=endpoint[1]), endpoint[0])
                except OSError:
                    pass
        time.sleep(discovery.BEACON_EVERY)


def _fetch_node_directory(node):
    parsed, connect = watch_relay.endpoint(node["url"])
    connection = connect()
    connection.timeout = 3
    try:
        connection.request("GET", "/rooms")
        response = connection.getresponse()
        if response.status != 200:
            raise ValueError("HTTP %s" % response.status)
        rooms = json.loads(response.read(watch_relay.MAX_BODY)).get("rooms", [])
        out_rooms = []
        for room in rooms[:64]:
            if not (isinstance(room, dict) and
                    re.fullmatch(r"[A-Za-z0-9_-]{32}", str(room.get("code", ""))) and
                    re.fullmatch(r"[A-Za-z0-9_-]{8,32}", str(room.get("roomId", "")))):
                continue
            item = {
                "roomId": room["roomId"],
                "name": room.get("name") or ("持久房间" if room.get("persistent") else "房主"),
                "base": "relay://%s/%s" % (node["id"], room["code"]),
                "nodeId": node["id"],
                "nodeName": node["name"],
                "source": "server",
                "persistent": bool(room.get("persistent")),
                "roomType": room.get("roomType") or ("kook" if room.get("persistent") else "instant"),
            }
            if room.get("title"):
                item["title"] = str(room["title"])[:100]
            if room.get("persistent"):
                item["onlineCount"] = int(room.get("onlineCount") or 0)
                item["memberCount"] = int(room.get("memberCount") or item["onlineCount"] or 0)
                item["memberLimit"] = int(room.get("memberLimit") or 20)
                item["mediaMode"] = str(room.get("mediaMode") or "all")
                item["hasPassword"] = bool(room.get("hasPassword"))
                item["hasCookie"] = bool(room.get("hasCookie"))
                otag = str(room.get("ownerTag") or "")
                item["savedAccess"] = _kook_has_saved_access(room["roomId"], otag)
                my_tag = _device_kook_owner_tag()
                if otag and my_tag and hmac.compare_digest(otag, my_tag):
                    item["isOwner"] = True
            out_rooms.append(item)
        return True, out_rooms
    except (OSError, http.client.HTTPException, ValueError, AttributeError, TypeError):
        return False, []
    finally:
        connection.close()


def _watch_directory(source):
    if source == "lan":
        return {"ok": True, "rooms": [dict(room, source="lan") for room in discovery.watch_rooms()]}
    _, nodes = _get_relay_pool()
    enabled = [n for n in nodes if n.get("enabled", True)]
    if not enabled:
        return {"ok": False, "error": "房间服务器未配置"}
    if len(enabled) == 1:
        ok, rooms = _fetch_node_directory(enabled[0])
        return {"ok": True, "rooms": rooms} if ok else {"ok": False, "error": "房间服务器未连接"}
    any_ok = False
    merged = []
    seen = set()
    with ThreadPoolExecutor(max_workers=min(8, len(enabled))) as pool:
        futs = [pool.submit(_fetch_node_directory, n) for n in enabled]
        for fut in futs:
            try:
                ok, rooms = fut.result(timeout=4.0)
            except Exception:
                ok, rooms = False, []
            if ok:
                any_ok = True
                for item in rooms:
                    key = (item["nodeId"], item["base"])
                    if key not in seen:
                        seen.add(key)
                        merged.append(item)
    if not any_ok:
        return {"ok": False, "error": "房间服务器未连接"}
    return {"ok": True, "rooms": merged}


def _watch_public_id(sid, create=False):
    with S._watch_sessions_lock:
        found = next((key for key, value in S._watch_sessions.items() if value == sid), None)
        if create and sid and not found:
            found = secrets.token_urlsafe(18)
            S._watch_sessions[found] = sid
        return found


def _watch_private_id(public_id):
    with S._watch_sessions_lock:
        return S._watch_sessions.get(public_id or "")


def _watch_grant(sid):
    return S.WATCH.media_grant(_watch_private_id(sid))


def _watch_media_allowed(sid, key):
    with S._watch_sessions_lock:
        return S._watch_media_keys.get((sid, key), 0) > time.time()


def _watch_public_media_key(sid, key):
    with S._watch_sessions_lock:
        S._watch_media_keys[(sid, key)] = time.time() + 3600
        for item, exp in list(S._watch_media_keys.items()):
            if exp <= time.time():
                del S._watch_media_keys[item]


def _watch_ensure_lan(ips=None):
    global _watch_lan_beacon_started
    if not S.WATCH.room:
        return []
    with S._watch_lan_lock:
        if S._watch_lan_servers:
            httpd = S._watch_lan_servers[0]
            old_ip, old_port = httpd.server_address
            if ips is None or old_ip in ips:
                return ["http://%s:%d" % (old_ip, old_port)]
            httpd.shutdown()
            httpd.server_close()
            S._watch_lan_servers.clear()
        for ip in S._room_lan_ips() if ips is None else ips:
            for port in list(range(8820, 8830)) + [0]:
                try:
                    httpd = S._WatchLanServer((ip, port), S.Handler)
                except OSError:
                    continue
                httpd.watch_bound_ips = (ip,)
                S._watch_lan_servers.append(httpd)
                threading.Thread(target=httpd.serve_forever, daemon=True).start()
                if not _watch_lan_beacon_started:
                    _watch_lan_beacon_started = True
                    threading.Thread(target=_watch_lan_beacon, daemon=True).start()
                return ["http://%s:%d" % (ip, httpd.server_address[1])]
        return []


def _watch_native_lan_ips(values):
    addresses = []
    for value in values[:8]:
        try:
            ip = ipaddress.IPv4Address(value) if isinstance(value, str) else None
        except ipaddress.AddressValueError:
            continue
        if ip and any(ip in network for network in S._ROOM_RFC1918) and str(ip) not in addresses:
            addresses.append(str(ip))
    return addresses


def _watch_proxy(g, headers):
    sid = g("watch_session")
    key = g("watch_key")
    if key and not _watch_media_allowed(sid, key):
        return 403, {"error": "媒体授权无效或已过期"}
    sid = _watch_private_id(sid)
    song = S.WATCH.media_song(sid, g("source"), g("id"), g("cid"))
    if not song:
        return 403, {"error": "资源不属于当前一起看房间"}
    src = S.SRC.get(g("source"))
    if not src:
        return 400, {"error": "该资源不支持一起看"}
    try:
        # 本调用始终运行在提供解析的房主进程, 因此 src 使用房主自己的 Cookie。
        if g("kind") == "audio":
            info = S._call_get_stream(src, song, quality=g("quality") or None)
        else:
            info = src.get_video(song, qn=g("qn") or 127)
    except Exception as exc:
        return 502, {"error": str(exc)}
    if not isinstance(info, dict) or info.get("error") or not info.get("url"):
        return 502, info if isinstance(info, dict) else {"error": "无可用视频流"}
    headers.update(dict(info.get("headers") or {}))
    headers.setdefault("User-Agent", UA)
    urls = [info["url"]] + [u for u in (info.get("segments") or []) if u != info["url"]]
    backups = [u for u in (info.get("backup_urls") or [])
               if isinstance(u, str) and urllib.parse.urlparse(u).scheme in ("http", "https")]
    if any(urllib.parse.urlparse(u).scheme not in ("http", "https") for u in urls):
        return 502, {"error": "上游地址无效"}
    return 200, {"url": info["url"], "segments": urls, "backup_urls": backups, "headers": headers}
