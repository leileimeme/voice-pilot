#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""快路径匹配 + 工具调用解析的回归测试（不联网、不真的打开软件）。"""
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
    # 1) 带动词/不带动词/口头词：都要认出软件名
    cases = {
        "打开谷歌浏览器": ("open_app", "chrome.exe"),
        "谷歌浏览器": ("open_app", "chrome.exe"),
        "帮我打开谷歌浏览器": ("open_app", "chrome.exe"),
        "请打开谷歌浏览器吧": ("open_app", "chrome.exe"),
        "打开chrome": ("open_app", "chrome.exe"),
        "打开记事本": ("open_app", "notepad.exe"),
    }
    for text, (kind, exe) in cases.items():
        a = fastcore.match(text)
        got = (a or {}).get("kind")
        cmd = ((a or {}).get("cmd") or [""])[0].lower()
        ok &= check(f"match {text}", got == kind and exe in cmd, f"{got} {cmd}")
    # 2) 「谷歌」= 网站，「谷歌浏览器」= 程序（顺序不能反）
    a = fastcore.match("打开谷歌")
    ok &= check("打开谷歌=网站", (a or {}).get("kind") == "open_url")
    ok &= check("打开谷歌浏览器=程序", (fastcore.match("打开谷歌浏览器") or {}).get("kind") == "open_app")
    # 3) 问句/聊天不能抢去执行
    for text in ("为什么谷歌浏览器打不开", "你觉得我该用什么浏览器", "谷歌浏览器是什么", "你觉得人工智能会改变教育吗"):
        ok &= check(f"不抢: {text}", fastcore.match(text) is None)
    # 3.5) 界面动作句不许抢成「打开软件」（实测：点击进入微信 / 进入微信 被抢成 open_app，
    #      结果只是又拉一次 weixin:// 登录界面，等于没点 → 必须交给大模型看控件再点）
    for text in ("点击进入微信", "进入微信", "把微信登录上去", "微信现在是没有登录的状态，你把它登录上去",
                 "点一下文件菜单", "点开设置按钮", "点一下微信里的进入微信按钮"):
        ok &= check(f"界面动作不抢: {text}", fastcore.match(text) is None)
    # 纯「打开/启动+软件名」仍走快路径（不能被误伤）
    a = fastcore.match("打开微信")
    ok &= check("纯打开微信仍走快路径", (a or {}).get("kind") == "open_app")
    # 3.6) 「搜索+发消息」复合句不许被 search 正则吞成一句搜索（实测 q=「今天的天气怎么样，给渣渣渣发个消息告诉他」），
    #      「打开微信给X发消息」也不许被 open_app 抢走（后半句直接丢）
    for text in ("你直接自己搜一下今天的天气怎么样，给渣渣渣发个消息告诉他",
                 "打开微信给喳喳喳发消息", "打开微信告诉喳喳喳今天天气怎么样",
                 "给喳喳喳发个消息，告诉他今天的天气如何"):
        ok &= check(f"复合句不抢: {text}", fastcore.match(text) is None)
    a = fastcore.match("搜索七里香")
    ok &= check("单纯搜索仍走快路径", (a or {}).get("kind") == "search" and a.get("q") == "七里香")
    # 4) 桌面软件列举
    a = fastcore.match("看一下桌面上有哪些软件")
    ok &= check("桌面软件", (a or {}).get("kind") == "desktop_apps")
    # 5) open_app_by_name：模型给软件名也能落地
    a = fastcore.open_app_by_name("谷歌浏览器")
    ok &= check("open_app_by_name 谷歌浏览器", "chrome.exe" in (((a or {}).get("cmd") or [""])[0]).lower())
    # 6) 工具白名单：认识的转动作，不认识的返回 None
    a = fastcore.tool_action("open_url", {"url": "https://www.baidu.com"})
    ok &= check("tool open_url", (a or {}).get("kind") == "open_url")
    ok &= check("tool unknown", fastcore.tool_action("rm_rf_everything", {}) is None)
    # 7) 工具调用流解析：fake SSE 里带 tool_calls
    import io, json, time, threading
    import live
    d1 = {"choices": [{"delta": {"tool_calls": [
        {"index": 0, "function": {"name": "press_key", "arguments": '{"key": '}}]}}]}
    d2 = {"choices": [{"delta": {"tool_calls": [
        {"index": 0, "function": {"arguments": '"enter"}'}}]}}]}
    payload = ("data: " + json.dumps(d1) + "\n\n" + "data: " + json.dumps(d2) + "\n\ndata: [DONE]\n\n").encode()

    class R(io.BytesIO):
        status = 200

    class Sock(io.BytesIO):
        def settimeout(self, t):
            pass

    class C:
        def __init__(self):
            self.sock = Sock()

        def request(self, *a, **k):
            pass

        def getresponse(self):
            return R(payload)

        def close(self):
            pass

    orig = live.http.client.HTTPSConnection
    live.http.client.HTTPSConnection = lambda *a, **k: C()
    try:
        st = {"cancel": threading.Event(), "first": False, "meta": None, "buf": ""}
        full, meta = live.llm_stream(
            {"llm": {"model": "x", "base_url": "https://h/v1", "api_key": "k", "timeout_s": 5}},
            "按下回车", lambda s: None, deadline=time.time() + 3, cancel=st["cancel"],
            model="x", state=st, tools=fastcore.TOOL_SCHEMA)
    finally:
        live.http.client.HTTPSConnection = orig
    tcs = meta.get("tool_calls") or []
    ok &= check("流式工具解析", tcs and tcs[0]["name"] == "press_key" and tcs[0]["arguments"].get("key") == "enter",
                str(tcs))
    ok &= check("工具也算 spoken", st.get("spoken") is True)
    # 8) 嘴炮承诺解析：只说「我来帮你打开X」也替它做
    a = fastcore.promise_action("好的，我来帮你打开谷歌浏览器。")
    ok &= check("promise 打开谷歌浏览器", (a or {}).get("kind") == "open_app" and "chrome.exe" in (((a or {}).get("cmd") or [""])[0]).lower())
    ok &= check("promise 纯聊天 None", fastcore.promise_action("会啊，因为学习更有趣了。") is None)
    # 9) 空回复兜底：命令类句子没被模型答出来 → 本地直接做
    a = fastcore.promise_action("打开记事本")
    ok &= check("兜底 打开记事本", (a or {}).get("kind") == "open_app")
    # 10) 问时间/日期 → 本地秒答，不调模型、不开浏览器
    for t in ("现在几点了", "今天星期几", "今天几号"):
        a = fastcore.match(t)
        ok &= check("时间/日期快路径 " + t, (a or {}).get("kind") == "clock", str(a))
    ok &= check("时间快路径有口头回复", "点" in fastcore.quick_reply({"kind": "clock", "_text": "现在几点了"}))
    # 11) 关闭类指令不能被快路径抢成「打开软件」（以前「把记事本关掉」→ fast:open_app）
    for t in ("把记事本关掉", "关掉记事本", "关闭记事本", "把微信最小化", "把记事本窗口最大化"):
        ok &= check("关闭/窗口类不被打开抢 " + t, fastcore.match(t) is None)
    print("ALL PASS" if ok else "FAILED")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
