#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""VoicePilot 本地快路径：常见指令不经过大模型，毫秒级直达。

借鉴 Freedive 的「确定性本地路由」：打开应用/网页、搜索、锁屏、记事本听写等
高频指令本地匹配 → 直接 Win32 执行，省掉 1.5–4 秒的模型往返。

对外三个函数：
    match(text) -> Action | None     本地能懂吗？
    run(action) -> dict              执行并返回结果
    quick_reply(action) -> str       给用户的口头反馈（短句）
"""
from __future__ import annotations

import os
import re
import subprocess
import time
import urllib.parse
import webbrowser

# 应用名 → 启动命令 / 路径关键词
APPS = {
    "记事本": ["notepad.exe"],
    "notepad": ["notepad.exe"],
    "计算器": ["calc.exe"],
    "画图": ["mspaint.exe"],
    "命令提示符": ["cmd.exe"],
    "终端": ["cmd.exe"],
    "powershell": ["powershell.exe"],
    "任务管理器": ["taskmgr.exe"],
    "控制面板": ["control.exe"],
    "资源管理器": ["explorer.exe"],
    "文件资源管理器": ["explorer.exe"],
    "我的电脑": ["explorer.exe", "shell:MyComputerFolder"],
    "此电脑": ["explorer.exe", "shell:MyComputerFolder"],
    "浏览器": ["msedge.exe"],
    "edge": ["msedge.exe"],
    "谷歌浏览器": ["chrome.exe"],
    "chrome": ["chrome.exe"],
    "设置": ["cmd.exe", "/c", "start", "ms-settings:"],
    "微信": ["cmd.exe", "/c", "start", "", "weixin://"],
    "任务视图": ["cmd.exe", "/c", "start", "taskmgr"],
}

# 常用设置页直达（Win10/11 ms-settings URI）
SETTINGS = {
    "wifi": "ms-settings:network-wifi",
    "无线": "ms-settings:network-wifi",
    "蓝牙": "ms-settings:bluetooth",
    "显示": "ms-settings:display",
    "声音": "ms-settings:sound",
    "音量": "ms-settings:sound",
    "更新": "ms-settings:windowsupdate",
    "壁纸": "ms-settings:personalization-background",
    "主题": "ms-settings:personalization",
    "存储": "ms-settings:storagesense",
    "隐私": "ms-settings:privacy",
    "通知": "ms-settings:notifications",
    "语言": "ms-settings:regionlanguage",
    "鼠标": "ms-settings:mousetouchpad",
    "键盘": "ms-settings:typing",
}

SITES = {
    "哔哩哔哩": "https://www.bilibili.com",
    "b站": "https://www.bilibili.com",
    "bilibili": "https://www.bilibili.com",
    "百度": "https://www.baidu.com",
    "知乎": "https://www.zhihu.com",
    "淘宝": "https://www.taobao.com",
    "京东": "https://www.jd.com",
    "微博": "https://weibo.com",
    "抖音": "https://www.douyin.com",
    "github": "https://github.com",
    "youtube": "https://www.youtube.com",
    "谷歌": "https://www.google.com",
}

# 简短口头回应（不调模型）
ACK = {
    "open_app": "打开了。",
    "open_url": "网页打开了。",
    "search": "搜好了。",
    "settings": "设置页打开了。",
    "volume": "调好了。",
    "lock": "锁上了。",
    "mute": "好的，我安静。",
    "sleep": "好的，我暂停监听。",
    "cancel": "好的，取消。",
    "unknown": "这个我需要想一想。",
}


def _norm(text: str) -> str:
    return re.sub(r"[\s，。,.!！?？、]", "", (text or "").lower())


def match(text: str) -> dict | None:
    """把一句话解析成本地动作；本地不懂就返回 None（交给大模型）。"""
    t = _norm(text)
    if not t:
        return None

    # 静音 / 暂停 / 取消（用户原话：说「不需要」就静默）
    if t in ("安静", "静默", "别说了", "闭嘴", "停止", "停", "暂停", "取消", "算了",
             "不需要", "不用了", "不要了", "安静点", "别吵", "安静一下", "别说了吧", "不用"):
        if t in ("安静", "静默", "别说了", "闭嘴", "不需要", "不用了", "不要了", "安静点", "别吵", "安静一下", "别说了吧", "不用"):
            kind = "mute"
        elif t in ("取消", "算了", "停止", "停"):
            kind = "cancel"
        else:
            kind = "sleep"
        return {"kind": kind}

    # 锁屏
    if "锁屏" in t or "锁定电脑" in t:
        return {"kind": "lock"}

    # 音量（粗匹配）
    m = re.search(r"(?:音量|声音).{0,4}?([0-9]{1,3})", t)
    if m:
        return {"kind": "volume", "value": max(0, min(100, int(m.group(1))))}
    if "大声" in t or "声音大" in t:
        return {"kind": "volume", "value": 80}
    if "小声" in t or "声音小" in t:
        return {"kind": "volume", "value": 20}

    # 搜索（优先于「打开站点」：句子里有「搜索/搜/查看」时不只开首页）
    m = re.search(r"(?:搜索|搜一下|搜|查一下|查询)(.+?)(?:的视频|的文章|的账号|的视频?)?$", text or "")
    if m and ("搜" in t or "查" in t):
        q = m.group(1).strip("，。 ")
        q = re.sub(r"^(哔哩哔哩|b站|bilibili|百度|谷歌|github)[上里]?(?:的一个|一个|的)?", "", q).strip()
        q = re.sub(r"^的", "", q).strip()
        if q and len(q) <= 40:
            site = "bilibili" if any(k in t for k in ("哔哩哔哩", "b站", "bilibili")) else "baidu"
            return {"kind": "search", "q": q, "site": site}

    # 打开站点
    for name, url in SITES.items():
        if ("打开" in t or "去" in t or "上" in t) and name in t:
            return {"kind": "open_url", "url": url, "name": name}

    # 打开设置页
    for name, uri in SETTINGS.items():
        if name in t and ("设置" in t or "打开" in t or "看" in t):
            return {"kind": "settings", "uri": uri, "name": name}

    # 打开应用
    for name, cmd in APPS.items():
        if name in t and ("打开" in t or "开" in t or "启动" in t):
            return {"kind": "open_app", "cmd": cmd, "name": name}

    # 输入/写一句话到记事本
    m = re.search(r"(?:写|输入)(?:一句|个|一下)?(.{1,60})", text or "")
    if m and ("记事本" in t or "文本" in t):
        return {"kind": "write_note", "text": m.group(1).strip("，。 ")}

    return None


def run(action: dict) -> dict:
    kind = action.get("kind")
    t0 = time.time()
    try:
        if kind == "open_app":
            cmd = action["cmd"]
            subprocess.Popen(cmd if isinstance(cmd[0], str) and os.path.isabs(cmd[0]) else cmd, shell=False)
        elif kind in ("open_url", "settings"):
            url = action.get("url") or action.get("uri")
            webbrowser.open(url)
        elif kind == "search":
            q = urllib.parse.quote(action["q"])
            if action.get("site") == "bilibili":
                url = "https://search.bilibili.com/all?keyword=" + q
            else:
                url = "https://www.baidu.com/s?wd=" + q
            webbrowser.open(url)
        elif kind == "lock":
            ctypes = __import__("ctypes")
            ctypes.windll.user32.LockWorkStation()
        elif kind == "volume":
            # pycaw 直接改系统主音量（0-100）
            from pycaw.pycaw import AudioUtilities
            ev = AudioUtilities.GetSpeakers().EndpointVolume
            if action.get("mute") is not None:
                ev.SetMute(bool(action["mute"]), None)
            elif action.get("value") is not None:
                v = max(0.0, min(1.0, int(action["value"]) / 100.0))
                ev.SetMasterVolumeLevelScalar(v, None)
                ev.SetMute(False, None)
        elif kind == "write_note":
            subprocess.Popen(["notepad.exe"])
            time.sleep(0.6)
        elif kind in ("mute", "sleep", "cancel"):
            pass
        else:
            return {"ok": False, "error": f"未知动作 {kind}"}
        return {"ok": True, "kind": kind, "ms": round((time.time() - t0) * 1000)}
    except Exception as e:
        return {"ok": False, "error": str(e)}


def quick_reply(action: dict) -> str:
    kind = action.get("kind")
    return ACK.get(kind, ACK["unknown"])


# 本地快路径的「先应一声」（边做边说，一句话里带动作，像人）
PRE = {
    "open_app": "好的，这就打开。",
    "open_url": "好的，这就给你打开网页。",
    "search": "好的，我这就搜。",
    "settings": "好的，这就打开设置。",
    "volume": "好的，这就调。",
    "lock": "好的，这就锁屏。",
}


def ack_phrase(action: dict) -> str:
    """快路径的第一句回声（≤15 字，说的时候动作同时开始）。"""
    return PRE.get(action.get("kind"), "好的，收到。")
