#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""统一「喇叭」：固定短语优先播真人感预渲染 wav（0ms），其余走 SAPI（~10ms）。

固定短语来自 tts_cache/natural/（由 tts_prerender.py 用神经网络音色提前合成，按文本 md5 索引）。
动态句子（模型回复等）没有预渲染，直接 SAPI 内存合成，保证延迟。

对 live.py 暴露和 FastVoice 一样的接口：speak / play_pcm / stop / busy / wait / close，
外加 speak_phrase(key_or_text, text) 方便调用固定短语。
"""
from __future__ import annotations

import hashlib
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent
NAT_DIR = ROOT / "tts_cache" / "natural"


def pkey(text: str) -> str:
    return hashlib.md5((text or "").encode("utf-8")).hexdigest()[:12]


class Voice:
    """对外统一接口。内部：SAPI 实时合成 + 预渲染 wav 播放 + 播放队列。"""

    def __init__(self, rate: int = 3, audio=None):
        from tts_fast import FastVoice
        self.fast = FastVoice(rate=rate, audio=audio)
        self._wavs: dict[str, tuple[bytes, int]] = {}
        self._lock = threading.Lock()
        self._stop_gen = 0
        self._queue: list = []          # (kind, payload, gen)
        self._wake = threading.Event()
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

    # -- 播报 -----------------------------------------------------------------
    def speak(self, text: str, prefer_wav: bool = True) -> float:
        """说一句（不阻塞）：有预渲染就播预渲染，否则 SAPI 现场合成。返回准备耗时 ms。"""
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
        pcm, ms = self.fast.synth(text)
        if pcm:
            self._enqueue(("pcm", (pcm, self.fast._sr, self.fast._ch)))
        return ms

    # -- 评审建议的统一命名（speak_fixed / speak_dynamic） -------------------
    def speak_fixed(self, text: str) -> float:
        """只播预渲染的固定短语；没有就退回动态合成，保证不哑火。"""
        with self._lock:
            has = text in self._wavs
        if not has:
            self.load_wav(text)
        return self.speak(text, prefer_wav=True)

    def speak_dynamic(self, text: str) -> float:
        """动态句：直接 SAPI 内存合成（10–20ms），不强求预渲染。"""
        return self.speak(text, prefer_wav=False)

    def is_busy(self) -> bool:
        return self.busy()

    def play_pcm(self, pcm: bytes, sr: int, ch: int = 1) -> None:
        self._enqueue(("pcm", (pcm, sr, ch)))

    def _enqueue(self, item) -> None:
        with self._lock:
            self._queue.append(item)
        self._wake.set()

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
                if kind == "pcm":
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
            self.fast.close()
        except Exception:
            pass


if __name__ == "__main__":
    v = Voice()
    for t in ["好的，收到。", "打开了。", "今天天气不错，适合出门走走。"]:
        ms = v.speak(t)
        print(f"{ms:.0f}ms {t}")
        time.sleep(0.3)
    v.wait()
    v.close()
