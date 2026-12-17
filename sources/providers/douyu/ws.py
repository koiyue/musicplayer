# -*- coding: utf-8 -*-
'''斗鱼 WSS + STT 协议的纯标准库编解码(弹幕接收与发送共用).'''
import base64
import os
import ssl
import struct

from sources.core.common import UA, open_tcp


class WsCodec:
    @staticmethod
    def pack_stt(msg):
        b = msg.encode('utf-8') + b'\x00'
        ln = len(b) + 8
        return struct.pack('<IIHH', ln, ln, 689, 0) + b

    @staticmethod
    def iter_stt(payload):
        pos = 0
        n = len(payload)
        while pos + 12 <= n:
            plen = struct.unpack('<I', payload[pos:pos + 4])[0]
            if plen < 8 or pos + plen + 4 > n:
                break
            yield payload[pos + 12:pos + plen + 4].decode('utf-8', 'replace')
            pos += plen + 4

    @staticmethod
    def send_frame(sock, opcode, payload):
        mask = os.urandom(4)
        n = len(payload)
        head = bytearray([0x80 | (opcode & 0x0F)])
        if n < 126:
            head.append(0x80 | n)
        elif n < 65536:
            head.append(0x80 | 126)
            head.extend(struct.pack('>H', n))
        else:
            head.append(0x80 | 127)
            head.extend(struct.pack('>Q', n))
        head.extend(mask)
        sock.sendall(bytes(head) + bytes(b ^ mask[i & 3] for i, b in enumerate(payload)))

    @staticmethod
    def open(host, port, timeout, on_socket=None):
        '''建立 TLS 连接并完成 WebSocket 握手, 返回 (sock, 握手后多读到的字节).'''
        raw = open_tcp(host, port, timeout=timeout, scheme='https')
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE
        try:
            ctx.set_ciphers('DEFAULT:@SECLEVEL=0')
        except Exception:
            pass
        sock = ctx.wrap_socket(raw, server_hostname=host)
        if on_socket:
            on_socket(sock)
        ws_key = base64.b64encode(os.urandom(16)).decode('ascii')
        req = (
            'GET / HTTP/1.1\r\n'
            'Host: %s:%d\r\n'
            'Upgrade: websocket\r\n'
            'Connection: Upgrade\r\n'
            'Sec-WebSocket-Key: %s\r\n'
            'Sec-WebSocket-Version: 13\r\n'
            'Origin: https://www.douyu.com\r\n'
            'User-Agent: %s\r\n\r\n' % (host, port, ws_key, UA)
        ).encode('utf-8')
        sock.sendall(req)
        buf = b''
        while b'\r\n\r\n' not in buf:
            c = sock.recv(4096)
            if not c:
                raise EOFError('handshake closed')
            buf += c
            if len(buf) > 65536:
                raise ValueError('handshake overflow')
        head, rest = buf.split(b'\r\n\r\n', 1)
        if b'101' not in head.split(b'\r\n', 1)[0]:
            raise ValueError('ws upgrade rejected')
        return sock, rest


class WsReader:
    '''带缓冲的 WebSocket 帧读取器.'''

    def __init__(self):
        self.sock = None
        self.rbuf = b''

    def attach(self, sock, rbuf=b''):
        self.sock = sock
        self.rbuf = rbuf

    def detach(self):
        self.sock = None
        self.rbuf = b''

    def recv_exact(self, cnt):
        while len(self.rbuf) < cnt:
            c = self.sock.recv(16384)
            if not c:
                raise EOFError('ws eof')
            self.rbuf += c
        out, self.rbuf = self.rbuf[:cnt], self.rbuf[cnt:]
        return out

    def recv_frame(self, head=None):
        b1, b2 = head or self.recv_exact(2)
        op = b1 & 0x0F
        ln = b2 & 0x7F
        if ln == 126:
            ln = struct.unpack('>H', self.recv_exact(2))[0]
        elif ln == 127:
            ln = struct.unpack('>Q', self.recv_exact(8))[0]
        mask = self.recv_exact(4) if (b2 & 0x80) else None
        payload = self.recv_exact(ln) if ln else b''
        if mask:
            payload = bytes(b ^ mask[i & 3] for i, b in enumerate(payload))
        return op, payload
