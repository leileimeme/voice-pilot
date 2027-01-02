#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""「学一次、以后本地跑」的技能记忆回归（不联网、不真的开软件）。

用户诉求：不要为我改一条新指令通路，要让助手像大模型一样理解
「打开网易云搜歌」这类没见过的指令，第一次问模型想、做；做成后学会，
下次同类（换歌名/换措辞）本地直接跑，**不再调模型**。
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import skills_mem as sm  # noqa: E402


def check(name, cond, detail=""):
    print(("PASS " if cond else "FAIL ") + name + ("  " + detail if detail else ""))
    return bool(cond)


def main() -> int:
    ok = True
    bak = sm.load()
    try:
        sm.clear()
        # 1) 槽位抽取：软件名/站点名留在骨架里，要搜的词抽成槽
        skel, slots = sm._extract_slots("打开网易云音乐搜周杰伦的歌")
        ok &= check("槽位 网易云", slots.get("k0") == "周杰伦" and "网易云音乐" in skel, f"{skel} {slots}")
        skel2, slots2 = sm._extract_slots("帮我打开哔哩哔哩搜索何同学")
        ok &= check("槽位 百度", slots2.get("k0") == "何同学" and "哔哩哔哩" in skel2, f"{skel2} {slots2}")
        ok &= check("泛词不当槽", sm._extract_slots("打开网易云音乐搜歌")[1] == {})

        # 2) 学会 → 换歌名命中 → 步骤里的槽位被替换
        sm.learn("打开网易云音乐搜周杰伦的歌",
                 [{"tool": "open_app", "args": {"name": "网易云音乐"}},
                  {"tool": "type_text", "args": {"text": "周杰伦"}},
                  {"tool": "press_key", "args": {"key": "enter"}}],
                 reply="网易云打开了，在搜周杰伦的歌。")
        sk, fill = sm.find("打开网易云音乐搜林俊杰的歌")
        ok &= check("换歌名命中", sk is not None and fill.get("k0") == "林俊杰", str(fill))
        steps = sm._fill_steps(sk.get("steps") or [], fill)
        ok &= check("步骤换词", any(s["args"].get("text") == "林俊杰" for s in steps))
        ok &= check("回复换词", "林俊杰" in sm.fill_reply(sk, fill))
        # 3) 不同意图不命中
        ok &= check("不同意图不命中", sm.find("打开记事本")[0] is None)
        # 4) 口语变体命中（的/了/看下）——A 修订版：用新工具名（read_window_text 已下线）
        sm.learn("打开微信然后看一下有没有未读的消息",
                 [{"tool": "open_app", "args": {"name": "微信"}},
                  {"tool": "look", "args": {"window": "微信"}}])
        ok &= check("同句命中", sm.find("打开微信然后看一下有没有未读的消息")[0] is not None)
        ok &= check("口语变体命中", sm.find("打开微信，然后看下有没有未读消息")[0] is not None)
        # 4.5) 已下线的旧技能（read_window_text / 固定 ref click）不再命中 → 走模型重学
        sm.learn("打开微信然后读里面的文字内容",
                 [{"tool": "open_app", "args": {"name": "微信"}},
                  {"tool": "read_window_text", "args": {"window": "微信"}}])
        ok &= check("旧 read_window_text 技能不命中", sm.find("打开微信然后读里面的文字内容")[0] is None)
        # 5) 同意图再学会覆盖、不重复堆
        n0 = sm.count()
        sm.learn("打开微信然后看一下有没有未读的消息",
                 [{"tool": "open_app", "args": {"name": "微信"}},
                  {"tool": "look", "args": {"window": "微信"}}])
        ok &= check("同意图不重复", sm.count() == n0, f"{sm.count()} vs {n0}")
        # 6) 失败的技能会被忘掉
        sid = sm.find("打开微信然后看一下有没有未读的消息")[0]["id"]
        sm.forget(sid)
        ok &= check("forget 可删除", sm.find("打开微信然后看一下有没有未读的消息")[0] is None)

        # 7) 闲聊/问答不能被学成技能（曾把「今天天气怎么样」学成 search+read_screen+open_url，
        #    之后每次 7~14 秒重放；用户体感「反应很慢」的来源之一）
        r = sm.learn("今天天气怎么样",
                     [{"tool": "search", "args": {"q": "今天天气"}},
                      {"tool": "read_screen", "args": {"question": "天气"}},
                      {"tool": "open_url", "args": {"url": "https://www.baidu.com/s?wd=今天天气"}}])
        ok &= check("闲聊不学成技能", r is None and sm.find("今天天气怎么样")[0] is None)
        r = sm.learn("帮我写一段自我介绍", [{"tool": "search", "args": {"q": "自我介绍"}}])
        ok &= check("纯搜索问答不学成技能", r is None)
        r = sm.learn("看看有哪些按钮", [{"tool": "look", "args": {"window": "记事本"}}])
        ok &= check("只读步骤不学成技能", r is None)
        # 固定编号（click ref=14）不可复用：换布局就点错 → 不学
        r = sm.learn("打开记事本然后点一下文件菜单",
                     [{"tool": "open_app", "args": {"name": "记事本"}},
                      {"tool": "look", "args": {"window": "记事本"}},
                      {"tool": "click", "args": {"ref": "14"}}])
        ok &= check("含固定编号 ref 不学", r is None)
        # 不靠编号的多步操作仍要学（回归别被闸误杀）
        r = sm.learn("打开记事本然后输入今天天气不错",
                     [{"tool": "open_app", "args": {"name": "记事本"}},
                      {"tool": "type_text", "args": {"text": "今天天气不错"}}],
                     reply="打开了记事本，已输入“今天天气不错”。")
        ok &= check("不靠编号的多步操作仍可学", r is not None)
        # 兜底话术「弄好了」不算做成，不学
        r = sm.learn("打开首页然后随便看看",
                     [{"tool": "open_app", "args": {"name": "记事本"}}], reply="弄好了。")
        ok &= check("兜底话术弄好了不学", r is None)
    finally:
        # 还原现场（别把测试学的假技能留给真实使用）
        sm.save(bak)
    print("ALL PASS" if ok else "FAIL")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
