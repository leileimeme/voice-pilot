#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""会话式追问回归（不联网）：用户说「打开微信→看未读消息」这类半步指令。

用户实测：说「打开微信」能行，接着说「看一下有哪些未读消息」就不行。
根因三条：
  A. 快路径把「看一下微信有没有未读消息」误判成「打开微信」（快捷方式反向包含）
  B. 复合命令「打开微信然后看未读」只做了第一件事，后半句丢了
  C. 大模型只跑一轮工具就念固定短句（「现在开着N个窗口」），拿不到屏幕内容
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import fastcore  # noqa: E402


def check(name, cond, detail=""):
    print(("PASS " if cond else "FAIL ") + name + ("  " + detail if detail else ""))
    return bool(cond)


def main() -> int:
    ok = True
    # A1 长句带软件名不能再被快捷方式兜底抢成「打开」
    for t in ("信看一下微信有没有未读的聊天记录", "那你看一下有什么我未读的聊天",
              "帮我看一下微信里有没有未读消息", "微信里面谁给我发消息了"):
        a = fastcore.match(t)
        ok &= check(f"不抢: {t}", a is None, str(a)[:60])
    # A2 光说名字/带「打开」仍然要认出来
    ok &= check("光说微信=打开", (fastcore.match("微信") or {}).get("kind") == "open_app")
    ok &= check("打开微信", (fastcore.match("打开微信") or {}).get("kind") == "open_app")
    # A3 快捷方式不做反向包含（长句不命中）
    # 用临时假快捷方式验证：find_shortcut 只认同名或前后缀
    ok &= check("find_shortcut 长句不命中", fastcore.find_shortcut("看一下微信有没有未读消息") is None)
    # B 复合命令整句交给大模型（不能只做第一件事）
    for t in ("打开微信然后看一下有没有未读的消息", "打开记事本并且输入一段文字"):
        ok &= check(f"复合交给模型: {t}", fastcore.match(t) is None)
    ok &= check("普通单命令仍快路径", (fastcore.match("打开记事本") or {}).get("kind") == "open_app")
    # C 工具白名单（A 修订版）：look 看控件清单 / screenshot 视觉兜底 / click 支持 ref
    names = [x["function"]["name"] for x in fastcore.TOOL_SCHEMA]
    ok &= check("有 look（控件清单）", "look" in names)
    ok &= check("有 screenshot（视觉兜底）", "screenshot" in names)
    ok &= check("有 scroll_n（滚动原语）", "scroll_n" in names)
    ok &= check("有 input_and_send（输入并发送）", "input_and_send" in names)
    ok &= check("有 done（收工标志）", "done" in names)
    ok &= check("click 支持 ref", "ref" in fastcore.TOOL_SCHEMA[[x["function"]["name"] for x in fastcore.TOOL_SCHEMA].index("click")]["function"]["parameters"]["properties"])
    ok &= check("工具数=16", len(names) == 16, str(len(names)))
    # 高危工具一律不许在白名单里（评审 P0）
    for danger in ("powershell", "PowerShell", "registry", "Registry", "filesystem", "FileSystem", "process", "Process"):
        ok &= check(f"白名单不含高危 {danger}", danger not in names)
    ok &= check("只读工具不在可执行动作表", not any(n in fastcore._TOOL_ACTION
                                                    for n in fastcore.READ_ONLY_TOOLS
                                                    if n not in ("desktop_apps",)))
    # D 视觉回复清洗：把「分析过程」剥掉，只留结论
    m = {"content": "1. **分析请求：**\n * 目标：微信群\n * 订阅号有红点\n * 微信支付有1条", "reasoning_content": ""}
    txt = fastcore._clean_vision_text(m)
    ok &= check("清洗推理块", "分析" not in txt, txt[:80])
    print("ALL PASS" if ok else "FAIL")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
