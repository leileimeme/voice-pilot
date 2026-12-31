#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""统一「喇叭」：所有播报都是晓晓（Edge 神经语音）同一个声音，离线缓存兜底。

优先级（speak 时决定）：
  1. 预渲染固定短语（tts_cache/natural/，晓晓逐字渲染，0ms 起播）
  2. 动态句（大模型回复/带博主名/下载进度）：后台用常驻 websocket 的晓晓合成
     （首字音频 ~200-350ms，与上一句播放并行，不占调用方时间），结果缓存复用
  3. 网络不通 / 冷却中：退回 SAPI（~10ms 本地）保证不哑火——唯一会换声音的情况

对 live.py 暴露和 FastVoice 一样的接口：speak / play_pcm / stop / busy / wait / close，
外加 speak_fixed / speak_dynamic / is_busy。
配置：config [voice] fixed_voice / fixed_rate（音色与语速）、dynamic_engine = "edge"|"sapi"。
"""
from __future__ import annotations

import hashlib
import queue
import threading
import time
from collections import OrderedDict
from pathlib import Path

ROOT = Path(__file__).resolve().parent
NAT_DIR = ROOT / "tts_cache" / "natural"
CACHE_MAX = 48                      # 动态句 PCM 缓存条数（超出丢最旧）


def pkey(text: str) -> str:
    return hashlib.md5((text or "").encode("utf-8")).hexdigest()[:12]


def _voice_cfg() -> dict:
    try:
        import vp_config
        return dict(vp_config.load(strict=False).get("voice") or {})
    except Exception:
        return {}


class Voice:
    """对外统一接口。内部：晓晓(edge) 实时合成 + 预渲染 wav + SAPI 兜底 + 播放队列。"""

    def __init__(self, rate: int = 3, audio=None, voice: str | None = None,
                 speech_rate: str | None = None, engine: str | None = None,
                 with_edge: bool = True):
        from tts_fast import FastVoice
        self.fast = FastVoice(rate=rate, audio=audio)
        self._wavs: dict[str, tuple[bytes, int]] = {}
        self._lock = threading.Lock()
        self._stop_gen = 0
        self._queue: list = []          # ("pcm", (pcm, sr, ch)) | ("tts", text)
        self._wake = threading.Event()
        self._cache: "OrderedDict[str, tuple[bytes, int]]" = OrderedDict()
        self._synth: dict[str, dict] = {}     # text -> {"ev": Event, "pcm": bytes, "sr": int}
        cfgv = _voice_cfg()
        self.engine = (engine or str(cfgv.get("dynamic_engine") or "edge")).lower()
        self.voice_name = voice or str(cfgv.get("fixed_voice") or "zh-CN-XiaoxiaoNeural")
        self.speech_rate = speech_rate or str(cfgv.get("fixed_rate") or "+22%")
        self._edge = None
        if with_edge and self.engine == "edge":
            try:
                from tts_edge import EdgeVoice
                self._edge = EdgeVoice(self.voice_name, self.speech_rate).start(wait=True)
                self._edge.warmup()          # 后台先握手，第一句不付握手成本
            except Exception:
                self._edge = None
        self._pf_q: "queue.Queue[str]" = queue.Queue(maxsize=32)
        self._pf = threading.Thread(target=self._prefetch_run, name="vp-tts-pf", daemon=True)
        self._pf.start()
        self._worker = threading.Thread(target=self._run, name="vp-voice", daemon=True)
        self._worker.start()

    # -- 准备 -----------------------------------------------------------------
    def load_wav(self, text: str) -> bool:
        """把预渲染 wav 读进内存；命中返回 True。"""
        p = NAT_DIR / f"{pkey(text)}.wav"
        if not p.exists():
            return False
        try:
            import numpy as np
            import soundfile as sf
            x, sr = sf.read(str(p), dtype="float32")
            if x.ndim > 1:
                x = x.mean(axis=1)
            pcm = (np.clip(x, -1, 1) * 32767).astype("<i2").tobytes()
            with self._lock:
                self._wavs[text] = (pcm, sr)
            return True
        except Exception:
            return False

    def has_wav(self, text: str) -> bool:
        with self._lock:
            return text in self._wavs

    def preload(self, texts=None) -> int:
        """启动时把常用固定短语全部读进内存（0ms 起播）。"""
        n = 0
        if texts is None:
            import tts_prerender as tp
            texts = tp.PHRASES
        for t in texts:
            if self.load_wav(t):
                n += 1
        return n

    # -- 动态句缓存 / 后台合成 ------------------------------------------------
    def _cache_get(self, text: str):
        with self._lock:
            v = self._cache.get(text)
            if v is not None:
                self._cache.move_to_end(text)
            return v

    def _cache_put(self, text: str, pcm: bytes, sr: int) -> None:
        with self._lock:
            self._cache[text] = (pcm, sr)
            self._cache.move_to_end(text)
            while len(self._cache) > CACHE_MAX:
                self._cache.popitem(last=False)
            ent = self._synth.pop(text, None)
        if ent is not None:
            ent["pcm"], ent["sr"] = pcm, sr
            ent["ev"].set()

    def _prefetch(self, text: str) -> None:
        """安排一句后台合成（同一句只合成一次）。"""
        if text in self._cache:
            return
        with self._lock:
            ent = self._synth.get(text)
            if ent is None:
                ent = {"ev": threading.Event(), "pcm": b"", "sr": 0}
                self._synth[text] = ent
            else:
                return              # 已在合成队列
        try:
            self._pf_q.put_nowait(text)
        except queue.Full:
            with self._lock:
                self._synth.pop(text, None)
            ent["ev"].set()

    def _prefetch_run(self) -> None:
        while True:
            text = self._pf_q.get()
            pcm, sr = b"", 0
            try:
                if self._edge is not None and self._edge.available():
                    pcm, sr = self._edge.synth_sync(text)
            except Exception:
                pcm, sr = b"", 0
            if pcm:
                self._cache_put(text, pcm, sr)
            else:
                # 合成失败：标记失败，让播放线程立刻走 SAPI 兜底
                with self._lock:
                    ent = self._synth.pop(text, None)
                if ent is not None:
                    ent["ev"].set()

    # -- 播报 -----------------------------------------------------------------
    def speak(self, text: str, prefer_wav: bool = True) -> float:
        """说一句（不阻塞）：预渲染直接播；动态句后台晓晓合成；兜底 SAPI。返回准备耗时 ms。"""
        if not text or not text.strip():
            return 0.0
        t0 = time.time()
        if prefer_wav:
            with self._lock:
                w = self._wavs.get(text)
            if w is None and self.load_wav(text):
                with self._lock:
                    w = self._wavs.get(text)
            if w is not None:
                pcm, sr = w
                self._enqueue(("pcm", (pcm, sr, 1)))
                return (time.time() - t0) * 1000
        if self._edge is not None:
            got = self._cache_get(text)
            if got is not None:
                self._enqueue(("pcm", (got[0], got[1], 1)))
                return (time.time() - t0) * 1000
            if self._edge.available():
                self._prefetch(text)
                self._enqueue(("tts", text))
                return (time.time() - t0) * 1000
        pcm, ms = self.fast.synth(text)
        if pcm:
            self._enqueue(("pcm", (pcm, self.fast._sr, self.fast._ch)))
        return ms

    def speak_fixed(self, text: str) -> float:
        """固定短语；没有预渲染就按动态句处理（保证不哑火）。"""
        return self.speak(text, prefer_wav=True)

    def speak_dynamic(self, text: str) -> float:
        """动态句：跳过预渲染查表（晓晓放在后台合成，不阻塞调用方）。"""
        return self.speak(text, prefer_wav=False)

    def is_busy(self) -> bool:
        return self.busy()

    def play_pcm(self, pcm: bytes, sr: int, ch: int = 1) -> None:
        self._enqueue(("pcm", (pcm, sr, ch)))

    def _enqueue(self, item) -> None:
        with self._lock:
            self._queue.append(item)
        self._wake.set()

    def _wait_synth(self, text: str, timeout: float = 5.0):
        """等一句的后台合成结果；失败返回 (b"", 0)。"""
        with self._lock:
            ent = self._synth.get(text)
        if ent is None:
            got = self._cache_get(text)
            return got if got is not None else (b"", 0)
        ent["ev"].wait(timeout)
        return ent["pcm"], ent["sr"]

    def _run(self) -> None:
        while True:
            self._wake.wait(timeout=0.5)
            if not self._wake.is_set():
                continue
            self._wake.clear()
            while True:
                with self._lock:
                    if not self._queue:
                        break
                    kind, payload = self._queue.pop(0)
                    gen = self._stop_gen
                if gen != self._stop_gen:
                    continue
                if kind == "tts":
                    text = payload
                    pcm, sr = self._wait_synth(text)
                    if gen != self._stop_gen:
                        continue
                    if not pcm:
                        # 晓晓不可用：SAPI 兜底（声音会变，但不哑火）
                        pcm, _ms = self.fast.synth(text)
                        sr = self.fast._sr
                        ch = self.fast._ch
                    else:
                        ch = 1
                    if not pcm:
                        continue
                    self.fast._out.play_pcm(pcm, sr, ch)
                    while self.fast._out.busy() and gen == self._stop_gen:
                        time.sleep(0.01)
                elif kind == "pcm":
                    pcm, sr, ch = payload
                    self.fast._out.play_pcm(pcm, sr, ch)
                    while self.fast._out.busy() and gen == self._stop_gen:
                        time.sleep(0.01)

    def stop(self) -> None:
        with self._lock:
            self._stop_gen += 1
            self._queue.clear()
        try:
            self.fast._out.stop()
        except Exception:
            pass
        try:
            self.fast.stop()
        except Exception:
            pass

    def busy(self) -> bool:
        with self._lock:
            if self._queue:
                return True
        return self.fast._out.busy()

    def wait(self, timeout: float | None = None) -> bool:
        t0 = time.time()
        while self.busy():
            if timeout is not None and time.time() - t0 > timeout:
                return False
            time.sleep(0.02)
        return True

    def close(self) -> None:
        self.stop()
        try:
            if self._edge is not None:
                self._edge.close()
        except Exception:
            pass
        try:
            self.fast.close()
        except Exception:
            pass


if __name__ == "__main__":
    v = Voice()
    for t in ["好的，收到。", "打开了。", "今天天气不错，适合出门走走。"]:
        ms = v.speak(t)
        print(f"{ms:.0f}ms {t}")
        time.sleep(0.3)
    v.wait(10)
    v.close()
