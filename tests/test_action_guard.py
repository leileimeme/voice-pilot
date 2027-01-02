#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""回归测试：本地快路径不许吞「界面动作」+ 大模型只读不收工（必须动手守卫）。

背景（2027-01-02 实测）：
  「点击进入微信」「进入微信」被 fastcore.match 抢成 open_app（只又拉一次 weixin://），
  「微信没登录，你把它登录上去」交给大模型后它只调 list_windows/read_screen/look_window，
  明明拿到了 [6] 进入微信（960,635）却不点，回一句「弄好了。」→ 用户看着就是「没反应」。

这里两层分别锁死：
  A. 快路径：界面动作词出现 → match 返回 None（交给大模型看控件再点）
  B. 工具轮：要操作但只调只读工具 → 推一把让它调动作工具；推不动也别播「弄好了」
"""
from __future__ import annotations

import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import fastcore  # noqa: E402
import live  # noqa: E402


def check(name, cond, detail=""):
    print(("PASS " if cond else "FAIL ") + name + ("  " + detail if detail else ""))
    return bool(cond)


def _FakeRes(ok=True, **kw):
    """伪造 fastcore.run_tool 结果：直接用 dict，能 json.dumps。"""
    return {"ok": ok, **kw}


def _scripted_llm(monkeypatch_holder, seq):
    """把 live.llm_stream 换成按剧本回答的假模型。"""
    def fake_llm(cfg, user_text, cb, deadline=None, cancel=None, model=None,
                 state=None, peers=None, tools=None, messages=None):
        m = seq.pop(0) if seq else {"tool_calls": [], "full": ""}
        return (m.get("full") or ""), {
            "tool_calls": m.get("tool_calls") or [],
            "full": m.get("full") or "",
            "model": model, "first_ms": 1, "error": None,
        }
    monkeypatch_holder.append(True)
    return fake_llm


def main() -> int:
    ok = True

    # ---- A. 快路径不许抢界面动作 -----------------------------------------
    for t in ("点击进入微信", "进入微信", "把微信登录上去", "点一下文件菜单",
              "点开设置按钮", "点一下微信里的进入微信按钮", "按一下那个按钮"):
        ok &= check(f"快路径不抢: {t}", fastcore.match(t) is None)
    # 纯「打开 + 软件」仍要走快路径（不能被误伤成变慢）
    a = fastcore.match("打开记事本")
    ok &= check("打开记事本仍走快路径", (a or {}).get("kind") == "open_app")
    a = fastcore.match("打开微信")
    ok &= check("打开微信仍走快路径", (a or {}).get("kind") == "open_app")

    # ---- B. 工具轮必须动手守卫 -------------------------------------------
    eng = live.LiveEngine()
    said = []
    eng.say = lambda s, *a, **k: said.append(s)          # 别真播音
    orig_llm = live.llm_stream
    orig_run_tool = fastcore.run_tool
    try:
        # B1) 只读收工：模型只调 look_window 两次、每次都想说「弄好了。」→
        #     推 2 次仍不动手 → 不认「弄好了」，改为如实说没点到
        seq = [
            {"tool_calls": [{"name": "look_window", "arguments": {"window": "微信"}}], "full": ""},
            {"tool_calls": [], "full": "弄好了。"},
            {"tool_calls": [], "full": "弄好了。"},
            {"tool_calls": [], "full": "弄好了。"},
        ]
        live.llm_stream = _scripted_llm([], seq)
        fastcore.run_tool = lambda nm, args, cfg=None: _FakeRes(
            ok=True, tool=nm, window="微信", count=8,
            text="[6] 进入微信（Button，下中区，960,635）", items=[])
        rec = {"ts": "t", "text": "把微信登录上去"}
        r = eng._run_tools(rec, [{"name": "look_window", "arguments": {"window": "微信"}}],
                           time.time(), time.time(),
                           {"played": 0, "t": None, "sent_t": None}, "把微信登录上去")
        ok &= check("只读收工被识别", r.get("must_act") is True and r.get("acted") is False
                    and r.get("no_action") is True)
        ok &= check("只读收工不许说弄好了", "弄好了" not in (r.get("reply") or ""),
                    str(r.get("reply")))
        ok &= check("只读收工播报如实说明", "还没动手" in (r.get("reply") or ""),
                    str(r.get("reply")))

        # B2) 推一把就动手：第 1 轮 look_window，第 2 轮「弄好了」被推 → 第 3 轮 click
        seq = [
            {"tool_calls": [{"name": "look_window", "arguments": {"window": "微信"}}], "full": ""},
            {"tool_calls": [], "full": "弄好了。"},
            {"tool_calls": [{"name": "click", "arguments": {"ref": "6"}}], "full": ""},
            {"tool_calls": [], "full": "点好了。"},
        ]
        live.llm_stream = _scripted_llm([], seq)
        fastcore.run_tool = lambda nm, args, cfg=None: _FakeRes(
            ok=True, tool=nm, window="微信", count=8, ref="6", name="进入微信",
            text="[6] 进入微信（Button，下中区，960,635）", items=[])
        rec = {"ts": "t", "text": "把微信登录上去"}
        r = eng._run_tools(rec, [{"name": "look_window", "arguments": {"window": "微信"}}],
                           time.time(), time.time(),
                           {"played": 0, "t": None, "sent_t": None}, "把微信登录上去")
        ok &= check("推一把后真的点了", r.get("must_act") is True and r.get("acted") is True)
        ok &= check("确实执行了 click(ref=6)",
                    any(x.get("tool") == "click" and x.get("ok") for x in (r.get("action") or [])))
        ok &= check("动手后正常汇报", (r.get("reply") or "") == "点好了。", str(r.get("reply")))

        # B3) 纯聊天/提问不该被守卫误伤（不触发 must_act）
        seq = [{"tool_calls": [{"name": "read_screen", "arguments": {"question": "现在什么界面"}}], "full": ""},
               {"tool_calls": [], "full": "是记事本。"}]
        live.llm_stream = _scripted_llm([], seq)
        fastcore.run_tool = lambda nm, args, cfg=None: _FakeRes(
            ok=True, tool=nm, text="屏幕上是个空记事本。", window="屏幕")
        rec = {"ts": "t", "text": "现在是什么界面"}
        r = eng._run_tools(rec, [{"name": "read_screen", "arguments": {"question": "现在什么界面"}}],
                           time.time(), time.time(),
                           {"played": 0, "t": None, "sent_t": None}, "现在是什么界面")
        ok &= check("纯提问不触发守卫", r.get("must_act") is False and not r.get("no_action"))
        ok &= check("纯提问正常回答", (r.get("reply") or "") == "是记事本。", str(r.get("reply")))

        # ---- C. 发消息必须「输入+发送」才算做完 -----------------------------
        msg = "给喳喳喳发个消息，告诉他今天的天气如何"
        ok &= check("发消息句触发 must_act", live._user_wants_action(msg) is True)
        ok &= check("告诉谁算要发消息", live._user_wants_action("你直接告诉渣渣渣，今天天气怎么样") is True)
        ok &= check("「告诉我」是问信息不算操作", live._user_wants_action("告诉我今天天气怎么样") is False)

        # C1) 只点开会话就说「弄好了」→ 被推 → 仍只点了会话 → 不许说弄好了
        seq = [
            {"tool_calls": [{"name": "look_window", "arguments": {"window": "微信"}}], "full": ""},
            {"tool_calls": [{"name": "click", "arguments": {"ref": "6"}}], "full": ""},
            {"tool_calls": [], "full": "弄好了。"},
            {"tool_calls": [{"name": "look_window", "arguments": {"window": "微信"}}], "full": ""},
            {"tool_calls": [], "full": "弄好了。"},
        ]
        live.llm_stream = _scripted_llm([], seq)
        fastcore.run_tool = lambda nm, args, cfg=None: _FakeRes(
            ok=True, tool=nm, window="微信", count=8, ref="6", name="喳喳喳",
            text="[2] 喳喳喳（输入框，下右区，1150,854）", items=[])
        # 别让本地兜底真的去点微信：这里只测「没打出去不许说弄好了」的判定
        eng._finish_message_local = lambda t: {"ok": False, "error": "mock"}
        eng._send_enter_local = lambda: {"ok": False, "error": "mock"}
        rec = {"ts": "t", "text": msg}
        r = eng._run_tools(rec, [{"name": "look_window", "arguments": {"window": "微信"}}],
                           time.time(), time.time(),
                           {"played": 0, "t": None, "sent_t": None}, msg)
        ok &= check("只点会话不算发消息", r.get("msg_mode") is True and r.get("sent") is False
                    and r.get("msg_incomplete") is True)
        ok &= check("没发出去不许说弄好了", "弄好了" not in (r.get("reply") or "")
                    and "还没" in (r.get("reply") or ""), str(r.get("reply")))
        ok &= check("发消息类没做完不学成技能", not r.get("learned"))

        # C2) 只打了字没按回车 → 也要被推 → 按了 enter 才算 sent
        # 发送前校验是 P0 硬闸：测试里放行（真实校验在 tests/test_send_guard.py 单独测）
        # 第 6 轮起：内容必须来自用户原话（msg2 里带原文），否则会走「先口头确认」闸门
        msg2 = "给喳喳喳发个消息说：今天多云转晴"
        live._guard_send = lambda text, need_typed=False: {"ok": True, "title": "微信", "focus_name": "喳喳喳"}
        seq = [
            {"tool_calls": [{"name": "look_window", "arguments": {"window": "微信"}}], "full": ""},
            {"tool_calls": [{"name": "click", "arguments": {"ref": "2"}}], "full": ""},
            {"tool_calls": [{"name": "type_text", "arguments": {"text": "今天多云转晴"}}], "full": ""},
            {"tool_calls": [], "full": "弄好了。"},
            {"tool_calls": [{"name": "press_key", "arguments": {"key": "enter"}}], "full": ""},
            {"tool_calls": [], "full": "发好了。"},
        ]
        live.llm_stream = _scripted_llm([], seq)
        rec = {"ts": "t", "text": msg2}
        r = eng._run_tools(rec, [{"name": "look_window", "arguments": {"window": "微信"}}],
                           time.time(), time.time(),
                           {"played": 0, "t": None, "sent_t": None}, msg2)
        ok &= check("打了字没发送会被推去按回车", r.get("typed") is True and r.get("sent") is True)
        ok &= check("发出去后正常汇报", (r.get("reply") or "") == "发好了。", str(r.get("reply")))
        # 本地兜底同样不做假：没发出去 → 明确说没发出去
        eng._finish_message_local = lambda t: {"ok": False, "error": "mock"}
        eng._send_enter_local = lambda: {"ok": False, "error": "mock"}
        seq = [
            {"tool_calls": [{"name": "look_window", "arguments": {"window": "微信"}}], "full": ""},
            {"tool_calls": [{"name": "click", "arguments": {"ref": "6"}}], "full": ""},
            {"tool_calls": [{"name": "type_text", "arguments": {"text": "今天多云转晴"}}], "full": ""},
            {"tool_calls": [], "full": "发好了。"},
            {"tool_calls": [], "full": "发好了。"},
        ]
        live.llm_stream = _scripted_llm([], seq)
        rec = {"ts": "t", "text": msg2}
        r = eng._run_tools(rec, [{"name": "look_window", "arguments": {"window": "微信"}}],
                           time.time(), time.time(),
                           {"played": 0, "t": None, "sent_t": None}, msg2)
        ok &= check("兜底也失败时不说发好了", r.get("sent") is False and "还没" in (r.get("reply") or ""),
                    str(r.get("reply")))

        # ---- D. 自声回声过滤：刚播报的「我在。」被 ASR 听回来 → 不当指令 --------
        eng2 = live.LiveEngine.__new__(live.LiveEngine)
        eng2.cfg = live.load_config()
        eng2.voice = type("V", (), {"speak": lambda self, t: 0.0, "busy": lambda self: False,
                                    "stop": lambda self: None})()
        eng2.stats = []
        eng2.quiet = False
        eng2._busy_lock = __import__("threading").Lock()
        eng2._pending_confirm = None
        eng2._state = "idle"
        eng2.esp32 = None
        eng2._hw_wake = False
        eng2._cancel = __import__("threading").Event()
        eng2._req_id = 0
        eng2._first_audio_t = None
        got = []
        eng2.handle = lambda t, **kw: got.append(t) or {}
        loop = live.MicLoop(eng2)
        loop.awake = True
        loop.awake_until = time.time() + 25
        eng2.say("我在。")
        loop.process_text("我在", time.time())
        ok &= check("回声『我在』被过滤掉", got == [], str(got))
        loop.process_text("打开记事本", time.time())
        ok &= check("正常指令不被过滤误伤", got == ["打开记事本"], str(got))
    finally:
        live.llm_stream = orig_llm
        fastcore.run_tool = orig_run_tool

    print("ALL PASS" if ok else "FAILED")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
