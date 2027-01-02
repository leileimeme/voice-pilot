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

import json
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
    "clock": "",
    "mute": "好的，我安静。",
    "sleep": "好的，我暂停监听。",
    "offline": "好的，我先待命，需要时喊我。",
    "cancel": "好的，取消。",
    "unknown": "这个我需要想一想。",
}


def _norm(text: str) -> str:
    return re.sub(r"[\s，。,.!！?？、]", "", (text or "").lower())


_CHAT_HINT = ("怎么", "为什么", "什么是", "是什", "你觉得", "做什么", "能做", "能干",
              "你会", "你叫", "你好", "谢谢", "打不开", "没反应", "不了", "how", "what", "why")

# 会话式追问提示（不是「打开软件」，而是「在里面看/查/找/读」）：
# 看到软件名 + 这些词且没说「打开」时，交给大模型处理，不抢成 open_app。
_FOLLOW_HINT = ("看一下", "看看", "看下", "查一下", "查看", "有没有", "未读", "消息", "聊天",
                "记录", "内容", "里面", "有什么", "哪些", "哪个", "找一下", "找找", "读一下",
                "回复", "发给", "发消息", "搜一下", "搜索")

# 界面动作提示（不是「打开软件」，而是「在已打开的窗口里点/按/输入」）：
# 看到软件名 + 这些词时，本地快路径只认「打开软件」会误抢：
# 实测「点击进入微信」「进入微信」被抢成 open_app（weixin:// 又拉一次登录界面，等于没点），
# 「把微信登录上去」也差点被「微信」两个字抢走。这类界面动作必须交给大模型看控件再点。
_UI_ACTION_HINT = ("点击", "点一下", "点开", "点下", "按一下", "按下", "按钮", "菜单", "选项",
                   "输入框", "勾选", "选中", "登录", "登入", "进入", "切换", "关闭", "退出",
                   "最小化", "最大化", "滚动", "拖动", "拖到", "截图", "里面的", "页面上",
                   "窗口里", "界面上", "对话框", "弹窗", "二维码", "扫码")

# 复合命令（「打开微信然后看一下有没有未读」）：本地快路径只做第一件事会丢掉后半句，
# 整句交给大模型多步执行（open_app → read_window_text/read_screen）。
_COMPOUND_RE = re.compile(r"(?:然后|接着|之后|顺便|并且|同时|完了|再|把).{0,8}"
                          r"(?:看|查|找|读|发|回|搜|打开|输入|写|点|按)")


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
    """按名字找桌面快捷方式（精确 → 短名包含），返回全路径。

    注意：**不做反向包含**（快捷方式名出现在用户长句里不算命中）——
    以前 `k in key` 让「看一下微信有没有未读消息」这种长句被误判成「打开微信」，
    把大模型路径整个抢走（用户实测：说开后没反应）。
    """
    if not name:
        return None
    key = re.sub(r"[\s·_-]", "", (name or "").lower())
    if not key:
        return None
    for stem, path in _desktop_shortcuts():
        if re.sub(r"[\s·_-]", "", stem.lower()) == key:
            return path
    # 允许用户多说一两个字（「微信电脑版」→「微信」），但只认前/后缀，不认中间长句
    for stem, path in _desktop_shortcuts():
        k = re.sub(r"[\s·_-]", "", stem.lower())
        if len(k) >= 2 and len(key) - len(k) <= 4 and (key.startswith(k) or key.endswith(k)):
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
    # ---- 本地动作（Win32/系统，安全、快）----
    {"type": "function", "function": {
        "name": "open_app", "description": "打开/启动一个软件（谷歌浏览器、微信、记事本、QQ、Steam 等）",
        "parameters": {"type": "object", "properties": {"name": {"type": "string", "description": "软件名"}},
                       "required": ["name"]}}},
    {"type": "function", "function": {
        "name": "open_url", "description": "用浏览器打开一个网址",
        "parameters": {"type": "object", "properties": {"url": {"type": "string"}}, "required": ["url"]}}},
    {"type": "function", "function": {
        "name": "search", "description": "在网上搜索一个词（百度）",
        "parameters": {"type": "object", "properties": {"q": {"type": "string"}}, "required": ["q"]}}},
    {"type": "function", "function": {
        "name": "desktop_apps", "description": "查看桌面上有哪些软件图标",
        "parameters": {"type": "object", "properties": {}}}},
    {"type": "function", "function": {
        "name": "volume", "description": "设置系统音量 0-100",
        "parameters": {"type": "object", "properties": {"value": {"type": "integer"}}, "required": ["value"]}}},
    # ---- 界面原语（Windows-MCP 执行层，只读/输入类，无高危工具）----
    {"type": "function", "function": {
        "name": "look", "description": "看屏幕：读当前前台窗口（或指定窗口）的界面控件清单，返回带编号的 [ref] 名字（类型，x,y）。点控件前先调它拿编号；不花视觉模型，约 0.7 秒",
        "parameters": {"type": "object", "properties": {
            "window": {"type": "string", "description": "可选：只看某个窗口（标题关键词，如 微信、记事本、抖音）"},
            "max_items": {"type": "integer", "description": "最多返回几个控件，默认 25"}}}}},
    {"type": "function", "function": {
        "name": "click", "description": "点击鼠标左键。点 look 清单里的控件必须传 ref=编号；只有看截图后点非控件位置才传 x,y",
        "parameters": {"type": "object", "properties": {
            "ref": {"type": "integer", "description": "look 清单里的编号，如 12"},
            "x": {"type": "integer"}, "y": {"type": "integer"},
            "button": {"type": "string", "description": "left/right/middle，默认 left"}}}}},
    {"type": "function", "function": {
        "name": "type_text", "description": "往当前输入框输入一段文字（支持中文，先确保光标在输入框里）",
        "parameters": {"type": "object", "properties": {"text": {"type": "string"}}, "required": ["text"]}}},
    {"type": "function", "function": {
        "name": "press_key", "description": "按一个键：enter/esc/tab/space/backspace/up/down/left/right/pageup/pagedown/home/end 等",
        "parameters": {"type": "object", "properties": {"key": {"type": "string"},
                                                         "times": {"type": "integer"}}, "required": ["key"]}}},
    {"type": "function", "function": {
        "name": "hotkey", "description": "按组合键，如 ctrl+c、alt+tab、ctrl+v",
        "parameters": {"type": "object", "properties": {"keys": {"type": "array", "items": {"type": "string"}}},
                       "required": ["keys"]}}},
    {"type": "function", "function": {
        "name": "scroll", "description": "滚轮滚动一下：clicks 正数向上、负数向下（如 -3 向下 3 格）；可传 x,y 指定位置",
        "parameters": {"type": "object", "properties": {"clicks": {"type": "integer"},
                                                         "x": {"type": "integer"}, "y": {"type": "integer"}},
                       "required": ["clicks"]}}},
    {"type": "function", "function": {
        "name": "scroll_n", "description": "连续刷/滚 N 次（本地循环，每格约 0.12 秒；刷视频、翻列表用它，比一次一次调 scroll 快得多）",
        "parameters": {"type": "object", "properties": {"n": {"type": "integer", "description": "滚几次，1-30"},
                                                         "down": {"type": "boolean", "description": "默认 true 向下，false 向上"}},
                       "required": ["n"]}}},
    {"type": "function", "function": {
        "name": "input_and_send", "description": "在已聚焦的输入框里输入一句话并按回车发送（发消息最后一步用它；比 type_text + press_key 两步快）",
        "parameters": {"type": "object", "properties": {"text": {"type": "string"}}, "required": ["text"]}}},
    {"type": "function", "function": {
        "name": "list_windows", "description": "列出当前打开的窗口（标题和位置）",
        "parameters": {"type": "object", "properties": {}}}},
    {"type": "function", "function": {
        "name": "screenshot", "description": "看截图（视觉模型读图）：look 的控件清单读不到内容（网页画布/内嵌页面/视频画面）时才用，每个任务最多 3 次",
        "parameters": {"type": "object", "properties": {
            "question": {"type": "string", "description": "要在图上找什么/回答什么"},
            "window": {"type": "string", "description": "可选：只看某个窗口"}},
            "required": ["question"]}}},
    {"type": "function", "function": {
        "name": "done", "description": "任务做完了：调用它并给一句不超过 20 字的汇报，结束本轮",
        "parameters": {"type": "object", "properties": {"reply": {"type": "string"}}, "required": ["reply"]}}},
]

# 工具名 → fastcore 动作 kind（可以直接用 run() 或本地执行）
_TOOL_ACTION = {
    "open_app": lambda a: open_app_by_name(a.get("name", "")),
    "open_url": lambda a: {"kind": "open_url", "url": str(a.get("url", ""))},
    "search": lambda a: {"kind": "search", "q": str(a.get("q", "")), "site": "baidu"},
    "desktop_apps": lambda a: {"kind": "desktop_apps"},
    "volume": lambda a: {"kind": "volume", "value": int(a.get("value", 50))},
}


# ---------------------------------------------------------------------------
# 眼睛：截图 + 视觉模型读图。主模型（glm-5.3-flash）不收图片，所以由这里
# 调能看图的模型（deepseek-v4.1-flash）把图读成文字，再作为工具结果回给主模型。
# ---------------------------------------------------------------------------
def _vision_cfg(cfg: dict | None) -> dict:
    lc = (cfg or {}).get("llm") or {}
    return {
        "base_url": lc.get("base_url", "https://xn--ai-xg4e312c.com/v1"),
        "api_key": lc.get("api_key", ""),
        "model": lc.get("vision_model", "deepseek-v4.1-flash"),
        "timeout_s": float(lc.get("vision_timeout_s", 25)),
    }


def _clean_vision_text(msg: dict) -> str:
    """视觉模型的回复清洗：有的模型把分析过程塞进 content（不是 reasoning_content），
    要剥掉推理块只留结论；没有结论才退回推理串。"""
    c = (msg.get("content") or "").strip()
    r_ = (msg.get("reasoning_content") or "").strip()
    if c and not re.match(r"^\s*(?:\d+[\.\)）]|分析|思路|我们|需要|用户|首先)", c):
        return c
    # content 里是分析过程 → 从里面抽结论行（带名字的短行）最靠后的那几行
    src = c or r_
    lines = [ln.strip(" -*•\t") for ln in src.splitlines() if ln.strip()]
    tail = [ln for ln in lines if 0 < len(ln) <= 30 and not ln.endswith((":", "："))]
    if tail:
        return "；".join(tail[-6:])
    return (c or r_)[:300]


def vision_ask(cfg: dict | None, image_b64: str, question: str, max_tokens: int = 900) -> dict:
    """把一张 PNG(base64) 给视觉模型看，返回 {ok, text, error}。同步调用。"""
    vc = _vision_cfg(cfg)
    if not vc["api_key"]:
        return {"ok": False, "error": "没配置模型 key，看不了屏幕"}
    import http.client
    import json as _json
    host = vc["base_url"].split("//", 1)[1].split("/", 1)[0]
    path = "/" + vc["base_url"].split("//", 1)[1].split("/", 1)[1].rstrip("/") + "/chat/completions"
    body = {
        "model": vc["model"],
        "messages": [{"role": "user", "content": [
            {"type": "text", "text": question},
            {"type": "image_url", "image_url": {"url": "data:image/png;base64," + image_b64}},
        ]}],
        "max_tokens": max_tokens,
        "temperature": 0.2,
    }
    try:
        c = http.client.HTTPSConnection(host, 443, timeout=vc["timeout_s"])
        c.request("POST", path, _json.dumps(body).encode(), {
            "Authorization": "Bearer " + vc["api_key"], "Content-Type": "application/json"})
        r = c.getresponse()
        raw = r.read()
        if r.status != 200:
            return {"ok": False, "error": f"视觉模型 HTTP {r.status}: {raw[:120]!r}"}
        d = _json.loads(raw)
        msg = d["choices"][0]["message"]
        txt = _clean_vision_text(msg)
        return {"ok": bool(txt), "text": txt[:600], "error": None if txt else "视觉模型没给回复"}
    except Exception as e:
        return {"ok": False, "error": str(e)[:160]}


# 软件名 → 进程名关键词：有些窗口的标题不是软件名（网易云音乐窗口标题是「歌名 - 歌手」，
# 微信最小化时窗口被挪到屏幕外 -25600，只按标题找一律「没找到窗口」→ 后续步骤全废）
_WIN_ALIASES = {
    "网易云音乐": ("cloudmusic", "orpheusbrowserhost"),
    "网易云": ("cloudmusic",),
    "微信": ("weixin", "wechat"),
    "谷歌浏览器": ("chrome",),
    "chrome": ("chrome",),
    "浏览器": ("msedge", "chrome", "firefox"),
    "edge": ("msedge",),
    "记事本": ("notepad",),
    "qq": ("qq.exe",),
    "钉钉": ("dingtalk",),
    "哔哩哔哩": ("bilibili",),
}


def _pid_name(pid: int) -> str:
    try:
        import psutil
        return (psutil.Process(pid).name() or "").lower()
    except Exception:
        return ""


def _top_windows() -> list[dict]:
    """所有顶层窗口 + 所属进程名（按进程名找「标题不是软件名」的窗口用）。"""
    import ctypes as _ct
    from ctypes import wintypes as _wt
    u = _ct.windll.user32
    out: list[dict] = []

    @_ct.WINFUNCTYPE(_ct.c_bool, _wt.HWND, _wt.LPARAM)
    def _cb(h, _):
        try:
            ln = u.GetWindowTextLengthW(h)
            buf = _ct.create_unicode_buffer(ln + 1)
            u.GetWindowTextW(h, buf, ln + 1)
            rc = _wt.RECT()
            u.GetWindowRect(h, _ct.byref(rc))
            pid = _wt.DWORD()
            u.GetWindowThreadProcessId(h, _ct.byref(pid))
            out.append({"hwnd": int(h), "title": buf.value, "pid": int(pid.value),
                        "rect": [int(rc.left), int(rc.top), int(rc.right - rc.left), int(rc.bottom - rc.top)],
                        "visible": bool(u.IsWindowVisible(h)), "proc": _pid_name(pid.value)})
        except Exception:
            pass
        return True

    u.EnumWindows(_cb, 0)
    return out


def _onscreen(w: dict) -> bool:
    r = w.get("rect") or [0, 0, 0, 0]
    return bool(w.get("visible")) and r[2] >= 200 and r[0] > -30000


def _win_brief(w: dict) -> dict:
    return {"hwnd": w["hwnd"], "title": w.get("title") or "", "rect": w.get("rect") or [0, 0, 0, 0]}


def _find_window(title_kw: str = "") -> dict | None:
    """找窗口：先按标题关键字；找不到再按进程名别名（网易云/微信这类标题里没软件名的）。"""
    if not title_kw:
        return None
    kw = title_kw.lower()
    try:
        ws = _top_windows()
    except Exception:
        ws = []
    cand = [w for w in ws if kw in (w.get("title") or "").lower()]
    if cand:
        cand.sort(key=lambda w: 0 if _onscreen(w) else 1)
        return _win_brief(cand[0])
    procs = _WIN_ALIASES.get(kw) or ()
    if procs:
        # 最小化时好多窗口被挪到屏幕外（rect 变成 -25600 或只有 159x27 的标题条）：
        # 这类也要认出来，交给调用方 activate_window 还原
        cand = [w for w in ws if any(p in (w.get("proc") or "") for p in procs)
                and w.get("visible") and (w.get("rect") or [0, 0, 0, 0])[2] >= 80]
        if cand:
            cand.sort(key=lambda w: (0 if _onscreen(w) else 1, -(w["rect"][2] * w["rect"][3])))
            return _win_brief(cand[0])
    return None


def read_screen(cfg: dict | None, question: str = "", window: str = "") -> dict:
    """看屏幕（可选只看某个窗口）：截屏 → 视觉模型读图 → 文字结果。"""
    try:
        mod = _mcp_import()
    except Exception as e:
        return {"ok": False, "error": "看不了屏幕：" + str(e)[:100]}
    try:
        if window:
            w = _find_window(window)
            if w is None:
                return {"ok": False, "error": f"没找到「{window}」窗口", "text": ""}
            # 先把窗口提到前台再截，不然可能被别的窗口盖住/截到别的界面
            try:
                mod.activate_window(w["hwnd"])
                time.sleep(0.25)
                w = _find_window(window) or w
            except Exception:
                pass
            r = w["rect"]
            shot = mod.screenshot_region(*r)
            q = (question or "屏幕上有什么") + f"\n（这是「{window}」窗口的截图，请只根据图里的内容回答）"
        else:
            shot = mod.screenshot(max_side=900)
            q = (question or "屏幕上有什么") + "\n（这是整屏截图，请只根据图里的内容回答）"
        v = vision_ask(cfg, shot["image_b64"], q)
        if not v.get("ok"):
            return {"ok": False, "text": "", "error": v.get("error")}
        return {"ok": True, "text": v["text"], "window": window or "屏幕"}
    except Exception as e:
        return {"ok": False, "error": str(e)[:160], "text": ""}


def read_window_uia(window: str = "") -> dict:
    """读窗口里的控件文字（会话列表等），不截图、毫秒级。

    返回 {ok, items: 会话/列表项名字（去掉置顶、按钮等噪声），unread: 名字里带未读标记的}.
    """
    try:
        mod = _mcp_import()
        w = _find_window(window) if window else None
        if w is None:
            return {"ok": False, "error": f"没找到「{window}」窗口"}
        r = mod.read_window_text(w["hwnd"], max_items=200)
        if not r.get("ok"):
            return r
        # 只留列表项/文本/按钮名/输入框，去重；以前把 EditControl 过滤掉了，读不到聊天输入框。
        names, seen, unread = [], set(), []
        edits = []
        for it in r.get("items") or []:
            nm = it.get("name") or ""
            t = it.get("type") or ""
            if not nm or nm in seen:
                continue
            if t == "EditControl":
                edits.append(nm)
                continue
            if t not in ("ListItemControl", "TextControl", "ButtonControl", None):
                continue
            # 去掉「已置顶」后缀和纯装饰项
            clean = nm.replace("已置顶", "").strip()
            if not clean or clean in ("俗", "SessionListItem", "聊天", "通讯录", "收藏", "聊天文件",
                                      "朋友圈", "视频号", "小程序面板", "手机", "设置及其他",
                                      "发起群聊", "置顶", "最小化", "最大化", "关闭", "导航"):
                continue
            if clean in seen:
                continue
            seen.add(clean)
            if "条新消息" in clean or "未读" in clean:
                unread.append(clean)
            names.append(clean)
        return {"ok": True, "window": window, "items": names[:40], "unread": unread,
                "edits": edits[:10], "count": len(names)}
    except Exception as e:
        return {"ok": False, "error": str(e)[:160]}


def look_window(window: str = "", max_items: int = 30) -> dict:
    """看窗口控件清单（编号+名字+坐标）：先找窗口再让 UIA 枚举，不截图、不调视觉模型。

    和 read_window_text 的区别：那个只返回文字名（用来「看内容」）；
    这个返回**可点的编号 + 屏幕坐标**，用来「看有什么能按、按哪个」。
    """
    try:
        mod = _mcp_import()
        w = _find_window(window) if window else None
        if w is None:
            return {"ok": False, "error": f"没找到「{window}」窗口", "items": [], "text": ""}
        # 用了进程名别名找到的窗口，标题里可能没软件名（网易云「歌名 - 歌手」），
        # 所以这里直接把 hwnd 传给 server 版本，不走标题匹配
        r = mod.look_window_by_hwnd(w["hwnd"], max_items=max_items)
        r["tool"] = "look_window"
        r["window"] = window
        return r
    except Exception as e:
        return {"ok": False, "error": str(e)[:160], "items": [], "text": ""}


def model_tool_content(r) -> str:
    """把工具结果压成给模型看的一段 JSON（<=1500 字）。

    look 特殊处理：items 原始坐标表会占满 1500 字、把后面模型真正要读的
    [编号] 名字 清单（text）挤掉 → 模型拿不到编号只好猜坐标点空（实测 (180,120) 点偏）。
    所以只回 text 精简版。
    """
    if isinstance(r, dict) and r.get("tool") in ("look", "look_window"):
        return json.dumps({
            "ok": r.get("ok"), "window": r.get("window"), "count": r.get("count"),
            "text": (r.get("text") or "")[:1200], "error": r.get("error"),
        }, ensure_ascii=False)
    return json.dumps(r, ensure_ascii=False)[:1500]


# 哪些工具「只读、不该被 promise_action 当动作」——不发命令，仅信息
READ_ONLY_TOOLS = ("desktop_apps", "list_windows", "look", "look_window", "screenshot",
                   "read_screen", "read_window_text")

# 决定性的「做完了」信号：模型调 done 即收工（防止它反复看窗口不收尾）
DONE_TOOL = "done"


def tool_action(call_name: str, args: dict):
    """把模型发来的工具调用转换成 fastcore 动作；不是本地动作就返回 None。"""
    fn = _TOOL_ACTION.get(call_name)
    if fn is None:
        return None
    try:
        return fn(args or {})
    except Exception:
        return None


# 否定/纠正：「不是谷歌浏览器，你帮我打开微信吧」「不对，是记事本」→ 不能把被否掉的名字当目标
_NEG_RE = re.compile(r"(?:不是|不用|别|不要|不打开|没让你|我说错|说错|不对|错了|而是|改成|换成)[^，。,.!！?？]{0,12}")

# 界面/操作类动词：出现就说明用户要「在窗口里点/按/输入/滚/拖」，不是「打开软件」，
# 一律交给大模型（用 look/click/type_text/scroll 去做），本地快路径不抢。
_UI_VERB_RE = re.compile(r"(?:点击|点一下|点开|点下|按下|按一下|输入|打字|输进|"
                         r"滚动|滚一下|滚到|刷一刷|刷刷|刷会儿|刷一会|往下翻|往下滑|上滑|下滑|"
                         r"拖动|拖到|拖一下|勾选|选中|发消息|发个消息|发一条|发条|发给|发个|"
                         r"告诉他|告诉她|回复|回消息|带话|登录|登入|扫码|截图|弹窗|对话框|"
                         r"按钮|菜单|选项|输入框|列表|里面的|页面上|窗口里|界面上|"
                         r"关掉|关闭|关一下|退出|最小化|最大化|还原|全屏)")

# 纯本地命令（不涉及界面操作）：只有这些才走快路径，别的都交给大模型
_CMD_ONLY = {
    "lock": ("锁屏", "锁定电脑"),
    "desktop_apps": ("桌面上有哪些软件", "桌面上有什么软件", "桌面有哪些软件"),
}


def _strip_correction(text: str) -> str:
    """去掉「不是X / 不对 / 我说错了」这类否定纠正片段，只留用户最终要的那半句。
    实测：「嗯嗯那个，我刚刚说错了，不是谷歌浏览器，你帮我打开微信吧」以前会命中 chrome.exe。"""
    t = text or ""
    if not _NEG_RE.search(t):
        return t
    parts = re.split(r"[，,。.；;！!?？\n]+", t)
    keep = [p for p in parts if p and not _NEG_RE.search(p)]
    return "，".join(keep) if keep else t


# 让助手「下线 / 待命 / 先休息」的口头说法（用户：什么时候下线由我说了算）。
# 只在整句归一后等于这些词（或去掉客套前后缀后等于）才认，避免误伤「休息一下再说」类聊天。
_OFFLINE_WORDS = ("下线", "休息", "去休息", "歇会", "歇着", "待命", "等待", "等一下", "等一会",
                  "等着", "待着", "退下", "晚安", "这样", "不聊了",
                  "拜拜", "再见", "关掉你", "关闭你", "下班")
_OFFLINE_PRE = ("好的", "好了", "好吧", "行", "嗯", "那", "那个", "谢谢", "谢谢你", "可以", "没事",
                "我不需要了", "不需要了", "不用了", "先", "你", "您", "请", "现在", "今天", "就", "去吧", "去")
_OFFLINE_SUF = ("吧", "了", "呀", "啊", "一下", "一会", "一会儿", "好吗", "谢谢", "呗", "哦", "呢", "先")


def _is_offline(t: str) -> bool:
    """归一后的短句是不是「让助手下线/待命」：剥掉客套前后缀后落在词表里。"""
    if not t or len(t) > 18:
        return False
    # 否定/提问/条件句不是「让它下线」：「你要下线了吗」「我不想休息」「先别下线」
    if any(k in t for k in ("吗", "么", "要不要", "不想", "不休息", "别下", "不要下", "不下", "继续", "回来")):
        return False
    s = t
    changed = True
    while changed and s:
        changed = False
        for w in _OFFLINE_PRE:
            if s.startswith(w) and len(s) > len(w):
                s = s[len(w):]
                changed = True
                break
        for w in _OFFLINE_SUF:
            if s.endswith(w) and len(s) > len(w):
                s = s[:-len(w)]
                changed = True
                break
    return s in _OFFLINE_WORDS


# 明确让「记住 / 忘掉」某件事：写入跨会话记忆（上线读一遍，不用重复说）
_MEM_RE = re.compile(r"^(?:你|请|麻烦|帮我|你给我)?(?:要)?(?:记住|记一下|记下来?)[，,：: ]*(?P<v>.+)$")
_FORGET_RE = re.compile(r"^(?:你|请)?(?:忘掉|忘记|忘了吧|删掉记忆)[，,：: ]*(?P<v>.+)$")


def match_memory(text: str) -> dict | None:
    """识别「记住… / 忘掉…」；不是这类话返回 None。"""
    t = (text or "").strip().rstrip("。.！!？? ")
    m = _MEM_RE.match(t)
    if m and m.group("v").strip(" ，,"):
        return {"kind": "remember", "text": m.group("v").strip(" ：:，,")}
    m = _FORGET_RE.match(t)
    if m and m.group("v").strip(" ，,"):
        return {"kind": "forget", "text": m.group("v").strip(" ：:，,")}
    return None


def match(text: str) -> dict | None:
    """把一句话解析成本地动作；本地不懂就返回 None（交给大模型）。

    只做「纯命令、零界面」的快路径：静音/锁屏/音量/搜索/打开软件/打开站点/设置/桌面软件。
    凡是「在窗口里点、按、输入、滚、发消息」这类界面操作，一律交给大模型
    （look → click/type_text/scroll → done），见 A 修订版。
    """
    t = _norm(_strip_correction(text))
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

    # 下线 / 待命 / 先休息（用户口头决定什么时候让助手下线；说「你先下线/你先等待一下/晚安」等）
    if _is_offline(t):
        return {"kind": "offline"}

    # 锁屏
    if "锁屏" in t or "锁定电脑" in t:
        return {"kind": "lock"}

    # 问时间/日期（本地直接答，毫秒级；不调模型、不开浏览器）
    if any(k in t for k in ("几点了", "现在几点", "什么时间", "现在时间", "今天几号", "今天星期几",
                             "星期几", "今天周几", "现在是哪天")):
        return {"kind": "clock"}

    # 复合命令（打开微信然后看一下有没有未读）→ 整句给大模型多步做，别只做第一件事
    if _COMPOUND_RE.search(t):
        return None

    # 音量（粗匹配）
    m = re.search(r"(?:音量|声音).{0,4}?([0-9]{1,3})", t)
    if m:
        return {"kind": "volume", "value": max(0, min(100, int(m.group(1))))}
    if "大声" in t or "声音大" in t:
        return {"kind": "volume", "value": 80}
    if "小声" in t or "声音小" in t:
        return {"kind": "volume", "value": 20}

    # 界面操作句（在窗口里点/按/输/滚/发消息）→ 不抢，交给大模型
    if _UI_VERB_RE.search(t):
        return None

    # 社交/内容场景入口（「打开朋友圈」「刷视频」「看视频」「逛淘宝」）：不是「打开软件」，
    # 是要在软件界面里点/滚/看 → 交给大模型（look → click → scroll_n）；快路径只认
    # 「打开某软件/某网站」这种只开窗口的纯命令。
    if any(k in t for k in ("朋友圈", "视频号", "刷视频", "刷抖音", "刷刷", "刷一会", "刷会儿",
                            "看视频", "短视频", "小程序", "红包", "转账", "点赞", "评论")):
        return None

    # 「进入/切到/切回/切换到 + 软件/界面」= 要在窗口里操作/切窗口，不是「打开」→ 交给模型
    if re.search(r"(?:进入|切到|切回|切换到).{0,8}(?:微信|qq|钉钉|浏览器|窗口|界面|页面|首页)", t):
        return None

    # 问句/聊天不抢去执行
    if any(k in t for k in _CHAT_HINT) or "?" in t or "？" in t:
        return None

    # 搜索（优先于「打开站点」：句子里有「搜索/搜/查」时不只开首页）
    # 但「打开网易云音乐搜周杰伦」这类「在软件里搜」不是网页搜索 → 交给大模型/技能。
    m = re.search(r"(?:搜索|搜一下|搜|查一下|查询)(.+?)(?:的视频|的文章|的账号|的视频?)?$", text or "")
    if m and ("搜" in t or "查" in t):
        q_raw = m.group(1)
        # 「搜一下今天的天气怎么样，给喳喳喳发个消息」：后半句还有动作 → 整句交模型
        if any(k in text for k in ("给", "发个", "发消息", "发一条", "告诉", "消息", "回复")):
            return None
        if any(n in t for n in APPS) and not any(s in t for s in SITES):
            return None
        q = m.group(1).strip("，。 ")
        q = re.sub(r"^(哔哩哔哩|b站|bilibili|百度|谷歌|github)[上里]?(?:的一个|一个|的)?", "", q).strip()
        q = re.sub(r"^的", "", q).strip()
        if q and len(q) <= 40:
            site = "bilibili" if any(k in t for k in ("哔哩哔哩", "b站", "bilibili")) else "baidu"
            return {"kind": "search", "q": q, "site": site}

    # 打开应用（必须排在「打开站点」之前：「打开谷歌浏览器」= 开 Chrome 程序）。
    # 只认「光说名字 / 打开+名字」的短命令（<=10 字 + 请求前缀），长句是会话式请求，
    # 交给大模型，绝不抢。
    pre = _CMD_PREFIX.sub("", t)
    pre = _CMD_SUFFIX.sub("", pre)
    ask = any(k in t for k in ("打开", "启动", "运行", "开一下", "开个"))
    if len(pre) <= 10 or ask:
        for name in sorted(APPS, key=len, reverse=True):
            if name in t and (ask or _is_command_like(t, pre)):
                return {"kind": "open_app", "cmd": APPS[name], "name": name}

    # 桌面快捷方式兜底：APPS 表没收的软件（QQ、Steam…）按桌面图标名开（短句才认）
    if len(pre) <= 10:
        w = find_shortcut(pre)
        if w:
            return {"kind": "open_app", "cmd": [w], "name": Path(w).stem}

    # 查看桌面上有哪些软件
    if "桌面" in t and any(k in t for k in ("软件", "应用", "程序", "图标", "有哪些")):
        return {"kind": "desktop_apps"}

    # 打开设置页（排在站点前：「声音设置」不是网站）
    for name, uri in SETTINGS.items():
        if name in t and ("设置" in t or "打开" in t or "看" in t):
            return {"kind": "settings", "uri": uri, "name": name}

    # 打开站点
    for name, url in SITES.items():
        bare = (pre == name or pre.startswith(name)) and len(pre) <= len(name) + 1
        if name in t and ("打开" in t or "去" in t or "上" in t or "进" in t or bare):
            return {"kind": "open_url", "url": url, "name": name}

    # 输入/写一句话到记事本 → 交给大模型（要输入就得看窗口）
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


_OPEN_STATE = {"t": 0.0, "name": "", "before": set()}


def _settle_after_open(timeout_s: float = 1.8) -> None:
    """刚开过软件就输入/按键：等新窗口出现、提到前台并把焦点给它，
    不然字会打空（实测：open_app 后 20ms 内 type_text，记事本里一个字都没有）。"""
    st = _OPEN_STATE
    if not st.get("t") or (time.time() - st["t"]) > 8.0:
        return
    try:
        mod = _mcp_import()
    except Exception:
        return
    name = st.get("name") or ""
    before = st.get("before") or set()
    deadline = time.time() + timeout_s
    w = None
    while time.time() < deadline:
        try:
            ws = mod.list_windows()
        except Exception:
            ws = []
        # 只认「这个软件名」的窗口：优先这次新冒出来的，其次已开着的同名窗口。
        # 不去抓「任意新窗口」——实测会把别的程序（夸克浏览器等）抓到前台，后面 look 看错窗口。
        cands = [x for x in ws if name and name in (x.get("title") or "")] if name else []
        for x in cands:
            if x.get("hwnd") not in before:
                w = x
                break
        if w is None and cands:
            w = cands[0]
        if w is not None:
            break
        time.sleep(0.08)
    try:
        if w is not None:
            mod.activate_window(w["hwnd"])
            time.sleep(0.22)
    except Exception:
        pass
    st["t"] = 0.0          # 只等一次，避免后面每次按键都提窗


# ---------------------------------------------------------------------------
# 工具白名单（只认这 16 个；未列入的直接拒绝——评审 P0：禁 PowerShell/Registry/FileSystem/Process）
# ---------------------------------------------------------------------------
ALLOWED_TOOLS = tuple(x["function"]["name"] for x in TOOL_SCHEMA)
# 每次任务内允许调用次数的硬上限（防模型打转）
_VISION_BUDGET_PER_TASK = 3
_TASK_STATE = {"vision_calls": 0, "task_id": 0, "started": 0.0, "sent_pairs": set()}
_TASK_MAX_S = 22.0            # 整轮工具阶段硬上限（秒），超出即停


def reset_task_budget(text: str = "") -> None:
    """每次新任务开始时清视觉兜底计数（由 live.py 在 _run_tools_inner 开头调）。
    text=用户原话：发送前校验目标会话、危险控件放行判断都用它。"""
    _TASK_STATE["vision_calls"] = 0
    _TASK_STATE["task_id"] = int(_TASK_STATE.get("task_id", 0)) + 1
    _TASK_STATE["started"] = time.time()
    _TASK_STATE["text"] = str(text or "")
    _TASK_STATE["sent_pairs"] = set()


def _take_send_once(target: str, body: str) -> bool:
    """评审 P0：一个任务里同一「目标+内容」只允许真发一次（防超时/重试/模型打转造成重复发送）。
    返回 True=这是第一次（放行）；False=已经发过（拦下）。登记发生在真正执行发送前。"""
    key = (str(target or "").strip(), str(body or "").strip()[:120])
    if not key[1]:
        return True
    pairs = _TASK_STATE.setdefault("sent_pairs", set())
    if key in pairs:
        return False
    pairs.add(key)
    return True


def _task_text() -> str:
    return str(_TASK_STATE.get("text") or "")


def _clean_target(name: str) -> str:
    """把「微信里叫文件传输助手的」「文件传输助手的」这类壳剥成联系人名。"""
    n = str(name or "").strip("，。,.!！?？ ")
    # 「在微信里发消息给 X」→ 取「给」后面的
    m = re.search(r"(?:发消息|发个消息|发条消息|发消息给|发个消息给|发消息给叫)(?:给)?(.+)$", n)
    if m:
        n = m.group(1)
    n = re.sub(r"^(?:微信|qq|QQ|钉钉)里?(?:的)?(?:叫)?", "", n).strip()
    n = re.sub(r"^(?:叫)", "", n).strip()
    n = re.sub(r"(?:发个?|发了?|说|转|带话|消息)$", "", n).strip()
    n = re.sub(r"[的了个]$", "", n).strip()
    if n not in ("文件传输助手", "文件助手") and n.startswith("文件传输助手"):
        n = "文件传输助手"
    return n


def _send_target(text: str) -> str:
    """从用户原话里抠出「发给谁」（只认明确的名字；抠不到返回空）。"""
    t = str(text or "")
    cands = []
    # 1) 在微信里发消息给 X / 在微信里给 X 发消息
    for rx in (
        re.compile(r"(?:在)?(?:微信|qq|QQ|钉钉)里(?:发消息|发个消息|发条消息)?(?:给|跟|和|对)?([^，。,.!！?？\s]{1,14}?)(?:发|说|告诉|回|转|带话)"),
        re.compile(r"发消息给(.{1,14}?)(?:说|告诉|发|，|,|$)"),
        re.compile(r"(?:^|[，,。\s])(?:给|跟|对|和|向)([^，。,.!！?？\s]{1,14}?)(?:发|说|告诉|回|转|带话)"),
        re.compile(r"(?:告诉|回复)([^，。,.!！?？\s]{1,14}?)(?:说|一句|一下|，|,|\s|$)"),
    ):
        m = rx.search(t)
        if m:
            cands.append(m.group(1))
    _STOP = ("今天", "明天", "天气", "一下", "一句", "一声", "消息", "什么", "怎么样", "如何")
    for raw in cands:
        name = _clean_target(raw)
        if not name or len(name) > 14:
            continue
        if name in ("他", "她", "它", "我", "你", "谁", "那边", "大家", "老王", "你"):
            continue
        # 「告诉喳喳喳今天天气不错」→ 名字只取前 2-6 个非停用字（真人昵称/备注一般 2-6 字）
        cut = len(name)
        for stop in _STOP:
            i = name.find(stop)
            if 0 < i < cut:
                cut = i
        name = name[:cut].strip()
        if 1 <= len(name) <= 8:
            return name
    return ""


def _send_allowed_any() -> bool:
    """没写发给谁时，只允许「回复/回他一句」这种针对当前会话的发送。"""
    t = _task_text()
    return any(k in t for k in ("回复", "回他", "回她", "回一下", "回个", "回消息"))


def task_time_left() -> float:
    """本轮工具阶段还剩多少秒（给 live.py 的循环判硬上限用）。"""
    st = _TASK_STATE.get("started") or 0.0
    if not st:
        return _TASK_MAX_S
    return max(0.0, _TASK_MAX_S - (time.time() - st))


def _wmcp():
    """惰性导入 Windows-MCP 执行层适配器；不可用返回 None。"""
    try:
        import wmcp_exec
        if wmcp_exec.available():
            return wmcp_exec
    except Exception:
        pass
    return None


def _ui_timeout_guard():
    """执行层没就绪时，给模型一个明确报错而不是崩溃。"""
    return {"ok": False, "error": "执行层没就绪（Windows-MCP 隔离依赖缺失），先退回旧版 server：检查 .cache/wmcp_pkg"}


def _call_local_windows() -> list:
    try:
        return _mcp_import().list_windows()
    except Exception:
        return []


def _focus_after_open():
    """刚开过软件 → 等它的窗口出现并切到前台（用 server 的 activate_window，快且已验证）。"""
    _settle_after_open()


_BROWSER_HINT = ("百度", "搜索", "必应", "google", "bing", "bilibili", "哔哩哔哩",
                 "夸克", "chrome", "edge", "firefox", "抖音", "douyin", "淘宝", "京东")


def _focus_after_nav(before: set, timeout_s: float = 2.5) -> None:
    """open_url/search 打开网页后：等浏览器窗口出来并切到前台（不切的话截图/看屏幕还是旧窗口）。"""
    try:
        mod = _mcp_import()
    except Exception:
        return
    deadline = time.time() + timeout_s
    hwnd = None
    while time.time() < deadline:
        try:
            ws = mod.list_windows()
        except Exception:
            ws = []
        # 1) 这次新冒出来的窗口（标题带浏览器/搜索关键词的优先）
        news = [w for w in ws if w.get("hwnd") not in before and (w.get("title") or "").strip()]
        cands = [w for w in news if any(k in (w.get("title") or "").lower() for k in _BROWSER_HINT)]
        if not cands:
            cands = news
        # 2) 没有新窗口：浏览器早就开着（只是被调到前面）→ 找最大的浏览器窗口
        if not cands:
            ex = [w for w in ws if any(k in (w.get("title") or "").lower() for k in _BROWSER_HINT)
                  and (w.get("rect") or [0, 0, 0, 0])[0] > -10000]
            ex.sort(key=lambda w: -int((w.get("rect") or [0, 0, 0, 0])[2]) * int((w.get("rect") or [0, 0, 0, 0])[3]))
            cands = ex[:1]
        if cands:
            hwnd = cands[0].get("hwnd")
            # 新窗口可能还没就绪（白屏）→ 多等一会儿再切
            if hwnd in before:
                pass
            else:
                break
        time.sleep(0.12)
    if hwnd is None:
        return
    try:
        mod.activate_window(hwnd)
        time.sleep(0.35)
    except Exception:
        pass


def _win_bbox(title_kw: str) -> tuple[int, int, int, int] | None:
    """按标题关键字找窗口矩形 (x,y,w,h)，给截图/视觉兜底用。"""
    kw = (title_kw or "").strip().lower()
    if not kw:
        return None
    try:
        ws = _call_local_windows()
    except Exception:
        ws = []
    cands = [w for w in ws if kw in (w.get("title") or "").lower() and (w.get("rect") or [0, 0])[0] > -10000]
    if not cands:
        return None
    r = cands[0].get("rect") or [0, 0, 0, 0]
    if int(r[2]) < 100 or int(r[3]) < 100:
        return None
    return int(r[0]), int(r[1]), int(r[2]), int(r[3])


def run_tool(name: str, args: dict, cfg: dict | None = None) -> dict:
    """执行大模型发来的工具调用。安全：只认 ALLOWED_TOOLS 白名单；结果回 ok/error。"""
    t0 = time.time()
    a = args or {}
    name = str(name or "")
    if name not in ALLOWED_TOOLS:
        return {"ok": False, "tool": name, "error": f"工具 {name} 不在白名单里，拒绝执行"}
    try:
        # ---------- 本地动作（Win32/系统，快） ----------
        if name == "open_app":
            try:
                _OPEN_STATE["before"] = {x.get("hwnd") for x in _call_local_windows()}
            except Exception:
                _OPEN_STATE["before"] = set()
            act = open_app_by_name(str(a.get("name", "")))
            r = run(act) if act is not None else {"ok": False, "error": "找不到这个软件"}
            _OPEN_STATE["t"] = time.time()
            _OPEN_STATE["name"] = str(a.get("name", ""))
            r["tool"] = name
            r["ms"] = round((time.time() - t0) * 1000)
            return r
        if name == "desktop_apps":
            names = list_desktop_apps()
            return {"ok": True, "tool": name, "apps": names, "count": len(names),
                    "ms": round((time.time() - t0) * 1000)}
        if name == "open_url":
            before = {x.get("hwnd") for x in _call_local_windows()}
            r = run({"kind": "open_url", "url": str(a.get("url", ""))})
            if r.get("ok"):
                _focus_after_nav(before)
            r["tool"] = name
            r["ms"] = round((time.time() - t0) * 1000)
            return r
        if name == "search":
            before = {x.get("hwnd") for x in _call_local_windows()}
            r = run({"kind": "search", "q": str(a.get("q", "")), "site": "baidu"})
            if r.get("ok"):
                _focus_after_nav(before)
            r["tool"] = name
            r["ms"] = round((time.time() - t0) * 1000)
            return r
        if name == "volume":
            r = run({"kind": "volume", "value": int(a.get("value", 50))})
            r["tool"] = name
            return r
        if name == "list_windows":
            ws = _call_local_windows()
            return {"ok": True, "tool": name, "windows": ws[:12], "count": len(ws),
                    "ms": round((time.time() - t0) * 1000)}
        if name == "done":
            return {"ok": True, "tool": name, "reply": str(a.get("reply") or "")[:60],
                    "ms": round((time.time() - t0) * 1000)}

        # ---------- 界面原语（Windows-MCP 执行层） ----------
        wm = _wmcp()
        if name == "look":
            if wm is None:
                return _ui_timeout_guard() | {"tool": name}
            _focus_after_open()
            r = wm.look(str(a.get("window") or ""), int(a.get("max_items", 25) or 25))
            r["tool"] = "look"
            r["ms"] = round((time.time() - t0) * 1000)
            return r
        if name == "click":
            if wm is None:
                return _ui_timeout_guard() | {"tool": name}
            _focus_after_open()
            ref = a.get("ref")
            if ref not in (None, ""):
                try:
                    ref_i = int(str(ref).strip().strip("[]#"))
                except Exception:
                    return {"ok": False, "tool": name, "error": f"ref 要是整数：{ref!r}"}
                _cn = wm._node_name(ref_i)
                if ("发送" in _cn and "文件" not in _cn):
                    # 点「发送」按钮 = 发送动作：过发送校验（当前会话必须是用户说的那个人）
                    _tt = _task_text()
                    _tgt = _send_target(_tt)
                    _msg_like = any(k in _tt for k in ("发消息", "发个消息", "发条", "告诉", "回复", "发给", "跟他说", "对他说"))
                    if _msg_like or _tgt:
                        _chk = wm.check_send_target(_tgt, allow_any=(not _tgt and _send_allowed_any()))
                        if not _chk.get("ok"):
                            return {"ok": False, "tool": name, "blocked": "send_target",
                                    "error": _chk.get("error"),
                                    "hint": "发送被拦下：当前窗口/输入框不是用户说的那个人，先确认会话再发"}
                r = wm.click_ref(ref_i, button=str(a.get("button") or "left"),
                                 times=int(a.get("times", 1) or 1), guard_text=_task_text())
            else:
                if a.get("x") is None or a.get("y") is None:
                    return {"ok": False, "tool": name, "error": "要给 ref（look 清单编号）或者 x,y"}
                r = wm.click_at(int(a["x"]), int(a["y"]))
            r["tool"] = name
            r["ms"] = round((time.time() - t0) * 1000)
            return r
        if name == "type_text":
            if wm is None:
                return _ui_timeout_guard() | {"tool": name}
            _focus_after_open()
            r = wm.type_text(str(a.get("text", "")), a.get("x"), a.get("y"))
            r["tool"] = name
            r["ms"] = round((time.time() - t0) * 1000)
            return r
        if name == "press_key":
            if wm is None:
                return _ui_timeout_guard() | {"tool": name}
            _focus_after_open()
            r = wm.press_key(str(a.get("key", "enter")), int(a.get("times", 1) or 1))
            r["tool"] = name
            r["ms"] = round((time.time() - t0) * 1000)
            return r
        if name == "hotkey":
            if wm is None:
                return _ui_timeout_guard() | {"tool": name}
            _focus_after_open()
            r = wm.hotkey(list(a.get("keys") or []))
            r["tool"] = name
            r["ms"] = round((time.time() - t0) * 1000)
            return r
        if name == "scroll":
            if wm is None:
                return _ui_timeout_guard() | {"tool": name}
            _focus_after_open()
            r = wm.scroll(int(a.get("clicks", 0)), a.get("x"), a.get("y"))
            r["tool"] = name
            r["ms"] = round((time.time() - t0) * 1000)
            return r
        if name == "scroll_n":
            # 循环原语：本地一口气滚 N 次（刷视频 10 条 3~5s，不用模型一步步等）
            if wm is None:
                return _ui_timeout_guard() | {"tool": name}
            _focus_after_open()
            n = max(1, min(30, int(a.get("n", 3) or 3)))
            down = a.get("down", True)
            if isinstance(down, str):
                down = down.strip().lower() not in ("false", "0", "no", "up")
            r = wm.scroll_n(n, down=bool(down))
            r["tool"] = name
            r["ms"] = round((time.time() - t0) * 1000)
            return r
        if name == "input_and_send":
            # 输入并发送原语：type_text + 回车一气呵成（发消息最后一步）
            if wm is None:
                return _ui_timeout_guard() | {"tool": name}
            _focus_after_open()
            _tt = _task_text()
            _tgt = _send_target(_tt)
            # 任务不是发消息（如记事本输入）但用户句子像「给X发…」→ 不校验目标，仅查焦点是输入框
            _msg_like = any(k in _tt for k in ("发消息", "发个消息", "发条", "告诉", "回复", "发给", "跟他说", "对他说", "说一句"))
            _body = str(a.get("text", ""))
            if _msg_like and not _take_send_once(_tgt, _body):
                return {"ok": False, "tool": name, "blocked": "duplicate_send",
                        "error": "同一句话已经发过了，不要重复发送；直接 done 汇报即可"}
            r = wm.input_and_send(_body, target=_tgt,
                                  allow_any=(_msg_like and not _tgt and _send_allowed_any()))
            if not r.get("ok") and r.get("blocked") == "send_target":
                r["hint"] = ("发送被拦下：请先确认当前聊天窗口就是要发给的人"
                             "（look 看窗口/输入框名字），再点会话/输入框重新发；不要重复盲发。")
            r["tool"] = name
            r["ms"] = round((time.time() - t0) * 1000)
            return r
        if name == "screenshot":
            # 视觉兜底：限次（每任务 ≤3 次）；有 window 就截窗口区域
            if int(_TASK_STATE.get("vision_calls", 0)) >= _VISION_BUDGET_PER_TASK:
                return {"ok": False, "tool": name, "error": f"本轮看截图次数已用完（{_VISION_BUDGET_PER_TASK} 次），改用 look/click"}
            _TASK_STATE["vision_calls"] = int(_TASK_STATE.get("vision_calls", 0)) + 1
            if _wmcp() is None:
                return _ui_timeout_guard() | {"tool": name}
            window = str(a.get("window") or "")
            question = str(a.get("question") or "屏幕上有什么")
            bbox = None
            if window:
                try:
                    _wmcp().activate(window)
                    time.sleep(0.15)
                except Exception:
                    pass
                bbox = _win_bbox(window)
            shot = _wmcp().screenshot(bbox)
            if not shot.get("ok"):
                return {"ok": False, "tool": name, "error": shot.get("error")}
            q = (question + (f"\n（这是「{window}」窗口的截图，只根据图里内容回答）" if window else "\n（这是整屏截图，只根据图里内容回答）"))
            v = vision_ask(cfg, shot["image_b64"], q)
            if not v.get("ok"):
                return {"ok": False, "tool": name, "error": v.get("error"), "text": ""}
            return {"ok": True, "tool": name, "text": v["text"], "window": window or "屏幕",
                    "ms": round((time.time() - t0) * 1000)}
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
        elif kind == "clock":
            pass
        elif kind in ("mute", "sleep", "offline", "cancel"):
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
    if kind == "clock":
        import datetime
        now = datetime.datetime.now()
        _wd = "一二三四五六日"[now.weekday()]
        if any(k in (action.get("_text") or "") for k in ("几号", "哪天", "星期", "周几")):
            return f"今天{now.month}月{now.day}日，星期{_wd}。"
        return f"现在是{now.hour}点{now.minute:02d}分。"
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
