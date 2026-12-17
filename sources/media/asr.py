# -*- coding: utf-8 -*-
"""系统音频回环实时语音识别(FunASR paraformer 流式中文模型).

用 pyaudiowpatch 的 WASAPI loopback 捕获当前正在播放的声音, 重采样为 16kHz
单声道后送入 FunASR 流式模型; 模型从国内 ModelScope 自动下载, 无需 API Key。
输出定稿字幕段和正在识别的半句, 由前端映射到播放进度。
"""
import json
import os
import threading
import time

_lock = threading.Lock()
_ctl = threading.Lock()   # 串行化 start/stop, 防并发启停竞态
_model = None            # 进程级缓存(首次加载/下载模型需要一些时间)
_thread = None
_stop = None
_state = {"running": False, "error": ""}
_seq = 0
_segments = []           # [{seq, t, text}] 环形保留最近 _MAX_KEEP 条
_partial = ""            # 当前未定稿的半句
_MAX_KEEP = 400

_TARGET_RATE = 16000
_CHUNK_SECONDS = 0.6     # paraformer streaming 标准 600ms 步长
_CHUNK_BYTES = int(_TARGET_RATE * _CHUNK_SECONDS) * 2


def _load_model():
    global _model
    if _model is not None:
        return _model
    # 动态导入: 打包时不要把 torch/funasr 这类几百 MB 的可选依赖一起塞进安装包
    import importlib

    torch = importlib.import_module("torch")
    AutoModel = getattr(importlib.import_module("funasr"), "AutoModel")
    torch.set_num_threads(8)
    _model = AutoModel(model="paraformer-zh-streaming", device="cpu",
                       disable_update=True)
    return _model


def _pick_loopback(p):
    """优先取默认输出设备对应的回环。
    回环设备名通常带 " [Loopback]" 后缀, 直接等值比较会失配而选错无声设备."""
    want = None
    try:
        want = (p.get_default_output_device_info() or {}).get("name")
    except Exception:
        pass

    def norm(name):
        return (name or "").replace("[Loopback]", "").strip().lower()

    first = None
    for info in p.get_loopback_device_info_generator():
        if first is None:
            first = info
        if want and norm(info.get("name")) == norm(want):
            return info
    return first


def _clean(text):
    # FunASR 中文一般无空格; 去掉空白和首尾空白, 纯标点丢弃
    t = "".join((text or "").split())
    return t if any("\u4e00" <= c <= "\u9fff" or c.isalnum() for c in t) else ""


class _Utterance:
    # 当前句子的累积状态: 文本与静音起点
    def __init__(self):
        self.text = ''
        self.silence_since = None

    def finish(self):
        global _seq, _partial
        text = _clean(self.text)
        self.text = ''
        _partial = ''
        if text:
            with _lock:
                _seq += 1
                _segments.append({'seq': _seq, 't': time.time(), 'text': text})
                del _segments[:-_MAX_KEEP]

    def track_silence(self, rms, now):
        if rms > 250:
            self.silence_since = None
        elif self.silence_since is None:
            self.silence_since = now

    def add(self, text):
        global _partial
        if text:
            # paraformer streaming 每块返回增量文本, 拼成当前句
            self.text += text
            _partial = self.text

    def should_cut(self, now):
        # 停顿收尾, 或句子过长时主动切句, 防止字幕越滚越长
        if not self.text:
            return False
        quiet = self.silence_since is not None and now - self.silence_since > 1.0
        return quiet or len(self.text) > 64


def _recognize_block(np, model, cache, block):
    samples = np.frombuffer(block, dtype=np.int16)
    rms = float(np.sqrt(np.mean(samples.astype(np.float64) ** 2))) if len(samples) else 0.0
    wave = samples.astype(np.float32) / 32768.0
    res = model.generate(input=wave, cache=cache, is_final=False,
                         chunk_size=[0, 10, 5],
                         encoder_chunk_look_back=4,
                         decoder_chunk_look_back=1)
    return rms, _clean(res[0].get('text') if res else '')


def _capture_loop(stop_ev, np, model, stream, channels, rate, chunk, utt):
    import audioop  # Python 3.13+ 已移除, 延迟导入, 缺失时仅识别功能报错, 不影响启动
    cache = {}
    pcm = bytearray()
    while not stop_ev.is_set():
        data = stream.read(chunk, exception_on_overflow=False)
        if channels == 2:
            data = audioop.tomono(data, 2, 0.5, 0.5)
        data, _ = audioop.ratecv(data, 2, 1, rate, _TARGET_RATE, None)
        pcm.extend(data)
        if len(pcm) < _CHUNK_BYTES:
            continue
        block = bytes(pcm[:_CHUNK_BYTES])
        del pcm[:_CHUNK_BYTES]
        now = time.time()
        rms, text = _recognize_block(np, model, cache, block)
        utt.track_silence(rms, now)
        utt.add(text)
        if utt.should_cut(now):
            utt.finish()
            utt.silence_since = None


def _run(stop_ev):
    # 识别线程: 停止事件经参数传入, 不读全局 _stop, 避免新旧实例竞态覆盖
    global _thread, _stop
    err = ''
    utt = _Utterance()
    try:
        import numpy as np
        import pyaudiowpatch as pyaudio
        model = _load_model()
        p = pyaudio.PyAudio()
        try:
            dev = _pick_loopback(p)
            if not dev:
                raise RuntimeError('未找到 WASAPI 回环设备')
            rate = int(dev.get('defaultSampleRate') or 48000)
            chunk = 2400
            # WASAPI 回环通常只允许按设备声道数(2)打开; 识别器要 16k 单声道
            channels = 2 if int(dev.get('maxInputChannels') or 2) >= 2 else 1
            stream = p.open(format=pyaudio.paInt16, channels=channels, rate=rate, input=True,
                            input_device_index=dev['index'], frames_per_buffer=chunk)
            try:
                _capture_loop(stop_ev, np, model, stream, channels, rate, chunk, utt)
            finally:
                stream.stop_stream()
                stream.close()
        finally:
            p.terminate()
    except Exception as e:
        err = str(e)
    if utt.text:
        utt.finish()
    with _lock:
        _state['running'] = False
        _state['error'] = err
    # 身份判断后再清全局引用: 若 start() 已写入新实例, 绝不覆盖新句柄
    if _stop is stop_ev:
        _stop = None
    if _thread is threading.current_thread():
        _thread = None


def start():
    global _thread, _stop, _seq, _partial
    with _ctl:
        with _lock:
            if _state["running"]:
                return {"ok": True, "running": True}
        th = _thread
        if th is not None and th.is_alive():
            # 上一次实例仍在收尾: 先置停并等待, 避免双线程同时占用回环设备
            ev = _stop
            if ev is not None:
                ev.set()
            try:
                th.join(5)
            except Exception:
                pass
        try:
            _load_model()
        except Exception as e:
            return {"error": "加载 FunASR 模型失败: %s" % e}
        with _lock:
            _segments.clear()
            _seq = 0
            _state["running"] = True
            _state["error"] = ""
        _partial = ""
        ev = threading.Event()
        _stop = ev
        _thread = threading.Thread(target=_run, args=(ev,), name="MusicHubFunASR", daemon=True)
        _thread.start()
        return {"ok": True, "running": True, "engine": "funasr"}


def stop():
    with _ctl:
        ev = _stop
        th = _thread
        if ev:
            ev.set()
        if th and th.is_alive() and th is not threading.current_thread():
            try:
                th.join(3)
            except Exception:
                pass
        with _lock:
            _state["running"] = False
        return {"ok": True, "running": False}


def poll(after):
    try:
        after = int(after)
    except Exception:
        after = 0
    with _lock:
        out = [s for s in _segments if s["seq"] > after][-100:]
        return {"running": _state["running"], "error": _state["error"],
                "segments": out, "partial": _partial, "seq": _seq,
                "engine": "funasr"}
