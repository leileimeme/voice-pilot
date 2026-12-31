#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""VoicePilot 实时语音：一直听，说完一句就转成文字写到 transcripts.jsonl。

用法：
    python voice_loop.py                # 持续监听麦克风
    python voice_loop.py --device 1     # 指定输入设备编号
    python voice_loop.py --list         # 列出可用输入设备

输出：
    每识别出一句话，追加一行 JSON 到同目录 transcripts.jsonl：
    {"ts": "...", "text": "打开记事本"}
    同时打印到标准输出，方便 Agent 轮询文件。
"""
from __future__ import annotations

import argparse
import json
import time
from pathlib import Path

import numpy as np
import sounddevice as sd

SAMPLE_RATE = 16000
FRAME_MS = 30
FRAME_LEN = SAMPLE_RATE * FRAME_MS // 1000
OUT = Path(__file__).parent / "transcripts.jsonl"
MODEL_DIR = Path(__file__).parent / "models" / "sense-voice"

_recognizer = None


def get_recognizer():
    global _recognizer
    if _recognizer is None:
        import sherpa_onnx as so

        _recognizer = so.OfflineRecognizer.from_sense_voice(
            model=str(MODEL_DIR / "model.int8.onnx"),
            tokens=str(MODEL_DIR / "tokens.txt"),
            num_threads=4,
            use_itn=True,
            language="auto",
        )
    return _recognizer


def transcribe(samples: np.ndarray) -> str:
    """samples: float32, 16k mono. 返回识别文本。"""
    rec = get_recognizer()
    s = rec.create_stream()
    s.accept_waveform(SAMPLE_RATE, samples)
    rec.decode_stream(s)
    return (s.result.text or "").strip()


def rms(x: np.ndarray) -> float:
    return float(np.sqrt(np.mean(np.square(x))) + 1e-9)


def list_devices() -> None:
    for i, d in enumerate(sd.query_devices()):
        if d["max_input_channels"] > 0:
            print(i, d["name"], "default" if i == sd.default.device[0] else "")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--device", type=int, default=None)
    ap.add_argument("--list", action="store_true")
    ap.add_argument("--threshold", type=float, default=0.012, help="语音能量阈值（越小越灵敏）")
    args = ap.parse_args()

    if args.list:
        list_devices()
        return

    print(f"🎙 监听中…（阈值 {args.threshold}，说完一句自动识别，Ctrl+C 退出）", flush=True)
    print(f"   识别结果写入 {OUT}", flush=True)

    buf: list[np.ndarray] = []
    active = False
    silence_frames = 0
    speech_frames = 0
    silence_needed = int(0.65 * 1000 / FRAME_MS)
    speech_needed = 3

    def callback(indata, _frames, _time, _status):
        nonlocal active, silence_frames, speech_frames, buf
        x = indata[:, 0].astype(np.float32).copy()
        level = rms(x)
        if not active:
            if level > args.threshold:
                speech_frames += 1
                buf.append(x)
                if speech_frames >= speech_needed:
                    active = True
                    silence_frames = 0
            else:
                speech_frames = 0
                if buf:
                    buf.clear()
        else:
            buf.append(x)
            if level < args.threshold:
                silence_frames += 1
            else:
                silence_frames = 0
            if silence_frames >= silence_needed:
                active = False
                speech_frames = 0
                audio = np.concatenate(buf)
                buf = []
                text = ""
                if len(audio) / SAMPLE_RATE > 0.25:
                    text = transcribe(audio).strip("。.，,!！?？ ")
                    if len(text) < 2:
                        text = ""
                if text:
                    rec = {"ts": time.strftime("%Y-%m-%d %H:%M:%S"), "text": text}
                    with open(OUT, "a", encoding="utf-8") as f:
                        f.write(json.dumps(rec, ensure_ascii=False) + "\n")
                    print(f"\n📝 {text}", flush=True)
                silence_frames = 0

    with sd.InputStream(samplerate=SAMPLE_RATE, channels=1, dtype="float32",
                        blocksize=FRAME_LEN, device=args.device, callback=callback):
        try:
            while True:
                time.sleep(0.2)
        except KeyboardInterrupt:
            print("\n停止监听")


if __name__ == "__main__":
    main()
