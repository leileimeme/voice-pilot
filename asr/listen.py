#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""VoicePilot 本地离线语音：按一下开始听，说完自动转文字。

用法：
    python listen.py              # 回车开始录音，回车结束并识别
    python listen.py --once       # 录 5 秒就自动识别（不用按回车）
    python listen.py --stdin      # 从标准输入读 WAV 路径来识别（给脚本/Agent 用）

依赖：
    pip install funasr sounddevice
    模型 SenseVoiceSmall 首次运行会从魔搭下载（约 256MB），之后离线可用。
"""
from __future__ import annotations

import argparse
import sys
import wave
from pathlib import Path

SAMPLE_RATE = 16000
TEMP_WAV = Path(__file__).parent / "record.wav"

_model = None


def _load_model():
    global _model
    if _model is not None:
        return _model
    from funasr import AutoModel  # 延迟导入：不录音的路径不加载 torch

    _model = AutoModel(model="iic/SenseVoiceSmall", device="cpu", disable_update=True)
    return _model


def transcribe(wav_path: str | Path) -> str:
    """把 WAV 文件转成文字。"""
    from funasr.utils.postprocess_utils import rich_transcription_postprocess

    res = _load_model().generate(input=str(wav_path), language="auto", use_itn=True)
    text = rich_transcription_postprocess(res[0]["text"])
    # SenseVoice 会带 <|zh|><|NEUTRAL|> 之类的标签，去掉
    import re

    text = re.sub(r"<\|[^|]+\|>", "", text).strip()
    return text


def record_seconds(seconds: float = 5.0) -> Path:
    """录固定时长，返回 WAV 路径。"""
    import sounddevice as sd

    print(f"🎙 开始录音（{seconds:.0f} 秒）…")
    audio = sd.rec(int(seconds * SAMPLE_RATE), samplerate=SAMPLE_RATE, channels=1, dtype="int16")
    sd.wait()
    print("✓ 录音完成")
    with wave.open(str(TEMP_WAV), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(SAMPLE_RATE)
        w.writeframes(audio.tobytes())
    return TEMP_WAV


def record_until_enter() -> Path:
    """按回车开始，再按回车停止。"""
    import sounddevice as sd

    input("🎙 按回车开始说话（说完再按回车停止）…")
    frames: list[bytes] = []

    def _cb(indata, _frames, _time, _status):
        frames.append(bytes(indata))

    with sd.RawInputStream(samplerate=SAMPLE_RATE, channels=1, dtype="int16", callback=_cb):
        input("   … 正在听，说完按回车")
    with wave.open(str(TEMP_WAV), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(SAMPLE_RATE)
        w.writeframes(b"".join(frames))
    return TEMP_WAV


def main() -> None:
    ap = argparse.ArgumentParser(description="VoicePilot 本地离线语音转文字")
    ap.add_argument("--once", type=float, metavar="SECONDS", help="录指定秒数后自动识别")
    ap.add_argument("--stdin", action="store_true", help="从标准输入读 WAV 路径并识别")
    ap.add_argument("--file", help="直接识别指定 WAV 文件")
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
    print(f"\n📝 {text}")
    try:
        import subprocess

        subprocess.run(["clip.exe"], input=text.encode("utf-16-le"), check=False)
        print("（已复制到剪贴板）")
    except Exception:
        pass


if __name__ == "__main__":
    main()
