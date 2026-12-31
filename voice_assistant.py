#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""VoicePilot 语音助手：说一句话 → 本地识别 → 写指令文件 → 本机 Agent 轮询执行 → 喇叭播报。

为什么这么做：Agent（WorkBuddy）没有“耳朵”去直接听麦克风，但它有文件系统。
所以这里做一条「文件队列」管道：
    voice_assistant.py  --说-->  ear/command.json（最新一条指令）
    轮询器/Agent         --读-->  ear/command.json 并处理
    处理中              --写-->  ear/status.json {"state": "working", "note": "打开记事本中"}
    Agent              --说-->  tts.py / speak 工具 → 喇叭
最终由 Agent 自己调用 MCP 工具执行；本脚本只负责“耳朵”。

用法：
    python voice_assistant.py --list            # 看麦克风
    python voice_assistant.py                   # 持续听（默认麦克风），每句写 command.json
    python voice_assistant.py --device 1 --threshold 0.012
    python voice_assistant.py --say "你好"       # 只播报一句（测喇叭）
    python voice_assistant.py --status          # 看当前指令/状态文件
    python voice_assistant.py --relay           # 不用麦克风：只盯 command.json 并念 Agent 写的 status.note
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

import numpy as np
import sounddevice as sd

ROOT = Path(__file__).resolve().parent
ASR = ROOT / "asr"
sys.path.insert(0, str(ASR))
sys.path.insert(0, str(ROOT / "mcp"))

SAMPLE_RATE = 16000
FRAME_MS = 30
FRAME_LEN = SAMPLE_RATE * FRAME_MS // 1000
EAR = ROOT / "ear"
CMD = EAR / "command.json"
STATUS = EAR / "status.json"
LOG = EAR / "events.jsonl"
SILENCE_NEEDED = int(0.65 * 1000 / FRAME_MS)
SPEECH_NEEDED = 3


def _log_event(kind: str, text: str) -> None:
    EAR.mkdir(exist_ok=True)
    with open(LOG, "a", encoding="utf-8") as f:
        f.write(json.dumps({"ts": time.strftime("%Y-%m-%d %H:%M:%S"), "kind": kind, "text": text},
                           ensure_ascii=False) + "\n")


def _say(text: str) -> None:
    try:
        import tts
        tts.say(text, rate=3, wait=False)
    except Exception as e:  # pragma: no cover
        print(f"[say] 失败: {e}", flush=True)


def _poll_status():
    """每 2 秒看一次 Agent 写来的状态，念出来（state=working / done）。"""
    last = None
    while True:
        try:
            if STATUS.exists():
                s = json.loads(STATUS.read_text(encoding="utf-8"))
                key = (s.get("ts"), s.get("state"), s.get("note"))
                if key != last and s.get("note"):
                    last = key
                    _say(str(s["note"]))
        except Exception:
            pass
        time.sleep(2)


def relay() -> None:
    """无麦克风模式：盯着 command.json 的变化就念「收到」，盯着 status.json 念状态。"""
    EAR.mkdir(exist_ok=True)
    print(f"[relay] 盯着 {CMD} 与 {STATUS}…", flush=True)
    seen_cmd = None
    seen_status = None
    while True:
        if CMD.exists():
            try:
                c = json.loads(CMD.read_text(encoding="utf-8"))
            except Exception as e:
                print(f"[relay] 读 command.json 失败: {e}", flush=True)
                c = None
            if c:
                key = f"{c.get('ts')}|{c.get('text')}"
                if key != seen_cmd and c.get("text"):
                    seen_cmd = key
                    print(f"[relay] 听到: {c['text']}", flush=True)
                    _say("收到。")
                    _log_event("relay-command", c["text"])
        if STATUS.exists():
            try:
                st = json.loads(STATUS.read_text(encoding="utf-8"))
            except Exception as e:
                print(f"[relay] 读 status.json 失败: {e}", flush=True)
                st = None
            if st:
                key = f"{st.get('ts')}|{st.get('note')}"
                if st.get("note") and key != seen_status:
                    seen_status = key
                    print(f"[relay] 状态: {st['note']}", flush=True)
                    _say(str(st["note"]))
                    _log_event("relay-status", str(st["note"]))
        time.sleep(1.0)


def main() -> None:
    ap = argparse.ArgumentParser(description="VoicePilot 语音助手（耳朵）")
    ap.add_argument("--device", type=int, default=None, help="麦克风编号（--list 查看）")
    ap.add_argument("--threshold", type=float, default=0.012, help="语音能量阈值（越小越灵敏）")
    ap.add_argument("--list", action="store_true", help="列出输入设备")
    ap.add_argument("--say", metavar="TEXT", help="只播报一句（测喇叭）")
    ap.add_argument("--status", action="store_true", help="查看指令/状态文件")
    ap.add_argument("--once", action="store_true", help="只识别一句就退出（测试用）")
    ap.add_argument("--relay", action="store_true", help="无麦克风：只盯文件队列做播报")
    args = ap.parse_args()

    if args.say:
        _say(args.say)
        time.sleep(max(0.5, len(args.say) * 0.1))
        return
    if args.relay:
        relay()
        return
    if args.status:
        for name, p in (("command", CMD), ("status", STATUS)):
            print(name, "=", p.read_text(encoding="utf-8") if p.exists() else "(无)")
        return
    if args.list:
        for i, d in enumerate(sd.query_devices()):
            if d["max_input_channels"] > 0:
                print(i, d["name"], "default" if i == sd.default.device[0] else "")
        return

    from voice_loop import transcribe, rms

    EAR.mkdir(exist_ok=True)
    import threading
    threading.Thread(target=_poll_status, daemon=True).start()
    print(f"[voice] 监听中（阈值 {args.threshold}）→ 指令写入 {CMD}", flush=True)
    _say("语音助手已启动。")

    buf: list[np.ndarray] = []
    active = False
    silence_frames = 0
    speech_frames = 0
    done = False

    def callback(indata, _frames, _time, _status):
        nonlocal active, silence_frames, speech_frames, buf, done
        x = indata[:, 0].astype(np.float32).copy()
        level = rms(x)
        if not active:
            if level > args.threshold:
                speech_frames += 1
                buf.append(x)
                if speech_frames >= SPEECH_NEEDED:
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
            if silence_frames >= SILENCE_NEEDED:
                active = False
                speech_frames = 0
                audio = np.concatenate(buf)
                buf = []
                text = ""
                if len(audio) / SAMPLE_RATE > 0.25:
                    text = transcribe(audio).strip("。.，,!！?？ ")
                    if len(text) < 2:
                        text = ""
                silence_frames = 0
                if text:
                    rec = {"ts": time.strftime("%Y-%m-%d %H:%M:%S"), "text": text}
                    CMD.write_text(json.dumps(rec, ensure_ascii=False), encoding="utf-8")
                    _log_event("heard", text)
                    print(f"\n[heard] {text}", flush=True)
                    _say("收到。")
                if args.once:
                    done = True

    with sd.InputStream(samplerate=SAMPLE_RATE, channels=1, dtype="float32",
                        blocksize=FRAME_LEN, device=args.device, callback=callback):
        try:
            while not done:
                time.sleep(0.2)
        except KeyboardInterrupt:
            print("\n[voice] 停止")


if __name__ == "__main__":
    main()
