#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Windows-MCP 执行层适配器（A 方案第二步）。

只做一件事：把 Windows-MCP 0.8.5 的 Desktop 包成 voice-pilot 能直接调的几个原语，
对外吐 fastcore 风格的 dict（{ok, ...}），失败时可被上层捕获。不联网、不遥测、不碰
PowerShell / Registry / FileSystem / Process 等危险工具（那些不在本模块里）。

设计要点（评审 P0 共识）：
  - 依赖全部隔离在 .cache/wmcp_pkg（不打进系统 Python 环境），缺依赖时 available()=False；
  - 关掉 posthog（用桩替换）+ 仪表盘上下文（fastmcp 不装，桩掉 Context）——只做桌面自动化；
  - 复用 Windows-MCP 的 UIA CacheRequest + 500 节点预算（Tree.get_state），不自己造轮子；
  - 快照分两种：observe() 带树带图（要等视觉得用），look() 只读 UIA 树（模型看屏幕用，
    ~0.7s，不给视觉模型花钱）；screenshot() 只截图（~50ms，视觉兜底用）。

调用方式：
    import wmcp_exec
    if wmcp_exec.available():
        r = wmcp_exec.click_ref(12)          # 点当前快照里的第 12 号控件
        r = wmcp_exec.type_text("你好")       # 输入文字
        r = wmcp_exec.press_key("enter")      # 按键
        r = wmcp_exec.scroll(-3)              # 向下滚 3 格（负=向下）
"""
from __future__ import annotations

import os
import sys
import threading
import time
from pathlib import Path

# 危险控件词（乱点/误发红线）：模型只能点到这些词的时候一律拒绝，除非指令本身就是「发送/关闭」
_DANGER_WORDS = ("删除", "卸载", "格式化", "关机", "重启", "注销", "支付", "付款", "转账",
                 "同意", "确定", "确认", "覆盖", "清空", "退出登录", "注销登录")


_PKG_DIR = Path(__file__).resolve().parent / ".cache" / "wmcp_pkg"
_LOCK = threading.Lock()
_state: dict = {"imported": False, "desktop": None, "error": None, "stubs": {}}


# ---------------------------------------------------------------------------
# 依赖隔离 + 桩（fastmcp / posthog）
# ---------------------------------------------------------------------------
def _install_stubs() -> None:
    """Windows-MCP 只需要 fastmcp.Context 做类型注解、posthog 做遥测；
    这两个都缺失时用最小桩顶上（不联网、不发送任何数据）。"""
    import types

    if "fastmcp" not in sys.modules or getattr(sys.modules["fastmcp"], "__stub__", False):
        fm = types.ModuleType("fastmcp")
        fm.__stub__ = True
        fm.Context = type("Context", (), {})
        fm.FastMCP = type("FastMCP", (), {})
        ut = types.ModuleType("fastmcp.utilities")
        utt = types.ModuleType("fastmcp.utilities.types")

        class _Image:
            def __init__(self, *a, **k):
                self.a, self.k = a, k

        utt.Image = _Image
        sys.modules["fastmcp"] = fm
        sys.modules["fastmcp.utilities"] = ut
        sys.modules["fastmcp.utilities.types"] = utt
    if "posthog" not in sys.modules or getattr(sys.modules["posthog"], "__stub__", False):
        ph = types.ModuleType("posthog")
        ph.__stub__ = True

        class _PH:
            def __init__(self, *a, **k):
                pass

            def capture(self, *a, **k):
                pass

            def flush(self):
                pass

        ph.Posthog = _PH
        sys.modules["posthog"] = ph


def _import_desktop():
    """惰性导入 Windows-MCP 的 Desktop（隔离目录进 sys.path；兼容 pywin32 的 .pth 不生效）。"""
    with _LOCK:
        if _state["imported"]:
            return _state["desktop"], _state["error"]
        _state["imported"] = True
        if not _PKG_DIR.exists():
            _state["error"] = "隔离目录不存在：.cache/wmcp_pkg"
            return None, _state["error"]
        try:
            for p in (str(_PKG_DIR), str(_PKG_DIR / "win32"), str(_PKG_DIR / "win32" / "lib")):
                if p not in sys.path:
                    sys.path.insert(0, p)
            _install_stubs()
            from windows_mcp.desktop.service import Desktop  # type: ignore

            _state["desktop"] = Desktop()
            _state["error"] = None
        except Exception as e:  # noqa: BLE001
            _state["desktop"] = None
            _state["error"] = f"{type(e).__name__}: {e}"
        return _state["desktop"], _state["error"]


def available() -> bool:
    """Windows-MCP 执行层能不能用（隔离依赖是否齐全）。"""
    d, _ = _import_desktop()
    return d is not None


def status() -> dict:
    d, err = _import_desktop()
    return {"available": d is not None, "error": err, "pkg": str(_PKG_DIR)}


# ---------------------------------------------------------------------------
# 快照 / 看 / 截
# ---------------------------------------------------------------------------
def look(window: str | None = None, max_items: int = 30) -> dict:
    """看屏幕：UIA 控件树（带编号 + 名字 + 坐标），不截图、不调视觉模型。

    返回 {"ok": True, "window": 当前前台窗口名, "items": [{ref,name,type,x,y,area}],
          "text": "人话清单", "scrollable": [...], "ms": 耗时}
    window: 只列某个窗口的控件（标题关键字）；不传就列当前前台窗口 + 所有可见窗口。

    清单排序（实测微信窗口 70+ 节点，会话列表把「朋友圈」等入口挤出 25 条上限）：
    按钮/编辑框/菜单等「入口」优先，会话列表项放后面且最多留 10 条；同窗口同名控件去重。
    """
    t0 = time.time()
    d, err = _import_desktop()
    if d is None:
        return {"ok": False, "error": err or "Windows-MCP 不可用", "items": [], "text": ""}
    try:
        st = d.get_state(use_ui_tree=True, use_vision=False, use_annotation=False)
        ts = st.tree_state
        active = st.active_window.name if st.active_window else ""
        items = list(ts.interactive_nodes or [])
        kw = (window or "").strip().lower()
        rows: list[dict] = []
        for i, n in enumerate(items):
            wn = str(getattr(n, "window_name", "") or "")
            if kw and kw not in wn.lower():
                # 指定窗口时只认该窗口的控件（不再按控件名包含，避免任务栏「微信 - 1 个运行窗口」混进来）
                continue
            c = getattr(n, "center", None)
            x = int(getattr(c, "x", 0)) if c is not None else 0
            y = int(getattr(c, "y", 0)) if c is not None else 0
            nm = str(getattr(n, "name", "") or "").strip()[:60]
            ct = str(getattr(n, "control_type", "") or "").replace("Control", "")
            bb = getattr(n, "bounding_box", None)
            area = 0
            if bb is not None:
                try:
                    area = int((bb.right - bb.left) * (bb.bottom - bb.top))
                except Exception:
                    area = 0
            rows.append({"ref": i, "name": nm, "type": ct, "x": x, "y": y,
                         "window": wn, "area": area})
        # ---- 排序 + 去重 + 限流（编号 ref 保持原始索引，只影响展示顺序） ----
        _is_list = lambda r: r["type"] in ("列表项目", "树项目", "数据项目")
        # 1) 同名控件在同一窗口内去重（微信会话每条有 列表项+按钮 同名；头像按钮「俗」重复很多）
        #    列表项与按钮同名时：留列表项（带「3条新消息」信息）、丢按钮
        #    微信会话按钮名可能比列表项短（「童赋苑房客」vs「童赋苑房客3条新消息」）→ 前缀匹配
        list_names = [r["name"] for r in rows if _is_list(r) and r["name"]]
        seen = set(); uniq = []
        for r in rows:
            if r["type"] == "按钮" and len(r["name"]) >= 2 and any(
                    ln.startswith(r["name"]) for ln in list_names):
                continue
            key = (r["window"], r["type"], r["name"])
            if r["name"] and key in seen:
                continue
            if r["name"]:
                seen.add(key)
            uniq.append(r)
        # 2) 列表项最多留 8 条；窗口按钮「关闭/最大化/最小化」和任务栏只在还有空位时补（别挤掉入口和输入框）
        _chrome = {"关闭", "最大化", "最小化", "系统"}
        n_list = 0; out = []
        for r in uniq:
            if _is_list(r):
                n_list += 1
                if n_list > 8:
                    continue
            out.append(r)
        # 3) 排序：编辑框（输入框）最前、不用视觉；其次窗口内入口按钮；列表项其次；
        #    窗口按钮/任务栏垫底；有名字的在前、小控件在前（避免整块窗口盖住按钮）
        def _rk(r):
            is_edit = 0 if r["type"] in ("编辑", "Edit", "文档", "Document") else 1
            is_list = 1 if _is_list(r) else 0
            is_chrome = 1 if (r["name"] in _chrome or r["window"] == "任务栏") else 0
            named = 0 if r["name"] and r["name"] != "俗" else 1
            return (is_chrome, is_list, is_edit, named, r["area"])
        out.sort(key=_rk)
        out = out[:max_items] if max_items else out
        # 类型翻译成人话：「编辑」→「输入框」（微信聊天输入框的可访问名字是当前聊天对象名，
        # 标成「输入框」模型就不会把它当成会话名去点）；按钮/菜单/列表项照旧
        _TL = {"编辑": "输入框", "Edit": "输入框", "菜单项目": "菜单", "列表项目": "列表项",
               "树项目": "列表项", "数据项目": "列表项"}
        for it in out:
            it["label"] = _TL.get(it["type"], it["type"] or "控件")
        lines = [f"[{it['ref']}] {it['name']}（{it['label']}，{it['x']},{it['y']}）" for it in out]
        sc = []
        for n in (ts.scrollable_nodes or [])[:6]:
            c = getattr(n, "center", None)
            sc.append({"name": str(getattr(n, "name", "") or "")[:40],
                       "type": str(getattr(n, "control_type", "") or ""),
                       "x": int(getattr(c, "x", 0)) if c else 0,
                       "y": int(getattr(c, "y", 0)) if c else 0})
        with _LOCK:
            _state["last_nodes"] = items
            _state["last_tree"] = st
            _state["last_ts"] = time.time()
        return {"ok": True, "window": active, "items": out, "count": len(out),
                "text": "\n".join(lines) if lines else "没读到可点的控件",
                "scrollable": sc, "ms": round((time.time() - t0) * 1000)}
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "error": f"{type(e).__name__}: {str(e)[:120]}", "items": [], "text": ""}


def screenshot(bbox: tuple[int, int, int, int] | None = None) -> dict:
    """截屏（JPEG→PNG base64，不调视觉模型）。bbox=(x,y,w,h) 只截某窗口。"""
    t0 = time.time()
    d, err = _import_desktop()
    if d is None:
        return {"ok": False, "error": err or "Windows-MCP 不可用"}
    try:
        from PIL import ImageGrab
        if bbox:
            x, y, w, h = bbox
            im = ImageGrab.grab(bbox=(x, y, x + w, y + h), all_screens=True)
        else:
            im = ImageGrab.grab(all_screens=True)
        w, h = im.size
        max_side = 960
        if max(w, h) > max_side:
            r = max_side / max(w, h)
            im = im.resize((int(w * r), int(h * r)))
        import base64
        import io
        buf = io.BytesIO()
        im.save(buf, format="JPEG", quality=60)
        return {"ok": True, "width": w, "height": h, "image_b64": base64.b64encode(buf.getvalue()).decode("ascii"),
                "mime": "image/jpeg", "ms": round((time.time() - t0) * 1000)}
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "error": f"{type(e).__name__}: {str(e)[:120]}"}


# ---------------------------------------------------------------------------
# 动作原语（对应 Windows-MCP Desktop 的 click/type/scroll/shortcut）
# ---------------------------------------------------------------------------
def _node_center(ref: int) -> tuple[int, int] | None:
    with _LOCK:
        nodes = _state.get("last_nodes") or []
    try:
        n = nodes[int(ref)]
    except Exception:
        return None
    c = getattr(n, "center", None)
    if c is None:
        return None
    return int(c.x), int(c.y)


def click_ref(ref: int, button: str = "left", times: int = 1, guard_text: str = None) -> dict:
    """点 last look() 里第 ref 号控件（屏幕坐标）。
    guard_text=用户原话：危险控件（删除/支付/确认…）只有原话里也提到该词才放行。"""
    t0 = time.time()
    d, err = _import_desktop()
    if d is None:
        return {"ok": False, "error": err or "Windows-MCP 不可用"}
    rc = _node_center(ref)
    if rc is None:
        return {"ok": False, "error": f"没有编号 {ref}，先 look 拿清单"}
    nm = _node_name(ref)
    g = str(guard_text or "")
    if nm and any(w in nm for w in _DANGER_WORDS) and not any(w in nm and w in g for w in _DANGER_WORDS):
        return {"ok": False, "error": f"「{nm}」是危险按钮（删除/支付/确认类），用户没说要按，拒绝点击"}
    x, y = rc
    try:
        d.click((x, y), button=button, clicks=max(1, min(3, int(times or 1))))
        return {"ok": True, "ref": int(ref), "x": x, "y": y,
                "name": _node_name(ref), "ms": round((time.time() - t0) * 1000)}
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "error": f"{type(e).__name__}: {str(e)[:120]}"}


def _node_name(ref: int) -> str:
    with _LOCK:
        nodes = _state.get("last_nodes") or []
    try:
        return str(getattr(nodes[int(ref)], "name", "") or "")[:40]
    except Exception:
        return ""


def click_at(x: int, y: int) -> dict:
    t0 = time.time()
    d, err = _import_desktop()
    if d is None:
        return {"ok": False, "error": err or "Windows-MCP 不可用"}
    try:
        sz = d.get_screen_size()            # 新版返回 Size(width,height)，旧版是元组
        w = int(getattr(sz, "width", None) or sz[0])
        h = int(getattr(sz, "height", None) or sz[1])
        if not (0 <= int(x) < w and 0 <= int(y) < h):
            return {"ok": False, "error": f"坐标 ({x},{y}) 超出屏幕 {w}x{h}"}
        # 坐标若落在危险控件（删除/支付/确认…）上 → 拒绝（没名字的空白处照常点）
        with _LOCK:
            nodes = _state.get("last_nodes") or []
        for nd in nodes:
            c = getattr(nd, "center", None)
            if c is None:
                continue
            try:
                if abs(int(c.x) - int(x)) <= 12 and abs(int(c.y) - int(y)) <= 12:
                    nm = str(getattr(nd, "name", "") or "")
                    if any(wd in nm for wd in _DANGER_WORDS):
                        return {"ok": False, "error": f"坐标 ({x},{y}) 落在危险控件「{nm}」上，拒绝点击"}
            except Exception:
                pass
        d.click((int(x), int(y)))
        return {"ok": True, "x": int(x), "y": int(y), "ms": round((time.time() - t0) * 1000)}
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "error": f"{type(e).__name__}: {str(e)[:120]}"}


def type_text(text: str, x: int | None = None, y: int | None = None) -> dict:
    """输入文字。x,y 缺省 = 当前光标位置（焦点已在输入框里时不乱点）；
    给了 x,y = 先点那里再输入（Windows-MCP type(loc, text) 的行为）。"""
    t0 = time.time()
    d, err = _import_desktop()
    if d is None:
        return {"ok": False, "error": err or "Windows-MCP 不可用"}
    try:
        s = str(text)
        if x is None or y is None:
            cur = d.get_cursor_location() if hasattr(d, "get_cursor_location") else (0, 0)
            x, y = int(cur[0]), int(cur[1])
        # 长文本/含特殊字符走 SendKeys 会丢字或卡顿 → 统一用 Win32 SendInput 的 Unicode 通道
        # （底层还是 Windows-MCP 自己的 uia 模块；短文本也够快）
        try:
            from windows_mcp import uia as _u
            _u.SendKeys(s, interval=0.006, waitTime=0.02)
        except Exception:
            d.type((int(x), int(y)), s)
        return {"ok": True, "chars": len(s), "ms": round((time.time() - t0) * 1000)}
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "error": f"{type(e).__name__}: {str(e)[:120]}"}


def press_key(key: str, times: int = 1) -> dict:
    t0 = time.time()
    d, err = _import_desktop()
    if d is None:
        return {"ok": False, "error": err or "Windows-MCP 不可用"}
    try:
        k = str(key or "").lower().strip()
        if k in ("enter", "return"):
            d.shortcut("enter")
        elif k in ("esc", "escape"):
            d.shortcut("esc")
        elif k in ("tab", "space", "backspace", "delete", "up", "down", "left", "right",
                   "home", "end", "pageup", "pagedown"):
            d.shortcut(k)
        else:
            d.shortcut(k)
        return {"ok": True, "key": k, "ms": round((time.time() - t0) * 1000)}
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "error": f"{type(e).__name__}: {str(e)[:120]}"}


def hotkey(keys: list) -> dict:
    t0 = time.time()
    d, err = _import_desktop()
    if d is None:
        return {"ok": False, "error": err or "Windows-MCP 不可用"}
    try:
        ks = [str(k).lower().strip() for k in (keys or []) if str(k).strip()]
        d.shortcut("+".join(ks))
        return {"ok": True, "keys": ks, "ms": round((time.time() - t0) * 1000)}
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "error": f"{type(e).__name__}: {str(e)[:120]}"}


def scroll(clicks: int, x: int | None = None, y: int | None = None) -> dict:
    """滚轮：clicks>0 向上，clicks<0 向下（Windows-MCP Desktop.scroll 约定）。"""
    t0 = time.time()
    d, err = _import_desktop()
    if d is None:
        return {"ok": False, "error": err or "Windows-MCP 不可用"}
    try:
        n = int(clicks)
        d.scroll(loc=(int(x), int(y)) if x is not None and y is not None else None,
                 type="vertical", direction="down" if n < 0 else "up", wheel_times=abs(n))
        return {"ok": True, "clicks": n, "ms": round((time.time() - t0) * 1000)}
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "error": f"{type(e).__name__}: {str(e)[:120]}"}


def scroll_n(n: int, down: bool = True) -> dict:
    """本地循环滚动原语：连滚 n 格（刷视频/翻列表），每格间隔 ~0.12s。
    底层用 windows_mcp.uia 的 WheelDown/WheelUp（就是 Windows-MCP 自己的实现），
    比 Desktop.scroll 快（后者每格默认等待 0.5s + sleep）。"""
    t0 = time.time()
    d, err = _import_desktop()
    if d is None:
        return {"ok": False, "error": err or "Windows-MCP 不可用", "n": 0}
    k = int(n)
    k = max(1, min(60, k))
    try:
        from windows_mcp import uia as _u
        fn = _u.WheelDown if down else _u.WheelUp
        for _ in range(k):
            fn(1, interval=0.02, waitTime=0.10)
        return {"ok": True, "n": k, "down": bool(down), "ms": round((time.time() - t0) * 1000)}
    except Exception:
        try:
            d.scroll(None, type="vertical", direction="down" if down else "up", wheel_times=k)
            return {"ok": True, "n": k, "down": bool(down), "ms": round((time.time() - t0) * 1000)}
        except Exception as e:  # noqa: BLE001
            return {"ok": False, "error": f"{type(e).__name__}: {str(e)[:120]}", "n": 0}


def input_and_send(text: str, target: str = "", allow_any: bool = False) -> dict:
    """在已聚焦的输入框里输入 text 并按回车发送（type_text + Enter 一步完成）。
    target=目标会话名（发消息前填「给谁发」）；发送前按 check_send_target 硬校验，防误发真人。"""
    t0 = time.time()
    d, err = _import_desktop()
    if d is None:
        return {"ok": False, "error": err or "Windows-MCP 不可用"}
    chk = check_send_target(target, allow_any)
    if not chk.get("ok"):
        return {"ok": False, "error": chk.get("error"), "blocked": "send_target",
                "title": chk.get("title"), "focus_name": chk.get("focus_name")}
    try:
        s = str(text)
        r1 = type_text(s)
        if not r1.get("ok"):
            return r1
        time.sleep(0.05)
        r2 = press_key("enter")
        if not r2.get("ok"):
            return r2
        return {"ok": True, "text": s[:80], "sent": True, "ms": round((time.time() - t0) * 1000)}
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "error": f"{type(e).__name__}: {str(e)[:120]}"}


def foreground_info() -> dict:
    """当前前台窗口标题 + 焦点控件（名/类型），给发送前校验用（~0.1s 不依赖 look）。"""
    try:
        import ctypes
        from ctypes import wintypes as wt
        u = ctypes.windll.user32
        h = u.GetForegroundWindow()
        ln = u.GetWindowTextLengthW(h)
        buf = ctypes.create_unicode_buffer(ln + 1)
        u.GetWindowTextW(h, buf, ln + 1)
        title = buf.value
        fname, ftype = "", ""
        try:
            from windows_mcp import uia as _u
            c = _u.GetFocusedControl()
            fname = str(getattr(c, "Name", "") or "")
            ftype = str(getattr(c, "ControlTypeName", "") or "")
        except Exception:
            pass
        return {"ok": True, "title": title, "focus_name": fname, "focus_type": ftype,
                "is_edit": ("Edit" in ftype or "Document" in ftype or "编辑" in ftype)}
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "error": str(e)[:80], "title": "", "focus_name": "", "focus_type": "",
                "is_edit": False}


def check_send_target(target: str = "", allow_any: bool = False) -> dict:
    """发送前硬校验（评审 P0：误发给真人不可撤回）。

    规则：
      1) 焦点必须是可编辑输入框（不是搜索框/按钮/列表）；
      2) 目标名非空 → 必须出现在当前窗口标题或焦点控件名里（当前会话）；
      3) 目标名为文件传输助手/自己 → 放行；目标为空且 allow_any=False → 拒绝（不知道发给谁）。
    返回 {ok, title, focus_name, error}。
    """
    info = foreground_info()
    title = str(info.get("title") or "")
    fname = str(info.get("focus_name") or "")
    ftype = str(info.get("focus_type") or "")
    base = {"title": title, "focus_name": fname, "focus_type": ftype}
    if not info.get("ok"):
        return {**base, "ok": False, "error": "读不到当前窗口/焦点，拒绝发送"}
    if not info.get("is_edit"):
        return {**base, "ok": False,
                "error": f"当前焦点不是输入框（焦点：{fname or '无'} / {ftype or '?'}），拒绝发送"}
    if "搜索" in fname:
        return {**base, "ok": False, "error": "焦点在搜索框里，不能当聊天输入框发送"}
    tgt = str(target or "").strip()
    if allow_any:
        return {**base, "ok": True}
    if not tgt:
        return {**base, "ok": False, "error": "不知道要发给谁（目标会话为空），拒绝发送"}
    # 注意：文件传输助手/自己 也不能绕过「当前会话必须就是它」——否则用户说发给
    # 文件传输助手、当前却开着跟别人的聊天，就会误发给真人（评审 P0）。
    if tgt in title or tgt in fname:
        return {**base, "ok": True}
    return {**base, "ok": False,
            "error": f"当前窗口/输入框（{title[:20]} / {fname[:20]}）不是发给「{tgt}」的，拒绝发送"}


def drag(x1: int, y1: int, x2: int, y2: int, duration_ms: int = 400) -> dict:
    t0 = time.time()
    d, err = _import_desktop()
    if d is None:
        return {"ok": False, "error": err or "Windows-MCP 不可用"}
    try:
        d.drag((int(x1), int(y1)), (int(x2), int(y2)), duration=float(duration_ms) / 1000.0)
        return {"ok": True, "ms": round((time.time() - t0) * 1000)}
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "error": f"{type(e).__name__}: {str(e)[:120]}"}


def activate(name: str) -> dict:
    """按窗口标题关键字切到前台（自己按标题找 hwnd，比 switch_app 的模糊匹配快且可控）。"""
    t0 = time.time()
    kw = str(name or "").strip().lower()
    if not kw:
        return {"ok": False, "error": "要切哪个窗口？"}
    try:
        import ctypes
        from ctypes import wintypes as wt
        u = ctypes.windll.user32
        cands: list[tuple[int, int, str, list]] = []

        @ctypes.WINFUNCTYPE(ctypes.c_bool, wt.HWND, wt.LPARAM)
        def _cb(h, _):
            try:
                if not u.IsWindowVisible(h):
                    return True
                ln = u.GetWindowTextLengthW(h)
                if not ln:
                    return True
                buf = ctypes.create_unicode_buffer(ln + 1)
                u.GetWindowTextW(h, buf, ln + 1)
                title = buf.value
                if kw in title.lower():
                    rc = wt.RECT()
                    u.GetWindowRect(h, ctypes.byref(rc))
                    w, hh = rc.right - rc.left, rc.bottom - rc.top
                    if w >= 200 and hh >= 150:
                        cands.append((int(h), w * hh, title, [rc.left, rc.top, w, hh]))
            except Exception:
                pass
            return True

        u.EnumWindows(_cb, 0)
        if not cands:
            return {"ok": False, "error": f"没找到标题含「{name}」的窗口"}
        cands.sort(key=lambda a: -a[1])
        hwnd = cands[0][0]
        if u.IsIconic(hwnd):
            u.ShowWindow(hwnd, 9)
        else:
            u.ShowWindow(hwnd, 5)
        # 实测 SetForegroundWindow 经常被系统拒（当前前台不是本进程，只把任务栏按钮闪一下），
        # 用 AttachThreadInput 把前台线程的输入队列挂到自己线程上再设前台才稳。
        try:
            k32 = ctypes.windll.kernel32
            cur_tid = k32.GetCurrentThreadId()
            fg = int(u.GetForegroundWindow()) or 0
            fg_tid = u.GetWindowThreadProcessId(fg, None) if fg else 0
            tgt_tid = u.GetWindowThreadProcessId(hwnd, None)
            for tid in (fg_tid, tgt_tid):
                if tid and tid != cur_tid:
                    try:
                        u.AttachThreadInput(cur_tid, tid, True)
                    except Exception:
                        pass
            try:
                u.BringWindowToTop(hwnd)
                u.SetForegroundWindow(hwnd)
                u.SetActiveWindow(hwnd)
                u.SetFocus(hwnd)
            finally:
                for tid in (fg_tid, tgt_tid):
                    if tid and tid != cur_tid:
                        try:
                            u.AttachThreadInput(cur_tid, tid, False)
                        except Exception:
                            pass
        except Exception:
            try:
                u.SetForegroundWindow(hwnd)
            except Exception:
                pass
        time.sleep(0.12)
        # 有别的窗口挡着（比如对话框）或切换没成功 → 再试一次（Alt 键法）
        if int(u.GetForegroundWindow()) != hwnd:
            try:
                u.keybd_event(0x12, 0, 0, 0)      # Alt down
                u.keybd_event(0x12, 0, 2, 0)      # Alt up
                u.ShowWindow(hwnd, 5)
                u.SetForegroundWindow(hwnd)
                time.sleep(0.1)
            except Exception:
                pass
        ok_fg = int(u.GetForegroundWindow()) == hwnd
        return {"ok": True, "name": str(name), "hwnd": hwnd, "title": cands[0][2][:60],
                "foreground": ok_fg, "ms": round((time.time() - t0) * 1000)}
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "error": f"{type(e).__name__}: {str(e)[:120]}"}
