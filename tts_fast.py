#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""VoicePilot 快速说话（SAPI 内存合成 → waveOut 直出，~10ms 起播，带播放队列）。

和 mcp/tts.py 的区别：
  tts.py       给 Agent 的「喇叭」工具用（独立进程、方便被 MCP 调用）
  tts_fast.py  给实时语音循环用：常驻进程里合成只要 ~10ms，直接喂声卡；
               多句话排队按顺序说，支持立刻打断（stop），
               能查「还在说吗」（busy，麦克风门控用，避免自己听到自己）。

用法：
    s = FastVoice(rate=3)
    s.speak("打开了。")          # 合成 + 排队，立刻开始说（不阻塞调用方）
    s.speak("下一步，打开网页。")  # 如果上一句没说完，等它说完接着说
    s.stop()                    # 打断：清空队列 + 立即静音
    s.busy()                    # 还在说吗
    s.wait()                    # 等队列说完
"""
from __future__ import annotations

import os
import sys
import threading
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))


class FastVoice:
    def __init__(self, rate: int = 3, audio=None):
        import comtypes.client as cc
        import audio_out
        self._cc = cc
        self._out = audio or audio_out.AudioOut()
        self._lock = threading.Lock()
        self._speak_lock = threading.Lock()
        self._queue: list = []
        self._wake = threading.Event()
        self._stop_gen = 0
        self._voice = None
        self.rate = rate
        self._init_sapi()
        self._worker = threading.Thread(target=self._run, name="vp-speak", daemon=True)
        self._worker.start()

    def _init_sapi(self):
        cc = self._cc
        v = cc.CreateObject("SAPI.SpVoice")
        vs = v.GetVoices()
        for i in range(vs.Count):
            if "Chinese" in vs.Item(i).GetDescription():
                v.Voice = vs.Item(i)
                break
        v.Rate = max(-10, min(10, int(self.rate)))
        self._voice = v
        self._fmt = v.AudioOutputStream.Format
        self._orig_out = v.AudioOutputStream
        w = self._fmt.GetWaveFormatEx()
        self._sr, self._ch = int(w.SamplesPerSec), int(w.Channels)

    # -- 合成 ----------------------------------------------------------------
    def synth(self, text: str) -> tuple[bytes, float]:
        """合成到内存，返回 (pcm 16-bit, 耗时 ms)。每次新建流，保证不串音。"""
        t0 = time.time()
        with self._speak_lock:
            ms = self._cc.CreateObject("SAPI.SpMemoryStream")
            ms.Format = self._fmt
            self._voice.AudioOutputStream = ms
            try:
                self._voice.Speak(text, 0)
                data = bytes(ms.GetData())
            finally:
                self._voice.AudioOutputStream = self._orig_out
        return data, (time.time() - t0) * 1000

    # -- 播报 ----------------------------------------------------------------
    def play_pcm(self, pcm: bytes, sr: int, ch: int = 1) -> None:
        """直接播一段 16-bit PCM（如预合成好的 Kokoro / Edge 音频数据），不合成。"""
        with self._lock:
            self._queue.append((pcm, sr, ch))
        self._wake.set()

    def speak(self, text: str) -> float:
        """合成并排队（不阻塞）。返回合成耗时 ms。"""
        if not text or not text.strip():
            return 0.0
        pcm, ms = self.synth(text)
        if pcm:
            with self._lock:
                self._queue.append((pcm, self._sr, self._ch))
            self._wake.set()
        return ms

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
                    pcm, sr, ch = self._queue.pop(0)
                    gen = self._stop_gen
                if gen != self._stop_gen:
                    continue
                self._out.play_pcm(pcm, sr, ch)
                # 等这首播完（如果期间被 stop，_out 会立刻返回）
                while self._out.busy() and gen == self._stop_gen:
                    time.sleep(0.01)

    def stop(self) -> None:
        """打断：清空队列 + 立即静音。"""
        with self._lock:
            self._stop_gen += 1
            self._queue.clear()
        self._out.stop()

    def busy(self) -> bool:
        with self._lock:
            if self._queue:
                return True
        return self._out.busy()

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
            self._voice.AudioOutputStream = self._orig_out
        except Exception:
            pass


if __name__ == "__main__":
    v = FastVoice(rate=3)
    texts = sys.argv[1:] or ["好的，收到。", "打开了。", "这个问题让我想一下，请稍等。"]
    for t in texts:
        ms = v.speak(t)
        print(f"[{ms:.0f}ms] {t}", flush=True)
        time.sleep(0.4)
    v.wait()
    v.close()
