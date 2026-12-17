# -*- coding: utf-8 -*-
"""CDN 上游连接池、慢节点标记与带 Range 的上游抓取."""
import http.client
import ipaddress
import json
import os
import socket
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from sources.core import common
from sources.media import cache as media_cache
from sources.routes._core import S


def _is_safe_public_url(url):
    """校验成员直连 CDN URL: 仅允许公网 http(s) 域名或公网 IP, 拒绝本机/内网地址防 SSRF, 兼容 Clash Fake-IP 及全量省级 CDN 镜像."""
    try:
        u = urllib.parse.urlsplit(url)
        if u.scheme not in ("http", "https") or not u.hostname or u.username is not None:
            return False
        host = u.hostname.strip().lower().rstrip(".")
        if (not host or host == "localhost" or "." not in host or
                host.endswith((".local", ".internal", ".lan", ".home.arpa", ".localhost"))):
            return False
        try:
            ip = ipaddress.ip_address(host)
            return bool(ip.is_global)
        except ValueError:
            pass
        return True
    except Exception:
        return False


class _UpstreamPool:
    """线程安全的 HTTP/1.1 Keep-Alive 连接池: 复用 CDN TLS 会话与 TCP 连接, 避免每分块重握手与慢启动."""

    def __init__(self, max_per_host=8, idle_ttl=25.0):
        self._lock = threading.Lock()
        self._pools = {}  # (scheme, host, port) -> [(ts, conn), ...]
        self._max_per_host = max_per_host
        self._idle_ttl = idle_ttl

    def _acquire(self, scheme, host, port, timeout):
        key = (scheme, host, port)
        now = time.monotonic()
        with self._lock:
            bucket = self._pools.get(key)
            while bucket:
                ts, conn = bucket.pop()
                if now - ts < self._idle_ttl and conn.sock is not None:
                    conn.timeout = timeout
                    try:
                        conn.sock.settimeout(timeout)
                        return conn, True
                    except OSError:
                        pass
                try:
                    conn.close()
                except Exception:
                    pass
        cls = http.client.HTTPSConnection if scheme == "https" else http.client.HTTPConnection
        return cls(host, port, timeout=timeout), False

    def _release(self, scheme, host, port, conn):
        if conn.sock is None:
            return
        key = (scheme, host, port)
        now = time.monotonic()
        with self._lock:
            bucket = self._pools.setdefault(key, [])
            if len(bucket) >= self._max_per_host:
                old = bucket.pop(0)[1]
                try:
                    old.close()
                except Exception:
                    pass
            bucket.append((now, conn))

    def get_range(self, url, headers, start, end, timeout=20):
        u = urllib.parse.urlsplit(url)
        scheme = u.scheme.lower()
        host = u.hostname
        port = u.port or (443 if scheme == "https" else 80)
        path = (u.path or "/") + ("?" + u.query if u.query else "")
        req_headers = dict(headers)
        req_headers["Range"] = "bytes=%d-%d" % (start, end)
        req_headers["Connection"] = "keep-alive"
        # 复用连接若恰好被远端空闲关闭, 透明重试一次新建连接
        for attempt in range(2):
            conn, reused = self._acquire(scheme, host, port, timeout)
            try:
                conn.request("GET", path, headers=req_headers)
                if not reused and conn.sock is not None:
                    try:
                        conn.sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
                    except OSError:
                        pass
                resp = conn.getresponse()
                code = resp.status
                hdrs = {
                    "Content-Type": resp.getheader("Content-Type") or "",
                    "Content-Range": resp.getheader("Content-Range") or "",
                    "Content-Length": resp.getheader("Content-Length") or "",
                }
                data = resp.read()
                keep = (not resp.will_close) and (resp.getheader("Connection") or "").lower() != "close"
                if keep:
                    self._release(scheme, host, port, conn)
                else:
                    conn.close()
                return code, hdrs, data
            except (http.client.HTTPException, OSError):
                try:
                    conn.close()
                except Exception:
                    pass
                if reused and attempt == 0:
                    continue
                raise


def _order_cdn_urls(urls):
    """将近期被标记为限速/慢速的 CDN 节点临时降权, 优先尝试更快的备用镜像."""
    if len(urls) <= 1:
        return urls
    now = time.monotonic()
    with S._SLOW_CDN_LOCK:
        slow = {h for h, exp in list(S._SLOW_CDN.items()) if exp > now}
    if not slow:
        return urls
    fast = [u for u in urls if (urllib.parse.urlsplit(u).hostname or "").lower() not in slow]
    demoted = [u for u in urls if (urllib.parse.urlsplit(u).hostname or "").lower() in slow]
    return fast + demoted


def _mark_slow_cdn(url, elapsed, nbytes):
    # 512KB 分块耗时 > 1.8s (< ~280KB/s) 时临时降权该节点 60s
    if nbytes >= 256 * 1024 and elapsed > 1.8:
        host = (urllib.parse.urlsplit(url).hostname or "").lower()
        if host:
            with S._SLOW_CDN_LOCK:
                S._SLOW_CDN[host] = time.monotonic() + 60.0


def _set_stream_timeout(sock_owner, seconds=180):
    """响应头已收到后放宽流式读超时, 避免 Chromium 媒体背压触发过早断流."""
    try:
        sock = getattr(sock_owner, "sock", None)
        if sock is None:
            fp = getattr(sock_owner, "fp", None)
            raw = getattr(fp, "raw", None)
            sock = getattr(raw, "_sock", None)
        if sock is not None:
            sock.settimeout(seconds)
    except Exception:
        pass


def _normalize_media_content_type(ctype, url="", data=b""):
    """纠偏音频/视频流响应头(先魔数嗅探, 再按 URL 扩展名兜底)."""
    sniffed = media_cache.sniff_media_type(ctype, data)
    mime = (sniffed or "").split(";", 1)[0].strip().lower()
    if mime.startswith(("audio/", "video/")):
        return sniffed
    if not mime or mime in ("application/x-www-form-urlencoded", "application/octet-stream", "binary/octet-stream"):
        ext = os.path.splitext(urllib.parse.urlsplit(url or "").path)[1].lower()
        if ext in S.AUDIO_TYPES:
            return S.AUDIO_TYPES[ext]
        if ext in (".mp4", ".m4v", ".webm"):
            return S.SKIN_TYPES[ext]
    return sniffed


def _http_fetch_range(urls, headers, start, end, timeout=20):
    """按候选 URL 顺序拉取固定字节区间 [start, end]; 无代理时走 Keep-Alive 连接池."""
    ordered = _order_cdn_urls(urls)
    last_err = None
    for idx, url in enumerate(ordered):
        scheme = (urllib.parse.urlsplit(url).scheme or "https").lower()
        t0 = time.monotonic()
        if common.use_direct_pool(scheme):
            try:
                code, hdrs, data = S._UPSTREAM_POOL.get_range(url, headers, start, end, timeout=timeout)
                if code in (200, 206):
                    nt = _normalize_media_content_type(hdrs.get("Content-Type"), url, data)
                    if nt:
                        hdrs["Content-Type"] = nt
                    if len(ordered) > 1:
                        _mark_slow_cdn(url, time.monotonic() - t0, len(data))
                    return code, hdrs, data
                if code in (301, 302, 303, 307, 308):
                    # 遇重定向时退回 urllib 自动跟随
                    pass
                elif code in (403, 410, 404) or code >= 500:
                    last_err = (code, hdrs, b"")
                    if idx + 1 < len(ordered):
                        continue
                    return last_err
                else:
                    return code, hdrs, data
            except Exception as e:
                last_err = (502, {"Content-Type": "application/json; charset=utf-8"},
                            json.dumps({"error": "上游取流失败: %s" % e}, ensure_ascii=False).encode("utf-8"))
                if idx + 1 < len(ordered):
                    continue
                return last_err
        req_headers = dict(headers)
        req_headers["Range"] = "bytes=%d-%d" % (start, end)
        req = urllib.request.Request(url, headers=req_headers)
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                code = resp.getcode()
                hdrs = {
                    "Content-Type": resp.headers.get("Content-Type") or "",
                    "Content-Range": resp.headers.get("Content-Range") or "",
                    "Content-Length": resp.headers.get("Content-Length") or "",
                }
                data = resp.read()
                nt = _normalize_media_content_type(hdrs.get("Content-Type"), url, data)
                if nt:
                    hdrs["Content-Type"] = nt
                if len(ordered) > 1:
                    _mark_slow_cdn(url, time.monotonic() - t0, len(data))
                return code, hdrs, data
        except urllib.error.HTTPError as e:
            code = e.code
            hdrs = {}
            if e.headers:
                for k in ("Content-Type", "Content-Range", "Content-Length"):
                    v = e.headers.get(k)
                    if v:
                        hdrs[k] = v
            if code in (403, 410, 404) or code >= 500:
                last_err = (code, hdrs, b"")
                if idx + 1 < len(ordered):
                    continue
                return last_err
            return code, hdrs, b""
        except Exception as e:
            last_err = (502, {"Content-Type": "application/json; charset=utf-8"},
                        json.dumps({"error": "上游取流失败: %s" % e}, ensure_ascii=False).encode("utf-8"))
            if idx + 1 < len(ordered):
                continue
    return last_err or (502, {}, b"")
