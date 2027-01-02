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
    finally:
        live.llm_stream = orig_llm
        fastcore.run_tool = orig_run_tool

    print("ALL PASS" if ok else "FAILED")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
