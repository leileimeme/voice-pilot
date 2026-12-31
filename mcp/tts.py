#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""VoicePilot 喇叭：把 Agent 的话念出来——和实时语音同一个声音（晓晓，Edge 神经语音）。

音色统一：所有播报（固定短语/大模型回复/MCP 喇叭）都是 zh-CN-XiaoxiaoNeural +22%；
网络不通时自动退回 Windows 自带 SAPI，保证不哑火。

用法：
    python tts.py "好的，收到，我这就去打开记事本"          # 念一句
    python tts.py --wait "完成了"                           # 等念完
    python tts.py --list                                    # 看当前音色配置
    echo 第一句 | python tts.py --stdin                     # 逐行念（可管道）

设计：单例队列，一个后台线程按顺序念；`say()` 立即返回（不阻塞 Agent 思考）。
依赖：voice_core/tts_edge（父目录）、comtypes（SAPI 兜底）。
"""
from __future__ import annotations

import argparse
import os
import queue
import sys
import threading
import time

_HERE = os.path.dirname(os.path.abspath(__file__))
_ROOT = os.path.dirname(_HERE)
for _p in (_ROOT, _HERE):
    if _p not in sys.path:
        sys.path.insert(0, _p)

_voice = None
_queue: "queue.Queue[tuple[str, int, int] | None] | None" = None
_thread = None
_lock = threading.Lock()
_ready = threading.Event()
_error: str | None = None


def _init_voice():
    """优先统一晓晓引擎；失败退回 SAPI。"""
    try:
        from voice_core import Voice
        return Voice(with_edge=True)
    except Exception:
        return None


def _sapi_worker() -> None:
    """SAPI 兜底（晓晓模块不可用时才走）。"""
    global _error
    import comtypes.client as cc
    v = cc.CreateObject("SAPI.SpVoice")
    voices = v.GetVoices()
    for i in range(voices.Count):
        vo = voices.Item(i)
        desc = vo.GetDescription()
        if "Chinese" in desc or "中文" in desc:
            v.Voice = vo
            break
    assert _queue is not None
    while True:
        item = _queue.get()
        if item is None:
            break
        text, rate, vol = item
        if not text or not text.strip():
            continue
        try:
            v.Rate = max(-10, min(10, int(rate)))
            v.Volume = max(0, min(100, int(vol)))
            v.Speak(text, 0)
        except Exception:
            pass


def _voice_worker() -> None:
    global _error, _voice
    v = _init_voice()
    _voice = v
    if v is None:
        _error = "语音引擎不可用"
        _ready.set()
        return
    _voice = v
    _ready.set()
    assert _queue is not None
    while True:
        item = _queue.get()
        if item is None:
            break
        text, _rate, _vol = item
        if not text or not text.strip():
            continue
        try:
            v.speak(text)
        except Exception:
            try:
                v.fast.speak(text)      # 真不行再 SAPI
            except Exception:
                pass


def _ensure_worker() -> None:
    global _queue, _thread
    with _lock:
        if _queue is None:
            _queue = queue.Queue()
            _thread = threading.Thread(target=_voice_worker, name="voicepilot-tts", daemon=True)
            _thread.start()
    _ready.wait(timeout=8)


def say(text: str, rate: int = 2, volume: int = 100, wait: bool = False) -> dict:
    """把一句话加入播报队列；默认立即返回（不阻塞）。wait=True 等这句念完。"""
    _ensure_worker()
    if _error and _voice is None:
        return {"ok": False, "error": _error}
    assert _queue is not None
    t0 = time.time()
    est = max(0.6, len(text) * 0.11) if _voice is not None else max(0.2, len(text) * 0.12)
    _queue.put((text, rate, volume))
    if wait:
        time.sleep(est)
        if _voice is not None:
            try:
                _voice.wait(timeout=est + 4.0)
            except Exception:
                pass
    return {"ok": True, "queued": True, "chars": len(text), "engine": "xiaoxiao" if _voice is not None else "sapi",
            "ms": round((time.time() - t0) * 1000)}


def stop() -> None:
    """打断：清空未读队列 + 立刻停播。"""
    if _queue is not None:
        while not _queue.empty():
            try:
                _queue.get_nowait()
            except queue.Empty:
                break
    if _voice is not None:
        try:
            _voice.stop()
        except Exception:
            pass


def list_voices() -> list[dict]:
    cfg = {}
    try:
        import vp_config
        cfg = dict((vp_config.load(strict=False).get("voice") or {}))
    except Exception:
        pass
    return [{"engine": "edge", "voice": cfg.get("fixed_voice", "zh-CN-XiaoxiaoNeural"),
             "rate": cfg.get("fixed_rate", "+22%"),
             "note": "统一晓晓；网络不通时自动退回 Windows SAPI"}]


def main() -> None:
    ap = argparse.ArgumentParser(description="VoicePilot 喇叭（晓晓，统一音色）")
    ap.add_argument("text", nargs="?", help="要念的文字")
    ap.add_argument("--stdin", action="store_true", help="从标准输入逐行念")
    ap.add_argument("--rate", type=int, default=2, help="（兼容保留）SAPI 语速 -10..10")
    ap.add_argument("--volume", type=int, default=100, help="音量 0..100")
    ap.add_argument("--wait", action="store_true", help="念完再退出")
    ap.add_argument("--list", action="store_true", help="显示当前音色")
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
