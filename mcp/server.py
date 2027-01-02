#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""VoicePilot MCP server — Windows 电脑操控，给 Agent 一双手和一双眼睛。

协议：MCP over stdio（JSON-RPC 2.0，一行一条消息，UTF-8）。
依赖：仅 Pillow（截图）；鼠标键盘、窗口、UIA 全部走 ctypes 调 Win32，不引入重型框架。

设计原则：
  1. 最小实现：单文件，能改一处就生效。
  2. 确定性优先：能用 UIA 读控件就不靠猜像素；截图只做兜底。
  3. 安全不让步：鼠标甩到屏幕左上角 (0,0) 即急停；每个工具只干一件事。

环境变量：
  VOICEPILOT_ALLOW_DANGER=1   允许标记为高危的动作（目前仅 delete 类窗口/文件操作，预留）
  VOICEPILOT_LOG=path         审计日志文件路径，默认与脚本同目录下 audit.log
"""
from __future__ import annotations

import base64
import ctypes
import io
import json
import os
import sys
import threading
import time
import traceback
from ctypes import wintypes

from PIL import ImageGrab

# ---------------------------------------------------------------------------
# Win32 基础
# ---------------------------------------------------------------------------
# 必须在任何窗口/屏幕调用之前声明：否则截图、UIA、GetWindowRect 给物理像素(1920x1080)，
# SetCursorPos 收逻辑像素(1536x864)，点 (1511,886) 会被夹到 863 —— 点空。实测过。
try:
    ctypes.windll.user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))  # PER_MONITOR_AWARE_V2
except Exception:
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)
    except Exception:
        pass

user32 = ctypes.windll.user32
gdi32 = ctypes.windll.gdi32

INPUT_MOUSE = 0
INPUT_KEYBOARD = 1
MOUSEEVENTF_LEFTDOWN = 0x0002
MOUSEEVENTF_LEFTUP = 0x0004
MOUSEEVENTF_RIGHTDOWN = 0x0008
MOUSEEVENTF_RIGHTUP = 0x0010
MOUSEEVENTF_MIDDLEDOWN = 0x0020
MOUSEEVENTF_MIDDLEUP = 0x0040
MOUSEEVENTF_WHEEL = 0x0800
KEYEVENTF_KEYUP = 0x0002
KEYEVENTF_UNICODE = 0x0004

# 鼠标急停区：屏幕左上角 8x8 像素
FAILSAFE_SIZE = 8
_log_lock = threading.Lock()


class MOUSEINPUT(ctypes.Structure):
    _fields_ = [("dx", wintypes.LONG), ("dy", wintypes.LONG), ("mouseData", wintypes.DWORD),
                ("dwFlags", wintypes.DWORD), ("time", wintypes.DWORD), ("dwExtraInfo", ctypes.POINTER(ctypes.c_ulong))]


class KEYBDINPUT(ctypes.Structure):
    _fields_ = [("wVk", wintypes.WORD), ("wScan", wintypes.WORD), ("dwFlags", wintypes.DWORD),
                ("time", wintypes.DWORD), ("dwExtraInfo", ctypes.POINTER(ctypes.c_ulong))]


class HARDWAREINPUT(ctypes.Structure):
    _fields_ = [("uMsg", wintypes.DWORD), ("wParamL", wintypes.WORD), ("wParamH", wintypes.WORD)]


class _INPUTunion(ctypes.Union):
    _fields_ = [("mi", MOUSEINPUT), ("ki", KEYBDINPUT), ("hi", HARDWAREINPUT)]


class INPUT(ctypes.Structure):
    _fields_ = [("type", wintypes.DWORD), ("u", _INPUTunion)]


def _send_input(*inputs: INPUT) -> None:
    n = len(inputs)
    arr = (INPUT * n)(*inputs)
    user32.SendInput(n, arr, ctypes.sizeof(INPUT))


def _mouse_input(dx=0, dy=0, data=0, flags=0) -> INPUT:
    i = INPUT()
    i.type = INPUT_MOUSE
    i.u.mi = MOUSEINPUT(dx, dy, data, flags, 0, None)
    return i


def _key_input(vk=0, scan=0, flags=0) -> INPUT:
    i = INPUT()
    i.type = INPUT_KEYBOARD
    i.u.ki = KEYBDINPUT(vk, scan, flags, 0, None)
    return i


def _log(tool: str, args: dict, ok: bool, detail: str = "") -> None:
    path = os.environ.get("VOICEPILOT_LOG", os.path.join(os.path.dirname(os.path.abspath(__file__)), "audit.log"))
    line = json.dumps({"ts": time.strftime("%Y-%m-%d %H:%M:%S"), "tool": tool, "ok": ok,
                       "args": {k: (v if len(str(v)) < 200 else str(v)[:200] + "…") for k, v in (args or {}).items()},
                       "detail": detail[:300]}, ensure_ascii=False)
    try:
        with _log_lock:
            with open(path, "a", encoding="utf-8") as f:
                f.write(line + "\n")
    except OSError:
        pass


# ---------------------------------------------------------------------------
# 屏幕
# ---------------------------------------------------------------------------
def get_screen_size() -> tuple[int, int]:
    return user32.GetSystemMetrics(0), user32.GetSystemMetrics(1)


def get_cursor_pos() -> tuple[int, int]:
    class POINT(ctypes.Structure):
        _fields_ = [("x", ctypes.c_long), ("y", ctypes.c_long)]
    p = POINT()
    user32.GetCursorPos(ctypes.byref(p))
    return p.x, p.y


def _failsafe_ok() -> bool:
    """急停只看鼠标当前是否停在左上角：停在角落 = 急停；移开 = 自动解除。"""
    x, y = get_cursor_pos()
    return not (x <= FAILSAFE_SIZE and y <= FAILSAFE_SIZE)


# ---------------------------------------------------------------------------
# 鼠标
# ---------------------------------------------------------------------------
def _check_xy(x: int, y: int) -> tuple[int, int]:
    """坐标越界就报错，别静默夹到边缘点空（以前 (1511,886) 会被夹成 863 还不知道）。"""
    w, h = get_screen_size()
    if not (0 <= x < w and 0 <= y < h):
        raise ValueError(f"坐标 ({x},{y}) 超出屏幕范围 {w}x{h}，先看清单/截图再点")
    return int(x), int(y)


def move_smooth(x: int, y: int, duration_ms: int = 300) -> tuple[int, int]:
    """带缓动的平滑移动，模拟真人轨迹。"""
    if not _failsafe_ok():
        raise RuntimeError("fail-safe 已触发：鼠标在屏幕左上角。请先把鼠标移开。")
    x, y = _check_xy(x, y)
    x0, y0 = get_cursor_pos()
    x0 = max(0, min(x0, get_screen_size()[0] - 1))
    y0 = max(0, min(y0, get_screen_size()[1] - 1))
    steps = max(8, min(60, duration_ms // 16))
    for i in range(1, steps + 1):
        t = i / steps
        # ease-in-out cubic
        e = 4 * t * t * t if t < 0.5 else 1 - pow(-2 * t + 2, 3) / 2
        nx = int(round(x0 + (x - x0) * e))
        ny = int(round(y0 + (y - y0) * e))
        user32.SetCursorPos(nx, ny)
        time.sleep(duration_ms / 1000 / steps)
    user32.SetCursorPos(x, y)
    return x, y


def mouse_click(x: int, y: int, button: str = "left", clicks: int = 1, interval_ms: int = 80) -> None:
    if not _failsafe_ok():
        raise RuntimeError("fail-safe 已触发：鼠标在屏幕左上角。请先把鼠标移开。")
    move_smooth(x, y, 220)
    down, up = {"left": (MOUSEEVENTF_LEFTDOWN, MOUSEEVENTF_LEFTUP),
                "right": (MOUSEEVENTF_RIGHTDOWN, MOUSEEVENTF_RIGHTUP),
                "middle": (MOUSEEVENTF_MIDDLEDOWN, MOUSEEVENTF_MIDDLEUP)}[button]
    for i in range(max(1, min(5, clicks))):
        _send_input(_mouse_input(flags=down))
        time.sleep(0.03)
        _send_input(_mouse_input(flags=up))
        if i + 1 < clicks:
            time.sleep(interval_ms / 1000)


def mouse_drag(x1: int, y1: int, x2: int, y2: int, button: str = "left", duration_ms: int = 500) -> None:
    if not _failsafe_ok():
        raise RuntimeError("fail-safe 已触发")
    down, up = {"left": (MOUSEEVENTF_LEFTDOWN, MOUSEEVENTF_LEFTUP),
                "right": (MOUSEEVENTF_RIGHTDOWN, MOUSEEVENTF_RIGHTUP),
                "middle": (MOUSEEVENTF_MIDDLEDOWN, MOUSEEVENTF_MIDDLEUP)}[button]
    move_smooth(x1, y1, 200)
    _send_input(_mouse_input(flags=down))
    time.sleep(0.08)
    # 拖拽过程中用更少的步数
    steps = max(10, duration_ms // 20)
    for i in range(1, steps + 1):
        t = i / steps
        user32.SetCursorPos(int(round(x1 + (x2 - x1) * t)), int(round(y1 + (y2 - y1) * t)))
        time.sleep(duration_ms / 1000 / steps)
    time.sleep(0.08)
    _send_input(_mouse_input(flags=up))


def mouse_scroll(clicks: int, x: int | None = None, y: int | None = None) -> None:
    if not _failsafe_ok():
        raise RuntimeError("fail-safe 已触发")
    if x is not None and y is not None:
        move_smooth(x, y, 200)
    _send_input(_mouse_input(data=int(clicks * 120), flags=MOUSEEVENTF_WHEEL))


# ---------------------------------------------------------------------------
# 键盘
# ---------------------------------------------------------------------------
_VK = {
    "ctrl": 0x11, "shift": 0x10, "alt": 0x12, "win": 0x5B, "enter": 0x0D, "tab": 0x09,
    "esc": 0x1B, "escape": 0x1B, "space": 0x20, "backspace": 0x08, "delete": 0x2E,
    "up": 0x26, "down": 0x28, "left": 0x25, "right": 0x27, "home": 0x24, "end": 0x23,
    "pageup": 0x21, "pagedown": 0x22, "capslock": 0x14,
    "f1": 0x70, "f2": 0x71, "f3": 0x72, "f4": 0x73, "f5": 0x74, "f6": 0x75,
    "f7": 0x76, "f8": 0x77, "f9": 0x78, "f10": 0x79, "f11": 0x7A, "f12": 0x7B,
}


def _vk_of(k: str) -> int:
    k = k.lower().strip()
    if k in _VK:
        return _VK[k]
    if len(k) == 1:
        return user32.VkKeyScanW(ord(k)) & 0xFF
    raise ValueError(f"未知按键: {k}")


def press_key(key: str, times: int = 1) -> None:
    if not _failsafe_ok():
        raise RuntimeError("fail-safe 已触发")
    vk = _vk_of(key)
    for _ in range(max(1, min(20, times))):
        _send_input(_key_input(vk=vk), _key_input(vk=vk, flags=KEYEVENTF_KEYUP))
        time.sleep(0.04)


def hotkey(keys: list[str]) -> None:
    if not _failsafe_ok():
        raise RuntimeError("fail-safe 已触发")
    vks = [_vk_of(k) for k in keys]
    for vk in vks:
        _send_input(_key_input(vk=vk))
        time.sleep(0.02)
    for vk in reversed(vks):
        _send_input(_key_input(vk=vk, flags=KEYEVENTF_KEYUP))
        time.sleep(0.02)


def type_text(text: str) -> None:
    """输入任意文本：逐字符走 SendInput 的 Unicode 通道（不受输入法/大小写/键盘布局影响）。"""
    if not _failsafe_ok():
        raise RuntimeError("fail-safe 已触发")
    if not text:
        return
    # UTF-16 码元（含代理对，覆盖 BMP 之外的字符），每个码元一次 KEYEVENTF_UNICODE
    data = text.encode("utf-16-le")
    for i in range(0, len(data), 2):
        code = data[i] | (data[i + 1] << 8)
        _send_input(_key_input(scan=code, flags=KEYEVENTF_UNICODE),
                    _key_input(scan=code, flags=KEYEVENTF_UNICODE | KEYEVENTF_KEYUP))
        time.sleep(0.006)


def _clipboard_paste(text: str) -> None:
    user32.OpenClipboard(0)
    try:
        user32.EmptyClipboard()
        data = (text + "\0").encode("utf-16-le")
        kernel32 = ctypes.windll.kernel32
        kernel32.GlobalAlloc.restype = ctypes.c_void_p
        kernel32.GlobalLock.restype = ctypes.c_void_p
        kernel32.GlobalLock.argtypes = [ctypes.c_void_p]
        kernel32.GlobalUnlock.argtypes = [ctypes.c_void_p]
        user32.SetClipboardData.argtypes = [wintypes.UINT, ctypes.c_void_p]
        h = kernel32.GlobalAlloc(0x0002, len(data))
        p = kernel32.GlobalLock(h)
        ctypes.memmove(p, data, len(data))
        kernel32.GlobalUnlock(h)
        user32.SetClipboardData(13, h)  # CF_UNICODETEXT
    finally:
        user32.CloseClipboard()
    time.sleep(0.06)
    hotkey(["ctrl", "v"])


def _clipboard_get() -> str:
    """读取当前剪贴板文本（用于读回页面/控件内容做校验）。"""
    user32.OpenClipboard(0)
    try:
        user32.GetClipboardData.restype = ctypes.c_void_p
        user32.GetClipboardData.argtypes = [wintypes.UINT]
        h = user32.GetClipboardData(13)  # CF_UNICODETEXT
        if not h:
            return ""
        kernel32 = ctypes.windll.kernel32
        kernel32.GlobalLock.restype = ctypes.c_void_p
        kernel32.GlobalLock.argtypes = [ctypes.c_void_p]
        kernel32.GlobalUnlock.argtypes = [ctypes.c_void_p]
        p = kernel32.GlobalLock(h)
        if not p:
            return ""
        try:
            return ctypes.wstring_at(p)
        finally:
            kernel32.GlobalUnlock(h)
    finally:
        user32.CloseClipboard()


# ---------------------------------------------------------------------------
# 截图
# ---------------------------------------------------------------------------
def _png_b64(img) -> str:
    buf = io.BytesIO()
    img.save(buf, format="PNG", optimize=True)
    return base64.b64encode(buf.getvalue()).decode("ascii")


def screenshot(max_side: int = 1280) -> dict:
    im = ImageGrab.grab(all_screens=True)
    w, h = im.size
    if max(w, h) > max_side:
        r = max_side / max(w, h)
        im = im.resize((int(w * r), int(h * r)))
    return {"width": w, "height": h, "image_b64": _png_b64(im), "mime": "image/png"}


def screenshot_region(x: int, y: int, w: int, h: int) -> dict:
    im = ImageGrab.grab(bbox=(x, y, x + w, y + h), all_screens=True)
    return {"width": w, "height": h, "image_b64": _png_b64(im), "mime": "image/png"}


# ---------------------------------------------------------------------------
# 窗口
# ---------------------------------------------------------------------------
def list_windows() -> list[dict]:
    out: list[dict] = []

    @ctypes.WINFUNCTYPE(ctypes.c_bool, wintypes.HWND, wintypes.LPARAM)
    def _cb(hwnd, _):
        if not user32.IsWindowVisible(hwnd):
            return True
        ln = user32.GetWindowTextLengthW(hwnd)
        if ln == 0:
            return True
        buf = ctypes.create_unicode_buffer(ln + 1)
        user32.GetWindowTextW(hwnd, buf, ln + 1)
        rect = wintypes.RECT()
        user32.GetWindowRect(hwnd, ctypes.byref(rect))
        out.append({"hwnd": int(hwnd), "title": buf.value,
                    "rect": [rect.left, rect.top, rect.right - rect.left, rect.bottom - rect.top]})
        return True

    user32.EnumWindows(_cb, 0)
    return out


def activate_window(hwnd: int) -> None:
    # 最小化的窗口被挪到 -25600 的虚拟屏：SW_RESTORE(9) 才会真正拉回来（实测 ShowWindow(5) 不动）
    r = wintypes.RECT()
    user32.GetWindowRect(hwnd, ctypes.byref(r))
    if r.left < -10000 or r.top < -10000:
        user32.ShowWindow(hwnd, 9)   # SW_RESTORE
        time.sleep(0.2)
        r2 = wintypes.RECT()
        user32.GetWindowRect(hwnd, ctypes.byref(r2))
        if r2.left > -10000 and r2.right - r2.left > 300:
            pass
        else:
            w = r2.right - r2.left if r2.right - r2.left > 400 else 1000
            h = r2.bottom - r2.top if r2.bottom - r2.top > 300 else 820
            user32.SetWindowPos(hwnd, 0, 40, 40, w, h, 0x0040 | 0x0004)  # SWP_SHOWWINDOW|NOZORDER
    else:
        user32.ShowWindow(hwnd, 5)   # SW_RESTORE
    try:
        user32.SetForegroundWindow(hwnd)
    except Exception:
        pass
    time.sleep(0.15)


def read_window_text(hwnd: int, max_items: int = 40) -> dict:
    """读一个窗口里的文字（先 Win32 子控件，再 UIA 浅层遍历）。

    用于「看一下微信里有什么未读消息」这类「看内容」请求：
    优先拿控件名（微信/QQ 的会话列表是 UIA ListItem，Name 就是会话名+未读提示），
    拿不到就把窗口截图返回给能看图的模型（由调用方决定）。
    """
    import ctypes as _ct
    from ctypes import wintypes as _wt

    items: list[dict] = []
    title = _window_title(hwnd)

    # 1) Win32 子控件
    @_ct.WINFUNCTYPE(_ct.c_bool, _wt.HWND, _wt.LPARAM)
    def _cb(ch, _):
        if len(items) >= max_items:
            return False
        try:
            ln = user32.GetWindowTextLengthW(ch)
            if ln:
                buf = _ct.create_unicode_buffer(ln + 1)
                user32.GetWindowTextW(ch, buf, ln + 1)
                nm = buf.value.strip()
                if nm:
                    rc = _wt.RECT()
                    user32.GetWindowRect(ch, _ct.byref(rc))
                    items.append({"name": nm, "source": "win32",
                                  "rect": [int(rc.left), int(rc.top), int(rc.right - rc.left),
                                           int(rc.bottom - rc.top)]})
        except Exception:
            pass
        return True

    user32.EnumChildWindows(hwnd, _cb, 0)
    # Win32 子控件常常只返回一个「Chrome Legacy Window」占位名（网易云/Electron/CEF 都是）：
    # 这种不算读到内容，继续走 UIA 深挖（真正的文本在 UIA 树里）
    _placeholder = {"chrome legacy window", "internet explorer_server", "directuihwnd"}
    real = [it for it in items if (it.get("name") or "").strip().lower() not in _placeholder]
    if len(real) >= 2:
        return {"ok": True, "title": title, "source": "win32", "items": real[:max_items]}
    items = real

    # 2) UIA 遍历（微信会话列表、网易云/CEF 页面文字都在这里）
    try:
        import uiautomation as auto  # 可选依赖
        auto.SetGlobalSearchTimeout(0.8)
        win = auto.ControlFromHandle(hwnd)
        if win is not None:
            def _walk(c, d=0):
                if d > 16 or len(items) >= max_items or time.time() > deadline:
                    return
                try:
                    ch = c.GetChildren()
                except Exception:
                    return
                for x in ch:
                    try:
                        nm = (x.Name or "").strip()
                        ct = x.ControlTypeName or ""
                        r = x.BoundingRectangle
                    except Exception:
                        continue
                    if nm and len(nm) <= 80:
                        items.append({"name": nm, "source": "uia", "type": ct,
                                      "rect": [int(r.left), int(r.top), int(r.right - r.left),
                                               int(r.bottom - r.top)]})
                    _walk(x, d + 1)
                    if len(items) >= max_items or time.time() > deadline:
                        return
            deadline = time.time() + 2.4
            _walk(win)
    except Exception as e:
        return {"ok": False, "title": title, "error": str(e)[:120], "items": items[:max_items]}
    return {"ok": True, "title": title, "source": "uia", "items": items[:max_items]}


# ---------------------------------------------------------------------------
# UIA（延迟导入：没装 uiautomation 也能用其它工具）
# ---------------------------------------------------------------------------
def _enum_children(hwnd: int, name: str, max_results: int, items: list) -> None:
    """EnumChildWindows 收集原生子控件的文本与坐标（毫秒级，仅对经典 Win32 控件有效）。"""
    @ctypes.WINFUNCTYPE(ctypes.c_bool, wintypes.HWND, wintypes.LPARAM)
    def _cb(ch, _):
        if len(items) >= max_results:
            return False
        try:
            ln = user32.GetWindowTextLengthW(ch)
            buf = ctypes.create_unicode_buffer(ln + 1)
            user32.GetWindowTextW(ch, buf, ln + 1)
            nm = buf.value.strip()
            if nm and name.lower() in nm.lower():
                rc = wintypes.RECT()
                user32.GetWindowRect(ch, ctypes.byref(rc))
                cls = ctypes.create_unicode_buffer(64)
                user32.GetClassNameW(ch, cls, 64)
                items.append({"name": nm, "source": "win32-child", "hwnd": int(ch),
                              "class": cls.value,
                              "rect": [int(rc.left), int(rc.top), int(rc.right - rc.left), int(rc.bottom - rc.top)]})
        except Exception:
            pass
        return True
    user32.EnumChildWindows(hwnd, _cb, 0)


def find_elements(name: str, control_type: str | None = None, max_results: int = 10,
                  backend: str = "auto") -> dict:
    """按名称模糊查找屏幕上的元素。

    优先级：当前前台窗口内的 Win32 子控件（毫秒级）→ 若装了 uiautomation 且 backend="uia" 才走 UIA。
    UIA 在部分机器上单次调用可阻塞数十秒，所以默认不启用；需要时显式传 backend="uia"。
    """
    items: list[dict] = []
    fg = user32.GetForegroundWindow()
    if fg:
        _enum_children(fg, name, max_results, items)
    if items:
        return {"items": items[:max_results], "source": "win32", "window": _window_title(fg)}

    if backend == "uia":
        try:
            import uiautomation as auto  # 可选依赖，默认不触发
        except ImportError:
            return {"items": [], "error": "未安装 uiautomation，请执行: pip install uiautomation"}
        root = auto.GetRootControl()
        deadline = time.time() + 6.0
        for w in root.GetChildren()[:10]:
            if time.time() > deadline or len(items) >= max_results:
                break
            try:
                for el in (w.GetChildren() or [])[:60]:
                    if time.time() > deadline or len(items) >= max_results:
                        break
                    nm = el.Name or ""
                    ct = el.ControlTypeName or ""
                    if nm and (control_type is None or control_type.lower() in ct.lower()) and name.lower() in nm.lower():
                        r = el.BoundingRectangle
                        if r.right - r.left > 0:
                            items.append({"name": nm, "control_type": ct, "source": "uia",
                                          "rect": [int(r.left), int(r.top), int(r.right - r.left), int(r.bottom - r.top)]})
            except Exception:
                continue
        return {"items": items[:max_results], "source": "uia"}

    return {"items": [], "source": "win32",
            "hint": "未找到同名控件；桌面应用内容多在画布/Chromium 内，改用 screenshot + 视觉定位，或显式传 backend='uia'。"}


def _window_title(hwnd: int) -> str:
    ln = user32.GetWindowTextLengthW(hwnd)
    buf = ctypes.create_unicode_buffer(ln + 1)
    user32.GetWindowTextW(hwnd, buf, ln + 1)
    return buf.value


# ---------------------------------------------------------------------------
# 控件清单（借鉴 Codex：先读 UIA 控件树，拿「编号 + 名字 + 坐标」再点，
# 不靠截图猜像素。只读「可见、有名字、在屏内」的控件，编号 1..N 稳定可点。）
# ---------------------------------------------------------------------------
_REF_LOCK = threading.Lock()
_REFS: dict[str, dict] = {}  # "1" -> {name, type, x, y, where}; 最近一次 look_window 的结果

_CLICKABLE = {
    "ButtonControl", "MenuItemControl", "ListItemControl", "TabItemControl", "EditControl",
    "TreeItemControl", "HyperlinkControl", "CheckBoxControl", "RadioButtonControl",
    "ComboBoxControl", "SplitButtonControl", "TextControl", "DocumentControl",
    "ImageControl", "HeaderItemControl", "DataItemControl", "TreeControl", "SliderControl",
}
_REF_SKIP_NAMES = {"系统", "最小化", "最大化", "还原", "关闭", "恢复"}


def _uia_walk(win, max_nodes: int = 300, max_depth: int = 12, deadline: float | None = None) -> list[dict]:
    """遍历 UIA 树，返回 [{name, type, rect}]。

    只收：名字非空、矩形非空且面积>0、中心点在屏内。带时间预算：微信这类大窗口
    节点多，超时就返回已拿到的，不卡死。
    """
    sw, sh = get_screen_size()
    out: list[dict] = []
    nodes = 0

    def walk(c, d=0):
        nonlocal nodes
        if d > max_depth or nodes >= max_nodes:
            return
        if deadline is not None and time.time() > deadline:
            return
        try:
            ch = c.GetChildren()
        except Exception:
            return
        for x in ch:
            nodes += 1
            if nodes >= max_nodes:
                break
            try:
                nm = (x.Name or "").strip()
                ct = x.ControlTypeName or ""
                r = x.BoundingRectangle
            except Exception:
                continue
            if not nm or len(nm) > 60:
                walk(x, d + 1)
                continue
            w = int(r.right - r.left)
            h = int(r.bottom - r.top)
            if w <= 0 or h <= 0:
                walk(x, d + 1)
                continue
            cx, cy = int((r.left + r.right) // 2), int((r.top + r.bottom) // 2)
            if not (0 <= cx < sw and 0 <= cy < sh):
                walk(x, d + 1)
                continue
            out.append({"name": nm, "type": ct,
                        "rect": [int(r.left), int(r.top), w, h]})
            walk(x, d + 1)

    try:
        walk(win)
    except Exception:
        pass
    return out


def _ref_where(rect: list[int], win_rect: list[int] | None) -> str:
    """相对窗口的大致方位（上/中/下 + 左/中/右），给模型 / 人看。"""
    if not win_rect:
        return ""
    wx, wy, ww, wh = win_rect
    if ww <= 0 or wh <= 0:
        return ""
    cx = rect[0] + rect[2] / 2
    cy = rect[1] + rect[3] / 2
    row = "上" if cy < wy + wh / 3 else ("下" if cy > wy + wh * 2 / 3 else "中")
    col = "左" if cx < wx + ww / 3 else ("右" if cx > wx + ww * 2 / 3 else "中")
    return f"{row}{col}区"


def look_window_by_hwnd(hwnd: int, max_items: int = 40) -> dict:
    """看一个窗口「有哪些控件、各自在哪」——不截图、不调云端视觉模型。

    返回 {ok, window, items:[{ref,name,type,x,y,rect,where}], text: 人话清单}
    同时把 ref→坐标 存起来，click(ref="3") 就直接点第 3 个。
    """
    ws = list_windows()
    w = next((x for x in ws if x["hwnd"] == hwnd), None)
    if w is None:
        return {"ok": False, "error": "窗口不在了", "items": [], "text": ""}
    # 最小化的（rect 在 -32000）先还原再读，不然控件全在屏外读不到
    if (w.get("rect") or [0, 0])[0] <= -10000:
        activate_window(hwnd)
        time.sleep(0.35)
        w = next((x for x in list_windows() if x["hwnd"] == hwnd), w)
    win_rect = w.get("rect") or [0, 0]

    try:
        import uiautomation as auto
    except ImportError:
        return {"ok": False, "error": "未安装 uiautomation（pip install uiautomation）", "items": [], "text": ""}
    auto.SetGlobalSearchTimeout(0.6)
    try:
        ctrl = auto.ControlFromHandle(hwnd)
    except Exception as e:
        return {"ok": False, "error": f"读控件树失败: {str(e)[:80]}", "items": [], "text": ""}
    # 微信这类大窗口：浅层(12)/300 节点只读得到 90 来个控件，聊天输入框和发送按钮在
    # 更深/更后面，模型根本「看不见输入框」→ 只能点开会话就说弄好了。实测 16 层/700 节点
    # ~2s 能稳定读到 EditControl（输入框）和 ButtonControl 发送。
    raw = _uia_walk(ctrl, max_nodes=700, max_depth=16, deadline=time.time() + 2.4)

    all_items, seen = [], set()
    for it in raw:
        nm, ct = it["name"], it["type"]
        if nm in _REF_SKIP_NAMES and ct in ("MenuBarControl", "MenuItemControl", "TitleBarControl"):
            continue
        if ct not in _CLICKABLE and not nm:
            continue
        key = (ct, nm)
        if key in seen:
            continue
        seen.add(key)
        r = it["rect"]
        cx, cy = r[0] + r[2] // 2, r[1] + r[3] // 2
        all_items.append({"name": nm, "type": ct,
                          "x": cx, "y": cy, "rect": r, "where": _ref_where(r, win_rect)})

    # 超过 max_items 时别按树顺序硬截（会把输入框/发送截掉）：输入框、发送按钮排最前，
    # 其次是列表项，其余按原顺序补满。编号按排好的顺序 1..N 重排，click(ref) 才对得上。
    def _prio(it):
        ct, nm = it["type"], it["name"]
        if ct == "EditControl":
            return 0
        if "发送" in nm or ct in ("DocumentControl",):
            return 1
        if ct == "ListItemControl":
            return 2
        return 3

    if len(all_items) > max_items:
        all_items = sorted(all_items, key=_prio)[:max_items]
    items = [dict(it, ref=i + 1) for i, it in enumerate(all_items)]

    with _REF_LOCK:
        global _REFS
        _REFS = {str(it["ref"]): it for it in items}

    lines = [f"窗口「{_window_title(hwnd)}」里这些控件可以点（编号→名字→位置；标了输入框/发送按钮的是关键控件）："]
    for it in items:
        t = it["type"].replace("Control", "")
        if it["type"] == "EditControl":
            t = "输入框"
        elif it["type"] == "ButtonControl" and "发送" in it["name"] and "文件" not in it["name"]:
            t = "发送按钮"
        lines.append(f"[{it['ref']}] {it['name']}（{t}，{it['where']}，{it['x']},{it['y']}）")
    return {"ok": True, "window": _window_title(hwnd), "count": len(items),
            "items": items, "text": "\n".join(lines) if items else "这个窗口没读到可点的控件"}


def look_window(window: str = "", max_items: int = 40) -> dict:
    """按标题关键词找窗口，再看控件清单（供 MCP 直接调用）。"""
    if not window:
        return {"ok": False, "error": "先说要哪个窗口（window 传软件名）", "items": [], "text": ""}
    ws = list_windows()
    cands = [w for w in ws if window.lower() in (w.get("title") or "").lower()]
    if not cands:
        return {"ok": False, "error": f"没找到标题含「{window}」的窗口", "items": [], "text": ""}
    on = [w for w in cands if (w.get("rect") or [0, 0])[0] > -10000]
    w = (on or cands)[0]
    return look_window_by_hwnd(w["hwnd"], max_items=max_items)


def ref_center(ref) -> dict:
    """取 look_window 编号对应的屏幕中心 (x,y)。"""
    key = str(ref).strip()
    with _REF_LOCK:
        it = _REFS.get(key)
    if not it:
        return {"ok": False, "error": f"没有编号 {key}，先 look_window 拿清单"}
    return {"ok": True, "x": it["x"], "y": it["y"], "name": it["name"], "type": it["type"]}


# ---------------------------------------------------------------------------
# MCP 工具定义
# ---------------------------------------------------------------------------
TOOLS = [
    {"name": "screenshot", "description": "截取整屏画面，返回 PNG（base64）与屏幕尺寸。",
     "inputSchema": {"type": "object", "properties": {"max_side": {"type": "integer", "default": 1280}}}},
    {"name": "screenshot_region", "description": "截取屏幕指定区域（x,y,w,h）。",
     "inputSchema": {"type": "object", "properties": {"x": {"type": "integer"}, "y": {"type": "integer"},
                                                       "w": {"type": "integer"}, "h": {"type": "integer"}},
                     "required": ["x", "y", "w", "h"]}},
    {"name": "get_screen_info", "description": "返回屏幕分辨率、光标位置、急停状态。",
     "inputSchema": {"type": "object", "properties": {}}},
    {"name": "move_mouse", "description": "把鼠标平滑移到 (x,y)，带缓动，看起来像真人。",
     "inputSchema": {"type": "object", "properties": {"x": {"type": "integer"}, "y": {"type": "integer"},
                                                       "duration_ms": {"type": "integer", "default": 300}},
                     "required": ["x", "y"]}},
    {"name": "look_window", "description": "看一个窗口里有哪些控件（按钮/输入框/文字）、各自屏幕坐标；不截图、不调视觉模型。返回编号 ref，click(ref=编号) 就能点中。",
     "inputSchema": {"type": "object", "properties": {"window": {"type": "string", "description": "窗口标题关键词，如 微信、记事本"},
                                                       "max_items": {"type": "integer", "default": 40}},
                     "required": ["window"]}},
    {"name": "click", "description": "在 (x,y) 单击/双击/右键；也可以传 ref（look_window 的编号）直接点那个控件。",
     "inputSchema": {"type": "object", "properties": {"x": {"type": "integer"}, "y": {"type": "integer"},
                                                       "ref": {"type": "string", "description": "look_window 返回的编号，如 '3'"},
                                                       "button": {"type": "string", "enum": ["left", "right", "middle"], "default": "left"},
                                                       "clicks": {"type": "integer", "default": 1}},
                     "required": []}},
    {"name": "drag", "description": "从 (x1,y1) 拖到 (x2,y2)。",
     "inputSchema": {"type": "object", "properties": {"x1": {"type": "integer"}, "y1": {"type": "integer"},
                                                       "x2": {"type": "integer"}, "y2": {"type": "integer"},
                                                       "button": {"type": "string", "default": "left"},
                                                       "duration_ms": {"type": "integer", "default": 500}},
                     "required": ["x1", "y1", "x2", "y2"]}},
    {"name": "scroll", "description": "滚轮滚动，clicks 正数向上、负数向下。",
     "inputSchema": {"type": "object", "properties": {"clicks": {"type": "integer"},
                                                       "x": {"type": "integer"}, "y": {"type": "integer"}},
                     "required": ["clicks"]}},
    {"name": "type_text", "description": "输入文本（支持中文，走剪贴板粘贴）。",
     "inputSchema": {"type": "object", "properties": {"text": {"type": "string"}}, "required": ["text"]}},
    {"name": "press_key", "description": "按一个键（enter/tab/esc/f1-f12/up/down/...）。",
     "inputSchema": {"type": "object", "properties": {"key": {"type": "string"}, "times": {"type": "integer", "default": 1}},
                     "required": ["key"]}},
    {"name": "hotkey", "description": "按组合键，如 [\"ctrl\",\"c\"]、[\"alt\",\"tab\"]。",
     "inputSchema": {"type": "object", "properties": {"keys": {"type": "array", "items": {"type": "string"}}},
                     "required": ["keys"]}},
    {"name": "list_windows", "description": "列出所有可见窗口（标题、坐标、大小）。",
     "inputSchema": {"type": "object", "properties": {}}},
    {"name": "activate_window", "description": "激活并前置指定 hwnd 的窗口。",
     "inputSchema": {"type": "object", "properties": {"hwnd": {"type": "integer"}}, "required": ["hwnd"]}},
    {"name": "find_elements", "description": "按名称模糊查找 UI 元素：先查前台窗口的 Win32 子控件（毫秒级），返回控件名与坐标；backend='uia' 时才启用较慢的 UI Automation。",
     "inputSchema": {"type": "object", "properties": {"name": {"type": "string"},
                                                       "control_type": {"type": "string"},
                                                       "max_results": {"type": "integer", "default": 10},
                                                       "backend": {"type": "string", "enum": ["auto", "win32", "uia"], "default": "auto"}},
                     "required": ["name"]}},
    {"name": "speak", "description": "用电脑喇叭念一句中文（统一晓晓音色，和实时语音同一个声音）。默认立即返回不阻塞；wait=true 等念完。说『收到/我现在去做/完成了』这类过程播报时用。",
     "inputSchema": {"type": "object", "properties": {"text": {"type": "string"},
                                                       "rate": {"type": "integer", "default": 2, "description": "语速 -10..10，默认 2"},
                                                       "wait": {"type": "boolean", "default": False}},
                     "required": ["text"]}},
]


# ---------------------------------------------------------------------------
# 喇叭（惰性加载同目录 tts.py）
# ---------------------------------------------------------------------------
_tts_mod = None


def _speak(text: str, rate: int = 2, wait: bool = False) -> dict:
    global _tts_mod
    if _tts_mod is None:
        sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
        import tts as _tts_mod  # type: ignore
    return _tts_mod.say(text, rate=rate, wait=wait)


def dispatch(name: str, args: dict) -> str:
    try:
        if name == "screenshot":
            return json.dumps(screenshot(args.get("max_side", 1280)), ensure_ascii=False)
        if name == "screenshot_region":
            return json.dumps(screenshot_region(args["x"], args["y"], args["w"], args["h"]), ensure_ascii=False)
        if name == "get_screen_info":
            w, h = get_screen_size()
            return json.dumps({"width": w, "height": h, "cursor": list(get_cursor_pos()), "safe": _failsafe_ok()}, ensure_ascii=False)
        if name == "move_mouse":
            return json.dumps({"cursor": list(move_smooth(args["x"], args["y"], args.get("duration_ms", 300)))}, ensure_ascii=False)
        if name == "look_window":
            return json.dumps(look_window(str(args.get("window") or ""), int(args.get("max_items", 40))), ensure_ascii=False)
        if name == "click":
            ref = args.get("ref")
            if ref not in (None, ""):
                rc = ref_center(ref)
                if not rc.get("ok"):
                    return json.dumps({"error": rc.get("error")}, ensure_ascii=False)
                mouse_click(rc["x"], rc["y"], args.get("button", "left"), args.get("clicks", 1))
                return json.dumps({"ok": True, "ref": str(ref), "name": rc.get("name"),
                                   "at": [rc["x"], rc["y"]]}, ensure_ascii=False)
            mouse_click(args["x"], args["y"], args.get("button", "left"), args.get("clicks", 1))
            return json.dumps({"ok": True, "at": [args["x"], args["y"]]}, ensure_ascii=False)
        if name == "drag":
            mouse_drag(args["x1"], args["y1"], args["x2"], args["y2"], args.get("button", "left"), args.get("duration_ms", 500))
            return json.dumps({"ok": True}, ensure_ascii=False)
        if name == "scroll":
            mouse_scroll(args["clicks"], args.get("x"), args.get("y"))
            return json.dumps({"ok": True}, ensure_ascii=False)
        if name == "type_text":
            type_text(args["text"])
            return json.dumps({"ok": True, "chars": len(args["text"])}, ensure_ascii=False)
        if name == "press_key":
            press_key(args["key"], args.get("times", 1))
            return json.dumps({"ok": True}, ensure_ascii=False)
        if name == "hotkey":
            hotkey(args["keys"])
            return json.dumps({"ok": True}, ensure_ascii=False)
        if name == "list_windows":
            return json.dumps({"windows": list_windows()}, ensure_ascii=False)
        if name == "activate_window":
            activate_window(args["hwnd"])
            return json.dumps({"ok": True}, ensure_ascii=False)
        if name == "find_elements":
            return json.dumps(find_elements(args["name"], args.get("control_type"), args.get("max_results", 10),
                                            args.get("backend", "auto")), ensure_ascii=False)
        if name == "speak":
            return json.dumps(_speak(args["text"], args.get("rate", 2), args.get("wait", False)), ensure_ascii=False)
        return json.dumps({"error": f"未知工具: {name}"}, ensure_ascii=False)
    except Exception as e:
        return json.dumps({"error": str(e), "trace": traceback.format_exc()[-500:]}, ensure_ascii=False)


# ---------------------------------------------------------------------------
# JSON-RPC / MCP 传输（stdio）
# ---------------------------------------------------------------------------
def _send(obj: dict) -> None:
    sys.stdout.write(json.dumps(obj, ensure_ascii=False) + "\n")
    sys.stdout.flush()


def _result(rid, result):
    _send({"jsonrpc": "2.0", "id": rid, "result": result})


def _error(rid, code, message):
    _send({"jsonrpc": "2.0", "id": rid, "error": {"code": code, "message": message}})


def handle(msg: dict) -> None:
    method = msg.get("method")
    rid = msg.get("id")
    params = msg.get("params") or {}
    if method == "initialize":
        _result(rid, {"protocolVersion": "2024-11-05",
                      "capabilities": {"tools": {}},
                      "serverInfo": {"name": "voice-pilot", "version": "0.1.0"}})
    elif method == "notifications/initialized":
        pass
    elif method == "ping":
        _result(rid, {})
    elif method == "tools/list":
        _result(rid, {"tools": TOOLS})
    elif method == "tools/call":
        name = params.get("name", "")
        args = params.get("arguments") or {}
        out = dispatch(name, args)
        _log(name, args, "error" not in out, out[:200])
        if name == "screenshot" or name == "screenshot_region":
            # 截图的图片直接作为 image content 返回，免得把 base64 塞进文本
            try:
                obj = json.loads(out)
                if "image_b64" in obj:
                    _result(rid, {"content": [
                        {"type": "image", "data": obj.pop("image_b64"), "mimeType": obj.get("mime", "image/png")},
                        {"type": "text", "text": json.dumps(obj, ensure_ascii=False)}]})
                    return
            except Exception:
                pass
        _result(rid, {"content": [{"type": "text", "text": out}], "isError": "error" in out})
    else:
        if rid is not None:
            _error(rid, -32601, f"Method not found: {method}")


def main() -> None:
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            handle(json.loads(line))
        except Exception as e:
            sys.stderr.write(f"[voice-pilot] {e}\n{traceback.format_exc()}\n")


if __name__ == "__main__":
    main()
