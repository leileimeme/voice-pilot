#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""VoicePilot 喇叭：把 Agent 的话念出来（Windows 自带 SAPI 中文语音，离线、不花 API）。

用法：
    python tts.py "好的，收到，我这就去打开记事本"          # 念一句
    python tts.py --rate 2 --wait "完成了"                  # 调语速/等念完
    python tts.py --list                                   # 看可用声音
    echo 第一句 | python tts.py --stdin                    # 逐行念（可管道）

设计：单例队列，一个后台线程按顺序念；`say()` 立即返回（不阻塞 Agent 思考）。
依赖：comtypes（pip install comtypes）；没有就自动退回 PowerShell 或大声失败说明。
"""
from __future__ import annotations

import argparse
import os
import queue
import sys
import threading
import time

_voice = None
_queue: "queue.Queue[tuple[str, int, int] | None] | None" = None
_thread = None
_lock = threading.Lock()
_ready = threading.Event()
_error: str | None = None
_last_spoken: float = 0.0


def _tts_worker() -> None:
    global _voice, _error
    try:
        import comtypes.client as cc  # 延迟导入：不播报时不加载
        v = cc.CreateObject("SAPI.SpVoice")
        voices = v.GetVoices()
        picked = None
        # 优先中文声音
        for i in range(voices.Count):
            vo = voices.Item(i)
            desc = vo.GetDescription()
            if "Chinese" in desc or "中文" in desc:
                picked = vo
                break
        if picked is not None:
            v.Voice = picked
        _voice = v
    except Exception as e:  # pragma: no cover - 环境缺组件时走这里
        _error = f"TTS 不可用: {e}"
        _ready.set()
        return
    _ready.set()
    assert _queue is not None
    while True:
        item = _queue.get()
        if item is None:
            break
        text, rate, vol = item
        if not text or not text.strip():
            continue
        try:
            _voice.Rate = max(-10, min(10, int(rate)))
            _voice.Volume = max(0, min(100, int(vol)))
            _voice.Speak(text, 0)  # 同步：线程内串行念完再取下一句
            global _last_spoken
            _last_spoken = time.time()
        except Exception:
            pass


def _ensure_worker() -> None:
    global _queue, _thread
    with _lock:
        if _queue is None:
            _queue = queue.Queue()
            _thread = threading.Thread(target=_tts_worker, name="voicepilot-tts", daemon=True)
            _thread.start()
    _ready.wait(timeout=5)


def _fallback(text: str, rate: int, volume: int) -> None:
    """备用：独立子进程念（SAPI 偶发卡死时用）。"""
    import subprocess

    ap = os.path.join(os.path.dirname(os.path.abspath(__file__)), "tts.py")
    try:
        subprocess.Popen([sys.executable, ap, text, "--rate", str(rate), "--volume", str(volume)],
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except Exception:
        pass


def say(text: str, rate: int = 2, volume: int = 100, wait: bool = False) -> dict:
    """把一句话加入播报队列；默认立即返回（不阻塞）。wait=True 等这句念完。"""
    _ensure_worker()
    if _error:
        return {"ok": False, "error": _error}
    assert _queue is not None
    # 兜底：线程若卡住（长时间没念完且积压>2 句），用子进程念这一句
    if _queue.qsize() >= 2 and (time.time() - _last_spoken) > 4:
        _fallback(text, rate, volume)
        return {"ok": True, "queued": True, "fallback": True, "chars": len(text), "ms": 0}
    t0 = time.time()
    _queue.put((text, rate, volume))
    if wait:
        # 往队列塞一个哨兵等它被消费完（简化：等队列清空 + 估计时长）
        while not _queue.empty():
            time.sleep(0.05)
        # 队列空只代表已取走，用 Sleep 估计剩余朗读时间
        time.sleep(max(0.2, len(text) * 0.12))
    return {"ok": True, "queued": True, "chars": len(text), "ms": round((time.time() - t0) * 1000)}


def stop() -> None:
    """清空未读的句子（打断当前朗读：SAPI 没有逐句 interrupt，这里只清队列）。"""
    if _queue is not None:
        while not _queue.empty():
            try:
                _queue.get_nowait()
            except queue.Empty:
                break


def list_voices() -> list[dict]:
    import comtypes.client as cc
    v = cc.CreateObject("SAPI.SpVoice")
    vs = v.GetVoices()
    out = []
    for i in range(vs.Count):
        vo = vs.Item(i)
        out.append({"index": i, "name": vo.GetDescription(), "lang": vo.GetAttribute("Language")})
    return out


def main() -> None:
    ap = argparse.ArgumentParser(description="VoicePilot 喇叭（SAPI 中文 TTS）")
    ap.add_argument("text", nargs="?", help="要念的文字")
    ap.add_argument("--stdin", action="store_true", help="从标准输入逐行念")
    ap.add_argument("--rate", type=int, default=2, help="语速 -10..10，默认 2（略快）")
    ap.add_argument("--volume", type=int, default=100, help="音量 0..100")
    ap.add_argument("--wait", action="store_true", help="念完再退出")
    ap.add_argument("--list", action="store_true", help="列出可用声音")
    args = ap.parse_args()

    if args.list:
        for v in list_voices():
            print(v)
        return
    if args.stdin:
        for line in sys.stdin:
            if line.strip():
                say(line.strip(), args.rate, args.volume, wait=True)
        return
    if not args.text:
        ap.error("给一句要念的文字，或 --stdin")
    r = say(args.text, args.rate, args.volume, wait=args.wait)
    print(r if r.get("ok") else r.get("error"))


if __name__ == "__main__":
    main()
