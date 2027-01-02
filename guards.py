# -*- coding: utf-8 -*-
"""收尾 / 发送 / 数字 / 清洗 守卫（纯函数：不碰声卡、不碰 UI、不联网，全部可单测）。

第 6 轮评审（qwen3.7-plus / deepseek-v4.1-flash / glm-5.3 / kimi-k3.1-pro 四家共识）落地：
  B  发消息意图收窄：只有「明确发送动词」才算发消息；「值守 / 只要…就 / 来消息就」是值守意图
  C  成功话术：没有证据不许说「弄好了」/「打开了」
  D  数字证据：回复里的事实数字必须在本轮工具结果或用户原话里出现过
  E  发送闸门：本轮没明确发送意图 → 发送动作直接拦；模型自己编的内容先口头确认再发
  I  脏话清洗：送模型 / 写记忆前洗掉脏话
  H  值守触发/停止词判定
"""
from __future__ import annotations

import re

# ---------------- I 脏话 / 辱骂清洗 ----------------
_PROFANE = ("傻逼", "傻b", "傻B", "沙比", "煞笔", "傻叉", "他妈", "他妈的", "妈的", "卧槽", "我操",
            "操你", "草泥马", "cnm", "神经病", "蠢货", "滚蛋", "有毛病", "狗东西", "贱人", "去死")


def clean(text: str) -> str:
    """洗掉脏话（只删词，不改别的意思）；顺带压缩重复标点。"""
    t = str(text or "")
    for w in _PROFANE:
        t = t.replace(w, "")
    t = re.sub(r"[，,]{2,}", "，", t)
    t = re.sub(r"\s{2,}", " ", t)
    return t.strip(" ，,")


# ---------------- B 发消息意图 / H 值守意图 ----------------
_SEND_VERBS = ("发消息", "发个消息", "发条消息", "发一条消息", "发一句话", "发一句", "发一条", "发条",
               "发个", "发给", "告诉", "回复", "回消息", "回他", "回她", "回一下", "带话", "转告",
               "跟他说", "跟她说", "对他说", "对她说", "留言", "说一声", "说一句")

# 值守/持续/条件句：不是「这一句就发」，而是「以后一直盯着」
_WATCH_RE = re.compile(
    r"值守|盯着|守着|看着微信|看着点|自动回|来消息就|发消息就|发消息来|给你发|给你回|他给你|她给你|"
    r"他回你|她回你|只要|一旦|每当|每次.*就|收到.*就|就给他|就给她|就回复|就回他|就回她|一直给他|"
    r"持续|以后.*就|帮你看着|帮我看一下微信")
_WATCH_CTX = ("微信", "消息", "回", "值守", "盯", "守", "看着", "持续", "只要", "一直")


def is_watch_intent(text: str) -> bool:
    """是不是「值守微信 / 对方发消息就回」这种持续需求。"""
    t = clean(text)
    if not t:
        return False
    if not _WATCH_RE.search(t):
        return False
    return any(k in t for k in _WATCH_CTX)


_WATCH_STOP = ("停止值守", "别值守", "不用值守", "取消值守", "别盯了", "不用盯了", "不要盯了",
               "别盯着", "不用盯着", "停止盯着", "不盯了", "别看着", "不用看着", "结束值守",
               "别守了", "不用守了", "取消盯着")


def is_watch_stop(text: str) -> bool:
    t = re.sub(r"[\s，。,.!！?？、]", "", clean(text))
    if not t or len(t) > 14:
        return False
    return any(w in t for w in _WATCH_STOP)


def is_send_intent(text: str) -> bool:
    """这句话是不是「现在就把某句话发给某人」（一次性、明确）。"""
    t = clean(text).strip()
    if not t:
        return False
    if is_watch_intent(t):
        return False
    if "告诉我" in t:            # 「告诉我今天天气」是问信息，不是让我去给别人发消息
        return False
    return any(k in t for k in _SEND_VERBS)


def _norm(s: str) -> str:
    return re.sub(r"[\s，。,.!！?？、：:；;“”\"'‘’]+", "", str(s or "")).lower()


def _overlap(content: str, user: str) -> float:
    """content 里有多少比例的字出现在 user 里（衡量「内容是否来自用户原话」）。"""
    c = _norm(content)
    u = _norm(user)
    if not c:
        return 0.0
    hit = sum(1 for ch in c if ch in u)
    return hit / len(c)


def send_content_check(user_text: str, content: str, target: str = "") -> dict:
    """发送闸门（E）：能不能把 content 发出去。
    返回 {allow, need_confirm, reason}；reason ∈ no_intent / empty / short / from_user / generated / verify"""
    ut = clean(user_text).strip()
    c = clean(content).strip()
    if not is_send_intent(ut):
        return {"allow": False, "need_confirm": False, "reason": "no_intent"}
    if len(c) < 2:
        return {"allow": False, "need_confirm": False, "reason": "empty"}
    if _norm(c) and (_norm(c) in _norm(ut) or _overlap(c, ut) >= 0.6):
        if len(_norm(c)) < 4:                 # 太短的内容（容易是 ASR 碎片）先口头确认
            return {"allow": False, "need_confirm": True, "reason": "short"}
        return {"allow": True, "need_confirm": False, "reason": "from_user"}
    # 模型自己补的内容（「给许丹发条消息」没给原话）：先口头确认，确认了才发
    return {"allow": False, "need_confirm": True, "reason": "generated"}


def send_confirm_text(target: str, content: str) -> str:
    who = target or "对方"
    c = clean(content)[:18]
    return f"要给{who}发「{c}」吗？说确认我就发。"


def msg_reason_text(typed: bool, sent: bool) -> str:
    """发消息没做成的如实话术（禁止再统一播「我只点开了聊天窗口…」）。"""
    if sent:
        return "消息发出去了。"
    if not typed:
        return "还没把内容打进去，所以没发出去。"
    return "字打进去了，还没按发送，没发出去。"


# ---------------- C 成功话术守卫 ----------------
_SUCCESS_CLAIM = ("弄好了", "搞定了", "弄完了", "完成了", "做好了", "发好了", "发出去了", "发出去了",
                  "打开了", "开好了", "已经打开", "已经发", "帮你打开", "帮你发", "数好了", "全看完了")
_NEG_WORDS = ("没", "不", "失败", "没法", "打不开", "找不到", "没找到", "没法打开", "未能")

FALLBACK_DONE = "我动过手了，但没确认到底成没成，你看一眼屏幕。"
FALLBACK_FAIL = "这个没做成，等会儿再试一次吧。"
CLAIM_BLOCKED = "没确认做成，先不报成功——你看一眼屏幕。"


def claim_unsupported(rep: str, acted: bool, any_ok: bool) -> bool:
    """模型说了「弄好了/打开了/发好了」这类成功话，但本轮没有成功动手证据 → True（要拦）。"""
    r = str(rep or "")
    if not r:
        return False
    if any(k in r for k in _NEG_WORDS):
        return False
    if not any(k in r for k in _SUCCESS_CLAIM):
        return False
    return not (acted and any_ok)


# ---------------- D 数字证据守卫 ----------------
_NUM_RE = re.compile(r"\d+(?:\.\d+)?")
# 回显用户指令的数字（不是给事实报数）：前面 3 个字里有这些词就放行
_NUM_ECHO_PRE = ("调到", "调成", "设为", "设成", "设置", "音量", "百分之", "到", "第", "点", "号",
                 "分钟", "秒", "点", "折", "层", "楼")

NUM_BLOCKED = "这个数我没核实，不敢乱报。"


def numeric_guard(rep: str, evidence: str, user_text: str) -> dict:
    """回复里的事实数字必须出现在本轮工具结果或用户原话里；否则拦下（返回 ok=False, bad=[...]）。"""
    r = str(rep or "")
    ev = str(evidence or "") + " " + str(user_text or "")
    bad = []
    for m in _NUM_RE.finditer(r):
        num = m.group(0)
        if num in ev:
            continue
        pre = r[max(0, m.start() - 3):m.start()]
        if any(k in pre for k in _NUM_ECHO_PRE):
            continue
        # 4 位以上数字多半是年份/价格等事实陈述，同样要有证据；这里统一拦
        bad.append(num)
    return {"ok": not bad, "bad": bad}
