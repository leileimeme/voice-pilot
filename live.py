#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""VoicePilot 实时对话引擎（<2 秒反馈的关键层）。

设计（借鉴 Skydive / MiniSkydive / Freedive 的共同点）：
  1. 本地快路径优先：常见指令（开应用/开网页/搜索/锁屏/静音/音量/看桌面软件）毫秒级做完，
     不进大模型；不强制动词，只报名字（"谷歌浏览器"）也认，带"请/帮我/一下/吧"等口头词也认，
     应用名没登记就走桌面快捷方式兜底。
  2. 自然节奏不抢话：说完后静默 0.9s 判停（语境自适应最多 2.2s），不立刻回声；需要想一下时
     小声说「让我想一下」，模型提前出字/被打断即停。
  3. 说了就做：需要大模型时带 OpenAI tools（白名单见 fastcore.TOOL_SCHEMA）流式调用，
     模型直接调 open_app/打开网页/搜索/按键/输入/点击/列窗口/调音量真的去做；
     模型只嘴上承诺（"我来帮你打开…"）或超时/空回复时，本地 promise_action 补做兜底。
  4. 流式规划：stream=True，拿到第一句就播（不等整段）；工具调用一到就算有结果。
  5. 唤醒词：喊「Hey Buddy」才应答；唤醒一次后一直听着（常醒，followup_s=0），
     直到用户口头说下线/待命/休息类话，或按板子 FLASH 键急停。
  6. 静默：说「安静 / 别说了 / 不需要 / 不用了 / 闭嘴」立刻闭麦并闭嘴；说「你先下线 / 你先休息 /
     待命 / 晚安」则进入待命（说句待命的话然后不再听）；再说 Hey Buddy 或按 FLASH 键恢复。
     上线时自动读一遍记忆（data/memory.json）：用户让记住的事 + 最近聊过，避免重复说。
  7. 防自听：喇叭在播时麦克风静音门控，播完再等 0.45s 才重新听。
  8. 全程埋点：每句话记录 t_asr / t_ack / t_first_audio / t_actionable，输出 p50/p95。

用法：
    python live.py --live                # 麦克风实时对话（推荐，start-voice.bat 默认走这个）
    python live.py --once "打开记事本"    # 文本测试一句（不走麦克风）
    python live.py --bench               # 跑内置延迟基准（无需麦克风）
    python live.py --simulate a.wav      # 把音频文件当麦克风输入跑一遍唤醒+对话（自测用）
"""
from __future__ import annotations

import argparse
import http.client
import json
import os
import re
import sys
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "mcp"))
sys.path.insert(0, str(ROOT / "asr"))

import fastcore  # noqa: E402
import guards  # noqa: E402


def _memory_block() -> str:
    """上线读一遍：把跨会话记忆（用户让记住的事 + 最近聊过）拼成一段系统提示。
    没记忆就返回空串。任何异常都不影响主流程。"""
    try:
        import memory_store
        s = memory_store.summary()
        if not s:
            return ""
        return "【你记得的事（上次留下的，直接参考，别让用户重复说）】\n" + s
    except Exception:
        return ""


def ops_window(cfg: dict) -> float:
    """确认窗口秒数（ops.confirm_window_s）。"""
    try:
        return float((cfg.get("ops") or {}).get("confirm_window_s", 12))
    except Exception:
        return 12.0

METRICS = ROOT / "logs" / "metrics.jsonl"

# 每模型近期表现（熔断/条件竞速用）：TTFT 滑动均值、连续失败数
_MODEL_STATS: dict = {}
_MSTAT_LOCK = threading.Lock()


_ACTION_WORDS = ("点", "按", "输", "输入", "写", "打开", "开一下", "启动", "运行", "登录", "登入",
                 "进入", "切换", "关闭", "关掉", "关一下", "关了", "退出", "最小化", "最大化", "暂停",
                 "拖动", "滚动", "选", "勾",
                 "发送", "发给", "回复", "搜索", "搜一下", "查一下", "下载", "保存", "粘贴", "复制",
                 # 「发消息/告诉」类：日志里「给喳喳喳发个消息」must_act=False → 守卫不生效
                 "发个", "发消息", "发一条", "告诉", "回消息", "带话",
                 # 界面上要动手的场景（刷视频/朋友圈/翻页/看视频/进小程序）
                 "刷", "视频", "朋友圈", "翻", "滚", "滑", "切到", "前面的", "贴吧", "热搜", "点进去")

# 「要在聊天窗口里把话发出去」的意图：光点了会话不算做完，必须输入 + 发送
_MSG_HINT = ("发消息", "发个消息", "发个", "发一条", "发条", "告诉", "回复", "回消息", "带话", "跟他说", "跟她说")

# 只是在「问/看」，没让动手：不触发必须动手守卫（「看看里面有哪些按钮」只要回答，不用点）
_ASK_ONLY_RE = re.compile(r"(?:看看|看一下|看下|查看|有哪些|有什么|是什么|哪里|多少|几个|读一下|念一下)")


def _user_wants_action(text: str) -> bool:
    """用户这句话是不是要「操作电脑」而不是纯聊天/提问。
    用于工具轮守卫：要操作但模型只调了只读工具（看窗口/截屏）→ 必须推它动手，不许「弄好了」交差。"""
    t = (text or "").strip()
    if not t:
        return False
    # 「告诉某人/发消息」类：哪怕句里带「怎么样」（要查天气再发）也算要动手
    if any(k in t for k in _MSG_HINT) or any(k in t for k in ("发个", "发条", "发一条", "发给")):
        if "告诉我" not in t:
            return True
    # 容器类场景（刷视频/看朋友圈/滚一下）明确要动手：不能被「有什么/有哪些」提问规则误伤
    if any(k in t for k in ("刷", "朋友圈", "视频号", "刷视频", "看视频", "切到", "贴吧", "热搜")):
        if not any(k in t for k in ("怎么", "为什么", "什么是")):
            return True
    if re.search(r"(?:发|发消息|发给|告诉)(?!我)", t) and any(k in t for k in ("消息", "微信", "发个", "发条")):
        return True
    # 「输入/打字/写」是明确的动手指令：句子里带「你好」也不能当聊天（「在记事本里输入你好世界」）；
    # 但「输入法怎么切换」这种提问不算
    if any(k in t for k in ("输入", "打字", "敲字", "写一句", "写一段", "写上")) and "输入法" not in t:
        return True
    if any(k in t for k in ("为什么", "怎么", "什么是", "你会", "你叫", "你好", "你觉得", "是什么",
                            "几点了", "几点", "现在时间", "今天几号", "星期几")):
        return False
    if _ASK_ONLY_RE.search(t) and not any(k in t for k in ("点击", "点一下", "点开", "按一下", "输入", "写", "发")):
        return False
    # 「告诉我…」是问信息（聊天），不是让我去给别人发消息
    tt = t.replace("告诉我", "")
    return any(k in tt for k in _ACTION_WORDS)


def _model_note(model: str, first_ms: float | None, error: str | None = None) -> None:
    with _MSTAT_LOCK:
        st = _MODEL_STATS.setdefault(model, {"ttft": None, "n": 0, "fails": 0})
        if error:
            st["fails"] = st.get("fails", 0) + 1
            return
        st["fails"] = 0
        if first_ms:
            n = st.get("n", 0)
            ttft = st.get("ttft") or first_ms
            st["ttft"] = round((ttft * n + first_ms) / (n + 1))
            st["n"] = min(n + 1, 20)


# ---------------------------------------------------------------------------
# 配置（模型 / 语音 / 操作 / 硬件）：config/default.toml + config/local.toml
# ---------------------------------------------------------------------------
def load_config() -> dict:
    import vp_config
    return vp_config.load()


# ---------------------------------------------------------------------------
# 大模型：流式，拿第一句就返回给播报
# ---------------------------------------------------------------------------
SYSTEM_PROMPT = (
    "你是坐在用户电脑里的语音助手，用大白话聊天："
    "最多两句、不超过30字，第一句必须是一句完整的话（有标点）；"
    "不说术语、不念步骤、不输出markdown/代码/列表/括号；"
    "让你做事时先说一句你要做什么，不要反问；不知道就直说不知道。"
)

# 带工具时的系统提示：要求「直接调工具真做」，不许只嘴上答应（杜绝嘴炮）
SYSTEM_PROMPT_TOOLS = (
    "你是坐在用户电脑里的语音助手，能像人一样看屏幕、点鼠标、敲键盘来操作电脑。"
    "用户要你做事时，必须直接调用工具真的去做，不要只回答“好的，我来帮你…”这类话，不要反问，不要讲步骤，不输出 markdown。"
    # 核心循环：看 → 做 → 再看 → 做完调 done
    "【做法】每一步都是：① look 看当前界面（返回带编号的控件清单 [编号] 名字（类型，x,y））；"
    "② 用 click(ref=编号) 点、type_text 输入、press_key 按键、scroll/scroll_n 滚动；"
    "③ 做完一件事再 look 看结果；④ 全部做完必须调 done(reply=一句不超过20字的大白话汇报)，不调 done 不算收工。"
    "点 look 清单里的控件必须用 click(ref=编号)，不要自己换算或猜坐标；清单里没有的控件才用 screenshot 看画面。"
    "清单里标着“输入框”的就是输入框（名字可能是当前聊天对象名的大输入框）；标着“搜索”的输入框只用来搜会话/联系人，不是聊天输入框。"
    # 发消息
    "【发消息/告诉某人/回复某人】按顺序：look（拿控件清单）→ 如果还没进对会话，click(ref=那个会话)；"
    "→ 再 look 找到标着“输入框/编辑”的控件，click(ref=输入框) 把光标放进去；"
    "→ input_and_send(text=要说的那句话) 一步输入并回车发送（或 type_text 后 press_key enter）；→ done。"
    "点了会话不等于发了消息，绝不能说“发好了”，除非 input_and_send 成功或 type_text + press_key enter 都成功。"
    "发送前系统会核对当前窗口/输入框是不是用户说的那个人；不对会被拦下（返回 blocked），这时别硬发，"
    "先 look 确认会话对了再发，实在找不到那个人就 done 如实说没找到。"
    "用户说“告诉他今天天气怎么样”没给原话时，先 search 查天气，再把结论发过去。"
    # 刷视频 / 朋友圈 / 滚动
    "【刷视频/看朋友圈/翻页】本质是“进到那个界面 → 滚 N 次”：先 look 找到入口控件（如“朋友圈”“视频号”“推荐”），click 进去；"
    "再 scroll_n(n=次数，down=true) 一口气滚（刷几条就 n=几，10 条约 3 秒），不要一次一次调 scroll；done。"
    "如果 look 读不到入口（比如内嵌页面），才用 screenshot 看图（每轮最多 3 次）。"
    # 切窗口 / 通用
    "【切窗口】用户说“把X切到前面/打开X”就用 open_app(X)，或 list_windows 看窗口标题。"
    "【通用】不认识的软件也一样：look 看它现在长什么样，按控件名字点/输入/滚动，看结果再继续。"
    "真做不了（没找到窗口/点不进去/没这个功能）就 done(reply=如实说没做成+原因)，不许编造成功。"
    "纯聊天或提问时不调工具，直接用大白话答，最多两句、不超过30字。"
)


def _guard_send(text: str, need_typed: bool = False) -> dict:
    """发送前硬校验（评审 P0：误发真人不可撤回）：当前窗口/输入框必须是用户说的那个人。
    返回 {ok, error}；need_typed=True 时要求焦点已在输入框里（先打字才能回车）。"""
    try:
        import fastcore
        import wmcp_exec
        if not wmcp_exec.available():
            return {"ok": False, "error": "执行层不可用"}
        tgt = fastcore._send_target(text)
        allow_any = (not tgt and fastcore._send_allowed_any())
        return wmcp_exec.check_send_target(tgt, allow_any=allow_any)
    except Exception as e:
        return {"ok": False, "error": str(e)[:80]}


# 收尾推一把的话术（_run_tools_inner 用；模型没调 done / 卡住时喂给它）
_NUDGE_DONE = ('还没收工：请立刻调用 done(reply=一句不超过20字的大白话汇报) 结束本轮，'
               '不要再 look，不要只回文字。')
_NUDGE_STROLL = ('你现在在刷/滚动类界面，内容主要在画面里，look 读不到；别再 look 了，'
                 '直接用 scroll_n(n=次数, down=true) 往前滚，滚完立刻 done(reply=…) 收工。')


_STROLL_HINT = ("朋友圈", "视频号", "短视频", "刷视频", "刷抖音", "抖音", "快手", "刷刷", "刷会儿",
                "刷一会儿", "刷几条", "刷一会", "看视频", "刷一刷", "刷下")


def _is_stroll_text(text: str) -> bool:
    t = str(text or "")
    return any(k in t for k in _STROLL_HINT)


def _system_prompt(tools: bool = False) -> str:
    """系统提示 + 跨会话记忆（上线读一遍）。"""
    base = SYSTEM_PROMPT_TOOLS if tools else SYSTEM_PROMPT
    mem = _memory_block()
    return (base + "\n\n" + mem) if mem else base


def llm_stream(cfg: dict, user_text: str, on_sentence, deadline: float | None = None,
               cancel=None, model: str | None = None, state: dict | None = None,
               peers: list | None = None, tools: list | None = None,
               messages: list | None = None) -> tuple[str, dict]:
    """流式调用模型，按句回调 on_sentence(句子) 让 TTS 立刻开播。

    deadline: 绝对时间（time.time()）；到点立刻收手（已播句子照播，没播的丢弃）。
    cancel:   外部取消（有 .is_set() 即可；新指令/「安静」时置位）。
    state:    可选，实时写 first_ms（竞速用，能第一时看到谁先出字）。
    messages: 可选，完整对话（多轮工具循环用：system → user → assistant(tool_calls) → tool → …）；
              给了就不再用 user_text 拼默认消息。
    返回 (完整文本, meta)；meta 里有 model / first_ms / ms / sentences / aborted / error。
    """
    import socket
    lc = cfg["llm"]
    body = {
        "model": model or lc["model"],
        "messages": messages if messages else [
            {"role": "system", "content": _system_prompt(bool(tools))},
            {"role": "user", "content": user_text}],
        "max_tokens": lc.get("max_tokens", 60),
        "stream": True,
        "temperature": lc.get("temperature", 0.5),
    }
    if tools:
        body["tools"] = tools
        body["tool_choice"] = "auto"
        body["max_tokens"] = max(int(lc.get("max_tokens", 60)), 160)
    if lc.get("reasoning_effort"):
        body["reasoning_effort"] = lc["reasoning_effort"]
    host = lc["base_url"].split("//", 1)[1].split("/", 1)[0]
    path = "/" + lc["base_url"].split("//", 1)[1].split("/", 1)[1] + "/chat/completions"
    t_start = time.time()
    meta = {"model": body["model"], "first_ms": None, "ms": 0, "sentences": 0,
            "aborted": None, "error": None}
    if state is None:
        state = {}
    state["first"] = False
    state["buf"] = ""
    conn = http.client.HTTPSConnection(host, 443, timeout=lc.get("timeout_s", 15))
    buf, full = "", ""
    tcs: dict = {}          # 流式 tool_calls 累积：index -> {name, arguments}

    def budget_left() -> float | None:
        return None if deadline is None else deadline - time.time()

    try:
        retries = int(lc.get("retry_connect", 1))
        for attempt in range(1 + retries):
            try:
                conn.request("POST", path, json.dumps(body).encode(), {
                    "Authorization": "Bearer " + lc["api_key"],
                    "Content-Type": "application/json",
                    "Accept": "text/event-stream",
                })
                r = conn.getresponse()
            except (OSError, socket.timeout, TimeoutError, http.client.HTTPException):
                if attempt < retries and not (cancel is not None and cancel.is_set()):
                    try:
                        conn.close()
                    except Exception:
                        pass
                    conn = http.client.HTTPSConnection(host, 443, timeout=lc.get("timeout_s", 15))
                    continue
                raise
            if r.status >= 500 and attempt < retries and not (cancel is not None and cancel.is_set()):
                try:
                    conn.close()
                except Exception:
                    pass
                conn = http.client.HTTPSConnection(host, 443, timeout=lc.get("timeout_s", 15))
                continue
            if r.status != 200:
                raise RuntimeError(f"HTTP {r.status}: {r.read()[:200]!r}")
            break
        while True:
            if cancel is not None and cancel.is_set():
                meta["aborted"] = "cancel"
                break
            left = budget_left()
            if left is not None and left <= 0:
                meta["aborted"] = "budget"
                break
            try:
                if left is not None:
                    conn.sock.settimeout(max(0.05, min(left, 3.0)))
                raw = r.readline()
            except (socket.timeout, TimeoutError, OSError):
                meta["aborted"] = "budget" if (deadline and time.time() >= deadline) else "timeout"
                break
            if not raw:
                break
            line = raw.decode("utf-8", "ignore").strip()
            if not line.startswith("data:"):
                continue
            payload = line[5:].strip()
            if payload == "[DONE]":
                break
            try:
                j = json.loads(payload)
            except Exception:
                continue
            delta = ((j.get("choices") or [{}])[0].get("delta") or {})
            for tcf in (delta.get("tool_calls") or []):
                idx = tcf.get("index", 0)
                slot = tcs.setdefault(idx, {"name": "", "arguments": ""})
                fn = tcf.get("function") or {}
                if fn.get("name"):
                    slot["name"] = str(fn["name"])
                if fn.get("arguments"):
                    slot["arguments"] += str(fn["arguments"])
                if not state.get("tool_hit"):
                    state["tool_hit"] = True
                    state["first"] = True
                    if meta["first_ms"] is None:
                        meta["first_ms"] = round((time.time() - t_start) * 1000)
                        state["first_ms"] = meta["first_ms"]
                        for p_ in (peers or []):
                            if p_ is not state:
                                p_["cancel"].set()
            piece = delta.get("content") or ""
            if piece:
                if meta["first_ms"] is None:
                    meta["first_ms"] = round((time.time() - t_start) * 1000)
                    state["first"] = True
                    state["first_ms"] = meta["first_ms"]
                    for p in (peers or []):
                        if p is not state:
                            p["cancel"].set()
                    if state.get("cancel") is not None:
                        state["cancel"].clear()   # 自己赢了，别被自己的取消标志挡住后续句子
                buf += piece
                full += piece
                state["full"] = full
                while True:
                    m = re.search(r"[。！？!?，,；;\n]", buf)
                    if m:
                        cut = m.end()
                    elif len(buf) >= 16:
                        cut = 16
                    else:
                        break
                    sent, buf = buf[:cut], buf[cut:]
                    sent = sent.strip().rstrip("，,；;")
                    if len(sent) >= 3:
                        meta["sentences"] += 1
                        state["first"] = True
                        state["spoken"] = True
                        on_sentence(sent)
        # 尾巴（没标点的剩余）：只在模型自然结束时才播（>=3 字），预算截断不播残句
        if buf.strip() and not (cancel is not None and cancel.is_set()):
            if meta["aborted"] is None and len(buf.strip()) >= 3:
                state["_tail_done"] = True
                meta["sentences"] += 1
                state["first"] = True
                state["spoken"] = True
                state["buf"] = ""
                on_sentence(buf.strip())
                buf = ""
    except Exception as e:
        meta["error"] = str(e)[:120]
    finally:
        try:
            conn.close()
        except Exception:
            pass
        # 兜底：异常/自然结束时还有剩余（没标点）且 >=3 字，作为尾句播出去
        tail = buf.strip()
        if tail and len(tail) >= 3 and not (cancel is not None and cancel.is_set()):
            if meta["aborted"] is None and not state.get("_tail_done"):
                state["_tail_done"] = True
                meta["sentences"] += 1
                state["first"] = True
                state["spoken"] = True
                state["buf"] = ""
                on_sentence(tail)
    if tcs:
        calls = []
        for _i, slot in sorted(tcs.items()):
            if not slot.get("name"):
                continue
            try:
                a = json.loads(slot.get("arguments") or "{}")
            except Exception:
                a = {}
            calls.append({"name": slot["name"], "arguments": a if isinstance(a, dict) else {}})
        if calls and meta.get("aborted") in (None, "timeout"):
            meta["tool_calls"] = calls
            state["spoken"] = True      # 工具调用也算「有结果」，让等待循环马上收手
            state["first"] = True
    meta["ms"] = round((time.time() - t_start) * 1000)
    meta["full"] = full
    state["meta"] = meta
    return full, meta


# ---------------------------------------------------------------------------
# 唤醒词：喊「Hey Buddy」。ASR 会把它听成各种写法（Hey buddy / 嘿y buddy / heybody /
# ハいバディ / ヘイバディ / Hey, bud …），这里先把字压成紧凑串再宽松匹配。
# ---------------------------------------------------------------------------
_WAKE_COMPACT = re.compile(
    r"^(?:hey|hei|hai|he|嘿|嗨|黑|喂|威|ハイ|ヘイ|へい|ヘ|ハ)[yiｙいー]?"
    r"[,，。.、!！]?"
    r"(?:buddy|buddi|bodydy|bodyd|body|budd|baddy|baddi|bady|badi|bad|bud|バディ|バデ|バダ|バdy|ばで)"
    r"|^(?:buddy|budd|bud|baddy|badi|bady|body|バディ|バデ)", re.I)
_KEEP_CH = re.compile(r"[0-9a-zA-Z\u3040-\u30ff\u4e00-\u9fff]")


def _compact(text: str) -> tuple[str, list[int]]:
    """去掉标点/空格，返回紧凑串和每个字符在原串中的下标。"""
    out, idx = [], []
    for i, ch in enumerate(text or ""):
        if _KEEP_CH.match(ch):
            out.append(ch)
            idx.append(i)
    return "".join(out), idx


# --- 拼音兜底：ASR 常把 "Hey Buddy" 听成中文同音字（黑巴迪 / 嘿巴迪 / 嗨巴蒂 / 黑八弟 / 黑8D…），
# 上面那条英文字面正则一个都认不出（实测「黑巴迪」「海巴迪」「黑8D」全部漏判 →
# 满屏 [ignored·未唤醒]）。这里把汉字转无声调拼音，按「hei/hai/he + ba/bo/bu + di/ti/de」
# 三音节宽松匹配，只认整组三音节，避免「黑屏」「海底」这类日常词误唤醒。
_WAKE_PY_HEADS = {"hei", "hai", "he", "wei"}
_WAKE_PY_BA = {"ba", "bo", "bu"}
_WAKE_PY_TAIL = {"di", "ti", "de", "d", "dy", "dyi"}
_WAKE_LAT_BUD = re.compile(r"^(?:buddy|buddi|budd|bud|body|baddy|baddi|bad|badi|bady)", re.I)
_WAKE_LAT_HEAD = re.compile(r"^(?:hey|hei|hai|he|ei|ai|a)", re.I)


def _pinyin_tokens(c: str, idx: list[int]):
    """把紧凑串切成 (原串起, 原串止, 规范化音, 是否汉字)。
    汉字 -> 无声调拼音；连续字母/数字 -> 小写原样。没有 pypinyin 返回 []。"""
    try:
        from pypinyin import lazy_pinyin, Style
    except Exception:
        return []

    def _cjk(ch: str) -> bool:
        return "\u4e00" <= ch <= "\u9fff"

    out: list[tuple[int, int, str, bool]] = []
    i = 0
    while i < len(c):
        ch = c[i]
        if _cjk(ch):
            try:
                py = lazy_pinyin(ch, style=Style.NORMAL)
            except Exception:
                py = []
            p = (py[0].lower() if py else "")
            if p and p.isalnum():
                out.append((idx[i], idx[i] + 1, p, True))
            i += 1
        else:
            j = i
            while j < len(c) and not _cjk(c[j]):
                j += 1
            out.append((idx[i], idx[j - 1] + 1, c[i:j].lower(), False))
            i = j
    return out


def _wake_end_pinyin(c: str, idx: list[int]) -> int | None:
    """拼音通道：返回唤醒词结束处（原串下标+1）；没匹配到返回 None。
    只在句首（第 0 个音节）匹配：唤醒词是叫人开口的，句中出现多半是「爱摆地摊(ai-bai-di)」
    「海北堤(hai-bei-di)」这类跨词误中；句首放行则「嘿巴迪，打开记事本」这类同句命令照常。"""
    toks = _pinyin_tokens(c, idx)
    n = len(toks)
    if n == 0:
        return None
    _, e1, w1, cjk1 = toks[0]
    if cjk1:
        if w1 not in _WAKE_PY_HEADS or n < 2:
            return None
        _, e2, w2, cjk2 = toks[1]
        if not cjk2:
            # 「嘿 buddy」「黑8D」「黑 8D」
            if _WAKE_LAT_BUD.match(w2) or re.match(r"^8d*$", w2):
                return e2
        elif w2 in _WAKE_PY_BA and n >= 3:
            _, e3, w3, cjk3 = toks[2]
            if cjk3 and w3 in _WAKE_PY_TAIL:
                return e3
            if not cjk3 and _WAKE_LAT_BUD.match(w3):
                return e3
    else:
        # 纯拉丁：「a buddy」「ai buddy」「hey buddy」中正则没覆盖的（如单字母 a）
        m = _WAKE_LAT_HEAD.match(w1)
        if m and m.end() < len(w1) and _WAKE_LAT_BUD.match(w1[m.end():]):
            return e1
        if w1 in ("a", "ai", "ei") and n >= 2:
            _, e2, w2, _ = toks[1]
            if _WAKE_LAT_BUD.match(w2):
                return e2
    return None


def find_wake(text: str) -> tuple[bool, str]:
    """返回 (是否含唤醒词, 唤醒词后面的命令文本)。"""
    t = (text or "").strip()
    c, idx = _compact(t)
    m = _WAKE_COMPACT.search(c)
    if m:
        # 映射回原串：唤醒词结束位置 = 匹配到的最后一个字在原串的下标 + 1
        end = idx[m.end() - 1] + 1
    else:
        end = _wake_end_pinyin(c, idx)
        if end is None:
            return False, ""
    rest = t[end:].lstrip("，。,.、!！?？:： ")
    return True, rest


def _strip_wake_prefixes(text: str) -> str:
    """「嘿 bud嘿 bud」这种 ASR 把唤醒词说两遍的：把开头的唤醒词全剥掉，剩下的才算命令
    （以前只剥一遍，剩下那半截「嘿 bud」被当普通话送进大模型，16:28:44 实测踩坑）。"""
    t = (text or "").strip()
    for _ in range(3):
        w, r = find_wake(t)
        if not w or not r.strip():
            return "" if w else t
        t = r.strip()
    return t


# ---------------------------------------------------------------------------
# 一轮对话（文本入口）
# ---------------------------------------------------------------------------
class LiveEngine:
    def __init__(self, cfg: dict | None = None):
        self.cfg = cfg or load_config()
        from voice_core import Voice
        self.voice = Voice(rate=int(self.cfg["voice"].get("rate", 3)))
        self.stats: list[dict] = []
        self.quiet = False
        self._busy_lock = threading.Lock()
        self._pending_confirm = None      # {"act": dict, "until": float}
        self._state = "idle"
        self.esp32 = None
        self._hw_wake = False
        # 预热：固定短语读进内存（真人感 wav）+ SAPI 热身（动态句 ~10ms）
        try:
            n = self.voice.preload()
            for extra in ("这个问题我暂时没想好。", "这个没做成，等会儿再试一次吧。", "桌面上没看到什么软件图标。"):
                if self.voice.load_wav(extra):
                    n += 1
            if os.environ.get("VP_DEBUG"):
                print(f"[voice] preloaded {n} phrases", flush=True)
        except Exception:
            pass
        # 可选 ESP32 桥：不在/打不开就跳过，不影响主程序
        try:
            from vp_esp32 import Esp32Bridge
            self.esp32 = Esp32Bridge(self.cfg, on_stop=self.hard_stop,
                                     on_wake=self.on_hw_wake, on_status=self._hw_status)
            self.esp32.start()
        except Exception as e:
            if os.environ.get("VP_DEBUG"):
                print(f"[esp32] skipped: {e}", flush=True)

    # -- 硬件桥回调（P0 急停 / P2 唤醒） -------------------------------------
    def set_state(self, name: str) -> None:
        """状态灯：idle/listen/think/act/mute/err。"""
        self._state = name
        try:
            if self.esp32 is not None:
                self.esp32.state(name)
        except Exception:
            pass

    def _hw_status(self, name: str) -> None:
        pass

    def flash_unwake(self) -> None:
        """听到人说话但没唤醒：让板子快闪一下（=我听见了，但得先叫醒我）。
        没接板子就什么都不做；不依赖板子返回，出错也不影响主流程。"""
        try:
            if self.esp32 is not None and (self._state or "idle") == "idle":
                self.esp32.state("err")
                threading.Timer(0.25, lambda: self.set_state("idle")).start()
        except Exception:
            pass

    def hard_stop(self) -> None:
        """物理急停键：不经过 ASR，直接停播 + 静默。"""
        try:
            self._cancel.set()
        except Exception:
            pass
        self.quiet = True
        self.stop_speaking()
        try:
            import voice_ops
            if voice_ops.cancel_job():
                print("[hw] 急停：已取消下载", flush=True)
        except Exception:
            pass
        self.set_state("mute")
        print("[hw] 急停：已停播并静默", flush=True)

    def on_hw_wake(self) -> None:
        """物理唤醒键（FLASH 键在静音时再按一下 = 启动）：标记，由 MicLoop 主线程置 awake。"""
        self._hw_wake = True
        print("[hw] 唤醒键 → 启动监听", flush=True)

    def take_hw_wake(self) -> bool:
        if not self._hw_wake:
            return False
        self._hw_wake = False
        return True

    def _metric(self, rec: dict) -> None:
        self.stats.append(rec)
        METRICS.parent.mkdir(exist_ok=True)
        try:
            with open(METRICS, "a", encoding="utf-8") as f:
                f.write(json.dumps(rec, ensure_ascii=False) + "\n")
        except Exception:
            pass

    def say(self, text: str) -> float:
        """说一句，返回合成耗时 ms（不阻塞）。"""
        self._note_spoken(text)
        with self._busy_lock:
            return self.voice.speak(text)

    def stop_speaking(self) -> None:
        try:
            self.voice.stop()
        except Exception:
            pass

    def _ops_done(self, r: dict, t_heard: float, text: str = "", confirmed: bool | None = None) -> None:
        """后台多步操作做完：记一笔结构化耗时/结果。"""
        try:
            self._metric({"ts": time.strftime("%H:%M:%S"), "text": text,
                          "ops_done": r.get("kind"), "ok": r.get("ok"),
                          "status": r.get("status"), "risk": "medium" if r.get("kind") == "bili_download" else "low",
                          "confirmed": confirmed, "error": r.get("error"),
                          "ops_ms": r.get("ms"),
                          "t_total": round((time.time() - t_heard) * 1000)})
            self.set_state("listen" if r.get("ok") else "err")
        except Exception:
            pass

    def new_request(self) -> None:
        """新的一句来了：取消上一轮还在跑的 LLM 请求/心跳线程。"""
        old = getattr(self, "_cancel", None)
        if old is not None:
            old.set()
        self._cancel = threading.Event()
        self._req_id = getattr(self, "_req_id", 0) + 1
        self._first_audio_t = None

    def _dbg(self, *a) -> None:
        if os.environ.get("VP_DEBUG"):
            print("[dbg]", *a, flush=True)

    def _say_metric(self, s: str) -> None:
        if getattr(self, "_first_audio_t", None) is None:
            self._first_audio_t = time.time()
        if not self.quiet:
            self._note_spoken(s)
            self.say(s)

    # -- 中风险操作的二次确认 -----------------------------------------------
    def _arm_confirm(self, act: dict) -> str:
        self._pending_confirm = {"act": act, "until": time.time() + 12.0}
        return act.get("_prompt") or ""

    def _take_confirm(self, text: str):
        """若在有效窗口内且用户明确说「确认/下载」，返回待执行的 act。"""
        p = self._pending_confirm
        if not p:
            return None
        if time.time() > p["until"]:
            self._pending_confirm = None
            return None
        import voice_ops
        if not voice_ops.is_affirmative(text):
            return None
        self._pending_confirm = None
        return p["act"]

    def handle(self, text: str, t_heard: float | None = None, opts: dict | None = None) -> dict:
        """处理一句用户话；返回本轮指标 dict。
        opts: 本轮说话语境（麦克风传入）—— 用户说话过程中停顿过（had_pause）/
              末端响度低（end_soft）/ 整句时长（speech_s）/ 听出语气没说完（maybe_more）。"""
        t0 = time.time()
        t_heard = t_heard or t0
        text = guards.clean(text)            # I：脏话先洗掉，别送进模型/记忆
        rec = {"ts": time.strftime("%H:%M:%S"), "text": text}
        opts = opts or {}
        if opts.get("had_pause"):
            rec["had_pause"] = True
        if opts.get("maybe_more"):
            rec["maybe_more"] = True
        wk = self.cfg["wake"]
        self.new_request()
        req_id = self._req_id

        # 0) 静音/关闭/下线（最高优先级：停播、清队、取消当前请求）
        act = fastcore.match(text)
        if act and act["kind"] in ("mute", "sleep", "offline", "cancel"):
            self._cancel.set()
            self.stop_speaking()
            self.quiet = True
            self._pending_confirm = None
            try:
                import voice_ops
                voice_ops.cancel_job()
            except Exception:
                pass
            self.set_state("mute")
            if act["kind"] == "offline":
                self.say(fastcore.ACK.get("offline") or "好的，我先待命，需要时喊我。")
            else:
                self.say(wk["silent_text"])
            rec["path"] = act["kind"]
            rec["t_ack"] = round((time.time() - t_heard) * 1000)
            self._metric(rec)
            # 通知麦克风循环：引擎侧静音了，awake 也要关掉（不然会以为还醒着）
            hook = getattr(self, "_on_silence", None)
            if callable(hook):
                try:
                    hook()
                except Exception:
                    pass
            return rec

        # 0.2) 明确「记住… / 忘掉…」→ 写入跨会话记忆（上线读一遍用）
        mem = fastcore.match_memory(text)
        if mem:
            got = 0
            try:
                import memory_store
                if mem["kind"] == "remember":
                    got = 1 if memory_store.add_fact(mem["text"]) else 0
                else:
                    got = memory_store.forget_fact(mem["text"])
            except Exception:
                got = 0
            if mem["kind"] == "remember":
                self.say("好的，我记住了。")
            else:
                self.say("好的，我忘了。" if got else "这件事我本来就没记。")
            self.set_state("listen")
            rec["path"] = "mem:" + mem["kind"]
            rec["reply"] = "记住了" if mem["kind"] == "remember" else "忘了"
            rec["t_ack"] = round((time.time() - t_heard) * 1000)
            rec["t_first_audio"] = rec["t_ack"]
            rec["t_actionable"] = rec["t_ack"]
            self._metric(rec)
            return rec

        # 0.3) 值守微信（H，评审共识：首版只提醒不自动回，绝不自动给真人发消息）
        if guards.is_watch_stop(text):
            self._watch_off("好，我不盯了。")
            rec["path"] = "watch:stop"
            rec["t_ack"] = round((time.time() - t_heard) * 1000)
            rec["t_first_audio"] = rec["t_actionable"] = rec["t_ack"]
            self._metric(rec)
            return rec
        if guards.is_watch_intent(text):
            rep_w = self._watch_arm(text)
            rec["path"] = "watch:arm"
            rec["reply"] = rep_w
            rec["t_ack"] = round((time.time() - t_heard) * 1000)
            rec["t_first_audio"] = rec["t_actionable"] = rec["t_ack"]
            self._metric(rec)
            return rec

        # 0.4) 发送二次确认（E）：「要给许丹发『…』吗？」→ 用户说「确认/好的」才真发
        ps = getattr(self, "_pending_send", None)
        if ps is not None and time.time() > ps.get("until", 0):
            self._pending_send = None
            ps = None
        if ps is not None:
            try:
                import voice_ops as _vo2
                _ok = _vo2.is_affirmative(text)
            except Exception:
                _ok = False
            self._pending_send = None
            if _ok:
                r = self._send_now(ps.get("to") or "", ps.get("text") or "")
                msg = "发出去了。" if r.get("ok") else "没发出去，现在的窗口不对，或者没找到输入框。"
                self._say_metric(msg)
                rec["path"] = "send:confirmed"
                rec["send_result"] = {k: r.get(k) for k in ("ok", "error", "blocked")}
                rec["reply"] = msg
                rec["t_ack"] = round((time.time() - t_heard) * 1000)
                rec["t_first_audio"] = rec["t_actionable"] = rec["t_ack"]
                self._metric(rec)
                return rec

        # 0.45) 同句确认：「下载何同学的最新视频，确认」→ 剥掉确认词再看
        inline_ok = False
        try:
            import voice_ops as _vo
            _base, inline_ok = _vo.strip_inline_confirm(text)
            if inline_ok:
                text = _base
        except Exception:
            pass

        # 0.5) 上一轮中风险操作说「确认/下载」→ 现在去做
        pend = None if inline_ok else self._take_confirm(text)
        if pend is not None:
            import voice_ops
            self.quiet = False
            self.set_state("act")
            pending = voice_ops.smart(pend.get("raw") or text, say=self._say_metric,
                                      done=lambda r: self._ops_done(r, t_heard, text, True),
                                      act=pend)
            rec["path"] = "ops:" + pend.get("kind", "?")
            rec["confirmed"] = True
            rec["t_ack"] = round((time.time() - t_heard) * 1000)
            rec["t_first_audio"] = rec["t_ack"]
            rec["t_actionable"] = rec["t_ack"]
            self._metric(rec)
            return rec

        # 1) 本地快路径：先做事，做完用自然短句汇报（不再抢一句刻意的「好的，这就打开」）
        if act:
            self.set_state("act")
            rec["path"] = "fast:" + act["kind"]
            rec["risk"] = "low"
            act_ = dict(act)
            act_["_text"] = text

            def _reply_of(r: dict) -> str:
                if act_.get("kind") == "desktop_apps":
                    return fastcore.desktop_reply((r or {}).get("apps") or [])
                if r and r.get("ok"):
                    return fastcore.quick_reply(act_)
                return "这个没做成，等会儿再试一次吧。"

            def _bg_fast(a=act_):
                r = fastcore.run(a)
                rec["action"] = r
                rep = _reply_of(r)
                rec["t_action"] = round((time.time() - t0) * 1000)
                if rep and not self.quiet:
                    rec["t_first_audio"] = round((time.time() - t_heard) * 1000)
                    self.say(rep)
                rec["t_actionable"] = round((time.time() - t_heard) * 1000)
                self._metric(rec)

            if act["kind"] in ("open_url", "search", "settings"):
                # webbrowser.open 可能阻塞 100-320ms（等浏览器 IPC），放后台不卡对话
                threading.Thread(target=_bg_fast, daemon=True, name="vp-fast").start()
                rec["t_ack"] = round((time.time() - t_heard) * 1000)
                self.set_state("listen")
                return rec
            rec["action"] = fastcore.run(act)
            rep = _reply_of(rec["action"])
            rec["t_ack"] = round((time.time() - t_heard) * 1000)
            if rep and not self.quiet:
                rec["t_first_audio"] = round((time.time() - t_heard) * 1000)
                self.say(rep)
            rec["t_actionable"] = round((time.time() - t_heard) * 1000)
            rec["t_action"] = round((time.time() - t0) * 1000)
            self._metric(rec)
            self.set_state("listen")
            return rec

        # 1.6) 学过的技能：以前大模型成功做过的同类事，本地直接做，不再调它（越用越快）
        try:
            import skills_mem
            sk, fill = skills_mem.find(text)
            if sk is not None and not self.quiet:
                self.set_state("act")
                rec["path"] = "skill"
                rec["skill"] = sk.get("id")
                results = skills_mem.run(sk, fill, self.cfg)
                rec["action"] = results
                ok_all = bool(results) and all(r.get("ok") for r in results)
                if ok_all:
                    rep = skills_mem.fill_reply(sk, fill) or "弄好了。"
                else:
                    # 步骤失败（软件没开/界面变了）→ 丢掉这条技能，这次退回大模型重做
                    skills_mem.forget(str(sk.get("id")))
                    rec["skill_failed"] = True
                    rec["path"] = "skill-retry"
                    sk = None
                if sk is not None:
                    rec["reply"] = rep[:200]
                    rec["t_ack"] = round((time.time() - t_heard) * 1000)
                    rec["t_first_audio"] = rec["t_ack"]
                    rec["t_actionable"] = rec["t_ack"]
                    rec["t_action"] = round((time.time() - t0) * 1000)
                    self._say_metric(rep)
                    self._metric(rec)
                    self.set_state("listen")
                    return rec
        except Exception as e:
            rec["skill_error"] = str(e)[:120]

        # 1.5) 多步操作（开 B 站→搜博主→最新视频→下载）
        try:
            import voice_ops
            oact = voice_ops.parse(text)
            if oact is not None and voice_ops.needs_confirm(oact) and not inline_ok:
                # 中风险：先问一句，用户说「确认/下载」才动手
                prompt = voice_ops.confirm_prompt(oact)
                oact["_prompt"] = prompt
                self._pending_confirm = {"act": oact,
                                         "until": time.time() + ops_window(self.cfg)}
                self._say_metric(prompt)
                rec["path"] = "ops:confirm"
                rec["risk"] = "medium"
                rec["confirmed"] = False
                rec["t_ack"] = round((time.time() - t_heard) * 1000)
                rec["t_first_audio"] = rec["t_ack"]
                rec["t_actionable"] = rec["t_ack"]
                self._metric(rec)
                return rec
            if oact is not None:
                self.quiet = False
                self.set_state("act")
                pending = voice_ops.smart(text, say=self._say_metric,
                                          done=lambda r: self._ops_done(r, t_heard, text, False),
                                          act=oact)
                if pending is not None:
                    rec["path"] = "ops:" + pending.get("kind", "?")
                    rec["risk"] = voice_ops.risk_level(oact)
                    if inline_ok:
                        rec["confirmed"] = True
                    rec["t_ack"] = round((time.time() - t_heard) * 1000)
                    rec["t_first_audio"] = rec["t_ack"]
                    rec["t_actionable"] = rec["t_ack"]
                    self._ops_pending = time.time()
                    self._metric(rec)
                    return rec
        except Exception as e:
            rec["ops_error"] = str(e)[:120]

        # 2) 大模型路径：不再抢「好的，收到。」——听完话先安静想：
        #    模型在 think_after_s 内出第一句就直接播；超过还没开口才说「让我想一下，请稍等。」；
        #    硬预算 budget_s 只是防卡死：到点仍没出整句才兜底，出了的照播完
        self.set_state("think")
        rec["t_ack"] = round((time.time() - t_heard) * 1000)
        first_audio = {"t": rec["t_ack"], "played": 0, "sent_t": None}
        ctx = {"first": first_audio, "req": req_id}
        cancel = self._cancel
        budget = float(self.cfg["llm"].get("budget_s", 3.5))
        deadline = time.time() + budget
        think_after = float(self.cfg["llm"].get("think_after_s", 1.3))
        # 语境自适应：用户说话中途停过 / 句尾语气没落定 / 句子较长 → 他可能还没说完，
        # 多给一点时间（最多多 0.9s）；短促干脆的指令按默认等待
        if opts.get("had_pause"):
            think_after += 0.5
        if opts.get("end_soft"):
            think_after += 0.3
        if float(opts.get("speech_s", 0) or 0) >= 4.0:
            think_after += 0.2
        if opts.get("maybe_more"):
            think_after += 0.4
        think_after = min(think_after, float(self.cfg["llm"].get("think_max_s", 2.2)))
        think_delay = max(0.05, think_after)

        def on_sentence(s):
            if ctx["req"] != getattr(self, "_req_id", 0) or cancel.is_set():
                self._dbg("on_sentence DROP:", s) if os.environ.get("VP_DEBUG") else None
                return
            now = time.time()
            if first_audio["sent_t"] is None:
                first_audio["sent_t"] = round((now - t_heard) * 1000)
            if first_audio["played"] == 0:
                first_audio["t"] = round((now - t_heard) * 1000)
            first_audio["played"] += 1
            self._say_metric(s)

        def think_whisper():
            # 分小步睡：模型提前出字/被取消/超预算就立刻退出，别到点后还补一句「让我想一下」把回答挤掉
            end_t = time.time() + think_delay
            while time.time() < end_t:
                if (first_audio["played"] > 0 or ctx["req"] != getattr(self, "_req_id", 0)
                        or cancel.is_set() or self.quiet or win["state"] is not None
                        or time.time() >= deadline):
                    return
                time.sleep(0.02)
            with lock:
                still = (first_audio["played"] == 0 and win["state"] is None)
            if (still and ctx["req"] == getattr(self, "_req_id", 0)
                    and not cancel.is_set() and not self.quiet):
                first_audio["t"] = round((time.time() - t_heard) * 1000)
                first_audio["played"] += 1
                self._say_metric(wk["think_text"])

        # 「对冲」：主模型 + 备用模型同时发，谁先出字谁上（先出字者立刻取消另一个）
        # 主线程不阻塞等模型：任一条先出字就返回；到预算还没字就给兜底话术
        lock = threading.Lock()
        win: dict = {"state": None}
        # 带工具：模型对需要操作电脑的请求直接调工具真做（安全白名单见 fastcore.TOOL_SCHEMA）
        use_tools = bool(self.cfg["llm"].get("tools", True)) and not self.quiet
        threading.Thread(target=think_whisper, daemon=True).start()

        def race_call(m: str, st: dict) -> None:
            def cb(sent: str) -> None:
                with lock:
                    if win["state"] is not None and win["state"] is not st:
                        return
                    win["state"] = st
                on_sentence(sent)

            try:
                _full, meta = llm_stream(self.cfg, text, cb, deadline=deadline, cancel=st["cancel"],
                                         model=m, state=st, peers=states,
                                         tools=fastcore.TOOL_SCHEMA if use_tools else None)
                # 工具调用没有句子回调 → cb 不会设赢家；这里补上（谁先给出 tool_calls 谁赢）
                if meta.get("tool_calls"):
                    with lock:
                        if win["state"] is None:
                            win["state"] = st
                _model_note(m, meta.get("first_ms"), meta.get("error") or
                            ("empty" if meta.get("first_ms") is None else None))
            except Exception as e:
                _model_note(m, None, str(e)[:80])

        models = [self.cfg["llm"]["model"]]
        fb = self.cfg["llm"].get("fallback_model")
        if fb and fb != models[0] and self.cfg["llm"].get("race", True):
            models.append(fb)
        states: list = [{"cancel": threading.Event(), "first": False, "meta": None,
                         "buf": "", "model": m} for m in models]
        started = [states[0]]
        # 条件竞速：主模型先发，等 hedge_delay_s 还没首字才拉备用；主模型
        # 近期不稳（连续失败≥2 或平均 TTFT>1.2s）则同时发（并行上限 = 2）
        hedge = float(self.cfg["llm"].get("hedge_delay_s", 0.35))
        st0 = _MODEL_STATS.get(models[0]) or {}
        if st0.get("fails", 0) >= 2 or (st0.get("ttft") and st0["ttft"] > 1200):
            hedge = 0.0
        threading.Thread(target=race_call, args=(models[0], states[0]), daemon=True,
                         name="vp-llm-" + models[0]).start()
        if len(models) > 1:
            def hedge_start():
                t0h = time.time()
                while time.time() - t0h < max(0.0, hedge):
                    if states[0].get("first") or states[0].get("meta") is not None:
                        return
                    if cancel.is_set() or time.time() >= deadline:
                        return
                    time.sleep(0.01)
                if not states[0].get("first") and states[0].get("meta") is None and not cancel.is_set():
                    started.append(states[1])
                    threading.Thread(target=race_call, args=(models[1], states[1]), daemon=True,
                                     name="vp-llm-" + models[1]).start()
            if hedge <= 0:
                started.append(states[1])
                threading.Thread(target=race_call, args=(models[1], states[1]), daemon=True,
                                 name="vp-llm-" + models[1]).start()
            else:
                threading.Thread(target=hedge_start, daemon=True, name="vp-hedge").start()

        winner = None
        # 赢家：先播出一个整句的流。只有「已经出字但还没凑成整句」的流不提前判空——
        # 给它时间攒出整句（llm_stream 16 字硬切，不会久等），到预算还没整句再兜底。
        while True:
            with lock:
                winner = win["state"]
            if winner is not None and winner.get("spoken"):
                break
            # 已发出的模型都结束了（报错/空回复）且没有一句能播：别干等预算，提前兜底
            if (started and all(st.get("meta") is not None for st in started)
                    and not any(st.get("spoken") for st in states)):
                break
            if cancel.is_set() or time.time() >= deadline:
                break
            time.sleep(0.01)
        # 赢家一定是回调过的那个；如果只是某条流结束了（没出整句），交给下面兜底。
        # 注意：winner 可能「有了 meta（报错/空回复）但一句都没播」——那不算赢，
        # 否则会把空回复当成功、指标里 sentences_played=0 还静默无声。
        rec["models_started"] = len(models)
        if winner is not None and not winner.get("spoken") and first_audio["played"] == 0:
            rec["llm_error"] = (winner.get("meta") or {}).get("error")
            winner = None
        if winner is None:
            rec["path"] = "llm-empty"
            rec["aborted"] = "budget" if time.time() >= deadline else ("cancel" if cancel.is_set() else "error")
            # 大模型没成（超时/报错/空）但这句话其实是「打开/搜索」类命令 → 本地直接做掉，别让用户白等
            if not cancel.is_set():
                pa = fastcore.promise_action(text)
                if pa is not None:
                    try:
                        rs = fastcore.run(pa)
                        rec["fallback_action"] = {"action": pa, "ok": rs.get("ok"), "ms": rs.get("ms")}
                    except Exception as e:
                        rec["fallback_action"] = {"action": pa, "ok": False, "error": str(e)[:80]}
            if not rec.get("llm_error"):
                for st in states:
                    m_ = st.get("meta") or {}
                    if m_.get("error") or m_.get("aborted"):
                        rec["llm_error"] = m_.get("error") or ("aborted:" + str(m_.get("aborted")))
            # F（评审）：空回复不静默、不摆烂——用备用/主模型同步重试一次（不再竞速）；
            #   真要动手就接着走工具循环，拿到文字就播出来；都没有才播兜底话术
            if (not self.quiet and not cancel.is_set()
                    and ctx["req"] == getattr(self, "_req_id", 0)):
                try:
                    _rm = self.cfg["llm"].get("fallback_model") or self.cfg["llm"]["model"]
                    _f2, _mt2 = llm_stream(self.cfg, text, lambda s: None,
                                           deadline=time.time() + 4.0, cancel=cancel,
                                           model=_rm, tools=fastcore.TOOL_SCHEMA if use_tools else None)
                    _c2 = list((_mt2 or {}).get("tool_calls") or [])
                    _t2 = ((_mt2 or {}).get("full") or "").strip()
                    if _c2:
                        rec["retry"] = "tools"
                        return self._run_tools(rec, _c2, t_heard, t0, first_audio, text=text)
                    if _t2:
                        rec["retry"] = "text"
                        rec["path"] = "llm-retry"
                        rec["model"] = _rm
                        self._say_metric(_t2[:80])
                        if first_audio.get("t") is None:
                            first_audio["t"] = round((time.time() - t_heard) * 1000)
                        first_audio["played"] = max(first_audio.get("played", 0), 1)
                        rec["reply"] = _t2[:200]
                except Exception:
                    pass
            if (not rec.get("retry") and not self.quiet and not cancel.is_set()
                    and ctx["req"] == getattr(self, "_req_id", 0)):
                # 操作类指令模型空回复（竞速超时/报错）→ 不能说「这个问题我暂时没想好」（像没听懂），
                # 要说「卡住了，再说一遍」；而且别重复调模型（改本地话术直接播）
                if fastcore.match(text) is None and _user_wants_action(text):
                    _bt = "刚才卡了一下，没能动手，你再说一遍我来做。"
                else:
                    _bt = wk.get("budget_text", "这个问题我暂时没想好。")
                self._say_metric(_bt)
                first_audio["played"] = max(first_audio["played"], 1)
            rec["t_first_audio"] = first_audio["t"] if first_audio["played"] else None
            rec["sentences_played"] = first_audio["played"] or None
            rec["t_first_sentence"] = first_audio["sent_t"]
            rec["t_actionable"] = round((time.time() - t_heard) * 1000)
            rec["t_action"] = round((time.time() - t0) * 1000)
            rec["think_spoken"] = first_audio["played"] > 0 and first_audio["sent_t"] is None
            self._metric(rec)
            self.set_state("err" if rec["aborted"] == "budget" else "listen")
            return rec

        meta = winner["meta"] or {}
        tcs_win = list(meta.get("tool_calls") or [])
        if tcs_win:
            return self._run_tools(rec, tcs_win, t_heard, t0, first_audio, text=text)
        # 兜底：模型嘴上说「我来帮你打开X/搜一下X」却没调工具 → 替它真的做掉（杜绝嘴炮）
        full_txt = meta.get("full") or winner.get("full") or ""
        pa = fastcore.promise_action(full_txt) if use_tools and full_txt else None
        if pa is not None:
            try:
                rs = fastcore.run(pa)
                rec["promise_done"] = {"action": pa, "ok": rs.get("ok"), "ms": rs.get("ms")}
            except Exception as e:
                rec["promise_done"] = {"action": pa, "ok": False, "error": str(e)[:80]}
        if not winner.get("meta"):
            # 赢家还在出字（已经播了整句）：不等它结束，剩下的话线程自己会播完
            meta = {"model": next((m for m, st in zip(models, states) if st is winner), None),
                    "first_ms": winner.get("first_ms"), "aborted": None}
        rec["model"] = meta.get("model") or next((m for m, st in zip(models, states) if st is winner), None)
        rec["first_ms"] = meta.get("first_ms") or winner.get("first_ms")
        rec["path"] = "llm"
        rec["sentences_played"] = first_audio["played"]
        # 返回时模型可能还在出字（只播了第一句就返回了），reply 记已收到的全部文本
        rec["reply"] = (meta.get("full") or winner.get("full") or winner.get("buf") or "")[:200]
        try:
            import memory_store
            if rec["reply"]:
                memory_store.note_exchange(text, rec["reply"])
        except Exception:
            pass
        rec["t_first_audio"] = first_audio["t"] if first_audio["played"] else None
        rec["t_first_sentence"] = first_audio["sent_t"]
        # t_actionable = 用户拿到完整第一句的时刻（没整句则取预算到点返回时刻）
        rec["t_actionable"] = first_audio["sent_t"] if first_audio["sent_t"] is not None else round((time.time() - t_heard) * 1000)
        rec["t_action"] = round((time.time() - t0) * 1000)
        self._metric(rec)
        self.set_state("listen")
        return rec

    def _run_tools(self, rec: dict, calls: list, t_heard: float, t0: float,
                   first_audio: dict, text: str = "") -> dict:
        """执行大模型发来的工具调用（真动手），把结果回传给模型继续推理（最多 3 轮）。

        以前只做一轮：模型调一次工具就把固定句子念出来（「现在开着N个窗口。」），
        所以「打开微信后帮我看看未读消息」永远答不了。现在：
          第 1 轮执行工具 → 结果作为 tool 消息回给模型 → 模型要么再调工具、要么用人话回答。
        """
        self.set_state("act")
        lc = self.cfg["llm"]
        budget = float(lc.get("budget_s", 3.5))
        deadline = time.time() + max(budget, float(lc.get("tool_budget_s", 12.0)))
        cancel = getattr(self, "_cancel", None)
        use_skill_learn = bool(lc.get("learn_skills", True))
        # 工具阶段也算「忙」：麦克风来的后续句子先排队，别把模型/工具打断
        self._busy_depth = getattr(self, "_busy_depth", 0) + 1
        try:
            return self._run_tools_inner(rec, calls, t_heard, t0, first_audio, text, lc,
                                         deadline, cancel)
        finally:
            self._busy_depth = max(0, getattr(self, "_busy_depth", 1) - 1)

    def busy(self) -> bool:
        """引擎是否正在处理（LLM/工具/播报）：排队的后续文本等它忙完再合并。"""
        try:
            if getattr(self, "_busy_depth", 0) > 0:
                return True
            return bool(self.voice.busy())
        except Exception:
            return False

    def _run_tools_inner(self, rec: dict, calls: list, t_heard: float, t0: float,
                         first_audio: dict, text: str, lc: dict, deadline: float,
                         cancel) -> dict:
        """工具循环（A 修订版）：看→做→再看→…→done。

        硬约束（评审 P0）：
          - 轮数上限 max_rounds（默认 10）+ 本阶段硬超时 _TASK_MAX_S=22s（reset_task_budget 起算）；
          - 连续 2 次 look 控件清单没变化 = 卡住 → 推一把动手；推不动就收工如实说；
          - 调 done(reply=...) 立刻收工；视觉兜底（screenshot）每任务 ≤3 次（fastcore 侧限）；
          - 收尾校验：用户要操作（must_act）但只读没动 → 不播「弄好了」；发消息没 input_and_send
            成功且没 type_text+enter → 不播「发好了」（本地兜底 _finish_message_local 仅微信）。
        """
        use_skill_learn = bool(lc.get("learn_skills", True))
        try:
            fastcore.reset_task_budget(text)
        except Exception:
            pass
        # G（评审）：进工具循环先说一句「我看一下」，别让用户干等十几秒（首句出声从 15s → ~1s）
        if first_audio.get("played", 0) == 0 and not getattr(self, "quiet", False):
            try:
                self._say_metric("我看一下。")
                first_audio["t"] = round((time.time() - t_heard) * 1000)
                first_audio["played"] = 1
                rec["transition"] = "我看一下。"
            except Exception:
                pass
        msgs: list = [
            {"role": "system", "content": _system_prompt(True)},
            {"role": "user", "content": text},
            {"role": "assistant", "content": None, "tool_calls": [
                {"id": f"call_{i}", "type": "function",
                 "function": {"name": c.get("name"), "arguments": json.dumps(c.get("arguments") or {},
                                                                               ensure_ascii=False)}}
                for i, c in enumerate(calls[:3])]},
        ]
        all_results: list = []
        all_steps: list = []
        spoken_any = first_audio["played"] > 0
        pending = []
        for c in calls[:3]:
            a_ = c.get("arguments") or {}
            if isinstance(a_, str):
                try:
                    a_ = json.loads(a_)
                except Exception:
                    a_ = {}
            pending.append({"name": c.get("name"), "arguments": a_})
        round_i = 0
        final_text = ""
        done_reply = ""
        must_act = _user_wants_action(text)
        t_norm = re.sub(r"[\s，。,.!！?？、]", "", text or "")
        # B（评审）：只认「一次性、明确发消息」；「值守/只要…就/来消息就」不算（值守走 handle 的 watch 分支）
        msg_mode = guards.is_send_intent(text)
        typed = False
        typed_text = ""
        sent = False
        gate_stop = ""
        in_search = False
        acted = False
        nudged = 0
        stuck = 0
        last_look_sig = ""
        max_rounds = int(lc.get("tool_rounds", 8))
        hard_s = float(lc.get("tool_budget_s", 15.0))
        t_task = time.time()
        while pending and round_i < max_rounds:
            if time.time() - t_task >= hard_s:
                rec["time_cut"] = True
                break
            round_i += 1
            results = []
            for c in pending:
                nm = str(c.get("name") or "")
                args = c.get("arguments") or {}
                if isinstance(args, str):
                    try:
                        args = json.loads(args)
                    except Exception:
                        args = {}
                if time.time() - t_task >= hard_s:
                    rec["time_cut"] = True
                    break
                # E 发送闸门（评审最高危：误发真人不可撤回）：
                #   input_and_send 任何时候都要过闸；回车发送在 msg_mode 下也要过闸
                #   —— 本轮没明确「给谁发什么」→ 直接拦；内容是模型自己编的 → 先口头确认再发
                _gate_blk = None
                if nm == "input_and_send":
                    _gate_blk = guards.send_content_check(text, str(args.get("text") or ""))
                elif (nm == "press_key" and msg_mode and not in_search and typed
                      and str(args.get("key") or "").lower() in ("enter", "return", "回车")):
                    _gate_blk = guards.send_content_check(text, typed_text)
                if _gate_blk is not None and not _gate_blk.get("allow"):
                    if _gate_blk.get("need_confirm"):
                        _txt = str(args.get("text") or typed_text or "")
                        try:
                            _to = fastcore._send_target(text) or ""
                        except Exception:
                            _to = ""
                        self._pending_send = {"to": _to, "text": _txt, "until": time.time() + 30.0}
                        rec["send_confirm"] = {"to": _to, "text": _txt[:40],
                                               "reason": _gate_blk.get("reason")}
                        gate_stop = guards.send_confirm_text(_to, _txt)
                    else:
                        rec["send_blocked"] = _gate_blk.get("reason")
                        gate_stop = "这句我没听明白是要给谁发什么，就没发出去。"
                    results.append({"ok": False, "tool": nm, "blocked": "send_gate",
                                    "error": _gate_blk.get("reason"),
                                    "hint": "发送被闸门拦下；已口头问用户确认或如实说没发"})
                    all_steps.append({"tool": nm, "args": args})
                    break
                # 发送前硬闸：发消息任务里要按回车发送 → 先校验当前会话/输入框是不是用户说的那个人
                if (nm == "press_key" and msg_mode and not in_search and typed
                        and str(args.get("key") or "").lower() in ("enter", "return", "回车")):
                    _chk = _guard_send(text)
                    if not _chk.get("ok"):
                        r = {"ok": False, "tool": nm, "blocked": "send_target",
                             "error": _chk.get("error"),
                             "hint": "发送被拦下：当前窗口/输入框不是用户说的那个人，先 look 确认会话对了再发"}
                        if os.environ.get("VP_DEBUG"):
                            self._dbg("tool-blocked", nm, args, r)
                        results.append(r)
                        all_steps.append({"tool": nm, "args": args})
                        continue
                r = fastcore.run_tool(nm, args, self.cfg)
                results.append(r)
                all_steps.append({"tool": nm, "args": args})
                if nm not in fastcore.READ_ONLY_TOOLS:
                    acted = True
                if nm == "click" and r.get("ok"):
                    _cn = str(r.get("name") or "") + " " + str(r.get("type") or "")
                    # 点了「搜索/搜索框」= 在搜索阶段；此时输入的是会话名，不算发消息
                    if "搜索" in str(r.get("name") or ""):
                        in_search = True
                    elif "编辑" in _cn or "edit" in _cn.lower() or "输入框" in str(r.get("type") or ""):
                        # 点了真正的输入框 → 离开搜索阶段（不然之后打字/回车会被一直当搜索）
                        in_search = False
                    if "发送" in _cn and "文件" not in _cn:
                        sent = True
                if nm == "type_text" and r.get("ok") and str(args.get("text") or "").strip():
                    if not in_search:
                        typed = True
                        typed_text = str(args.get("text") or "")
                if nm == "press_key" and r.get("ok") and str(args.get("key") or "").lower() in (
                        "enter", "return", "回车"):
                    if in_search:
                        in_search = False      # 搜索回车 = 打开会话，不算发送
                    elif typed:
                        # 回车=发送：已在执行前校验过（见下方 press_key 拦截），到这说明校验通过
                        sent = True
                if nm == "input_and_send" and r.get("ok"):
                    typed = True
                    sent = True
                    in_search = False
                if nm == "done":
                    done_reply = str(args.get("reply") or r.get("reply") or "").strip()
                    acted = True
                if os.environ.get("VP_DEBUG"):
                    self._dbg("tool", nm, args, r)
            all_results.extend(results)
            for i, r in enumerate(results):
                content = fastcore.model_tool_content(r)
                msgs.append({"role": "tool", "tool_call_id": f"call_{len(all_results) - len(results) + i}",
                             "content": content})
            if gate_stop:
                break
            if done_reply or any(str(c.get("name") or "") == "done" for c in pending):
                rec["done_tool"] = True
                break
            # 卡住检测：连续 look 的控件清单一样（按 ref+名字签名）
            look_sigs = []
            for r in results:
                if r.get("tool") == "look":
                    look_sigs.append(str(r.get("count")) + "|" + str(r.get("text") or "")[:200])
            if look_sigs:
                sig = look_sigs[-1]
                stuck = stuck + 1 if sig == last_look_sig else 0
                last_look_sig = sig
            else:
                stuck = 0
            # 让模型看结果：要么再调工具，要么直接回答
            next_calls = []
            next_msg = None
            if time.time() - t_task < hard_s:
                try:
                    _full, meta2 = llm_stream(
                        self.cfg, "", lambda s: None, deadline=deadline, cancel=cancel,
                        model=lc["model"], tools=fastcore.TOOL_SCHEMA, messages=msgs)
                except Exception as e:
                    rec["tool_error"] = str(e)[:120]
                    break
                m2 = (meta2 or {})
                next_calls = list(m2.get("tool_calls") or [])
                next_msg = (m2.get("full") or "").strip()
            if next_calls:
                msgs.append({"role": "assistant", "content": None, "tool_calls": [
                    {"id": f"call_{len(all_results) + i}", "type": "function",
                     "function": {"name": c.get("name"),
                                  "arguments": json.dumps(c.get("arguments") or {}, ensure_ascii=False)}}
                    for i, c in enumerate(next_calls[:2])]})
                pending = next_calls[:2]
                continue
            # 该推哪一把
            nudge_msg = ""
            # 滚动/刷场景识别（朋友圈/视频/列表翻页）：look 读不到内容 → 直接 scroll_n
            scroll_mode = (_is_stroll_text(text) or
                           any(k in text for k in ("往下翻", "往下滑", "向上滚", "向下滚",
                                                   "翻页", "刷一刷", "刷几条", "看朋友圈")))
            look_empty = any(r.get("tool") == "look" and r.get("ok")
                             and (not r.get("count") or r.get("count") == 0
                                  or "没读到可点" in str(r.get("text") or ""))
                             for r in results)
            if scroll_mode and look_empty and nudged < 2 and not any(
                    s_["tool"] in ("scroll_n", "scroll", "screenshot") for s_ in all_steps):
                nudge_msg = _NUDGE_STROLL
            elif msg_mode and (not typed or not sent) and nudged < 2:
                if not typed:
                    nudge_msg = ("还没发出去：先 click 点清单里标着“输入框”的控件把光标放进去，"
                                 "再调 input_and_send(text=要说的那句话) 一步发送；"
                                 "只点会话不算发出去，现在把剩下的步骤做完。")
                else:
                    nudge_msg = ("字已经打进去了，但还没发出去：请立刻 press_key(key=\"enter\")"
                                 " 或 click 点清单里的“发送按钮”，把消息发出去。")
            elif must_act and not acted and nudged < 2:
                nudge_msg = ("你刚才只看了窗口，还没有真的动手。用户要的是操作，请现在调用"
                             "动作工具（click 用 ref=编号 / type_text / input_and_send / scroll_n）"
                             "把这件事做掉；已经拿到控件清单就别再看，直接点对应编号。")
            elif stuck >= 2 and nudged < 2:
                nudge_msg = ("界面没变化，别再看窗口了：直接按清单里的编号点/输入/滚动；"
                             "如果确实做不了，就调 done(reply=\"没做成，原因…\") 收工。")
            if nudge_msg and nudged < 2:
                nudged += 1
                msgs.append({"role": "user", "content": nudge_msg})
                try:
                    _full, meta3 = llm_stream(
                        self.cfg, "", lambda s: None, deadline=deadline, cancel=cancel,
                        model=lc["model"], tools=fastcore.TOOL_SCHEMA, messages=msgs)
                    m3 = meta3 or {}
                    next_calls = list(m3.get("tool_calls") or [])
                    next_msg2 = (m3.get("full") or "").strip()
                    if next_calls:
                        msgs.append({"role": "assistant", "content": None, "tool_calls": [
                            {"id": f"call_{len(all_results) + i}", "type": "function",
                             "function": {"name": c.get("name"),
                                          "arguments": json.dumps(c.get("arguments") or {}, ensure_ascii=False)}}
                            for i, c in enumerate(next_calls[:2])]})
                        pending = next_calls[:2]
                        continue
                    if next_msg2:
                        next_msg = next_msg2
                except Exception as e:
                    rec["tool_error"] = str(e)[:120]
            if next_msg:
                final_text = next_msg
            # 模型只回了文字、没调 done → 补推一次收工（让模型补一句 done 汇报）
            if not done_reply and nudged < 2:
                nudged += 1
                msgs.append({"role": "user", "content": _NUDGE_DONE})
                try:
                    _f4, meta4 = llm_stream(
                        self.cfg, "", lambda s: None, deadline=deadline, cancel=cancel,
                        model=lc["model"], tools=fastcore.TOOL_SCHEMA, messages=msgs)
                    m4 = meta4 or {}
                    c4 = list(m4.get("tool_calls") or [])
                    for c_ in c4:
                        if str(c_.get("name") or "") == "done":
                            a4 = c_.get("arguments") or {}
                            if isinstance(a4, str):
                                try:
                                    a4 = json.loads(a4)
                                except Exception:
                                    a4 = {}
                            done_reply = str(a4.get("reply") or "").strip()
                            rec["done_tool"] = True
                            break
                    if not done_reply and c4:
                        pending = c4[:2]
                        round_i -= 1  # 这次推的不额外占轮数
                        continue
                    if not done_reply and (m4.get("full") or "").strip():
                        final_text = (m4.get("full") or "").strip()
                except Exception as e:
                    rec["tool_error"] = str(e)[:120]
            break
        # 守卫结果
        rec["acted"] = acted
        rec["must_act"] = must_act
        if msg_mode:
            rec["msg_mode"] = True
            rec["typed"] = typed
            rec["sent"] = sent
        if must_act and not acted:
            rec["no_action"] = True
        if msg_mode and (not typed or not sent):
            rec["msg_incomplete"] = True
        rec["path"] = "llm-tool"
        rec["tools"] = [{"name": c.get("name"), "args": c.get("arguments"),
                         "ok": all_results[i].get("ok") if i < len(all_results) else None}
                        for i, c in enumerate(calls[:3])]
        rec["all_steps"] = [s.get("tool") for s in all_steps]
        rec["action"] = all_results
        rec["tool_rounds"] = round_i
        ok_all = all(r.get("ok") for r in all_results) if all_results else False
        # 结果汇报：done(reply) > 模型自然答复 > 本地固定短句
        rep = done_reply or final_text.strip()
        model_reply = bool(rep)
        if not rep and not gate_stop:
            rep = self._tools_reply(pending or calls[:3], all_results[-len(pending or calls[:3]):], ok_all)
        overridden = False
        if gate_stop:
            rep = gate_stop
            overridden = True
        elif must_act and not acted:
            rep = "我看了窗口，但还没动手点到——你再说一遍刚才那句，我直接点。"
            overridden = True
        elif msg_mode and (not typed or not sent):
            # 兜底：模型已点开聊天窗口但没打字/没发送 → 本地替它收尾（仅微信）
            done_local = False
            if not typed:
                st = self._finish_message_local(text)
                if st.get("ok"):
                    typed = True
                    sent = bool(st.get("sent"))
                    done_local = sent
                    rec["local_finish"] = st
            elif not sent:
                st = self._send_enter_local()
                if st.get("ok"):
                    sent = True
                    done_local = True
                    rec["local_finish"] = st
            # B（评审）：按真实原因播报，不再用一句「话还没打进去」盖住所有情况
            rep = guards.msg_reason_text(typed, sent)
            if not sent:
                overridden = True
            elif done_local:
                overridden = True
        # D 数字证据 + C 成功话术守卫（评审）：只查模型自己说的话，不查本地模板句
        if rep and not overridden and model_reply:
            try:
                _ev = json.dumps(all_results, ensure_ascii=False)
            except Exception:
                _ev = str(all_results)
            _ng = guards.numeric_guard(rep, _ev, text)
            if not _ng.get("ok"):
                rec["numeric_blocked"] = _ng.get("bad")
                rep = guards.NUM_BLOCKED
                overridden = True
            elif guards.claim_unsupported(rep, acted, ok_all):
                rec["claim_blocked"] = True
                rep = guards.CLAIM_BLOCKED
                overridden = True
        if overridden:
            rec["reply_overridden"] = True
        # 跨会话记忆：记录本轮「用户说了什么 → 最后回复」（下次上线读得到，不用重复说）
        try:
            import memory_store
            if rep:
                memory_store.note_exchange(text, rep)
        except Exception:
            pass
        # 学会这次的做法（只学不靠固定编号、真收尾的）
        # 注意：done 也算「动过手」，但纯查询（只 look/list_windows/screenshot 然后 done）
        # 学到的是带具体结果的 reply（「开着微信、朋友圈…」），下次重复会念旧答案 → 不学。
        did_act = any(s.get("tool") not in fastcore.READ_ONLY_TOOLS and s.get("tool") != "done"
                      for s in all_steps)
        learn_ok = ok_all and all_steps and acted and did_act and not self.quiet and use_skill_learn
        if learn_ok and (msg_mode and (not typed or not sent)):
            learn_ok = False
        if learn_ok and any(s.get("tool") == "click" and "ref" in (s.get("args") or {})
                            for s in all_steps):
            learn_ok = False
        if learn_ok:
            try:
                import skills_mem
                if skills_mem.learn(text, all_steps, rep) is not None:
                    rec["learned"] = True
            except Exception as e:
                rec["learn_error"] = str(e)[:80]
        now = time.time()
        rec["t_ack"] = rec.get("t_ack") or 0
        if first_audio["played"] == 0:
            first_audio["t"] = round((now - t_heard) * 1000)
            first_audio["played"] = 1
            first_audio["sent_t"] = first_audio["t"]
        if rep and not self.quiet:
            self._say_metric(rep)
        rec["reply"] = rep[:200]
        rec["t_first_audio"] = first_audio["t"] if first_audio["played"] else None
        rec["t_actionable"] = round((now - t_heard) * 1000)
        rec["t_action"] = round((time.time() - t0) * 1000)
        rec["sentences_played"] = first_audio["played"]
        self._metric(rec)
        self.set_state("listen")
        return rec

    def _finish_message_local(self, text: str) -> dict:
        """模型已经点开聊天窗口、却不肯打字/发送时的本地兜底：找输入框→写入→回车。

        只在「发消息」类指令、且模型已经动过手（点开了会话/窗口）时调用；
        返回 {ok, sent, input_ref, msg}。A 修订版：走 wmcp_exec（look 控件清单→点输入框→input_and_send）。"""
        msg = self._extract_msg_body(text)
        if not msg:
            return {"ok": False, "error": "没想好要说什么"}
        try:
            import wmcp_exec
            if not wmcp_exec.available():
                return {"ok": False, "error": "执行层不可用"}
        except Exception as e:
            return {"ok": False, "error": str(e)[:60]}
        chk = _guard_send(text, need_typed=True)
        if not chk.get("ok"):
            return {"ok": False, "error": chk.get("error"), "blocked": "send_target"}
        ref, win = self._find_chat_input()
        if ref is None:
            return {"ok": False, "error": "没找到聊天输入框"}
        try:
            rc = wmcp_exec.click_ref(int(ref))
            if not rc.get("ok"):
                return {"ok": False, "error": rc.get("error")}
            time.sleep(0.25)
            _tgt = fastcore._send_target(text)
            rs = wmcp_exec.input_and_send(msg, target=_tgt,
                                          allow_any=(not _tgt and fastcore._send_allowed_any()))
            if not rs.get("ok"):
                return {"ok": False, "error": rs.get("error")}
            time.sleep(0.2)
            return {"ok": True, "sent": True, "input_ref": str(ref),
                    "msg": msg[:60], "window": win}
        except Exception as e:
            return {"ok": False, "error": str(e)[:80]}

    @staticmethod
    def _send_enter_local() -> dict:
        """字已打进去、只差发送：本地按一次回车（微信/QQ 回车即发送）。"""
        try:
            import wmcp_exec
            r = wmcp_exec.press_key("enter")
            if not r.get("ok"):
                return {"ok": False, "error": r.get("error")}
            time.sleep(0.2)
            return {"ok": True, "sent": True, "how": "enter"}
        except Exception as e:
            return {"ok": False, "error": str(e)[:80]}

    # -- 发送（口头确认后）与值守微信（H：首版只提醒不自动回，绝不自动给真人发消息） --------
    def _send_now(self, to: str, msg: str) -> dict:
        """二次确认后真发：再校验一次窗口/输入框是那个人 → 点输入框 → input_and_send。"""
        try:
            import wmcp_exec
            if not wmcp_exec.available():
                return {"ok": False, "error": "执行层不可用"}
        except Exception as e:
            return {"ok": False, "error": str(e)[:80]}
        try:
            allow_any = (not to and fastcore._send_allowed_any())
            chk = wmcp_exec.check_send_target(to, allow_any=allow_any)
        except Exception as e:
            return {"ok": False, "error": str(e)[:80]}
        if not chk.get("ok"):
            return {"ok": False, "error": chk.get("error") or "窗口不对", "blocked": "send_target"}
        ref, win = self._find_chat_input()
        if ref is None:
            return {"ok": False, "error": "没找到聊天输入框"}
        try:
            wmcp_exec.click_ref(int(ref))
            time.sleep(0.25)
            rs = wmcp_exec.input_and_send(msg, target=to,
                                          allow_any=(not to and fastcore._send_allowed_any()))
            try:
                self._metric({"ts": time.strftime("%H:%M:%S"), "path": "send:confirmed",
                              "to": to, "text": str(msg)[:60], "ok": bool(rs.get("ok"))})
            except Exception:
                pass
            return rs
        except Exception as e:
            return {"ok": False, "error": str(e)[:80]}

    _WATCH_UI_WORDS = ("微信", "聊天", "通讯录", "收藏", "朋友圈", "视频号", "看一看", "搜一搜",
                       "小程序", "文件传输助手", "会话", "发送", "表情", "截图", "聊天记录", "设置")

    @staticmethod
    def _watch_items(res: dict) -> list:
        """从 look 结果里挑出「会话列表里的消息文本」（只要列表项，排除按钮/输入框/时间）。"""
        out = []
        for it in (res.get("items") or []):
            nm = str(it.get("name") or "").strip()
            tp = str(it.get("type") or "")
            if not nm or len(nm) < 2 or len(nm) > 40:
                continue
            if not any(k in tp for k in ("列表", "list", "ListItem")):
                continue
            if re.match(r"^\d{1,2}[:：]\d{2}$", nm) or re.match(r"^(昨天|星期|周)", nm):
                continue
            if any(w == nm or w in nm for w in LiveEngine._WATCH_UI_WORDS):
                continue
            out.append(nm)
        return out

    def _watch_arm(self, text: str) -> str:
        """开值守（只提醒）：抠出联系人 → 起后台线程轮询，有新消息就播报，不自动回。"""
        try:
            to = fastcore._send_target(text) or ""
        except Exception:
            to = ""
        if not to:
            _who = ""
            for rx in (
                r"(?:值守|盯着|守着|看着|关注|帮我看(?:着)?)(?:一下)?(?:微信|QQ|qq)?[，,、：:\s]*"
                r"([\u4e00-\u9fffA-Za-z0-9_]{2,6}?)(?=$|[，,。、：:\s]|发消息|来消息|回消息|发来|给你|发给|就|回|说|他|她)",
                r"([\u4e00-\u9fffA-Za-z0-9_]{2,6}?)(?:发消息|来消息|回消息|发来|给你发|给你回|回你|他回|她回)",
                r"自动回(?:复)?(?:给|一下)?([\u4e00-\u9fffA-Za-z0-9_]{2,6})",
            ):
                m = re.search(rx, text)
                if m:
                    _who = m.group(1)
                    break
            for w0 in ("只要", "一旦", "要是", "如果", "每当", "每次", "我们", "帮我", "帮忙", "请你", "请",
                       "你", "我", "在", "先"):
                if _who.startswith(w0) and len(_who) - len(w0) >= 2:
                    _who = _who[len(w0):]
            to = _who
        if to in ("微信", "消息", "一下", "点", "你", "他", "她"):
            to = ""
        cw = self.cfg.get("watch", {}) if isinstance(self.cfg, dict) else {}
        w = {"on": True, "to": to, "seen": None,
             "until": time.time() + float(cw.get("max_min", 30.0)) * 60.0,
             "interval": float(cw.get("interval_s", 10.0)), "n": 0}
        self._watch = w
        th = getattr(self, "_watch_thread", None)
        if not th or not th.is_alive():
            self._watch_thread = threading.Thread(target=self._watch_loop, daemon=True, name="vp-watch")
            self._watch_thread.start()
        who = to or "微信"
        rep = f"我盯着{who}，有新消息就告诉你。"
        self._say_metric(rep)
        return rep

    def _watch_off(self, say_text: str = "") -> None:
        w = getattr(self, "_watch", None)
        if w:
            w["on"] = False
        self._watch = None
        if say_text and not getattr(self, "quiet", False):
            self._say_metric(say_text)

    def _watch_loop(self) -> None:
        """值守线程：每 interval 秒读一次微信窗口；到期自动停。只提醒、不点击、不发送。"""
        while True:
            w = getattr(self, "_watch", None)
            if not w or not w.get("on"):
                return
            if time.time() > w.get("until", 0):
                who = w.get("to") or "微信"
                self._watch = None
                if not getattr(self, "quiet", False):
                    self._say_metric(f"时间到了，先不盯{who}了。")
                return
            if getattr(self, "quiet", False):
                return
            time.sleep(float(w.get("interval", 10.0)))
            w = getattr(self, "_watch", None)
            if not w or not w.get("on"):
                return
            try:
                self._watch_tick(w)
            except Exception:
                pass

    def _watch_tick(self, w: dict) -> None:
        """一次轮询：look 微信窗口 → 会话列表文本项和上次快照比，多出来的当新消息播报。"""
        try:
            import wmcp_exec
            if not wmcp_exec.available():
                return
            r = wmcp_exec.look("微信", 30)
        except Exception:
            return
        if not r.get("ok"):
            return
        items = self._watch_items(r)
        if w.get("seen") is None:
            w["seen"] = set(items)
            return
        seen = w["seen"]
        new = [x for x in items if x not in seen]
        for x in new:
            seen.add(x)
        to = w.get("to") or ""
        for x in new[:3]:
            w["n"] = w.get("n", 0) + 1
            msg = (f"{to}来消息了：{x}" if to else f"微信有新消息：{x}")[:44]
            if not getattr(self, "quiet", False):
                self._say_metric(msg)
            try:
                self._metric({"ts": time.strftime("%H:%M:%S"), "path": "watch:alert",
                              "to": to, "text": x[:60], "heard": msg})
            except Exception:
                pass

    @staticmethod
    def _find_chat_input() -> tuple:
        """找聊天输入框编号：用 wmcp_exec.look 现查微信/QQ 窗口的控件清单。
        返回 (ref, 窗口名) 或 (None, "")。"""
        def _pick(items):
            # Windows-MCP 控件类型是中文（编辑/Edit）；搜索框排除
            out = []
            for it in (items or []):
                t = str(it.get("type") or "").lower()
                nm = str(it.get("name") or "")
                if ("编辑" in t or "edit" in t) and "搜索" not in nm:
                    out.append(it.get("ref"))
            return out

        try:
            import wmcp_exec
            if not wmcp_exec.available():
                return None, ""
            for wname in ("微信", "QQ", "TIM"):
                r = wmcp_exec.look(wname, 30)
                if not r.get("ok"):
                    continue
                cands = _pick(r.get("items"))
                if cands:
                    return cands[-1], wname
        except Exception:
            pass
        return None, ""

    @staticmethod
    def _extract_msg_body(text: str) -> str:
        """从「给X发个消息，告诉他今天的天气如何」里取出要说的正文。
        天气类 → 真查一次天气再说（不编温度）；其它 → 取「告诉/说」后面的原话。"""
        t = (text or "").strip()
        m = re.search(r"(?:告诉|对他说|跟他说|说)[他她]?[，,\s]*(.+)$", t)
        body = (m.group(1).strip("，。.!！?？ ") if m else "")
        want_weather = any(k in t for k in ("天气", "气温", "温度", "下雨"))
        if want_weather:
            w = LiveEngine.weather_brief()
            if w:
                return w
        if body:
            if any(k in body for k in ("如何", "怎么样", "怎样")):
                return ""
            return body[:80]
        return ""

    @staticmethod
    def weather_brief(city: str = "Suzhou", timeout_s: float = 3.0) -> str:
        """查一次实时天气（wttr.in，免费无 key）→ 一句人话。失败返回空串（不编造）。"""
        try:
            import urllib.request
            url = "https://wttr.in/" + urllib.request.quote(city) + "?format=j1&lang=zh"
            req = urllib.request.Request(url, headers={"User-Agent": "curl/8"})
            d = json.loads(urllib.request.urlopen(req, timeout=timeout_s).read().decode("utf-8"))
            cur = d["current_condition"][0]
            desc = ""
            try:
                lang = cur.get("lang_zh") or cur.get("lang_zh-cn") or []
                desc = (lang[0].get("value") if lang else "") or ""
            except Exception:
                desc = ""
            if not desc:
                desc = ((cur.get("weatherDesc") or [{}])[0].get("value") or "").strip()
            temp = cur.get("temp_C") or ""
            feel = cur.get("FeelsLikeC") or ""
            day = (d.get("weather") or [{}])[0]
            lo, hi = day.get("mintempC") or "", day.get("maxtempC") or ""
            parts = ["今天苏州"]
            if desc:
                en2zh = {"Smoky haze": "有烟霾", "Haze": "有霾", "Mist": "薄雾", "Fog": "有雾",
                         "Sunny": "晴", "Clear": "晴", "Partly cloudy": "多云", "Cloudy": "阴",
                         "Overcast": "阴天", "Light rain": "小雨", "Light drizzle": "毛毛雨",
                         "Moderate rain": "中雨", "Heavy rain": "大雨", "Patchy rain possible": "局部有雨",
                         "Light snow": "小雪", "Moderate snow": "中雪", "Heavy snow": "大雪",
                         "Light sleet": "小雨夹雪", "Patchy light snow": "局部小雪"}
                parts.append(en2zh.get(desc, desc if re.search(r"[\u4e00-\u9fff]", desc) else "").strip())
            if lo and hi:
                parts.append(f"{lo}到{hi}度")
            elif temp:
                parts.append(f"{temp}度")
            if feel and temp and feel != temp:
                parts.append(f"体感{feel}度")
            return "，".join(parts) + "，出门注意保暖。"
        except Exception:
            return ""

    @staticmethod
    def _tools_reply(calls: list, results: list, ok_all: bool) -> str:
        """模型没给自然答复时的本地短句汇报。"""
        rep = ""
        for c, r in zip(calls, results):
            if not r.get("ok"):
                err = str(r.get("error") or "")
                if "没找到" in err:
                    rep = "没找到这个窗口，先打开它吧。"
                else:
                    rep = "这个没做成，等会儿再试一次吧。"
                break
            nm = c.get("name")
            if nm == "desktop_apps":
                rep = fastcore.desktop_reply(r.get("apps") or [])
            elif nm == "list_windows":
                rep = f"现在开着{len(r.get('windows') or [])}个窗口。"
            elif nm in ("read_screen", "read_window_text"):
                rep = (str(r.get("text") or "") or "没看清屏幕上的内容。")[:60]
            elif nm in ("open_app", "open_url", "settings"):
                rep = fastcore.quick_reply({"kind": nm if nm != "settings" else "settings"})
        if not rep:
            # C（评审）：没有验收证据不许说「弄好了」
            rep = guards.FALLBACK_DONE if ok_all else guards.FALLBACK_FAIL
        return rep

    # -- 自声回声过滤 --------------------------------------------------------
    def _note_spoken(self, text: str) -> None:
        """记下刚播报过的句子（供回声过滤用）。"""
        try:
            t = str(text or "").strip()
            if not t:
                return
            lst = getattr(self, "_spoken_hist", None)
            if lst is None:
                lst = []
                self._spoken_hist = lst
            lst.append((time.time(), t))
            if len(lst) > 12:
                del lst[:-12]
        except Exception:
            pass

    def _is_echo(self, text: str, window_s: float = 6.0) -> bool:
        """ASR 把喇叭里刚播报的话（或它的残片）又听回来 → 丢弃。
        实测「我在。」播完后 ASR 又听出「我在」，被当成用户指令交给模型（回「你的消息没发完」/列窗口）。"""
        try:
            t = re.sub(r"[\s，。,.!！?？、]", "", str(text or ""))
            if len(t) < 2:
                return False
            now = time.time()
            for ts, sp in reversed(getattr(self, "_spoken_hist", []) or []):
                if now - ts > window_s:
                    break
                s = re.sub(r"[\s，。,.!！?？、]", "", sp)
                if not s:
                    continue
                if t == s or t in s or (len(t) >= 3 and t[:4] in s):
                    return True
                # 前缀/后缀残片：「我在」 vs 「我在。」已在上面命中；「好的我安静」残片也兜住
                if len(s) >= 2 and (s in t or (len(t) >= 4 and s[:4] in t)):
                    return True
            return False
        except Exception:
            return False

    # 兼容旧字段
    @property
    def speaker(self):
        return self.voice


# ---------------------------------------------------------------------------
# 麦克风实时循环（VAD → ASR → 唤醒 → 处理）
# ---------------------------------------------------------------------------
class MicLoop:
    def __init__(self, eng: LiveEngine, device: int | None = None, threshold: float | None = None):
        self.eng = eng
        self.dev = device
        self.threshold = threshold if threshold is not None else float(eng.cfg["audio"]["threshold"])
        self.SR = 16000
        self.FRAME_MS = 30
        self.FRAME = self.SR * self.FRAME_MS // 1000
        self.sil_needed = int(float(eng.cfg["audio"]["silence_s"]) * 1000 / self.FRAME_MS)
        self.min_speech = float(eng.cfg["audio"]["min_speech_s"])
        self.gate_tail = float(eng.cfg["audio"]["gate_tail_s"])
        self.awake_until = 0.0
        self.gate_until = 0.0
        self.awake = False
        self._asr = None
        # 自适应门限：用最近 env_s 秒的底噪中位数×倍率兜住「环境变吵/麦克风增益变高」；
        # 用户显式给了 --threshold / 配置 threshold 时仍以它作为下限（不挤掉手动覆盖）
        self._noise_t = float(eng.cfg["audio"].get("noise_s", 2.5))
        self._noise_mult = float(eng.cfg["audio"].get("noise_mult", 3.0))
        self._lvl_hist: list[float] = []
        self._noise_floor = 0.0
        self._auto_floor = 0.0
        # 播报门控：speaking 时 gate_until 一直往后推；播报结束后至少再等 gate_tail 才听
        self._speaking = False
        self._last_busy = 0.0
        # 由外部「静音/急停」发起的静默：只有唤醒或硬件键能解除（避免主人以为还醒着）
        self._muted_by_user = False
        # 刚唤醒后的短暂窗口：这时用户紧接着说的命令即使和「我在。」播报撞在一起，
        # 也要当命令处理（否则「Hey Buddy」→「打开记事本」会被当成播放背景忽略）
        self._await_until = 0.0
        # 引擎正忙（在处理上一句 / 在等大模型）时到达的后续文本：排队，忙完合并处理
        self._pending_texts: list[str] = []
        # WebRTC VAD（可选）：配合电平门限抑制稳态噪声（风扇/空调/音乐）误判成「有人说话」。
        # 没装 webrtcvad-wheels 就静默退回纯电平判断（不影响主流程）。
        self._vad = None
        self._vad_n = 0          # 连续被 VAD 判为语音的帧数
        try:
            import webrtcvad
            self._vad = webrtcvad.Vad(int(eng.cfg["audio"].get("vad_mode", 3)))
        except Exception:
            self._vad = None
        # 引擎静音（说了「安静」/硬件急停）时回调：清掉 awake，保持两边状态一致
        eng._on_silence = self.sync_silence_from_engine

    # -- ASR 惰性加载（预热一次，之后每句 ~0.17s） ---------------------------
    def _update_noise(self, lvl: float) -> None:
        """滚动底噪：每帧记一档电平，取最近 noise_s 秒的 30% 分位（忽略说话的高电平段）。"""
        win = max(200, int(self._noise_t * 1000.0 / self.FRAME_MS))
        self._lvl_hist.append(lvl)
        if len(self._lvl_hist) > win:
            del self._lvl_hist[: len(self._lvl_hist) - win]
        if len(self._lvl_hist) >= 20:
            s = sorted(self._lvl_hist)
            self._noise_floor = s[max(0, int(len(s) * 0.30))]
            # 只有底噪确实超过配置阈值时才抬高门限；正常安静环境不抬，
            # 避免把门限抬太高反而「听不见人说话」
            if self._noise_floor > self.threshold * 0.9:
                self._auto_floor = max(self._noise_floor * self._noise_mult,
                                       self._noise_floor + 0.010)
            else:
                self._auto_floor = 0.0

    @property
    def thr(self) -> float:
        """当前生效门限 = max(配置 threshold, 自动底噪门限)。"""
        return max(self.threshold, self._auto_floor)

    def _vad_says_speech(self, x) -> bool:
        """VAD 二次确认：只有「连续 2 帧(60ms) 被 VAD 判为语音」才算真有人声。
        没有 webrtcvad 就永远返回 False（调用方会退回电平门限，不受影响）。"""
        if self._vad is None:
            return False
        try:
            import numpy as np
            pcm = (np.clip(x, -1, 1) * 32767).astype("<i2").tobytes()
            if len(pcm) != 960:
                return False
            is_sp = bool(self._vad.is_speech(pcm, self.SR))
        except Exception:
            return False
        self._vad_n = self._vad_n + 1 if is_sp else 0
        return self._vad_n >= 2

    def prewarm_asr(self) -> bool:
        """提前把 SenseVoice 模型加载+跑一遍静音：第一句不再卡 1.8 秒（实测冷启动 1782ms，热态 54ms）。
        启动时后台线程调；失败不影响主流程（asr() 里还会再惰性加载）。"""
        if self._asr is not None:
            return True
        try:
            import numpy as np
            self.asr(np.zeros(self.SR // 2, dtype="float32"))
            return self._asr is not None
        except Exception:
            return False

    def asr(self, audio):
        import numpy as np
        if self._asr is None:
            from voice_loop import get_recognizer
            self._asr = get_recognizer()
            # 预热：跑一遍静音，避免第一句卡顿
            s = self._asr.create_stream()
            s.accept_waveform(self.SR, np.zeros(self.SR // 2, dtype="float32"))
            self._asr.decode_stream(s)
        # 前后各垫 80ms 静音：VAD 切出来的头尾太干，模型会把「Hey」听成「ハい」
        audio = np.concatenate([np.zeros(self.SR * 80 // 1000, dtype="float32"), audio,
                                np.zeros(self.SR * 80 // 1000, dtype="float32")])
        try:
            s = self._asr.create_stream()
            s.accept_waveform(self.SR, audio)
            self._asr.decode_stream(s)
            return re.sub(r"<\|[^|]+\|>", "", (s.result.text or "")).strip()
        except Exception as e:      # 识别线程偶发异常不能把麦克风循环打死
            if os.environ.get("VP_DEBUG"):
                print("[asr] err:", e, flush=True)
            return ""

    def _maybe_more(self, text: str) -> bool:
        """听出「话没说完」的语气：以连接词/停顿词结尾，或句中带明显停顿词。"""
        t = (text or "").strip().rstrip("。.!！?？ ")
        if not t:
            return False
        for w in _TRAILING_OPENERS:
            if t.endswith(w):
                return True
        return False

    def _opts_from_st(self, st: dict) -> dict:
        """从麦克风帧统计里提炼本轮语境。"""
        try:
            sp_frames = int(st.get("sp_frames", 0))
            speech_s = sp_frames * self.FRAME_MS / 1000.0
            return {
                "speech_s": round(speech_s, 2),
                "had_pause": bool(st.get("sp_long", 0)),
                "end_soft": bool(st.get("end_weak", False)),
            }
        except Exception:
            return {}

    def _silence_now(self) -> None:
        """用户说「安静/不需要」→ 真正静默：停播、清队、关掉 quiet 之外还要把 awake 关掉，
        否则用户以为自己被静音了、其实还醒着（之后说的话会被 [ignored·静默] 吞掉）。"""
        self.eng.quiet = True
        self.eng._state = "mute"
        self.awake = False
        self.awake_until = 0.0
        self._muted_by_user = True

    def sync_silence_from_engine(self) -> None:
        """引擎侧（handle 的静音分支 / 硬件急停）把 quiet 置 True 后，
        麦克风循环的 awake 也要跟着关掉——两边状态必须一致。"""
        if getattr(self.eng, "quiet", False) and self.awake:
            self.awake = False
            self.awake_until = 0.0

    def _followup_until(self, now: float) -> float:
        """唤醒后的免唤醒截止时间。followup_s<=0 表示「常醒」（一次唤醒后一直听，
        只有说「安静/不需要」或按板子 FLASH 急停才退出），返回 0 当哨兵。"""
        try:
            sec = float(self.eng.cfg.get("wake", {}).get("followup_s", 0))
        except Exception:
            sec = 0.0
        return (now + sec) if sec > 0 else 0.0

    def _is_awake(self, now: float) -> bool:
        """是否处于监听态：awake 且（常醒模式 或 仍在 followup 窗口内）。"""
        if not self.awake:
            return False
        if self.eng.quiet:
            return False
        return self.awake_until == 0.0 or now < self.awake_until

    def _wake_up(self) -> None:
        """唤醒（喊 Hey Buddy / 按板子键）：解除静默 + 进入监听（常醒时一直听）。"""
        self.eng.quiet = False
        self._muted_by_user = False
        self.awake = True
        now = time.time()
        self.awake_until = self._followup_until(now)
        self._await_until = now + float(self.eng.cfg["wake"].get("await_cmd_s", 4.0))
        self.eng.set_state("listen")

    def process_text(self, text: str, t_heard: float, during_play: bool = False,
                     opts: dict | None = None) -> bool:
        """处理一句识别文本；返回是否被当作命令处理了。"""
        text = text.strip("。.，,!！?？ ")
        if len(text) < 2:
            return False
        if during_play:
            # 播放中只认「打断词」「唤醒词」，以及「刚唤醒后紧接着说的命令」——
            # 后者常和「我在。」的播报撞在一起，如直接丢掉就表现为「说了没反应」。
            if is_interrupt(text):
                # 自声回声：喇叭里刚播的句子被麦克风听回去（含「休息/不用了/暂停」等词）→ 绝不当成用户打断
                try:
                    if self.eng._is_echo(text, window_s=12.0):
                        print(f"[ignored·打断回声] {text}", flush=True)
                        return False
                except Exception:
                    pass
                self.eng.stop_speaking()          # 先停，后面再说“好的，我安静”
                self._silence_now()
                try:
                    _a = fastcore.match(text)
                except Exception:
                    _a = None
                _kind = (_a or {}).get("kind") or ""
                _say = (fastcore.ACK.get("offline") if _kind == "offline"
                        else self.eng.cfg["wake"]["silent_text"])
                self.eng.say(_say)
                print(f"[interrupt] {text}", flush=True)
                # 打断路径原来不写 metrics，出了「说完一句就哑了」在日志里查不到原因
                try:
                    self.eng._metric({"ts": time.strftime("%H:%M:%S"), "text": text,
                                      "path": "interrupt:" + (_kind or "mute"), "during_play": True})
                except Exception:
                    pass
                return True
            now_a = time.time()
            if self.awake and now_a < self._await_until and text.strip():
                self._await_until = 0.0
                self.eng.stop_speaking()          # 别让「我在。」继续盖住用户
                self.awake_until = self._followup_until(now_a)
                print(f"[heard·唤醒即令] {text}", flush=True)
                self.eng.handle(text, t_heard=t_heard, opts=dict(opts or {}))
                return True
            woken, _ = find_wake(text)
            if woken:
                # 播报过程中喊唤醒词：先闭嘴，再进入聆听（之前这里只清 during_play 不唤醒，
                # 等于用户喊了 Hey Buddy 却被无视）
                self.eng.stop_speaking()
                self._wake_up()
                print(f"[wake·播放中] {text}", flush=True)
                self.eng.say(self.eng.cfg["wake"]["wake_reply"])
                return True
            self.during_play = False
            return False
        woken, rest = find_wake(text)
        now = time.time()
        opts = dict(opts or {})
        opts["maybe_more"] = self._maybe_more(text)
        if woken:
            self._wake_up()
            print(f"[wake] {text}", flush=True)
            self.eng.say(self.eng.cfg["wake"]["wake_reply"])
            rest = _strip_wake_prefixes(rest)
            if rest and len(rest) >= 2:
                self.eng.handle(rest, t_heard=t_heard, opts=opts)
            return True
        # 静默/急停期间：只有唤醒词能解除（上面已处理），其余一律不听
        if self.eng.quiet:
            print(f"[ignored·静默] {text}", flush=True)
            return False
        if self._is_awake(now):
            # 自声回声：ASR 把刚播报的话又听回来（「我在」「好的我安静」…）→ 别当指令
            try:
                if self.eng._is_echo(text):
                    print(f"[ignored·自声回声] {text}", flush=True)
                    return False
            except Exception:
                pass
            # ASR 把一句长命令切成两段时会连着来（「你看一下我桌面上」+「桌面上有」）：
            # 上一句还在处理（模型/工具/播报）时，新文本先排队，忙完再接着处理。
            if getattr(self.eng, "busy", None) and self.eng.busy():
                self._pending_texts.append(text)
                print(f"[queued·正在忙] {text}", flush=True)
                return True
            self.awake_until = self._followup_until(now)
            print(f"[heard] {text}", flush=True)
            self.eng.handle(text, t_heard=t_heard, opts=opts)
            return True
        # 未唤醒：不再冷冰冰一句「ignored」；告诉用户「我听见了，但得先叫醒我」。
        # 同一句重复只提示第一次（避免 10 分钟后还满屏刷）；ESP 板子闪一下提示「听见了但没醒」。
        _now = time.time()
        _last = getattr(self, "_unwake_note_t", 0.0)
        if _now - _last > 8.0:
            self._unwake_note_t = _now
            print(f"[没唤醒·听见了] {text} —— 先喊一声「Hey Buddy」（或按板子 FLASH 键）再说话", flush=True)
        else:
            print(f"[ignored·未唤醒] {text}", flush=True)
        try:
            self.eng.flash_unwake()
        except Exception:
            pass
        return False

    def feed(self, frames: list, t_base: float | None = None) -> list[str]:
        """离线喂一批 16k float32 30ms 帧（自测用）。返回处理过的文本列表。"""
        import numpy as np
        out = []
        buf: list = []
        pre: list = []           # 语音起点前的几帧（补回 VAD 切掉的辅音开头）
        active = False
        sil = 0
        speech = 0
        for i, x in enumerate(frames):
            level = float(np.sqrt(np.mean(np.square(x))) + 1e-9)
            if not active:
                pre.append(x)
                if len(pre) > 8:
                    pre.pop(0)
                if level > self.threshold:
                    speech += 1
                    buf.append(x)
                    if speech >= 3:
                        active = True
                        sil = 0
                        buf = pre[:-3] + buf   # 带上起点前 ~90ms
                else:
                    speech = 0
                    buf.clear()
            else:
                buf.append(x)
                if level < self.threshold:
                    sil += 1
                else:
                    sil = 0
                if sil >= self.sil_needed:
                    active = False
                    speech = 0
                    audio = np.concatenate(buf)
                    buf = []
                    pre = []
                    sil = 0
                    if len(audio) / self.SR >= self.min_speech:
                        text = self.asr(audio)
                        if self.process_text(text, time.time()):
                            out.append(text)
                            time.sleep(0.5)
        return out

    def _on_audio(self, x, st: dict) -> None:
        """真实麦克风的回调逻辑（可被 replay() 注入间接测试）。"""
        import numpy as np
        if st.get("lock") is not None and not st["lock"].acquire(blocking=False):
            return  # 上一帧 ASR 还没跑完（播放打断那几条），丢帧不排队
        try:
            now = time.time()
            playing = self.eng.voice.busy()
            if playing:
                self.during_play = True
                self.gate_until = now + self.gate_tail
                thr = float(self.eng.cfg["audio"].get("interrupt_threshold", 0.02))
                if float(np.sqrt(np.mean(np.square(x))) + 1e-9) > thr:
                    st["speech"] += 1
                    st["buf"].append(x)
                    if st["speech"] >= 3:
                        st["active"] = True
                        st["sil"] = 0
                    mx = int(float(self.eng.cfg["audio"].get("interrupt_max_s", 1.6)) * 1000 / self.FRAME_MS)
                    if len(st["buf"]) > mx:
                        st["buf"] = st["buf"][-int(1.0 * 1000 / self.FRAME_MS):]
                else:
                    if st["active"]:
                        st["sil"] += 1
                        st["buf"].append(x)
                        if st["sil"] >= 5:
                            st["active"] = False
                            st["speech"] = 0
                            st["sil"] = 0
                            audio = np.concatenate(st["buf"])
                            st["buf"] = []
                            if len(audio) / self.SR >= 0.12:
                                text = self.asr(audio)
                                if self.process_text(text, time.time() - 0.17, during_play=True):
                                    self.during_play = False
                return
            if now < self.gate_until:
                # 播报刚结束的冷却期：清掉残余缓冲，绝不把播报尾音当用户说话
                if st["active"]:
                    st["active"] = False
                    st["buf"] = []
                    st["speech"] = 0
                    st["sil"] = 0
                return
            self.during_play = False
            lvl = float(np.sqrt(np.mean(np.square(x))) + 1e-9)
            if not st["active"]:
                # 只在不说话时更新底噪，说话的高电平不会把门限抬上去
                self._update_noise(lvl)
            thr = self.thr
            if not st["active"]:
                # 电平过线之后再用 VAD 确认一次，挡住稳态噪声（装了 webrtcvad 才生效）
                if lvl > thr and (self._vad is None or self._vad_says_speech(x)):
                    st["speech"] += 1
                    st["buf"].append(x)
                    if st["speech"] >= 3:
                        st["active"] = True
                        st["sil"] = 0
                        st["sp_frames"] = 0
                        st["sp_long"] = 0
                        st["end_lvl"] = 0.0
                else:
                    st["speech"] = 0
                    if st["buf"]:
                        st["buf"].clear()
            else:
                st["buf"].append(x)
                st["sp_frames"] = int(st.get("sp_frames", 0)) + 1
                if lvl < thr:
                    st["sil"] += 1
                else:
                    st["sil"] = 0
                    st["end_lvl"] = lvl
                # 说了一半的停顿（≥0.3s 又接着说）：说明用户在想词，不是说完了
                if 0.30 * 1000 / self.FRAME_MS <= st["sil"] < self.sil_needed:
                    st["sp_long"] = 1
                # 兜底：背景音乐/持续噪声导致一直「没安静」时，最多 20 秒也强制收句去识别，
                # 不能永远卡在 active 上（卡住就表现为「说什么都没反应」）
                hard_cut = int(float(self.eng.cfg["audio"].get("max_utt_s", 20.0)) * 1000 / self.FRAME_MS)
                if st["sil"] >= self.sil_needed or st["sp_frames"] >= hard_cut:
                    st["active"] = False
                    st["speech"] = 0
                    audio = np.concatenate(st["buf"])
                    st["buf"] = []
                    st["sil"] = 0
                    if len(audio) / self.SR >= self.min_speech:
                        text = self.asr(audio)
                        t_heard = time.time()
                        opts = self._opts_from_st(st)
                        opts["end_soft"] = float(st.get("end_lvl", 0.0)) < thr * 2.2
                        if self.process_text(text, t_heard - 0.17, opts=opts):
                            self.gate_until = time.time() + self.gate_tail
        except Exception as e:
            if os.environ.get("VP_DEBUG"):
                print("[mic] on_audio err:", e, flush=True)
        finally:
            try:
                if st.get("lock") is not None:
                    st["lock"].release()
            except Exception:
                pass

    def replay(self, wavs: list[str], realtime: bool = True) -> None:
        """自动化替身（评审要求）：按真实时间节奏把 wav 当麦喂进 _on_audio。
        不依赖物理麦克风就能验证：播放中打断、播完门控、静默、唤醒。"""
        import wave
        import numpy as np
        st = {"buf": [], "active": False, "sil": 0, "speech": 0,
              "lock": threading.Lock()}
        for w in wavs:
            with wave.open(w, "rb") as f:
                rate, n = f.getframerate(), f.getnchannels()
                raw = f.readframes(f.getnframes())
            x = np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32768.0
            if n > 1:
                x = x.reshape(-1, n).mean(axis=1)
            if rate != self.SR:
                n2 = int(len(x) * self.SR / rate)
                x = np.interp(np.linspace(0, len(x) - 1, n2), np.arange(len(x)), x).astype("float32")
            print(f"--- replay {Path(w).name} ({len(x) / self.SR:.2f}s, playing={self.eng.voice.busy()}) ---", flush=True)
            for i in range(0, len(x), self.FRAME):
                self._on_audio(x[i:i + self.FRAME], st)
                if realtime:
                    time.sleep(self.FRAME_MS / 1000.0)

    def run(self) -> None:
        import numpy as np
        import sounddevice as sd
        print(f"[live] 监听中（阈值 {self.threshold}，先喊 Hey Buddy）…", flush=True)
        print("[live] 提示：先喊「Hey Buddy」（嘿巴迪/黑巴迪也能听懂）；听到「我在。」后直接说要干什么。", flush=True)
        try:
            from pypinyin import lazy_pinyin as _lp  # noqa: F401
        except Exception:
            print("[live] ⚠ 缺 pypinyin：中文同音唤醒词（嘿巴迪/黑巴迪/黑8D）识别不了，只认 Hey Buddy。"
                  "请跑 pip install pypinyin", flush=True)
        # 后台预热 ASR：不等第一句话才加载模型（实测首句 ASR 冷启动 1.8s → 热态 50ms）
        warm = threading.Thread(target=self.prewarm_asr, daemon=True, name="vp-asr-warm")
        warm.start()
        warm.join(timeout=8.0)   # 等预热完再播「准备好了」：播完即可用，不再首句慢 1.8s
        self.eng.say("语音助手准备好了，喊我 Hey Buddy。")
        self.during_play = False
        st = {"buf": [], "active": False, "sil": 0, "speech": 0,
              "lock": threading.Lock()}

        def callback(indata, _frames, _time, _status):
            self._on_audio(indata[:, 0].astype(np.float32).copy(), st)

        with sd.InputStream(samplerate=self.SR, channels=1, dtype="float32",
                            blocksize=self.FRAME, device=self.dev, callback=callback):
            try:
                while True:
                    if self.eng.take_hw_wake():
                        was_muted = bool(self.eng.quiet) or self.eng._state == "mute"
                        self._wake_up()
                        self._await_until = 0.0        # 硬件键只开监听窗口，不抢 4 秒内的命令
                        if was_muted:
                            try:
                                self.eng.say(self.eng.cfg["wake"]["wake_reply"])
                            except Exception:
                                pass
                        print("[hw] 唤醒键：进入监听窗口", flush=True)
                    # 忙时排队的后续文本（ASR 把一句切成两段）：合并成一句再处理
                    pend = getattr(self, "_pending_texts", None) or []
                    if pend and not (getattr(self.eng, "busy", None) and self.eng.busy()):
                        merged = "，".join(pend).strip("，。 ")
                        pend.clear()
                        if merged and len(merged) >= 2 and not self.eng.quiet:
                            print(f"[queued→合并] {merged}", flush=True)
                            self.process_text(merged, time.time(), opts={})
                    time.sleep(0.1)
            except KeyboardInterrupt:
                print("\n[live] 停止")


# 播放中的「打断词」：只认这些明确的短词，别的不处理（避免把喇叭回声/用户自己在说话当命令）
_INTERRUPT_WORDS = ("安静", "静默", "别说了", "闭嘴", "不需要", "不用了", "停下", "暂停", "取消")
# 播放中「口头下线」只认这些明确说法；不能把「休息一下/这样吧/再见/拜拜/暂停/取消」这类日常词算进来——
# 喇叭播报被麦克风听回去（自声回声）或用户随口一句「这样吧」会被误判成下线（实测：说完一句就哑了）
_OFFLINE_INTERRUPT = ("下线", "先下线", "退下", "待命", "待命吧", "待命一下", "晚安", "下班",
                      "你先休息", "去休息", "你休息吧", "休息吧", "你歇着吧", "歇着吧", "歇会吧")
_OFFLINE_INTERRUPT_NEG = ("吗", "么", "别", "不要", "不用", "不想", "不下", "继续", "回来")

# 话没说完的迹象：句末是连接词/停顿词（「我想让你…」「明天我…」）
_TRAILING_OPENERS = ("然后", "就是", "那个", "我想", "我要", "帮我", "能不能", "可不可以",
                     "还有", "另外", "因为", "但是", "不过", "所以", "如果", "比如",
                     "首先", "嗯", "呃", "就说", "或者")


def is_interrupt(text: str) -> bool:
    t = re.sub(r"[\s，。,.!！?？、]", "", (text or "").lower())
    if not t or len(t) > 12:
        return False
    # 播报中也认「你先下线/待命/晚安」类话——只认明确的，且带否定/疑问的不算
    if not any(w in t for w in _OFFLINE_INTERRUPT_NEG) and any(t == w or t.endswith(w) for w in _OFFLINE_INTERRUPT):
        return True
    if len(t) > 8:
        return False
    return any(w in t for w in _INTERRUPT_WORDS)


def bench() -> None:
    eng = LiveEngine()
    cases = ["打开记事本", "打开哔哩哔哩", "搜索人工智能", "帮我写一段自我介绍",
             "今天天气怎么样", "把音量调到50", "锁屏"]
    print("== 文本基准（每句处理耗时）==")
    for c in cases:
        r = eng.handle(c)
        print(f"{c:20s} path={str(r.get('path')):10s} t_ack={r.get('t_ack')}ms t_first_audio={r.get('t_first_audio')}ms t_actionable={r.get('t_actionable')}ms")
    import statistics
    for key in ("t_ack", "t_first_audio", "t_actionable", "t_action"):
        vals = [r.get(key) for r in eng.stats if r.get(key) is not None]
        if vals:
            vals.sort()
            p50 = statistics.median(vals)
            p95 = vals[int(len(vals) * 0.95) - 1] if len(vals) > 1 else vals[0]
            print(f"{key}: n={len(vals)} p50={p50:.0f}ms p95={p95:.0f}ms max={max(vals):.0f}ms")
    eng.stop_speaking()


def simulate(eng: LiveEngine, wavs: list[str]) -> None:
    """把 wav 当麦克风输入跑 VAD+ASR+唤醒+处理（自测）。"""
    import wave
    import numpy as np
    loop = MicLoop(eng)
    for w in wavs:
        with wave.open(w, "rb") as f:
            rate = f.getframerate()
            n = f.getnchannels()
            raw = f.readframes(f.getnframes())
        x = np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32768.0
        if n > 1:
            x = x.reshape(-1, n).mean(axis=1)
        if rate != loop.SR:
            n2 = int(len(x) * loop.SR / rate)
            x = np.interp(np.linspace(0, len(x) - 1, n2), np.arange(len(x)), x).astype("float32")
        frames = [x[i:i + loop.FRAME] for i in range(0, len(x), loop.FRAME)]
        # 尾部补足静音帧：feed() 要连续 sil_needed(0.9s) 的安静才收句，
        # 录音文件结尾常常是紧跟着的语音尾音，不补就会「一句都没识别到」（--simulate 静默失效）
        frames += [np.zeros(loop.FRAME, dtype="float32")] * (loop.sil_needed + 4)
        print(f"--- {Path(w).name} ({len(x) / loop.SR:.2f}s) ---", flush=True)
        treated = loop.feed(frames)
        if treated:
            time.sleep(0.3)
        # 等播完，模拟门控
        while eng.voice.busy():
            time.sleep(0.05)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--live", action="store_true", help="麦克风实时对话")
    ap.add_argument("--device", type=int, default=None, help="麦克风编号")
    ap.add_argument("--threshold", type=float, default=None)
    ap.add_argument("--once", metavar="TEXT", help="处理一句文本")
    ap.add_argument("--bench", action="store_true", help="内置基准")
    ap.add_argument("--simulate", nargs="+", metavar="WAV", help="用音频文件当输入自测")
    ap.add_argument("--replay", nargs="+", metavar="WAV", help="实时节奏注入 wav（验证播放中打断/门控，需真喇叭）")
    args = ap.parse_args()
    if args.bench:
        bench(); return
    eng = LiveEngine()
    if args.simulate:
        simulate(eng, args.simulate); return
    if args.replay:
        loop = MicLoop(eng)
        loop.replay(args.replay, realtime=True)
        time.sleep(1.5)
        return
    if args.once:
        r = eng.handle(args.once)
        print(json.dumps(r, ensure_ascii=False, indent=2))
        while eng.voice.busy():
            time.sleep(0.05)
        time.sleep(0.2)
        return
    if args.live:
        MicLoop(eng, device=args.device, threshold=args.threshold).run()
        return
    ap.print_help()


if __name__ == "__main__":
    main()
