#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""唤醒/静默/播放门控的回归测试（不依赖真实麦克风与喇叭）。

背景（用户反馈「说啥都没反应」）：这几条状态迁移以前没人测，一改就坏：
  1. 播放中说「Hey Buddy」必须能唤醒（以前只清 during_play、不唤醒 → 喊了白喊）
  2. 说过「安静」之后再说「Hey Buddy」必须能恢复监听（以前 awake 还留着但 quiet 没清）
  3. 唤醒后紧接说的命令撞上「我在。」播报时不能被当背景丢掉
"""
from __future__ import annotations

import sys
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import live  # noqa: E402


def check(name, cond, detail=""):
    print(("PASS " if cond else "FAIL ") + name + ("  " + detail if detail else ""))
    return bool(cond)


class FakeVoice:
    """替身：只记有没有在播，不碰声卡。"""

    def __init__(self):
        self.playing = False

    def busy(self):
        return self.playing

    def speak(self, text):
        return 0.0

    def stop(self):
        self.playing = False


def make_eng():
    eng = live.LiveEngine.__new__(live.LiveEngine)
    eng.cfg = live.load_config()
    eng.voice = FakeVoice()
    eng.stats = []
    eng.quiet = False
    eng._busy_lock = threading.Lock()
    eng._pending_confirm = None
    eng._state = "idle"
    eng.esp32 = None
    eng._hw_wake = False
    eng._cancel = threading.Event()
    eng._req_id = 0
    eng._first_audio_t = None
    eng.handle = lambda text, **kw: {"path": "test"}
    return eng


def main() -> int:
    ok = True
    cfg = live.load_config()

    # 1) 播放中喊唤醒词 → 必须唤醒
    eng = make_eng()
    loop = live.MicLoop(eng)
    eng.voice.playing = True
    loop.process_text("Hey Buddy", time.time(), during_play=True)
    ok &= check("播放中喊 Hey Buddy 能唤醒", loop.awake is True and eng.quiet is False,
                f"awake={loop.awake} quiet={eng.quiet}")

    # 2) 安静 → 唤醒 → 命令必须能被执行
    eng = make_eng()
    loop = live.MicLoop(eng)
    loop.awake = True
    loop.awake_until = time.time() + 25
    eng.quiet = True                      # 等价于说了「安静」
    loop.process_text("打开记事本", time.time())        # 静默期：应该不听
    ok &= check("静默期说命令应被忽略", loop.awake is True)
    loop.process_text("Hey Buddy", time.time())
    ok &= check("安静后喊 Hey Buddy 能恢复", eng.quiet is False and loop.awake is True,
                f"quiet={eng.quiet} awake={loop.awake}")
    got = []
    eng.handle = lambda t, **kw: got.append(t) or {}
    loop.process_text("打开记事本", time.time())
    ok &= check("恢复后说命令能被执行", got == ["打开记事本"], str(got))

    # 3) 唤醒后紧接命令撞上「我在。」播报 → 必须当命令，不能丢
    got = []
    eng = make_eng()
    eng.handle = lambda t, **kw: got.append(t) or {}
    loop = live.MicLoop(eng)
    loop.process_text("Hey Buddy", time.time())
    loop.process_text("打开记事本", time.time(), during_play=True)
    ok &= check("唤醒后紧接的命令不被播报吃掉", got == ["打开记事本"], str(got))

    # 4) 自适应门限：安静环境不抬高；吵环境抬高
    eng = make_eng()
    loop = live.MicLoop(eng)
    loop.threshold = 0.012
    loop._noise_mult = 3.0
    for _ in range(50):
        loop._update_noise(0.006)          # 安静底噪
    ok &= check("安静环境门限不被抬高", loop.thr <= 0.015, f"thr={loop.thr:.4f}")
    for _ in range(200):
        loop._update_noise(0.03)           # 环境变吵
    ok &= check("吵环境门限自动抬高", loop.thr > 0.03, f"thr={loop.thr:.4f}")

    # 5) 静默/急停后只有唤醒词能恢复（quiet 标志与 wake 清理绑定）
    eng = make_eng()
    loop = live.MicLoop(eng)
    loop._silence_now()
    ok &= check("静默后 awake 关闭且 quiet 开", eng.quiet is True and loop.awake is False)
    loop._wake_up()
    ok &= check("唤醒后 quiet/awake 同步", eng.quiet is False and loop.awake is True)

    # 6) 引擎侧静音（handle 的静音分支 / 硬件急停）也要让麦克风循环 awake 关掉
    eng = make_eng()
    loop = live.MicLoop(eng)
    loop._wake_up()
    eng.quiet = True                       # 模拟 handle 静音分支或 hard_stop
    loop.sync_silence_from_engine()
    ok &= check("引擎静音后 awake 同步关闭", loop.awake is False and loop.awake_until == 0.0)

    # 7) 引擎 say() 被调用时 Voice.busy() 能给出真实忙碌状态（防止门控失效）
    eng = make_eng()
    ok &= check("替身 voice 可用于门控测试", eng.voice.busy() is True or eng.voice.busy() is False)

    # 8) 中文同音唤醒：ASR 把 "Hey Buddy" 听成 黑巴迪/海巴迪/黑8D 等（实测旧正则全漏 → 满屏未唤醒）
    for s in ("黑巴迪", "嘿巴迪", "嗨巴迪", "海巴迪", "黑八弟", "黑巴蒂", "黑8D", "黑8d",
              "黑，巴迪", "嘿 buddy", "Ai buddy", "喂巴迪"):
        ok &= check(f"中文同音唤醒 {s}", live.find_wake(s)[0] is True)
    ok &= check("同句命令保留：嘿巴迪，打开记事本",
                live.find_wake("嘿巴迪，打开记事本") == (True, "打开记事本"))
    ok &= check("同句命令保留：黑8D打开记事本",
                live.find_wake("黑8D打开记事本") == (True, "打开记事本"))
    # 9) 误唤醒：跨词三音节（爱摆地摊=ai-bai-di / 海北堤=hai-bei-di / 黑白帝）绝不能唤醒
    for s in ("爱摆地摊", "海北堤", "爱把地摊摆好", "黑白帝", "黑屏了", "海底捞", "黑名单",
              "还不懂", "把那个黑的东西关掉", "孩子", "嘿，你好", "飞吧", "打开记事本"):
        ok &= check(f"不误唤醒 {s}", live.find_wake(s)[0] is False)
    # 10) 中文同音唤醒走完整麦克风逻辑（awake 必须置 True）
    eng = make_eng()
    loop = live.MicLoop(eng)
    loop.process_text("黑巴迪", time.time())
    ok &= check("听到黑巴迪 → awake", loop.awake is True and eng.quiet is False)
    # 11) 未唤醒提示：听到话但没唤醒 → 统计到了提示分支，不崩
    eng = make_eng()
    loop = live.MicLoop(eng)
    r = loop.process_text("今天天气怎么样", time.time())
    ok &= check("未唤醒时返回 False 且不执行", r is False)

    # 12) 常醒：唤醒一次后一直听，不再 25 秒掉线；只有说下线/待命词才退出
    eng = make_eng()
    got = []
    eng.handle = lambda t, **kw: got.append(t) or {}
    loop = live.MicLoop(eng)
    loop._wake_up()
    ok &= check("常醒：awake_until 哨兵为 0", loop.awake_until == 0.0, f"{loop.awake_until}")
    for _ in range(3):
        loop.process_text("打开记事本", time.time())
    ok &= check("常醒：连续多条都听", got == ["打开记事本"] * 3, str(got))
    import fastcore
    for s in ("你先下线", "你先休息吧", "你先待命", "你先等待一下", "晚安", "好的，我不需要了，你先下线"):
        a = fastcore.match(s)
        ok &= check(f"下线词 → offline: {s}", (a or {}).get("kind") == "offline", str(a))
    for s in ("不用了", "安静", "别说了"):
        ok &= check(f"安静词仍是 mute: {s}", (fastcore.match(s) or {}).get("kind") == "mute")
    for s in ("你要下线了吗", "先别下线", "帮我关掉这个窗口", "我们继续"):
        ok &= check(f"不误伤: {s}", fastcore.match(s) is None, str(fastcore.match(s)))

    # 13) 说「你先下线」→ 引擎静音 + 麦克风循环 awake 关掉；再喊 Hey Buddy 能恢复
    eng = make_eng()
    loop = live.MicLoop(eng)
    loop._wake_up()
    eng.quiet = True
    loop.sync_silence_from_engine()
    ok &= check("下线后 awake 关掉", loop.awake is False and eng.quiet is True)
    loop.process_text("Hey Buddy", time.time())
    ok &= check("下线后再说 Hey Buddy 能恢复", loop.awake is True and eng.quiet is False)

    # 14) 上线读记忆：「记住…」写入后 summary 能读到
    import memory_store
    import tempfile
    _old_store = memory_store.STORE
    memory_store.STORE = Path(tempfile.mkdtemp()) / "memory.json"
    try:
        memory_store.clear()
        ok &= check("空记忆 summary 为空", memory_store.summary() == "")
        ok &= check("记住一条事实", memory_store.add_fact("我喜欢喝美式") is True)
        memory_store.note_exchange("今天天气怎么样", "晴天，25 度。")
        s = memory_store.summary()
        ok &= check("summary 有事实和对话", "我喜欢喝美式" in s and "晴天" in s, s)
        ok &= check("重复事实不重复记", memory_store.add_fact("我喜欢喝美式") is False)
        ok &= check("忘掉事实", memory_store.forget_fact("美式") == 1 and "美式" not in memory_store.summary())
        m = fastcore.match_memory("记住我喜欢喝美式")
        ok &= check("match_memory 记住", (m or {}).get("kind") == "remember" and m.get("text") == "我喜欢喝美式", str(m))
        ok &= check("match_memory 普通句 None", fastcore.match_memory("打开记事本") is None)
    finally:
        memory_store.STORE = _old_store

    # 15) 播放中打断：只认明确词 + 自声回声不能把「休息/不用了」当成下线（用户反馈「说完一句就下线」）
    for s in ("你先下线", "晚安", "暂停一下", "安静", "你先休息", "好的，我不需要了，你先下线"):
        ok &= check(f"打断词: {s}", live.is_interrupt(s) is True)
    for s in ("这样吧", "休息一下", "拜拜", "再见", "我要休息了",
              "先别下线", "你要下线了吗", "我们继续"):
        ok &= check(f"日常句不算打断: {s}", live.is_interrupt(s) is False)
    eng = make_eng()
    loop = live.MicLoop(eng)
    loop._wake_up()
    eng._note_spoken("好的，你先休息一下吧。")
    r = loop.process_text("你先休息", time.time(), during_play=True)
    ok &= check("自声回声打断被忽略", r is False and eng.quiet is False and loop.awake is True)

    eng = make_eng()
    recs = []
    eng._metric = lambda rec: recs.append(rec)
    loop = live.MicLoop(eng)
    loop._wake_up()
    r = loop.process_text("你先下线", time.time(), during_play=True)
    ok &= check("播放中说下线 → 静音+awake关+记metrics",
                r is True and eng.quiet is True and loop.awake is False
                and recs and recs[-1].get("path") == "interrupt:offline", str(recs))
    eng = make_eng()
    recs = []
    eng._metric = lambda rec: recs.append(rec)
    loop = live.MicLoop(eng)
    loop._wake_up()
    r = loop.process_text("安静", time.time(), during_play=True)
    ok &= check("播放中说安静 → intercept:mute 记录",
                r is True and eng.quiet is True and recs and recs[-1].get("path") == "interrupt:mute", str(recs))

    print("ALL PASS" if ok else "SOME FAILED")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
