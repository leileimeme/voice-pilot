#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""第 6 轮：9 个问题的守卫单测（A 唤醒重复 / B 发消息意图 / C 成功话术 / D 数字证据 /
E 发送闸门 / H 值守提醒 / I 脏话清洗）+ handle 值守/发送确认冒烟。"""
from __future__ import annotations

import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import guards  # noqa: E402
import live  # noqa: E402


def check(name, cond, detail=""):
    print(("PASS " if cond else "FAIL ") + name + ("  " + detail if detail else ""))
    return bool(cond)


def main() -> int:
    ok = True

    # ---- A 唤醒词说两遍（ASR 重复）剥多遍 --------------------------------
    ok &= check("重复唤醒词剥干净", live._strip_wake_prefixes("嘿 bud嘿 bud打开记事本") == "打开记事本")
    ok &= check("纯重复唤醒词 → 空", live._strip_wake_prefixes("Hey Buddy Hey Buddy") == "")
    ok &= check("单个唤醒词正常", live._strip_wake_prefixes("Hey Buddy 打开记事本") == "打开记事本")
    ok &= check("没唤醒词原样返回", live._strip_wake_prefixes("打开记事本") == "打开记事本")

    # ---- I 脏话清洗 --------------------------------------------------------
    ok &= check("脏话洗掉", guards.clean("长你真傻逼") == "长你真", repr(guards.clean("长你真傻逼")))
    ok &= check("干净句子不变", guards.clean("打开微信") == "打开微信")
    ok &= check("含脏话仍可判意图", guards.is_send_intent("给许丹发个消息，傻逼") is True)

    # ---- B 发消息意图 / H 值守意图 ----------------------------------------
    for t in ("给许丹发一条消息", "给喳喳喳发个消息，告诉他今天天气", "告诉喳喳喳今天天气不错",
              "回复他：好的", "发消息给李四说开会"):
        ok &= check(f"发消息意图: {t}", guards.is_send_intent(t) is True)
    for t in ("有效活动", "在记事本里输入你好", "告诉我今天天气怎么样", "打开微信",
              "你帮我值守微信，许丹发消息你就回复", "只要许丹发消息你就回", "微信来消息就告诉我",
              "盯着许丹，他给你发消息就回复"):
        ok &= check(f"不是一次性发消息: {t}", guards.is_send_intent(t) is False)
    for t in ("你帮我值守微信，许丹发消息你就回复", "只要许丹发消息你就回",
              "微信来消息就告诉我", "盯着许丹，他给你发消息就回复", "自动回复许丹"):
        ok &= check(f"值守意图: {t}", guards.is_watch_intent(t) is True)
    for t in ("打开微信", "给许丹发一条消息", "今天天气怎么样"):
        ok &= check(f"不是值守: {t}", guards.is_watch_intent(t) is False)
    for t in ("停止值守", "别盯了", "不用盯着了", "取消值守", "好，停止值守。"):
        ok &= check(f"停值守: {t}", guards.is_watch_stop(t) is True)
    for t in ("值守微信", "打开记事本", "今天天气怎么样"):
        ok &= check(f"不是停值守: {t}", guards.is_watch_stop(t) is False)

    # ---- E 发送闸门 --------------------------------------------------------
    r = guards.send_content_check("有效活动", "有效活动")
    ok &= check("无发送意图 → no_intent", r["allow"] is False and r["need_confirm"] is False
                and r["reason"] == "no_intent", str(r))
    r = guards.send_content_check("给许丹发一条消息", "有效活动")
    ok &= check("模型编的内容 → 先确认", r["allow"] is False and r["need_confirm"] is True
                and r["reason"] == "generated", str(r))
    r = guards.send_content_check("给许丹发消息说：今晚六点见", "今晚六点见")
    ok &= check("内容来自用户原话 → 放行", r["allow"] is True and r["reason"] == "from_user", str(r))
    r = guards.send_content_check("给张三发个消息说好的", "好的")
    ok &= check("太短内容 → 先确认", r["allow"] is False and r["need_confirm"] is True
                and r["reason"] == "short", str(r))
    r = guards.send_content_check("给许丹发一条消息", "。")
    ok &= check("空内容 → empty", r["allow"] is False and r["reason"] == "empty", str(r))
    ok &= check("确认话术带目标与内容", "许丹" in guards.send_confirm_text("许丹", "有效活动")
                and "确认" in guards.send_confirm_text("许丹", "有效活动"))
    ok &= check("没打字如实说", "还没" in guards.msg_reason_text(False, False))
    ok &= check("打字没发送如实说", "还没按发送" in guards.msg_reason_text(True, False))
    ok &= check("发出去了如实说", guards.msg_reason_text(True, True) == "消息发出去了。")

    # ---- C 成功话术 --------------------------------------------------------
    ok &= check("没动手说弄好了 → 拦", guards.claim_unsupported("弄好了。", False, False) is True)
    ok &= check("只读工具说弄好了 → 拦", guards.claim_unsupported("弄好了。", True, False) is True)
    ok &= check("真动手成功 → 放行", guards.claim_unsupported("点好了。", True, True) is False)
    ok &= check("如实说没做成 → 放行", guards.claim_unsupported("还没打开。", False, False) is False)
    ok &= check("无关回复 → 放行", guards.claim_unsupported("今天晴。", False, False) is False)

    # ---- D 数字证据 --------------------------------------------------------
    r = guards.numeric_guard("今天有10条新消息。", "[] [11] 早安", "看看消息")
    ok &= check("编的数字 10 → 拦", r["ok"] is False and r["bad"] == ["10"], str(r))
    r = guards.numeric_guard("你微信共有909个好友。", "", "我有多少好友")
    ok &= check("编的数字 909 → 拦", r["ok"] is False and r["bad"] == ["909"], str(r))
    r = guards.numeric_guard("今天有11条新消息。", "[11] 早安", "看看消息")
    ok &= check("工具结果里的 11 → 放行", r["ok"] is True, str(r))
    r = guards.numeric_guard("音量调到30了。", "", "音量调到30")
    ok &= check("回显用户指令 30 → 放行", r["ok"] is True, str(r))
    r = guards.numeric_guard("今天晴，0到6度。", "天气 0~6", "今天天气")
    ok &= check("证据里的温度 → 放行", r["ok"] is True, str(r))
    ok &= check("拦下话术不报数", "核" in guards.NUM_BLOCKED or "不敢" in guards.NUM_BLOCKED)

    # ---- H 值守：窗口项过滤 / 开关 / 快照去重 -------------------------------
    items = [
        {"name": "许丹", "type": "列表项(ListItem)"},
        {"name": "许丹：在吗", "type": "ListItem"},
        {"name": "12:30", "type": "列表项(ListItem)"},
        {"name": "昨天", "type": "ListItem"},
        {"name": "星期三", "type": "ListItem"},
        {"name": "微信", "type": "列表项(ListItem)"},
        {"name": "文件传输助手", "type": "ListItem"},
        {"name": "聊天记录", "type": "ListItem"},
        {"name": "发送", "type": "按钮(Button)"},
        {"name": "许丹", "type": "按钮(Button)"},
        {"name": "工", "type": "ListItem"},
    ]
    got = live.LiveEngine._watch_items({"items": items})
    ok &= check("会话列表项过滤", got == ["许丹", "许丹：在吗"], str(got))

    eng = live.LiveEngine()
    said, metrics = [], []
    eng.quiet = False
    eng.say = lambda s, *a, **k: said.append(s)
    eng._say_metric = lambda s, *a, **k: said.append(s)
    eng._metric = lambda rec, *a, **k: metrics.append(rec)
    class _Alive:
        def is_alive(self):
            return True
    eng._watch_thread = _Alive()          # 别真起后台线程
    eng._watch = None

    # handle：值守意图 → watch:arm（不跑大模型）
    orig_llm = live.llm_stream
    live.llm_stream = lambda *a, **k: (_ for _ in ()).throw(AssertionError("值守不该调模型"))
    try:
        rec = eng.handle("你帮我值守微信，许丹发消息你就回复")
    finally:
        live.llm_stream = orig_llm
    ok &= check("handle 值守 → watch:arm", rec.get("path") == "watch:arm", str(rec.get("path")))
    ok &= check("值守只提醒不自动回话术", "盯着" in (rec.get("reply") or "")
                and "告诉你" in (rec.get("reply") or ""), str(rec.get("reply")))
    w = getattr(eng, "_watch", None)
    ok &= check("值守状态已建", bool(w) and w.get("on") is True and w.get("to") == "许丹", str(w))

    rec = eng.handle("停止值守")
    ok &= check("handle 停值守 → watch:stop", rec.get("path") == "watch:stop" and eng._watch is None,
                str(rec.get("path")))

    # _watch_tick：快照 → 无新增 → 新消息播报 → 去重
    import wmcp_exec
    orig_avail, orig_look = wmcp_exec.available, wmcp_exec.look
    try:
        wmcp_exec.available = lambda: True
        box = {"items": [{"name": "许丹", "type": "ListItem"},
                         {"name": "许丹：早安", "type": "ListItem"}]}
        wmcp_exec.look = lambda win, n=20: {"ok": True, "items": box["items"]}
        said.clear()
        w2 = {"on": True, "to": "许丹", "seen": None, "until": time.time() + 60, "interval": 10, "n": 0}
        eng._watch_tick(w2)
        ok &= check("首轮只建快照不播", said == [] and w2["seen"] == {"许丹", "许丹：早安"}, str(w2["seen"]))
        eng._watch_tick(w2)
        ok &= check("无新消息不播", said == [])
        box["items"] = box["items"] + [{"name": "许丹：今晚吃饭吗", "type": "ListItem"}]
        eng._watch_tick(w2)
        ok &= check("新消息播报", len(said) == 1 and "许丹来消息了" in said[0]
                    and "今晚吃饭吗" in said[0], str(said))
        eng._watch_tick(w2)
        ok &= check("同一条不重复播", len(said) == 1, str(said))
    finally:
        wmcp_exec.available, wmcp_exec.look = orig_avail, orig_look

    # 到期自动停
    said.clear()
    eng._watch = {"on": True, "to": "许丹", "seen": set(), "until": time.time() - 1,
                  "interval": 10, "n": 0}
    eng._watch_loop()
    ok &= check("值守到期自动停", eng._watch is None and any("时间到了" in s for s in said), str(said))

    # ---- handle：发送二次确认 → 确认后才 _send_now --------------------------
    calls = []
    eng._send_now = lambda to, msg: calls.append((to, msg)) or {"ok": True}
    eng._pending_send = {"to": "许丹", "text": "有效活动", "until": time.time() + 30}
    rec = eng.handle("确认")
    ok &= check("确认后真发", rec.get("path") == "send:confirmed" and calls == [("许丹", "有效活动")]
                and (rec.get("reply") or "") == "发出去了。", str(rec.get("reply")))
    ok &= check("确认后清掉待确认", eng._pending_send is None)
    calls.clear()
    eng._pending_send = {"to": "许丹", "text": "有效活动", "until": time.time() + 30}
    rec = eng.handle("今天天气怎么样")
    ok &= check("没确认不发送", calls == [] and eng._pending_send is None)

    print("ALL PASS" if ok else "FAILED")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
