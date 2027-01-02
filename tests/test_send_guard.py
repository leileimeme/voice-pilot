# -*- coding: utf-8 -*-
"""发送前硬校验 / 危险控件拒点（评审 P0）测试：
  - 目标名解析（给 X 发消息 / 在微信里发消息给 X / 告诉 X …）；
  - 目标不符 → input_and_send 被 blocked，不发送；
  - 焦点不是输入框 / 是搜索框 → 拒绝；
  - 危险控件（删除/支付/确认/发送按钮）没被用户点名 → click_ref 拒绝；
  - 文件传输助手等安全目标 → 放行。
不真的发消息：只测 check_send_target / 拒绝路径（放行只检查 ok=True 的返回，不落回车）。
"""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import fastcore
import wmcp_exec

ok = True


def check(name, cond, detail=""):
    global ok
    print(("PASS " if cond else "FAIL ") + name + ("  " + str(detail) if detail else ""))
    if not cond:
        ok = False
    return cond


def main():
    # ---- A. 目标名解析 ----
    cases = {
        "给文件传输助手发消息说晚安": "文件传输助手",
        "在微信里发消息给文件传输助手说测试一下": "文件传输助手",
        "给张三发个消息说我到了": "张三",
        "告诉喳喳喳今天天气不错": "喳喳喳",
        "发消息给李四说开会": "李四",
        "在记事本里输入你好": "",
        "打开朋友圈": "",
    }
    for t, want in cases.items():
        got = fastcore._send_target(t)
        check(f"目标解析 {t!r} -> {got!r}", got == want, f"want={want!r}")

    # ---- B. 焦点/目标校验（monkeypatch 前台信息，不依赖真实窗口）----
    orig = wmcp_exec.foreground_info
    try:
        wmcp_exec.foreground_info = lambda: {"ok": True, "title": "微信", "focus_name": "喳喳喳",
                                             "focus_type": "EditControl", "is_edit": True}
        r = wmcp_exec.check_send_target("嗡嗡嗡")
        check("目标不符（嗡嗡嗡）→ 拒绝", r.get("ok") is False and "不是发给" in r.get("error", ""), r.get("error"))
        r = wmcp_exec.check_send_target("喳喳喳")
        check("目标相符（喳喳喳）→ 放行", r.get("ok") is True, r.get("error"))
        r = wmcp_exec.check_send_target("文件传输助手")
        check("文件传输助手是安全目标? 当前会话是喳喳喳 → 仍拒绝", r.get("ok") is False)
        r = wmcp_exec.check_send_target("")
        check("目标为空且不允许任意发 → 拒绝", r.get("ok") is False and "不知道要发给谁" in r.get("error", ""))
        r = wmcp_exec.check_send_target("", allow_any=True)
        check("回复当前会话（allow_any）→ 放行", r.get("ok") is True)

        # 焦点不是输入框
        wmcp_exec.foreground_info = lambda: {"ok": True, "title": "微信", "focus_name": "发送(S)",
                                             "focus_type": "ButtonControl", "is_edit": False}
        r = wmcp_exec.check_send_target("喳喳喳")
        check("焦点是按钮不是输入框 → 拒绝", r.get("ok") is False and "不是输入框" in r.get("error", ""))

        # 焦点在搜索框
        wmcp_exec.foreground_info = lambda: {"ok": True, "title": "微信", "focus_name": "搜索",
                                             "focus_type": "EditControl", "is_edit": True}
        r = wmcp_exec.check_send_target("喳喳喳")
        check("焦点在搜索框 → 拒绝", r.get("ok") is False and "搜索框" in r.get("error", ""))

        # 文件传输助手会话 → 放行
        wmcp_exec.foreground_info = lambda: {"ok": True, "title": "微信", "focus_name": "文件传输助手",
                                             "focus_type": "EditControl", "is_edit": True}
        r = wmcp_exec.check_send_target("文件传输助手")
        check("会话=文件传输助手、目标=文件传输助手 → 放行", r.get("ok") is True)
    finally:
        wmcp_exec.foreground_info = orig

    # ---- C. 危险控件拒点（不依赖真实 focus：用假节点替换 last_nodes）----
    class _C:
        def __init__(self, x, y):
            self.x, self.y = x, y

    class _N:
        def __init__(self, name, x=100, y=100):
            self.name, self.center = name, _C(x, y)

    old_nodes = wmcp_exec._state.get("last_nodes")
    old_click_ref = wmcp_exec.click_ref
    old_import = wmcp_exec._import_desktop
    try:
        wmcp_exec._state["last_nodes"] = [_N("删除"), _N("发送(S)"), _N("关闭", 300, 50), _N("开始")]

        # 用一个假的 Desktop 包一层，确保不会真点
        class _FakeD:
            def click(self, *a, **k):
                return None

        wmcp_exec._import_desktop = lambda: (_FakeD(), None)
        r = wmcp_exec.click_ref(0, guard_text="在记事本里输入你好")
        check("危险控件「删除」没被点名 → 拒绝", r.get("ok") is False and "危险" in r.get("error", ""), r.get("error"))
        r = wmcp_exec.click_ref(0, guard_text="帮我把这个文件删除")
        check("用户原话里有「删除」→ 放行", r.get("ok") is True, r.get("error"))
        r = wmcp_exec.click_ref(2, guard_text="把窗口关掉")
        check("普通控件「关闭」不在危险词表 → 放行", r.get("ok") is True, r.get("error"))
    finally:
        wmcp_exec._state["last_nodes"] = old_nodes
        wmcp_exec.click_ref = old_click_ref
        wmcp_exec._import_desktop = old_import

    # ---- D. 同一任务内同一「目标+内容」只允许真发一次（评审 P0：防超时/重试重复发送）----
    fastcore.reset_task_budget("给文件传输助手发消息说晚安")
    check("第一次发「晚安」放行", fastcore._take_send_once("文件传输助手", "晚安") is True)
    check("内容相同（不同标点/空格不算）→ 第二次拦下",
          fastcore._take_send_once("文件传输助手", "晚安") is False)
    check("同目标不同内容 → 放行", fastcore._take_send_once("文件传输助手", "早安") is True)
    check("新任务重置后可再发", (fastcore.reset_task_budget("说晚安"),
                                fastcore._take_send_once("文件传输助手", "晚安"))[1] is True)

    print("ALL PASS" if ok else "FAILED")
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()
