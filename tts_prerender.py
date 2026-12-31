#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""把固定短语用「真人感神经音色」提前合成好，放进 tts_cache/natural/（按文本 md5 命名）。

为什么固定短语要预渲染：每句临时建连接握手要 ~700ms，实时对话等不起；
预渲染成 wav 后播的时候 0ms 起播。动态句子走 tts_edge.py 常驻 websocket 实时合成（首字 ~0.2-0.35s）。

用法：
    python tts_prerender.py              # 只补缺的
    python tts_prerender.py --force      # 全部重做
需要代理（HTTPS_PROXY，默认试 http://127.0.0.1:7890）。
"""
from __future__ import annotations

import asyncio
import hashlib
import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))
NAT_DIR = ROOT / "tts_cache" / "natural"
def _cfg_voice() -> tuple[str, str]:
    """音色/语速从 config/default.toml [voice] 读，可在 local.toml 覆盖。"""
    try:
        import vp_config
        v = (vp_config.load(strict=False).get("voice") or {})
        return (str(v.get("fixed_voice") or "zh-CN-XiaoxiaoNeural"),
                str(v.get("fixed_rate") or "+22%"))
    except Exception:
        return "zh-CN-XiaoxiaoNeural", "+22%"


VOICE, RATE = _cfg_voice()

# 所有会「张口就说」的固定短语（来自 config / fastcore / voice_ops）
PHRASES = [
    # 唤醒/应答/静默
    "好的，收到。", "让我想一下，请稍等。", "我在。", "好的，我安静。",
    "语音助手准备好了，喊我 Hey Buddy。",
    # 快路径：先应一声
    "好的，这就打开。", "好的，这就给你打开网页。", "好的，我这就搜。",
    "好的，这就打开设置。", "好的，这就调。", "好的，这就锁屏。",
    # 快路径：做完回一句
    "打开了。", "网页打开了。", "搜好了。", "设置页打开了。", "调好了。", "锁上了。",
    # B 站链路
    "好的，我去看看。", "打开了哔哩哔哩。", "打开了搜索结果。", "好，开始下载。",
    "下载好了，放在下载文件夹里。", "没下成，网络有点问题。",
    # 网络慢兜底
    "网络有点慢，你再说一遍好吗？",
    # 兜底 / 失败
    "这个问题我暂时没想好。", "这个没做成，等会儿再试一次吧。", "桌面上没看到什么软件图标。",
]


def key(text: str) -> str:
    return hashlib.md5(text.encode("utf-8")).hexdigest()[:12]


def path_of(text: str) -> Path:
    return NAT_DIR / f"{key(text)}.wav"


async def _one(text: str, out: Path) -> None:
    import edge_tts
    comm = edge_tts.Communicate(text, VOICE, rate=RATE)
    with tempfile.NamedTemporaryFile(suffix=".mp3", delete=False) as f:
        tmp = f.name
    try:
        await comm.save(tmp)
        import soundfile as sf
        x, sr = sf.read(tmp, dtype="float32")
        if x.ndim > 1:
            x = x.mean(axis=1)
        NAT_DIR.mkdir(parents=True, exist_ok=True)
        sf.write(str(out), x, sr, subtype="PCM_16")
    finally:
        try:
            os.remove(tmp)
        except OSError:
            pass


async def main(force: bool) -> None:
    todo = [p for p in PHRASES if force or not path_of(p).exists()]
    print(f"need {len(todo)} / {len(PHRASES)} phrases")
    for p in todo:
        out = path_of(p)
        for attempt in range(3):
            try:
                await _one(p, out)
                print("ok", out.name, p)
                break
            except Exception as e:
                print("retry", p, e)
                await asyncio.sleep(1.0)
        else:
            print("FAIL", p)


if __name__ == "__main__":
    asyncio.run(main("--force" in sys.argv))
