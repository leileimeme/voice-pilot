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
import sys
import time
import urllib.parse
import webbrowser
from pathlib import Path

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
    "谷歌浏览器": ["chrome.exe"],
    "谷歌chrome": ["chrome.exe"],
    "chrome浏览器": ["chrome.exe"],
    "googlechrome": ["chrome.exe"],
    "chrome": ["chrome.exe"],
    "浏览器": ["msedge.exe"],
    "edge浏览器": ["msedge.exe"],
    "microsoftedge": ["msedge.exe"],
    "edge": ["msedge.exe"],
    "火狐": ["firefox.exe"],
    "firefox": ["firefox.exe"],
    "网易云音乐": ["cmd.exe", "/c", "start", "", "orpheus://"],
    "钉钉": ["cmd.exe", "/c", "start", "", "dingtalk://"],
    "设置": ["cmd.exe", "/c", "start", "ms-settings:"],
    "微信": ["cmd.exe", "/c", "start", "", "weixin://"],
    "任务视图": ["cmd.exe", "/c", "start", "taskmgr"],
}

# 口头命令词（说话时常见的开头/结尾），匹配前剥掉再判断
_CMD_PREFIX = re.compile(r"^(?:请|请你|帮我|帮忙|你帮我|你给我|给我|麻烦|麻烦你|能不能|可不可以|可以|你能不能|你去|你|再|先|马上|立刻|赶紧|直接)+")
_CMD_SUFFIX = re.compile(r"(?:吧|呀|啊|呢|好吗|行吗|谢谢|一下|呗|嘛|了吧|了)$")

# 无动词时按「光说名字」补动作：「谷歌浏览器」「微信」也当「打开谷歌浏览器」
_NOUN_ONLY_PREFIX = re.compile(r"^(?:请|请你|帮我|帮忙|你帮我|给我|麻烦|麻烦你|能不能|可不可以|你能不能|好吗)+")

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


_CHAT_HINT = ("怎么", "为什么", "什么是", "是什", "你觉得", "做什么", "能做", "能干",
              "你会", "你叫", "你好", "谢谢", "打不开", "没反应", "不了", "how", "what", "why")


def _is_command_like(t: str, pre: str) -> bool:
    """是不是「去执行」类的短命令（而不是在聊天/提问）。
    条件：含「帮我/给我/请/麻烦」这类请求词，或剥掉口头词后 <=6 字的光杆软件名；
    且不是提问（怎么/为什么/打不开/？）。"""
    if any(k in t for k in _CHAT_HINT) or "?" in t or "？" in t:
        return False
    if any(k in t for k in ("帮我", "帮忙", "给我", "请你", "麻烦", "请", "你帮我", "开一下")):
        return True
    return len(pre) <= 6


def _resolve_exe(exe: str) -> str:
    """把 "chrome.exe" 解析成真实路径：PATH → App Paths 注册表 → 常见安装目录。
    找不到就原样返回（交给系统报错，不瞎猜）。"""
    import sys
    exe = str(exe or "")
    if not exe:
        return exe
    if os.path.isabs(exe) and os.path.exists(exe):
        return exe
    from shutil import which
    hit = which(exe)
    if hit:
        return hit
    # Windows 的「App Paths」注册表：软件自己登记的安装路径
    try:
        import winreg
        for hive in (winreg.HKEY_LOCAL_MACHINE, winreg.HKEY_CURRENT_USER):
            try:
                k = winreg.OpenKey(hive, r"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\\" + exe)
                pth = str(winreg.QueryValueEx(k, "")[0]).strip('"')
                if os.path.exists(pth):
                    return pth
            except Exception:
                continue
    except Exception:
        pass
    # 常见安装目录（Edge / Chrome）
    cands = [
        os.path.expandvars(r"%ProgramFiles%\Google\Chrome\Application\chrome.exe"),
        os.path.expandvars(r"%ProgramFiles(x86)%\Google\Chrome\Application\chrome.exe"),
        os.path.expandvars(r"%LocalAppData%\Google\Chrome\Application\chrome.exe"),
        os.path.expandvars(r"%ProgramFiles(x86)%\Microsoft\Edge\Application\msedge.exe"),
        os.path.expandvars(r"%ProgramFiles%\Microsoft\Edge\Application\msedge.exe"),
    ]
    for c in cands:
        if c.lower().endswith(os.path.basename(exe).lower()) and os.path.exists(c):
            return c
    return exe


# 桌面快捷方式目录（用户桌面 + 公共桌面）
def _desktop_dirs() -> list:
    from pathlib import Path
    dirs = []
    for p in (Path.home() / "Desktop", Path(os.environ.get("PUBLIC", r"C:\Users\Public")) / "Desktop"):
        if p.exists():
            dirs.append(p)
    return dirs


def list_desktop_apps() -> list:
    """列出桌面上可见的软件名（快捷方式 .lnk / .url / .exe），去掉 .lnk 等后缀。"""
    out = []
    for d in _desktop_dirs():
        try:
            for f in sorted(d.iterdir()):
                if f.suffix.lower() in (".lnk", ".url", ".exe") and not f.name.startswith("."):
                    out.append(f.stem)
        except Exception:
            pass
    # 去重保序
    seen, uniq = set(), []
    for n in out:
        if n and n not in seen:
            seen.add(n)
            uniq.append(n)
    return uniq


def _desktop_shortcuts() -> list:
    """[(名字, 路径)]：桌面（用户+公共）快捷方式全路径。"""
    out = []
    for d in _desktop_dirs():
        try:
            for f in sorted(d.iterdir()):
                if f.suffix.lower() in (".lnk", ".url", ".exe") and not f.name.startswith("."):
                    out.append((f.stem, str(f)))
        except Exception:
            pass
    return out


def find_shortcut(name: str) -> str | None:
    """按名字找桌面快捷方式（精确 → 包含 → 忽略空格大小写），返回全路径。"""
    if not name:
        return None
    key = re.sub(r"[\s·_-]", "", (name or "").lower())
    if not key:
        return None
    for stem, path in _desktop_shortcuts():
        if re.sub(r"[\s·_-]", "", stem.lower()) == key:
            return path
    for stem, path in _desktop_shortcuts():
        k = re.sub(r"[\s·_-]", "", stem.lower())
        if key in k or k in key:
            return path
    return None


def desktop_reply(names: list) -> str:
    """把桌面软件名念成一句自然的话（<=60 字，超过就报数量+前几个）。"""
    if not names:
        return "桌面上没看到什么软件图标。"
    if len(names) <= 6:
        return "桌面上有：" + "、".join(names) + "。"
    return f"桌面上有{len(names)}个软件，比如" + "、".join(names[:5]) + "这些。"


def open_app_by_name(name: str) -> dict:
    """按软件名找启动方式：APPS 别名 → 桌面快捷方式 → 直接当 exe/命令试。
    给大模型工具调用（open_app(name=...)）用，返回动作 dict（kind=open_app）。"""
    raw = (name or "").strip()
    k = _norm(raw)
    for a in sorted(APPS, key=len, reverse=True):
        if a and (a in k or k in a):
            return {"kind": "open_app", "cmd": APPS[a], "name": a}
    w = find_shortcut(raw)
    if w:
        return {"kind": "open_app", "cmd": [w], "name": Path(w).stem}
    exe = _resolve_exe(raw if raw.lower().endswith(".exe") else (raw + (".exe" if " " not in raw else "")))
    return {"kind": "open_app", "cmd": [exe], "name": raw}


# 大模型可调用的本地动作（OpenAI tools 定义）。只放「说话即执行」的常用手，
# 复杂/中风险操作（下载等）仍走 voice_ops 的确认流程。
TOOL_SCHEMA = [
    {"type": "function", "function": {
        "name": "open_app", "description": "在电脑上打开/启动一个软件，如 谷歌浏览器、微信、记事本、QQ、Steam 等",
        "parameters": {"type": "object", "properties": {"name": {"type": "string", "description": "软件名"}},
                       "required": ["name"]}}},
    {"type": "function", "function": {
        "name": "open_url", "description": "用浏览器打开一个网址（如 https://www.baidu.com）",
        "parameters": {"type": "object", "properties": {"url": {"type": "string"}}, "required": ["url"]}}},
    {"type": "function", "function": {
        "name": "search", "description": "在网上搜索一个词（百度）",
        "parameters": {"type": "object", "properties": {"q": {"type": "string"}}, "required": ["q"]}}},
    {"type": "function", "function": {
        "name": "desktop_apps", "description": "查看用户桌面上有哪些软件图标（用来回答/再打开）",
        "parameters": {"type": "object", "properties": {}}}},
    {"type": "function", "function": {
        "name": "press_key", "description": "按一个键，如 enter/esc/tab/space/up/down/left/right",
        "parameters": {"type": "object", "properties": {"key": {"type": "string"}}, "required": ["key"]}}},
    {"type": "function", "function": {
        "name": "hotkey", "description": "按组合键，如 [\"ctrl\",\"c\"]、[\"alt\",\"tab\"]、[\"win\",\"r\"]",
        "parameters": {"type": "object", "properties": {"keys": {"type": "array", "items": {"type": "string"}}},
                       "required": ["keys"]}}},
    {"type": "function", "function": {
        "name": "type_text", "description": "在当前输入框/窗口里输入一段文字（支持中文）",
        "parameters": {"type": "object", "properties": {"text": {"type": "string"}}, "required": ["text"]}}},
    {"type": "function", "function": {
        "name": "click", "description": "在屏幕坐标 (x,y) 点击鼠标左键",
        "parameters": {"type": "object", "properties": {"x": {"type": "integer"}, "y": {"type": "integer"}},
                       "required": ["x", "y"]}}},
    {"type": "function", "function": {
        "name": "list_windows", "description": "列出当前打开的窗口（标题和位置）",
        "parameters": {"type": "object", "properties": {}}}},
    {"type": "function", "function": {
        "name": "volume", "description": "设置系统音量（0-100）",
        "parameters": {"type": "object", "properties": {"value": {"type": "integer"}}, "required": ["value"]}}},
]

# 工具名 → fastcore 动作 kind（可以直接用 run() 或本地执行）
_TOOL_ACTION = {
    "open_app": lambda a: open_app_by_name(a.get("name", "")),
    "open_url": lambda a: {"kind": "open_url", "url": str(a.get("url", ""))},
    "search": lambda a: {"kind": "search", "q": str(a.get("q", "")), "site": "baidu"},
    "desktop_apps": lambda a: {"kind": "desktop_apps"},
    "volume": lambda a: {"kind": "volume", "value": int(a.get("value", 50))},
}


def tool_action(call_name: str, args: dict):
    """把模型发来的工具调用转换成 fastcore 动作；不是本地动作就返回 None。"""
    fn = _TOOL_ACTION.get(call_name)
    if fn is None:
        return None
    try:
        return fn(args or {})
    except Exception:
        return None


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

    # 打开应用（必须排在「打开站点」之前：「打开谷歌浏览器」= 开 Chrome 程序，
    # 不是开 google.com）。按名字长度从长到短匹配，避免「浏览器」抢走「谷歌浏览器」。
    # 动词不再强制：用户常常只报软件名（「谷歌浏览器」「微信」），说「帮我/给我/请」
    # 也一律当命令 —— 只要不是「想聊/问」类句子，命中软件名就直接去开。
    pre = _CMD_PREFIX.sub("", t)
    pre = _CMD_SUFFIX.sub("", pre)
    if any(k in t for k in _CHAT_HINT):
        return None      # 问句/聊天（「为什么X打不开」「你觉得…」）不抢去执行
    ask = any(k in t for k in ("打开", "启动", "运行", "开一下", "开个"))
    for name in sorted(APPS, key=len, reverse=True):
        if name in t and (ask or "打开" in t or "启动" in t or "运行" in t
                          or _is_command_like(t, pre)):
            return {"kind": "open_app", "cmd": APPS[name], "name": name}

    # 桌面快捷方式兜底：APPS 表没收的软件（QQ、Steam、炉石传说…）按桌面图标名开
    if len(pre) <= 16 and not any(k in t for k in _CHAT_HINT):
        w = find_shortcut(pre)
        if w:
            return {"kind": "open_app", "cmd": [w], "name": Path(w).stem}

    # 查看桌面上有哪些软件（读桌面快捷方式，播报名字）
    if "桌面" in t and any(k in t for k in ("软件", "应用", "程序", "图标", "有哪些")):
        return {"kind": "desktop_apps"}

    # 打开设置页（也要排在站点前：「声音设置」不是网站）
    for name, uri in SETTINGS.items():
        if name in t and ("设置" in t or "打开" in t or "看" in t):
            return {"kind": "settings", "uri": uri, "name": name}

    # 打开站点（「谷歌」这里只当网站 google.com；浏览器程序已被上面的应用规则抓走）
    # 「去/上」开头或整句就是站点名（「哔哩哔哩」「打开知乎」）都算
    for name, url in SITES.items():
        bare = (pre == name or pre.startswith(name)) and len(pre) <= len(name) + 1
        if name in t and ("打开" in t or "去" in t or "上" in t or "进" in t or bare):
            return {"kind": "open_url", "url": url, "name": name}

    # 输入/写一句话到记事本
    m = re.search(r"(?:写|输入)(?:一句|个|一下)?(.{1,60})", text or "")
    if m and ("记事本" in t or "文本" in t):
        return {"kind": "write_note", "text": m.group(1).strip("，。 ")}

    return None


def _mcp_import():
    """惰性导入 mcp/server.py 的底设（按键/输入/鼠标/窗口）。"""
    import importlib.util
    key = "_vp_mcp_server"
    mod = sys.modules.get(key)
    if mod is None:
        p = Path(__file__).resolve().parent / "mcp" / "server.py"
        spec = importlib.util.spec_from_file_location(key, str(p))
        mod = importlib.util.module_from_spec(spec)
        sys.modules[key] = mod
        spec.loader.exec_module(mod)
    return mod


_PROMISE_RE = re.compile(r"(?:帮你|给你|我来|我这就|我现在|我去|马上|这就|先)(?:去)?(?:打开|启动|运行|搜|查)")


def promise_action(text: str) -> dict | None:
    """大模型嘴上说「我来帮你打开X」却没调工具时，替它把这事真的做了。
    返回 fastcore 动作（open_app/open_url/search）；不是这类承诺就返回 None。"""
    t = (text or "").strip()
    if not t:
        return None
    # 先看是不是明确的「打开某软件/某网站/搜某词」
    a = match(t)
    if a is not None and a.get("kind") in ("open_app", "open_url", "search"):
        return a
    m = re.search(r"(?:打开|开一下|启动|运行)([A-Za-z0-9\u4e00-\u9fff]{2,14})", t)
    if m and _PROMISE_RE.search(t):
        name = m.group(1)
        act = open_app_by_name(name)
        if act and act.get("name"):
            return act
    return None


def run_tool(name: str, args: dict, cfg: dict | None = None) -> dict:
    """执行大模型发来的工具调用。安全：只认白名单工具；结果回 ok/error。"""
    t0 = time.time()
    a = args or {}
    try:
        if name == "press_key":
            _mcp_import().press_key(str(a.get("key", "enter")), int(a.get("times", 1) or 1))
            return {"ok": True, "tool": name, "ms": round((time.time() - t0) * 1000)}
        if name == "hotkey":
            keys = a.get("keys") or []
            _mcp_import().hotkey([str(k) for k in keys])
            return {"ok": True, "tool": name, "ms": round((time.time() - t0) * 1000)}
        if name == "type_text":
            _mcp_import().type_text(str(a.get("text", "")))
            return {"ok": True, "tool": name, "ms": round((time.time() - t0) * 1000)}
        if name == "click":
            _mcp_import().mouse_click(int(a.get("x", 0)), int(a.get("y", 0)), "left", 1)
            return {"ok": True, "tool": name, "ms": round((time.time() - t0) * 1000)}
        if name == "list_windows":
            ws = _mcp_import().list_windows()
            return {"ok": True, "tool": name, "windows": ws[:12], "count": len(ws),
                    "ms": round((time.time() - t0) * 1000)}
        if name == "sleep":
            time.sleep(max(0.0, min(2.0, float(a.get("seconds", 0.5)))))
            return {"ok": True, "tool": name}
        act = tool_action(name, a)
        if act is not None:
            r = run(act)
            r["tool"] = name
            return r
        return {"ok": False, "tool": name, "error": f"未知工具 {name}"}
    except Exception as e:
        return {"ok": False, "tool": name, "error": str(e)[:160]}


def run(action: dict) -> dict:
    kind = action.get("kind")
    t0 = time.time()
    try:
        if kind == "open_app":
            cmd = list(action["cmd"])
            if len(cmd) == 1 and os.path.exists(cmd[0]) and not cmd[0].lower().endswith(".exe"):
                os.startfile(cmd[0])          # .lnk / .url 快捷方式：让系统按注册方式打开
                return {"ok": True, "kind": kind, "ms": round((time.time() - t0) * 1000)}
            cmd[0] = _resolve_exe(cmd[0])
            if not os.path.exists(cmd[0]) and not os.path.basename(cmd[0]).lower().endswith(".exe"):
                cmd[0] = cmd[0] + ".exe"
            subprocess.Popen(cmd, shell=False)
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
        elif kind == "desktop_apps":
            names = list_desktop_apps()
            return {"ok": True, "kind": kind, "ms": round((time.time() - t0) * 1000),
                    "apps": names, "count": len(names)}
        elif kind in ("mute", "sleep", "cancel"):
            pass
        else:
            return {"ok": False, "error": f"未知动作 {kind}"}
        return {"ok": True, "kind": kind, "ms": round((time.time() - t0) * 1000)}
    except Exception as e:
        return {"ok": False, "error": str(e)}


def quick_reply(action: dict) -> str:
    kind = action.get("kind")
    if kind == "desktop_apps":
        return ""      # 由执行结果动态生成，见 desktop_reply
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
