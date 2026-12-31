#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""VoicePilot 本地离线语音（SenseVoiceSmall + sherpa-onnx）：
按回车录一段 / 录固定秒数 / 识别已有 WAV。

用法：
    python listen.py              # 回车开始录音，回车结束并识别
    python listen.py --once 5     # 录 5 秒就自动识别
    python listen.py --file a.wav # 直接识别已有 WAV
    python listen.py --stdin      # 从标准输入逐行读 WAV 路径并识别（每行输出一条）

依赖：pip install sherpa-onnx numpy sounddevice
模型：同目录 models/sense-voice/model.int8.onnx + tokens.txt（见 asr/README.md）
"""
from __future__ import annotations

import argparse
import re
import sys
import wave
from pathlib import Path

SAMPLE_RATE = 16000
HERE = Path(__file__).parent
TEMP_WAV = HERE / "record.wav"
MODEL_DIR = HERE / "models" / "sense-voice"

_recognizer = None


def _get_recognizer():
    global _recognizer
    if _recognizer is not None:
        return _recognizer
    import sherpa_onnx

    _recognizer = sherpa_onnx.OfflineRecognizer.from_sense_voice(
        model=str(MODEL_DIR / "model.int8.onnx"),
        tokens=str(MODEL_DIR / "tokens.txt"),
        num_threads=4,
        use_itn=True,
        language="auto",
    )
    return _recognizer


def _read_wav(path: str | Path) -> list[float]:
    """读 PCM WAV（16k 单声道，自动混为单声道并缩放到 [-1,1]）。"""
    import numpy as np

    with wave.open(str(path), "rb") as w:
        nch = w.getnchannels()
        width = w.getsampwidth()
        rate = w.getframerate()
        raw = w.readframes(w.getnframes())
    if width != 2:
        raise ValueError(f"只支持 16-bit PCM WAV，当前 {width * 8}-bit：{path}")
    x = np.frombuffer(raw, dtype=np.int16).astype("float32") / 32768.0
    if nch > 1:
        x = x.reshape(-1, nch).mean(axis=1)
    if rate != SAMPLE_RATE:
        n = int(round(len(x) * SAMPLE_RATE / rate))
        x = np.interp(np.linspace(0, len(x) - 1, n), np.arange(len(x)), x).astype("float32")
    return x


def transcribe(path: str | Path) -> str:
    """把 WAV 文件转成文字（去掉 SenseVoice 的 <|标签|>）。"""
    x = _read_wav(path)
    rec = _get_recognizer()
    s = rec.create_stream()
    s.accept_waveform(SAMPLE_RATE, x)
    rec.decode_stream(s)
    text = re.sub(r"<\|[^|]+\|>", "", s.result.text).strip()
    return text


def record_seconds(seconds: float = 5.0) -> Path:
    """录固定时长，返回 WAV 路径。"""
    import sounddevice as sd

    print(f"[rec] {seconds:.0f}s ...")
    audio = sd.rec(int(seconds * SAMPLE_RATE), samplerate=SAMPLE_RATE, channels=1, dtype="int16")
    sd.wait()
    with wave.open(str(TEMP_WAV), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(SAMPLE_RATE)
        w.writeframes(audio.tobytes())
    return TEMP_WAV


def record_until_enter() -> Path:
    """按回车开始，再按回车停止。"""
    import sounddevice as sd

    input("[rec] 按回车开始说话（说完再按回车停止）...")
    frames: list[bytes] = []

    def _cb(indata, _frames, _time, _status):
        frames.append(bytes(indata))

    with sd.RawInputStream(samplerate=SAMPLE_RATE, channels=1, dtype="int16", callback=_cb):
        input("  ... 正在听，说完按回车")
    with wave.open(str(TEMP_WAV), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(SAMPLE_RATE)
        w.writeframes(b"".join(frames))
    return TEMP_WAV


def main() -> None:
    ap = argparse.ArgumentParser(description="VoicePilot 本地离线语音转文字")
    ap.add_argument("--once", type=float, metavar="SECONDS", help="录指定秒数后自动识别")
    ap.add_argument("--file", help="直接识别指定 WAV 文件")
    ap.add_argument("--stdin", action="store_true", help="从标准输入读 WAV 路径并识别")
    args = ap.parse_args()

    if args.stdin:
        for line in sys.stdin:
            p = line.strip().strip('"')
            if p:
                print(transcribe(p), flush=True)
        return

    wav = args.file
    if not wav:
        wav = record_seconds(args.once) if args.once else record_until_enter()

    text = transcribe(wav)
    print(f"\n[text] {text}")


if __name__ == "__main__":
    main()
