#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""VoicePilot 真人感语音（Kokoro 多语言模型，本地离线，不联网、不花钱）。

模型目录：voice-pilot/.cache/kokoro/kokoro-multi-lang-v1_0（下载见 docs/VOICE.md）
  model.onnx / voices.bin / tokens.txt / lexicon-us-en.txt / lexicon-zh.txt
  espeak-ng-data / dict / phone-zh.fst / date-zh.fst

和 SAPI 的分工：
  - 固定短语（收到/想一下/我在/安静）：离线预渲染成 wav 放 tts_cache/natural/，播放是 0ms
  - 动态句子（模型回复）：本模块在后台合成（~0.6-1.3s/句），比 SAPI 慢但听起来像真人

用法：
    k = KokoroVoice(sid=50)
    k.say("今天天气不错，适合出门走走。")   # 后台合成 + 排队播放（不阻塞）
    k.stop()
"""
from __future__ import annotations

import os
import queue
import sys
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent
MODEL_DIR = ROOT / ".cache" / "kokoro" / "kokoro-multi-lang-v1_0"
FFPROBE = None


class KokoroVoice:
    def __init__(self, sid: int = 50, speed: float = 1.05, out=None):
        self.sid = sid
        self.speed = speed
        self._tts = None
        self._out = out
        self._q: "queue.Queue[tuple[str, int]]" = queue.Queue()
        self._stop_gen = 0
        self._lock = threading.Lock()
        self.ready = threading.Event()
        self.error = None
        threading.Thread(target=self._load, daemon=True).start()
        threading.Thread(target=self._work, daemon=True).start()

    def _load(self):
        try:
            import sherpa_onnx
            d = str(MODEL_DIR)
            cfg = sherpa_onnx.OfflineTtsConfig(
                model=sherpa_onnx.OfflineTtsModelConfig(
                    kokoro=sherpa_onnx.OfflineTtsKokoroModelConfig(
                        model=f"{d}/model.onnx", voices=f"{d}/voices.bin",
                        tokens=f"{d}/tokens.txt", data_dir=f"{d}/espeak-ng-data",
                        dict_dir=f"{d}/dict",
                        lexicon=f"{d}/lexicon-us-en.txt,{d}/lexicon-zh.txt",
                        lang="zh"),
                    num_threads=4, provider="cpu"),
                rule_fsts=f"{d}/phone-zh.fst,{d}/date-zh.fst", max_num_sentences=1)
            self._tts = sherpa_onnx.OfflineTts(cfg)
        except Exception as e:  # 模型没下/缺文件
            self.error = f"{e}"
        self.ready.set()

    def _work(self):
        while True:
            text, gen = self._q.get()
            if gen != self._stop_gen:
                continue
            if self._tts is None:
                continue
            try:
                a = self._tts.generate(text, sid=self.sid, speed=self.speed)
                import numpy as np
                import soundfile as sf
                import io
                x = np.array(a.samples, dtype=np.float32)
                buf = io.BytesIO()
                sf.write(buf, x, a.sample_rate, format="WAV", subtype="PCM_16")
                buf.seek(0)
                if gen != self._stop_gen:
                    continue
                # 用 waveOut 播放：读 16bit PCM
                import audio_out
                if self._out is not None:
                    self._out.play_pcm(buf.getvalue()[44:], a.sample_rate, 1)
            except Exception as e:
                print(f"[kokoro] 合成失败: {e}", file=sys.stderr)

    def say(self, text: str) -> None:
        """排队合成并播放（不阻塞）。"""
        with self._lock:
            self._q.put((text, self._stop_gen))

    def stop(self) -> None:
        with self._lock:
            self._stop_gen += 1
            try:
                while True:
                    self._q.get_nowait()
            except Exception:
                pass
        if self._out is not None:
            self._out.stop()

    def busy(self) -> bool:
        return not self._q.empty() or (self._out.busy() if self._out is not None else False)


if __name__ == "__main__":
    import audio_out
    o = audio_out.AudioOut()
    k = KokoroVoice(sid=int(sys.argv[1]) if len(sys.argv) > 1 else 50, out=o)
    k.ready.wait(30)
    print("ready, error:", k.error)
    text = sys.argv[2] if len(sys.argv) > 2 else "你好，我是你的语音助手，今天天气不错。"
    k.say(text)
    time.sleep(0.5)
    while k.busy():
        time.sleep(0.1)
