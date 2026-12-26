# -*- coding: utf-8 -*-
"""纯标准库 HTTP 工具, 供各音源模块复用.

8.6 修复: 增加重试 / 退避 / 总墙钟预算, 并把失败以既有 {"error": str} 形态显式返回,
让上层 `"error" in info` 通道自动生效; 非 JSON 响应在 {"_nonjson": ...} 上做超集扩展,
保留原诊断片段. 成功路径(含 raw=True / JSONP 剥离 / utf-8 replace 解码)逐字节保持原样.
"""
import base64
import http.client
import ipaddress
import json
import os
import random
import socket
import ssl
import sys
import tempfile
import time
import urllib.error
import urllib.request
import urllib.parse

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36")


_DATA_DIR_CACHE = {}


def app_base_dir(frozen=None, executable=None):
    """应用根目录: frozen EXE 返回可执行文件所在目录, 源码返回仓库根目录."""
    is_frozen = bool(getattr(sys, "frozen", False)) if frozen is None else bool(frozen)
    if is_frozen:
        return os.path.dirname(os.path.abspath(executable or sys.executable))
    return os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def _is_dir_writable(path):
    """探测目录是否可创建且可写入文件."""
    probe = None
    try:
        os.makedirs(path, exist_ok=True)
        fd, probe = tempfile.mkstemp(prefix=".write-test-", dir=path)
        os.close(fd)
        os.remove(probe)
        return True
    except OSError:
        if probe:
            try:
                os.remove(probe)
            except OSError:
                pass
        return False


def data_dir():
    """可写数据目录: Android/测试优先 MUSICHUB_DATA_DIR; 桌面优先便携 data/, 只读则回退用户目录."""
    env = os.environ.get("MUSICHUB_DATA_DIR")
    if env:
        return os.path.abspath(os.path.expanduser(env))
    is_frozen = bool(getattr(sys, "frozen", False))
    base = app_base_dir(frozen=is_frozen)
    local_app_data = os.environ.get("LOCALAPPDATA", "")
    cache_key = (is_frozen, base, local_app_data, os.name)
    cached = _DATA_DIR_CACHE.get(cache_key)
    if cached:
        return cached
    portable = os.path.join(base, "data")
    if _is_dir_writable(portable):
        resolved = portable
    elif os.name == "nt":
        resolved = os.path.join(local_app_data or os.path.expanduser("~"), "Galaxveil", "data")
        try:
            os.makedirs(resolved, exist_ok=True)
        except OSError:
            pass
    else:
        resolved = os.path.join(os.path.expanduser("~"), ".local", "share", "Galaxveil")
        try:
            os.makedirs(resolved, exist_ok=True)
        except OSError:
            pass
    _DATA_DIR_CACHE[cache_key] = resolved
    return resolved

# 仅这些 HTTP 状态码触发重试; 其余 4xx / 3xx / 解析失败一律不重试.
_RETRY_STATUS = frozenset({429, 500, 502, 503, 504})
# 退避基准(秒): 第 i 次重试前使用 _BACKOFF_BASE[min(i, len-1)] * jitter(0.85, 1.15).
_BACKOFF_BASE = (0.3, 0.9)
_JITTER_LO = 0.85
_JITTER_HI = 1.15


def _backoff_upper(attempts):
    """累计退避上界(未乘抖动前的最大值 * _JITTER_HI), 用于计算默认预算."""
    total = 0.0
    for i in range(max(0, int(attempts) - 1)):
        base = _BACKOFF_BASE[min(i, len(_BACKOFF_BASE) - 1)]
        total += base * _JITTER_HI
    return total


def _do_backoff(i, deadline):
    """按索引 i 睡眠, 受 wall-clock deadline 约束.
    返回 True 表示完成一次退避, False 表示预算耗尽."""
    base = _BACKOFF_BASE[min(i, len(_BACKOFF_BASE) - 1)]
    delay = base * random.uniform(_JITTER_LO, _JITTER_HI)
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        return False
    time.sleep(min(delay, remaining))
    return True


def _classify_urlerror(exc):
    """URLError 分流: 只对 timeout / ConnectionError 类做重试, 其他视为不可重试的网络错误."""
    reason = getattr(exc, "reason", None)
    if isinstance(reason, TimeoutError):
        return "timeout", "请求超时: %s" % (reason if reason is not None else exc,), True
    if isinstance(reason, ConnectionError):
        return "network", "连接错误: %s" % (reason,), True
    if isinstance(exc, TimeoutError):
        return "timeout", "请求超时: %s" % (exc,), True
    if isinstance(exc, ConnectionError):
        return "network", "连接错误: %s" % (exc,), True
    # 非白名单原因(如 unreachable host / ssl verify 失败等)不重试
    return "network", "网络错误: %s" % (reason if reason is not None else exc,), False


def _fetch(req, attempts, timeout, budget):
    """带重试 / 退避 / 预算的 urllib 请求执行器.

    返回 (payload_bytes, n_attempts, None) 表示成功;
    返回 (None, n_attempts, (kind, error_message)) 表示失败, kind ∈ {timeout, http_status, network}.
    """
    try:
        attempts = int(attempts)
    except Exception:
        attempts = 2
    if attempts < 1:
        attempts = 1
    try:
        timeout_f = float(timeout)
    except Exception:
        timeout_f = 12.0
    if budget is None:
        budget_f = timeout_f * attempts + _backoff_upper(attempts)
    else:
        try:
            budget_f = float(budget)
        except Exception:
            budget_f = timeout_f * attempts + _backoff_upper(attempts)
    if budget_f <= 0:
        budget_f = timeout_f if timeout_f > 0 else 12.0

    start = time.monotonic()
    deadline = start + budget_f
    n = 0
    last = ("network", "未知网络错误")
    for i in range(attempts):
        n = i + 1
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return None, n, ("timeout",
                             "总预算耗尽(%.2fs): %s" % (budget_f, last[1]))
        per_try = timeout_f if timeout_f < remaining else remaining
        try:
            with urllib.request.urlopen(req, timeout=per_try) as resp:
                payload = resp.read()
            return payload, n, None
        except urllib.error.HTTPError as e:
            code = getattr(e, "code", None)
            msg = "HTTP 状态码 %s" % (code,)
            last = ("http_status", msg)
            retryable = (code in _RETRY_STATUS) and (i + 1 < attempts)
            if retryable and _do_backoff(i, deadline):
                continue
            return None, n, last
        except urllib.error.URLError as e:
            kind, msg, retryable = _classify_urlerror(e)
            last = (kind, msg)
            if retryable and (i + 1 < attempts) and _do_backoff(i, deadline):
                continue
            return None, n, last
        except TimeoutError as e:
            last = ("timeout", "请求超时: %s" % (e,))
            if (i + 1 < attempts) and _do_backoff(i, deadline):
                continue
            return None, n, last
        except ConnectionError as e:
            last = ("network", "连接错误: %s" % (e,))
            if (i + 1 < attempts) and _do_backoff(i, deadline):
                continue
            return None, n, last
        except Exception as e:
            # 未预期的异常: 保留原语义不抛出, 归为 network, 不重试
            last = ("network", "请求异常 %s: %s" % (type(e).__name__, e))
            return None, n, last
    return None, n, last


def _nonjson_result(text, n_attempts):
    """非 JSON 响应: 在既有 {"_nonjson": ...} 形态上做超集扩展, 让 "error" in info 立即生效."""
    head = (text or "").strip()[:120]
    return {
        "error": "响应非 JSON (前 120 字符: %s)" % head,
        "_http_error": "non_json",
        "_attempts": n_attempts,
        "_nonjson": (text or "")[:300],
    }


def _fail_result(err, n_attempts):
    kind, msg = err
    return {"error": msg, "_http_error": kind, "_attempts": n_attempts}


_PROXY_CFG = {"mode": "system"}


def _android_system_proxies():
    """在 Android (Chaquopy) 下读取系统 Wi-Fi/VPN HTTP 代理属性."""
    if os.environ.get("MUSICHUB_CLIENT") != "android":
        return {}
    try:
        from java.lang import System as JavaSystem  # type: ignore
    except Exception:
        return {}
    out = {}
    try:
        h_host = (JavaSystem.getProperty("http.proxyHost") or "").strip()
        h_port = (JavaSystem.getProperty("http.proxyPort") or "").strip()
        if h_host:
            out["http"] = "http://%s:%s" % (h_host, h_port) if h_port else ("http://%s" % h_host)
        s_host = (JavaSystem.getProperty("https.proxyHost") or "").strip()
        s_port = (JavaSystem.getProperty("https.proxyPort") or "").strip()
        if s_host:
            out["https"] = "http://%s:%s" % (s_host, s_port) if s_port else ("http://%s" % s_host)
        elif "http" in out:
            out["https"] = out["http"]
    except Exception:
        return {}
    return out


class _SystemProxyHandler(urllib.request.ProxyHandler):
    """跟随系统模式: 动态读取环境变量及 Android 系统代理属性, 本机/局域网直连."""

    def __init__(self):
        super().__init__({})

    @staticmethod
    def _is_local(req):
        return _is_local_or_lan_host(getattr(req, "host", ""))

    @staticmethod
    def _resolve(scheme):
        proxies = urllib.request.getproxies() or {}
        p = proxies.get(scheme) or proxies.get("all")
        if p:
            return p
        ap = _android_system_proxies()
        return ap.get(scheme) or ap.get("http") or ""

    def http_open(self, req):
        if self._is_local(req):
            return None
        p = self._resolve("http")
        return self.proxy_open(req, p, "http") if p else None

    def https_open(self, req):
        if self._is_local(req):
            return None
        p = self._resolve("https")
        return self.proxy_open(req, p, "https") if p else None


_AndroidSystemProxyHandler = _SystemProxyHandler


class _CustomProxyHandler(urllib.request.ProxyHandler):
    """自定义代理模式: 本机/局域网直连, 其余走配置的 http/https 代理."""

    def __init__(self, proxies):
        super().__init__({})
        self._custom = dict(proxies or {})

    def http_open(self, req):
        if _is_local_or_lan_host(getattr(req, "host", "")):
            return None
        p = self._custom.get("http") or ""
        return self.proxy_open(req, p, "http") if p else None

    def https_open(self, req):
        if _is_local_or_lan_host(getattr(req, "host", "")):
            return None
        p = self._custom.get("https") or self._custom.get("http") or ""
        return self.proxy_open(req, p, "https") if p else None


def _proxy_handler_for_cfg(cfg):
    cfg = cfg if isinstance(cfg, dict) else {}
    mode = cfg.get("mode")
    if mode == "custom":
        http_p = str(cfg.get("http") or "").strip()
        https_p = str(cfg.get("https") or "").strip() or http_p
        proxies = {}
        if http_p:
            proxies["http"] = http_p
        if https_p:
            proxies["https"] = https_p
        return _CustomProxyHandler(proxies)
    if mode == "none":
        return urllib.request.ProxyHandler({})
    return _SystemProxyHandler()


def _is_local_or_lan_host(host):
    """本机回环或局域网私网地址始终直连, 不经外部代理."""
    h = str(host or "").strip()
    if not h:
        return False
    if h.startswith("[") and "]" in h:
        h = h[1:h.index("]")]
    elif ":" in h and h.count(":") == 1:
        h = h.split(":", 1)[0]
    hl = h.lower()
    if hl in ("localhost", "127.0.0.1", "::1"):
        return True
    try:
        ip = ipaddress.ip_address(hl)
        return bool(ip.is_loopback or ip.is_private or ip.is_link_local)
    except ValueError:
        return False


def resolve_proxy(scheme="https", host=""):
    """按当前应用内代理设置解析实际代理地址, 返回空串表示直连."""
    if _is_local_or_lan_host(host):
        return ""
    mode = (_PROXY_CFG.get("mode") or "system")
    if mode == "none":
        return ""
    if mode == "custom":
        http_p = str(_PROXY_CFG.get("http") or "").strip()
        https_p = str(_PROXY_CFG.get("https") or "").strip() or http_p
        return https_p if scheme == "https" else http_p
    proxies = urllib.request.getproxies() or {}
    p = proxies.get(scheme) or proxies.get("all")
    if p:
        return str(p).strip()
    ap = _android_system_proxies()
    return str(ap.get(scheme) or ap.get("http") or "").strip()


def _proxy_auth_headers(parsed_proxy):
    if not parsed_proxy or parsed_proxy.username is None:
        return {}
    user = urllib.parse.unquote(parsed_proxy.username or "")
    pwd = urllib.parse.unquote(parsed_proxy.password or "")
    token = base64.b64encode(("%s:%s" % (user, pwd)).encode("utf-8")).decode("ascii")
    return {"Proxy-Authorization": "Basic " + token}


def _format_netloc(host, port, default_port=80):
    h = str(host or "")
    if ":" in h and not h.startswith("["):
        h = "[%s]" % h
    return h if port == default_port else "%s:%d" % (h, port)


class _ProxiedHTTPConnection(http.client.HTTPConnection):
    """经由 HTTP 代理转发普通 HTTP 请求(支持流式/长轮询/SSE)."""

    def __init__(self, proxy_host, proxy_port, target_host, target_port,
                 proxy_headers=None, timeout=30):
        super().__init__(proxy_host, proxy_port, timeout=timeout)
        self._target_host = target_host
        self._target_port = target_port
        self._proxy_headers = dict(proxy_headers or {})

    def putrequest(self, method, url, skip_host=False, skip_accept_encoding=False):
        netloc = _format_netloc(self._target_host, self._target_port, 80)
        if url.startswith("/"):
            url = "http://%s%s" % (netloc, url)
        super().putrequest(method, url, skip_host=True,
                           skip_accept_encoding=skip_accept_encoding)
        if not skip_host:
            self.putheader("Host", netloc)
        for k, v in self._proxy_headers.items():
            self.putheader(k, v)


class _ProxiedOverHTTPSProxyConnection(http.client.HTTPSConnection):
    """经由 HTTPS 代理转发普通 HTTP 请求."""

    def __init__(self, proxy_host, proxy_port, target_host, target_port,
                 proxy_headers=None, timeout=30):
        super().__init__(proxy_host, proxy_port, timeout=timeout)
        self._target_host = target_host
        self._target_port = target_port
        self._proxy_headers = dict(proxy_headers or {})

    def putrequest(self, method, url, skip_host=False, skip_accept_encoding=False):
        netloc = _format_netloc(self._target_host, self._target_port, 80)
        if url.startswith("/"):
            url = "http://%s%s" % (netloc, url)
        super().putrequest(method, url, skip_host=True,
                           skip_accept_encoding=skip_accept_encoding)
        if not skip_host:
            self.putheader("Host", netloc)
        for k, v in self._proxy_headers.items():
            self.putheader(k, v)


class _TunneledHTTPSConnection(http.client.HTTPSConnection):
    """经由 HTTPS 代理建立 CONNECT 隧道后再进行目标 TLS 握手."""

    def __init__(self, host, port, timeout=30, context=None):
        super().__init__(host, port, timeout=timeout, context=context)

    def connect(self):
        raw = open_tcp(self.host, self.port, timeout=self.timeout, scheme="https")
        self.sock = self._context.wrap_socket(raw, server_hostname=self.host)


def open_tcp(host, port, timeout=8, scheme="https"):
    """按当前应用内代理设置建立 TCP 连接(有代理时自动走 HTTP CONNECT 隧道)."""
    proxy_url = resolve_proxy(scheme, host)
    if not proxy_url:
        return socket.create_connection((host, port), timeout=timeout)
    parsed = urllib.parse.urlparse(proxy_url)
    p_scheme = (parsed.scheme or "http").lower()
    p_host = parsed.hostname
    if p_scheme not in ("http", "https") or not p_host:
        return socket.create_connection((host, port), timeout=timeout)
    p_port = parsed.port or (443 if p_scheme == "https" else 80)
    sock = socket.create_connection((p_host, p_port), timeout=timeout)
    try:
        if p_scheme == "https":
            ctx = ssl.create_default_context()
            sock = ctx.wrap_socket(sock, server_hostname=p_host)
        target_hp = "[%s]:%d" % (host, port) if ":" in str(host) else "%s:%d" % (host, port)
        lines = [
            "CONNECT %s HTTP/1.1" % target_hp,
            "Host: %s" % target_hp,
            "Proxy-Connection: Keep-Alive",
        ]
        for k, v in _proxy_auth_headers(parsed).items():
            lines.append("%s: %s" % (k, v))
        sock.sendall(("\r\n".join(lines) + "\r\n\r\n").encode("ascii"))
        buf = b""
        while b"\r\n\r\n" not in buf:
            chunk = sock.recv(4096)
            if not chunk:
                raise OSError("代理服务器断开了 CONNECT 隧道")
            buf += chunk
            if len(buf) > 32768:
                raise OSError("代理服务器响应头过大")
        status_line = buf.split(b"\r\n", 1)[0].decode("latin1", "replace")
        parts = status_line.split(" ", 2)
        code = int(parts[1]) if len(parts) >= 2 and parts[1].isdigit() else 0
        if code != 200:
            raise OSError("代理 CONNECT 失败: %s" % status_line)
        return sock
    except Exception:
        try:
            sock.close()
        except OSError:
            pass
        raise


def open_http_connection(scheme, host, port, timeout=30, use_proxy=True):
    """按当前应用内代理设置创建 http.client 连接(供一起看房间/中继服务复用)."""
    scheme = (scheme or "http").lower()
    proxy_url = resolve_proxy(scheme, host) if use_proxy else ""
    if not proxy_url:
        cls = http.client.HTTPSConnection if scheme == "https" else http.client.HTTPConnection
        return cls(host, port, timeout=timeout)
    parsed = urllib.parse.urlparse(proxy_url)
    p_scheme = (parsed.scheme or "http").lower()
    p_host = parsed.hostname
    if p_scheme not in ("http", "https") or not p_host:
        cls = http.client.HTTPSConnection if scheme == "https" else http.client.HTTPConnection
        return cls(host, port, timeout=timeout)
    p_port = parsed.port or (443 if p_scheme == "https" else 80)
    p_headers = _proxy_auth_headers(parsed)
    if scheme == "https":
        if p_scheme == "https":
            return _TunneledHTTPSConnection(host, port, timeout=timeout)
        conn = http.client.HTTPSConnection(p_host, p_port, timeout=timeout)
        conn.set_tunnel(host, port, headers=p_headers or None)
        return conn
    if p_scheme == "https":
        return _ProxiedOverHTTPSProxyConnection(
            p_host, p_port, host, port, proxy_headers=p_headers, timeout=timeout)
    return _ProxiedHTTPConnection(
        p_host, p_port, host, port, proxy_headers=p_headers, timeout=timeout)


def use_direct_pool(scheme="https"):
    """当前代理配置允许直接走 HTTP/1.1 Keep-Alive 连接池时返回 True."""
    mode = (_PROXY_CFG.get("mode") or "system")
    if mode == "none":
        return True
    if mode == "custom":
        return False
    proxies = urllib.request.getproxies() or {}
    if proxies.get(scheme) or proxies.get("all"):
        return False
    ap = _android_system_proxies()
    return not (ap.get(scheme) or ap.get("http"))


def configure_proxy(cfg):
    """按设置安装全局 urllib opener, 影响所有音源搜索/取流/下载请求.

    mode=system 跟随系统/环境变量, none 强制直连, custom 使用自定义 HTTP 代理。
    本机回环请求(main.py 的 _loopback_opener)自建 opener, 不经此全局设置。
    """
    global _PROXY_CFG
    cfg = cfg if isinstance(cfg, dict) else {}
    _PROXY_CFG = dict(cfg)
    opener = urllib.request.build_opener(_proxy_handler_for_cfg(cfg))
    urllib.request.install_opener(opener)


def open_url(req, timeout=15, context=None):
    """带可选 SSLContext 的统一请求入口, 避免 urlopen(context=...) 绕过全局代理设置."""
    if context is None:
        return urllib.request.urlopen(req, timeout=timeout)
    opener = urllib.request.build_opener(
        _proxy_handler_for_cfg(_PROXY_CFG),
        urllib.request.HTTPSHandler(context=context),
    )
    return opener.open(req, timeout=timeout)


def http_get(url, headers=None, timeout=12, raw=False, attempts=2, budget=None):
    h = {"User-Agent": UA, "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8"}
    if headers:
        h.update(headers)
    req = urllib.request.Request(url, headers=h)
    payload, n, err = _fetch(req, attempts, timeout, budget)
    if err is not None:
        return _fail_result(err, n)
    if raw:
        return payload
    text = payload.decode("utf-8", "replace").lstrip()
    # 部分接口用 jsonp 包裹, 自动剥离
    if text and text[0] not in "{[":
        s, e = text.find("("), text.rfind(")")
        if s != -1 and e != -1:
            text = text[s + 1:e]
    try:
        return json.loads(text)
    except Exception:
        return _nonjson_result(text, n)


def http_post(url, data=None, headers=None, json_body=False, timeout=12,
              attempts=2, budget=None):
    h = {"User-Agent": UA}
    if headers:
        h.update(headers)
    body = None
    if data is not None:
        if json_body:
            body = json.dumps(data).encode("utf-8")
            h["Content-Type"] = "application/json"
        else:
            body = urllib.parse.urlencode(data).encode("utf-8")
            h["Content-Type"] = "application/x-www-form-urlencoded"
    req = urllib.request.Request(url, data=body, headers=h)
    payload, n, err = _fetch(req, attempts, timeout, budget)
    if err is not None:
        return _fail_result(err, n)
    text = payload.decode("utf-8", "replace")
    try:
        return json.loads(text)
    except Exception:
        return _nonjson_result(text, n)
