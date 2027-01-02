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
    "mute": "好的，我安静。",
    "sleep": "好的，我暂停监听。",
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
        "name": "look_window", "description": "看某个窗口里有哪些控件（按钮/输入框/列表项）和屏幕坐标，返回带编号的清单。要点某个控件前先调它，再用 click(ref=编号) 点；比截图快、不花视觉模型",
        "parameters": {"type": "object", "properties": {
            "window": {"type": "string", "description": "窗口标题关键词，如 微信、记事本、网易云音乐"},
            "max_items": {"type": "integer", "description": "最多返回几个控件，默认 30"}},
            "required": ["window"]}}},
    {"type": "function", "function": {
        "name": "click", "description": "点击鼠标左键。点 look_window 清单里的控件必须传 ref=编号（不要自己换算坐标）；只有看屏幕后要点击非控件位置才传 x,y",
        "parameters": {"type": "object", "properties": {
            "ref": {"type": "string", "description": "look_window 清单里的编号，如 '14'（点文件菜单就用清单里文件对应的编号）"},
            "x": {"type": "integer"}, "y": {"type": "integer"}}}}},
    {"type": "function", "function": {
        "name": "list_windows", "description": "列出当前打开的窗口（标题和位置）",
        "parameters": {"type": "object", "properties": {}}}},
    {"type": "function", "function": {
        "name": "volume", "description": "设置系统音量（0-100）",
        "parameters": {"type": "object", "properties": {"value": {"type": "integer"}}, "required": ["value"]}}},
    # 看屏幕（眼睛）：模型自己不能看图，所以 read_screen 内部用视觉模型读截图后回传文字结果。
    # 「看一下微信/网页/屏幕上有什么」这类「看内容」的请求走这个，不要再拿 list_windows 硬答。
    {"type": "function", "function": {
        "name": "read_screen", "description": "看屏幕内容（截图后由视觉模型读图回答）。问「有没有未读消息/页面上写了什么/现在打开的是什么界面」时必须用它，而不是 list_windows",
        "parameters": {"type": "object", "properties": {
            "question": {"type": "string", "description": "要在屏幕上找什么/回答什么，如「微信会话列表里哪些有未读红点」"},
            "window": {"type": "string", "description": "可选：只看某个窗口（标题关键词，如 微信）"}},
            "required": ["question"]}}},
    {"type": "function", "function": {
        "name": "read_window_text", "description": "读取某个窗口里的文字（控件名/列表项，如微信会话列表、聊天记录标题）",
        "parameters": {"type": "object", "properties": {
            "window": {"type": "string", "description": "窗口标题关键词，如 微信"}},
            "required": ["window"]}}},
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

    look_window 特殊处理：items 原始坐标表会占满 1500 字、把后面模型真正要读的
    [编号] 名字 清单（text）挤掉 → 模型拿不到编号只好猜坐标点空（实测 (180,120) 点偏）。
    所以只回 text 精简版。
    """
    if isinstance(r, dict) and r.get("tool") == "look_window":
        return json.dumps({
            "ok": r.get("ok"), "window": r.get("window"), "count": r.get("count"),
            "text": (r.get("text") or "")[:1200], "error": r.get("error"),
        }, ensure_ascii=False)
    return json.dumps(r, ensure_ascii=False)[:1500]


# 哪些工具「只读、不该被 promise_action 当动作」——不发命令，仅信息
READ_ONLY_TOOLS = ("desktop_apps", "list_windows", "read_screen", "read_window_text", "look_window")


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

    # 搜索（优先于「打开站点」：句子里有「搜索/搜/查看」时不只开首页）
    # 但「打开网易云音乐搜周杰伦」这类「在软件里搜」不是网页搜索——那是软件界面里的操作，
    # 交给学过的技能/大模型（本地只能开软件，搜不了它的界面）。
    m = re.search(r"(?:搜索|搜一下|搜|查一下|查询)(.+?)(?:的视频|的文章|的账号|的视频?)?$", text or "")
    if m and ("搜" in t or "查" in t):
        # 「搜一下今天的天气怎么样，给喳喳喳发个消息告诉他」：search 正则会把后半句一起吞掉，
        # 后面的发消息动作直接丢了。q 里带发/告诉/消息 → 整句交给大模型多步做。
        q_raw = m.group(1)
        if any(k in q_raw for k in ("给", "发个", "发消息", "发一条", "告诉他", "告诉她", "告诉", "消息", "聊", "回复")):
            return None
        if any(n in t for n in APPS) and not any(s in t for s in SITES):
            return None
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
    # 界面动作句（「点击进入微信」「进入微信」「把微信登录上去」「点一下文件菜单」）：
    # 不是「打开软件」，本地只认打开会误抢成 open_app —— 交给大模型看控件再点/输入。
    if any(k in t for k in _UI_ACTION_HINT):
        return None
    ask = any(k in t for k in ("打开", "启动", "运行", "开一下", "开个"))
    # 「打开微信给喳喳喳发消息」「打开微信告诉他今天天气」：不是「打开软件」，
    # 后面还有发消息的动作；快路径只认打开会抢走并丢掉后半句 → 整句交大模型。
    if any(k in t for k in ("发消息", "发个消息", "发一条", "发给", "告诉他", "告诉她", "告诉", "回消息", "回复他", "回复她")):
        return None
    # 会话式追问（「帮我看一下微信有没有未读消息」「微信里有哪些聊天」）：不是「打开软件」，
    # 必须交给大模型去查/去看；这里有软件名也不能抢成「打开它」。
    if not ask and any(k in t for k in _FOLLOW_HINT) and any(n in t for n in APPS):
        return None
    for name in sorted(APPS, key=len, reverse=True):
        if name in t and (ask or "打开" in t or "启动" in t or "运行" in t
                          or _is_command_like(t, pre)):
            return {"kind": "open_app", "cmd": APPS[name], "name": name}

    # 桌面快捷方式兜底：APPS 表没收的软件（QQ、Steam、炉石传说…）按桌面图标名开。
    # 只认「光说名字 / 打开+名字」的短句（<=10 字），长句是会话式请求，交给大模型，
    # 否则「看一下微信有没有未读消息」会被这里抢成「打开微信」。
    if len(pre) <= 10 and not any(k in t for k in _CHAT_HINT):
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
        # 优先「这次新冒出来的窗口」，没有再按标题含软件名找
        for x in ws:
            if x.get("hwnd") not in before and name and name in (x.get("title") or ""):
                w = x
                break
        if w is None:
            for x in ws:
                if x.get("hwnd") not in before:
                    w = x
                    break
        if w is None and name:
            # 软件早就开着（open_app 只是把它调到前面）：没有新窗口，也按名字找已有窗口
            for x in ws:
                if name in (x.get("title") or ""):
                    w = x
                    break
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


def run_tool(name: str, args: dict, cfg: dict | None = None) -> dict:
    """执行大模型发来的工具调用。安全：只认白名单工具；结果回 ok/error。"""
    t0 = time.time()
    a = args or {}
    try:
        if name == "open_app":
            try:
                _OPEN_STATE["before"] = {x.get("hwnd") for x in _mcp_import().list_windows()}
            except Exception:
                _OPEN_STATE["before"] = set()
            act = open_app_by_name(str(a.get("name", "")))
            r = run(act) if act is not None else {"ok": False, "error": "找不到这个软件"}
            _OPEN_STATE["t"] = time.time()
            _OPEN_STATE["name"] = str(a.get("name", ""))
            r["tool"] = name
            return r
        if name == "press_key":
            _settle_after_open()
            _mcp_import().press_key(str(a.get("key", "enter")), int(a.get("times", 1) or 1))
            return {"ok": True, "tool": name, "ms": round((time.time() - t0) * 1000)}
        if name == "hotkey":
            _settle_after_open()
            keys = a.get("keys") or []
            _mcp_import().hotkey([str(k) for k in keys])
            return {"ok": True, "tool": name, "ms": round((time.time() - t0) * 1000)}
        if name == "type_text":
            _settle_after_open()
            _mcp_import().type_text(str(a.get("text", "")))
            return {"ok": True, "tool": name, "ms": round((time.time() - t0) * 1000)}
        if name == "look_window":
            r = look_window(str(a.get("window") or ""), int(a.get("max_items", 30) or 30))
            r["tool"] = name
            r["ms"] = round((time.time() - t0) * 1000)
            return r
        if name == "click":
            mod = _mcp_import()
            ref = a.get("ref")
            if ref not in (None, ""):
                rc = mod.ref_center(ref)
                if not rc.get("ok"):
                    return {"ok": False, "tool": name, "error": rc.get("error")}
                x, y = rc["x"], rc["y"]
                _settle_after_open()
                mod.mouse_click(x, y, "left", 1)
                return {"ok": True, "tool": name, "ref": str(ref), "name": rc.get("name"),
                        "at": [x, y], "ms": round((time.time() - t0) * 1000)}
            _settle_after_open()
            _mcp_import().mouse_click(int(a.get("x", 0)), int(a.get("y", 0)), "left", 1)
            return {"ok": True, "tool": name, "ms": round((time.time() - t0) * 1000)}
        if name == "list_windows":
            ws = _mcp_import().list_windows()
            return {"ok": True, "tool": name, "windows": ws[:12], "count": len(ws),
                    "ms": round((time.time() - t0) * 1000)}
        if name == "read_screen":
            question = str(a.get("question") or "")
            window = str(a.get("window") or "")
            # 先试 UIA 文字（毫秒级、无网络）：控件里能读到会话名/未读数就不用等截图识图
            if window and any(k in question for k in ("未读", "会话", "聊天", "列表", "消息")):
                w = _find_window(window)
                if w is not None:
                    try:
                        u = read_window_uia(window)
                        if u.get("ok") and u.get("items"):
                            un = u.get("unread") or []
                            txt = ("窗口里这些会话有未读提示：" + "、".join(un)) if un else (
                                "窗口里没看到未读提示。会话：" + "、".join(u["items"][:20]))
                            r = {"ok": True, "tool": name, "source": "uia", "window": window,
                                 "text": txt, "unread": un, "items": u["items"][:20],
                                 "ms": round((time.time() - t0) * 1000)}
                            return r
                    except Exception:
                        pass
            r = read_screen(cfg, question, window)
            r["tool"] = name
            r["ms"] = round((time.time() - t0) * 1000)
            return r
        if name == "read_window_text":
            r = read_window_uia(str(a.get("window") or ""))
            r["tool"] = name
            r["ms"] = round((time.time() - t0) * 1000)
            return r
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
