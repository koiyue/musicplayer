# -*- coding: utf-8 -*-
"""网易云 weapi 加密: 纯标准库 AES-128-CBC + RSA(Android 端无 cryptography 依赖)."""
import base64
import json
import random

from .constants import WEAPI_EXP, WEAPI_IV, WEAPI_MODULUS, WEAPI_PRESET_KEY

_RCON = (0x01, 0x02, 0x04, 0x08, 0x10, 0x20, 0x40, 0x80, 0x1B, 0x36)
_ALPHA = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789"


def _rotl8(x, n):
    return ((x << n) | (x >> (8 - n))) & 0xFF


def _build_sbox():
    """按 Rijndael 有限域生成 S 盒, 避免硬编码 256 项表."""
    sbox = [0] * 256
    p = q = 1
    while True:
        p = (p ^ ((p << 1) & 0xFF) ^ (0x1B if p & 0x80 else 0)) & 0xFF
        q ^= (q << 1) & 0xFF
        q ^= (q << 2) & 0xFF
        q ^= (q << 4) & 0xFF
        if q & 0x80:
            q ^= 0x09
        x = q ^ _rotl8(q, 1) ^ _rotl8(q, 2) ^ _rotl8(q, 3) ^ _rotl8(q, 4)
        sbox[p] = x ^ 0x63
        if p == 1:
            break
    sbox[0] = 0x63
    return sbox


_SBOX = _build_sbox()


class Aes128Cbc:
    """AES-128-CBC + PKCS#7."""

    @staticmethod
    def _xtime(b):
        return ((b << 1) ^ (0x1B if b & 0x80 else 0)) & 0xFF

    @classmethod
    def _expand_key(cls, key):
        w = [list(key[i:i + 4]) for i in range(0, 16, 4)]
        for i in range(4, 44):
            temp = list(w[i - 1])
            if i % 4 == 0:
                temp = temp[1:] + temp[:1]
                temp = [_SBOX[b] for b in temp]
                temp[0] ^= _RCON[i // 4 - 1]
            w.append([w[i - 4][j] ^ temp[j] for j in range(4)])
        return w

    @staticmethod
    def _add_round_key(state, rk, rnd):
        for c in range(4):
            word = rk[rnd * 4 + c]
            for r in range(4):
                state[4 * c + r] ^= word[r]

    @staticmethod
    def _shift_rows(state):
        out = list(state)
        for r in range(4):
            for c in range(4):
                out[4 * c + r] = state[4 * ((c + r) % 4) + r]
        return out

    @classmethod
    def _mix_columns(cls, state):
        xt = cls._xtime
        for c in range(4):
            i = 4 * c
            a0, a1, a2, a3 = state[i], state[i + 1], state[i + 2], state[i + 3]
            state[i] = xt(a0) ^ (xt(a1) ^ a1) ^ a2 ^ a3
            state[i + 1] = a0 ^ xt(a1) ^ (xt(a2) ^ a2) ^ a3
            state[i + 2] = a0 ^ a1 ^ xt(a2) ^ (xt(a3) ^ a3)
            state[i + 3] = (xt(a0) ^ a0) ^ a1 ^ a2 ^ xt(a3)
        return state

    @classmethod
    def _encrypt_block(cls, block, rk):
        state = list(block)
        cls._add_round_key(state, rk, 0)
        for rnd in range(1, 10):
            state = [_SBOX[b] for b in state]
            state = cls._shift_rows(state)
            state = cls._mix_columns(state)
            cls._add_round_key(state, rk, rnd)
        state = [_SBOX[b] for b in state]
        state = cls._shift_rows(state)
        cls._add_round_key(state, rk, 10)
        return state

    @classmethod
    def encrypt(cls, data, key, iv):
        rk = cls._expand_key(key)
        pad = 16 - len(data) % 16
        data = bytes(data) + bytes([pad]) * pad
        out = bytearray()
        prev = list(iv)
        for off in range(0, len(data), 16):
            block = [data[off + i] ^ prev[i] for i in range(16)]
            enc = cls._encrypt_block(block, rk)
            out.extend(enc)
            prev = enc
        return bytes(out)


class WeapiCipher:
    """weapi 请求体加密: 两层 AES + RSA 加密随机密钥."""

    @staticmethod
    def rsa(secret):
        """encSecKey: 倒序密钥 -> 大整数 -> RSA(e=65537) -> 256 位十六进制."""
        m = int.from_bytes(secret[::-1], "big")
        c = pow(m, WEAPI_EXP, int(WEAPI_MODULUS, 16))
        return "%0256x" % c

    @classmethod
    def encrypt(cls, payload):
        text = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        secret = "".join(random.choice(_ALPHA) for _ in range(16)).encode("ascii")
        first = base64.b64encode(Aes128Cbc.encrypt(text, WEAPI_PRESET_KEY, WEAPI_IV))
        params = base64.b64encode(Aes128Cbc.encrypt(first, secret, WEAPI_IV)).decode()
        return {"params": params, "encSecKey": cls.rsa(secret)}
