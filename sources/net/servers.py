# -*- coding: utf-8 -*-
"""本地 HTTP 服务器基础类与端口探测."""
from http.server import ThreadingHTTPServer
import os
import socket


class _WatchLanServer(ThreadingHTTPServer):
    allow_reuse_address = False

    def server_bind(self):
        if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        super().server_bind()


class _ExclusiveServer(ThreadingHTTPServer):
    """Windows 下 SO_REUSEADDR 允许两个进程绑定同一端口, 请求会被旧进程截获.

    关闭地址复用(Windows 默认即独占), 让"端口被占用"能被正确检测并顺延。
    """
    allow_reuse_address = os.name != "nt"


def free_port(preferred=8787):
    """优先用 preferred, 被占用时在 preferred..preferred+19 内顺延, 最后退回系统分配."""
    for p in [preferred] + [preferred + i for i in range(1, 20)] + [0]:
        try:
            s = socket.socket()
            s.bind(("127.0.0.1", p))
            port = s.getsockname()[1]
            s.close()
            return port
        except OSError:
            continue
    return 0
