#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""会自己学的动作技能（让大模型少介入的关键）。

思路：新指令（比如「打开网易云搜周杰伦」）第一次遇到时让大模型现场想、现场做；
成功后把这一串工具调用「步骤 + 参数」存下来。下次同类话（不同歌名/不同词）本地
匹配模板、把槽位换掉直接执行，不调大模型 —— 越用越快、越用越少调用。

存储：JSON 文件（默认 data/skills.json），结构：
    { "skills": [ {"id","slots","steps":[{tool,args}], "hits", "created", "last"} ] }

对外：
    load() / save()                    读写
    find(text) -> (skill, fill)        找能直接用的已学技能（本地，毫秒级）
    learn(text, steps) -> skill|None   学会一条（同一意图覆盖旧步骤，保留命中数）
    run(skill, fill, cfg) -> list       执行步骤，返回结果列表（不调模型）
    clear() / forget(text)              管理
"""
from __future__ import annotations

import json
import re
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent
STORE = ROOT / "data" / "skills.json"

# 一句话里的槽位：数字、引号里的词、以及「搜/搜索/查/播放/放/打开/输入」后面那截话
_SLOT_WORDS = ("播放", "放一下", "放", "搜一下", "搜索", "搜", "查一下", "查找", "打开", "输入", "输入文字", "发")
# 槽位词太泛，单个字容易误切；允许后面带可不填的助词
_SLOT_RE = re.compile(r"(?:搜索|搜一下|搜|播放|查一下|查找|输入文字|输入|打开)\s*(?P<v>[^\s，。,.!！?？]{2,20})")
_QUOTED = re.compile(r"[“\"'‘「『](?P<v>[^”\"'’」』]{1,30})[”\"'’」』]")

# 意图归一：去掉常见客气词
_INTENT_STRIP = re.compile(r"^(?:请|请你|帮我|帮忙|给我|麻烦|麻烦你|能不能|可不可以|可不可以|你帮我|你去|你去帮我|再|先|马上|立刻|赶紧|直接)+")
_TAIL_STRIP = re.compile(r"(?:吧|呀|啊|呢|一下|好吗|行吗|谢谢|呗|嘛|了吧|了)$")


def _norm(text: str) -> str:
    return re.sub(r"[\s，。,.!！?？、]", "", (text or "").lower())


# 归一：去掉极小的虚词差异（「的」「了」「一下」），让口语变体也能对上同一骨架
# 注意：这里只删真正无义的虚词，不删「看/搜」等实词，也不做同义替换（「看一下」≠「看下」）。
_FILLER = ("的", "了", "一下", "吧", "呀", "呢", "啊", "吗")
# 口语同义归一（只做字面变体，不做语义猜测）：「看下」=「看一下」这类
_SAME_WORD = (("看下", "看一下"), ("查下", "查一下"), ("搜下", "搜一下"), ("听下", "听一下"))


def _key(text: str) -> str:
    """匹配用键：去标点、去单字虚词、口语同义归一。语义不变，保证「同义不同字」能命中。"""
    s = _norm(text)
    for a, b in _SAME_WORD:
        s = s.replace(a, b)
    for f in _FILLER:
        s = s.replace(f, "")
    return s


def _store_path() -> Path:
    return STORE


def _empty() -> dict:
    return {"skills": []}


def load() -> dict:
    p = _store_path()
    if not p.exists():
        return _empty()
    try:
        d = json.loads(p.read_text(encoding="utf-8"))
        if not isinstance(d, dict) or not isinstance(d.get("skills"), list):
            return _empty()
        return d
    except Exception:
        return _empty()


def save(d: dict) -> None:
    p = _store_path()
    try:
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps(d, ensure_ascii=False, indent=1), encoding="utf-8")
    except Exception:
        pass


# ---------------------------------------------------------------------------
# 槽位提取 & 模板（把一句话变成「骨架 + 槽位」，便于同义/换词复用）
# ---------------------------------------------------------------------------
# 动词后「第一个词」才是槽位所在：以空格/逗号或下一动词为界
_VERB_SPLIT = re.compile(r"(?:打开|启动|运行|搜索|搜一下|搜|查一下|查找|播放|放一下|输入文字|输入|发给|发消息给)?")
# 指令里的「动作词」：出现在这些词后面的内容才当槽位（长的在前，避免「搜索」被「搜」抢）
_SLOT_VERBS = ("搜索", "搜一下", "播放", "放一下", "查一下", "查找", "输入文字", "输入", "发给", "搜", "放")
# 泛词（不是槽位，是意图的一部分）：搜「音乐/歌」只是开着搜
_GENERIC = ("歌", "音乐", "首歌", "歌曲", "视频", "东西", "一下", "这个", "那个")
# 软件名/站点名：不可替换（是骨架的一部分）
_NO_SLOT_NAMES = ("网易云音乐", "网易云", "哔哩哔哩", "b站", "bilibili", "微信", "记事本", "谷歌浏览器",
                  "浏览器", "百度", "知乎", "微博", "淘宝", "京东", "抖音", "youtube", "github", "qq")


def _extract_slots(text: str) -> tuple[str, dict]:
    """抽出可变词。返回 (骨架, {键: 值})。骨架用 {k0} 占位。

    例：「打开网易云音乐搜周杰伦的歌」
      → 骨架「打开网易云音乐搜{k0}的歌」，slots {"k0":"周杰伦"}
    「帮我打开哔哩哔哩搜索何同学」→ 骨架「帮我打开哔哩哔哩搜索{k0}」
    """
    t = (text or "").strip()
    slots: dict = {}
    # 1) 引号里的词（用户明说要搜的内容）
    for m in _QUOTED.finditer(t):
        v = m.group("v").strip()
        if v and v not in slots.values() and v not in _GENERIC:
            slots[f"k{len(slots)}"] = v
    # 2) 搜/播放/查 后面紧跟的那一小段（到空格/标点/下一个动词/「的」为止）
    taken: set[int] = set()
    for verb in _SLOT_VERBS:
        start = 0
        while True:
            i = t.find(verb, start)
            if i < 0:
                break
            if i in taken:      # 已被更长的动词（「搜索」）吃掉
                start = i + 1
                continue
            taken.update(range(i, i + len(verb)))
            rest = t[i + len(verb):].lstrip()
            # 到下一个动词、标点或「的」前停下
            cut = len(rest)
            for v2 in _SLOT_VERBS + ("的", "歌", "视频", "，", ",", "。", " "):
                j = rest.find(v2)
                if 0 <= j < cut:
                    cut = j
            v = rest[:cut].strip("，。,. ！!?？")
            # 「搜音乐」「放首歌」这种泛词不算槽位
            if not v or v in _GENERIC or len(v) < 2:
                start = i + 1
                continue
            if any(v == n or v in ("的歌", "的音乐") for n in _NO_SLOT_NAMES):
                start = i + 1
                continue
            if v not in slots.values():
                slots[f"k{len(slots)}"] = v
            start = i + 1
    # 3) 用槽位值把原句挖空成骨架（长值先替换，避免短值先吃掉）
    skel = t
    for k, v in sorted(slots.items(), key=lambda kv: -len(kv[1])):
        skel = skel.replace(v, "{%s}" % k, 1)
    return skel, slots


def _match_score(skel_skill: str, skel_text: str) -> float:
    """骨架相似度 0..1（本地，很轻）：把占位符当成通配。"""
    a = re.escape(_key(skel_skill))
    a = re.sub(r"\\\{k\d+\\\}", r"(?:.{1,20}?)", a)
    b = _key(skel_text)
    if not a or not b:
        return 0.0
    if re.fullmatch(a, b):
        return 1.0
    # 去掉占位符后比「固定字」的重合度
    fa = re.sub(r"\{k\d+\}", "", _key(skel_skill))
    fb = re.sub(r"\{k\d+\}", "", _key(skel_text))
    if not fa:
        return 0.0
    hit = sum(1 for ch in fa if ch in fb)
    return hit / len(fa) * (0.8 if len(fb) >= len(fa) else 0.6)


def find(text: str, min_score: float = 0.86):
    """找一条「能直接用」的技能：返回 (skill, fill) 或 (None, {})。

    命中要求：整句套模板能完全匹配（换词也算），或骨架相似度 >= min_score 且固定字够多。
    """
    import fastcore
    d = load()
    best = (0.0, None, {})
    for sk in d.get("skills") or []:
        skel = sk.get("skel") or ""
        if not skel:
            continue
        # A 修订版：旧技能不兼容（固定 ref 点击 / 已下线工具）→ 不命中（让它走模型重学）
        _bad = False
        for _st in sk.get("steps") or []:
            _tools = _tool_set(_st.get("tool"), _st.get("args") or {})
            if any(t in _TOOL_RETIRED or t in _VOLATILE_SKILL_TOOLS or
                   _migrate_tool(t) not in getattr(fastcore, "ALLOWED_TOOLS", ())
                   for t in _tools):
                _bad = True
                break
            _nm = _migrate_tool(_st.get("tool"))
            if _nm == "click" and (_st.get("args") or {}).get("ref") not in (None, ""):
                _bad = True
                break
        if _bad:
            continue
        # 1) 严格：骨架当正则，换掉槽位后整句要对得上
        pat = re.escape(_key(skel))
        pat = re.sub(r"\\\{k\d+\\\}", r"(.{1,20}?)", pat)
        m = re.fullmatch(pat, _key(text))
        if m:
            keys = sk.get("slot_keys") or []
            fill = {keys[i]: m.group(i + 1) for i in range(min(len(keys), len(m.groups())))}
            sc = 1.0 + len(re.sub(r"\{k\d+\}", "", skel)) * 0.01
            if sc > best[0]:
                best = (sc, sk, fill)
            continue
        # 1.5) 严格但只差「修饰词/量词」（「搜晴天」→「搜七里香」不该命中，「搜晴天」→「搜七里香」
        #      这种换词是 1) 命中的；这里只接受末尾少/多一个字以内的近义）
        #      不额外放宽，避免把不同意图的技能误用。
        # 2) 宽松：骨架相似度 + 固定字重合
        sc = _match_score(skel, text)
        if sc >= min_score and sc > best[0]:
            # 宽松命中时槽位按「教师」抽出来的槽重新填
            _, fill = _extract_slots(text)
            keys = sk.get("slot_keys") or []
            # 按位置对齐：把新句槽位值依次灌进旧键
            vals = list(fill.values())
            fill2 = {}
            for i, k in enumerate(keys):
                if i < len(vals):
                    fill2[k] = vals[i]
            if len(fill2) == len(keys) or not keys:
                best = (sc, sk, fill2)
    if best[1] is None:
        return None, {}
    best[1]["hits"] = int(best[1].get("hits", 0)) + 1
    best[1]["last"] = time.strftime("%Y-%m-%d %H:%M:%S")
    try:
        d2 = load()
        for s2 in d2.get("skills") or []:
            if s2.get("id") == best[1].get("id"):
                s2["hits"] = best[1]["hits"]
                s2["last"] = best[1]["last"]
        save(d2)
    except Exception:
        pass
    return best[1], best[2]


def _templatize(steps: list, slots: dict) -> list:
    """把步骤参数里的槽位实际值换成 {k0} 占位符（学模板用）。"""
    out = []
    for st in steps or []:
        args = dict(st.get("args") or {})
        for k, v in (slots or {}).items():
            if not v:
                continue
            ph = "{%s}" % k
            for ak, av in list(args.items()):
                if isinstance(av, str) and v in av:
                    args[ak] = av.replace(v, ph)
        out.append({"tool": st.get("tool"), "args": args})
    return out


_INTENT_WORDS = ("打开", "开一下", "启动", "运行", "搜索", "搜一下", "查一下", "查找", "看看", "看一下",
                 "输入", "写", "发给", "播放", "放一下", "下载", "点击", "点一下", "按", "关闭", "关掉",
                 "截图", "读", "列出", "设置", "调", "找", "关")


# A 修订版：旧工具名 → 新工具名（读旧技能时兼容；新学的一律用新名）
_TOOL_ALIASES = {"look_window": "look", "read_screen": "screenshot"}
# 已下线且没有等价物的旧工具：含它的技能直接不认（避免拿 look 冒充「读文字」）
_TOOL_RETIRED = ("read_window_text",)


def _migrate_tool(name: str) -> str:
    return _TOOL_ALIASES.get(str(name or ""), str(name or ""))


def _tool_set(tool: str, args: dict) -> set:
    """这个步骤实际会用到哪些工具（含参数里嵌套的旧型 steps[].tool）。"""
    out = {str(tool or "")}
    for st in (args or {}).get("steps") or []:
        if isinstance(st, dict):
            out.add(str(st.get("tool") or ""))
    return out


def _migrate_step(st: dict) -> dict:
    """把旧技能步骤迁移到新工具名（含参数里嵌套的 steps）。"""
    nm = _migrate_tool(st.get("tool"))
    args = dict(st.get("args") or {})
    sub = args.get("steps")
    if isinstance(sub, list):
        args["steps"] = [_migrate_step(x) if isinstance(x, dict) else x for x in sub]
    return {"tool": nm, "args": args}


# 旧工具行为变了/含义不可信的整个技能不认：
#   read_window_text：已下线
#   screenshot：旧型 screenshot 是「整屏截图+问答」，被学成技能后每次原样截图念旧答案；
#               新 screenshot 是视觉兜底（每任务 ≤3 次），凡是带它的技能一律不认
#   desktop_apps / search：结果会变（桌面软件、搜索结果），学成技能会念旧结果
_VOLATILE_SKILL_TOOLS = ("desktop_apps", "search", "screenshot")


def _step_ok(name: str, args: dict, cfg=None) -> dict:
    """技能里的步骤能不能在新执行层跑：
    固定 ref 的 click、已下线的 read_window_text、不在白名单的旧工具 → 不认（丢弃该技能）。"""
    nm = _migrate_tool(name)
    if nm not in getattr(fastcore, "ALLOWED_TOOLS", ()):
        return {"ok": False, "error": f"旧工具 {name} 已下线"}
    if nm == "click" and (args or {}).get("ref") not in (None, ""):
        return {"ok": False, "error": "固定 ref 的 click 不可靠"}
    return fastcore.run_tool(nm, args or {}, cfg)


def learn(text: str, steps: list, reply: str = "") -> dict | None:
    """把一次成功的「大模型步骤」学成技能。只学有实际动作的（>=1 步），
    已有同骨架（相似度 >=0.9）就更新步骤、保留 hits。

    reply: 模型当时说的那句结果（含槽位词的换成 {k0} 当模板，下次照念）。
    """
    steps = [s for s in (steps or []) if s.get("tool")]
    if not steps or not text:
        return None
    # 闲聊/问答不算「技能」：像「今天天气怎么样」这种被模型绕去搜网页读了天气，
    # 存成技能后每次都被本地重放（开浏览器 + 读屏，7 秒+），以后直接问模型更快。
    raw = text or ""
    if not any(w in raw for w in _INTENT_WORDS):
        return None
    # A 修订版：新工具名迁移（look_window→look 等），按迁移后的名字判「只读/有动作」
    steps = [_migrate_step(st) for st in steps]
    # 只读/易变型工具单独组合不算操作技能（结果会变，学了会念旧答案）
    if all(s.get("tool") in ("screenshot", "look", "list_windows", "desktop_apps", "search")
           for s in steps):
        return None
    # 带 screenshot 的技能不学（每次重新看，旧答案没意义）
    if any("screenshot" in _tool_set(s.get("tool"), s.get("args") or {}) for s in steps):
        return None
    # 含 done 的步骤不学（done(reply=...) 里的汇报是当时的原话，换场景会说错）
    steps = [st for st in steps if st.get("tool") != "done"]
    if not steps:
        return None
    # 固定编号不可复用：click(ref="19") 只是「那一次」控件清单里的编号，换布局/换窗口就点到别处
    # （实测把「打开第二个对话框」学成 click ref 19，下次照样点错）。要学就学不靠编号的步骤。
    if any(s.get("tool") == "click" and (s.get("args") or {}).get("ref") not in (None, "")
           for s in steps):
        return None
    # 兜底话术不算「做成了」：reply 是「弄好了。」这类敷衍话 → 视为没达成，不学
    if (reply or "").strip() in ("弄好了", "弄好了。", "点好了", "点好了。", "OK", "ok"):
        return None
    skel, slots = _extract_slots(text)
    keys = list(slots.keys())
    tpl_steps = _templatize(steps, slots)
    reply_tpl = (reply or "").strip()
    for k, v in (slots or {}).items():
        if v and reply_tpl and v in reply_tpl:
            reply_tpl = reply_tpl.replace(v, "{%s}" % k)
    d = load()
    for old in d.get("skills") or []:
        if old.get("skel") == skel or _match_score(old.get("skel") or "", skel) >= 0.92:
            old["steps"] = tpl_steps
            old["slot_keys"] = keys
            old["reply"] = reply_tpl
            old["last"] = time.strftime("%Y-%m-%d %H:%M:%S")
            save(d)
            return old
    sk = {
        "id": f"sk_{int(time.time() * 1000)}",
        "skel": skel,
        "slot_keys": keys,
        "steps": tpl_steps,
        "reply": reply_tpl,
        "hits": 0,
        "created": time.strftime("%Y-%m-%d %H:%M:%S"),
        "last": time.strftime("%Y-%m-%d %H:%M:%S"),
        "example": text[:60],
    }
    d.setdefault("skills", []).append(sk)
    save(d)
    return sk


def forget(skill_id: str) -> None:
    """删掉一条技能（执行失败/过时）。"""
    d = load()
    d["skills"] = [s for s in (d.get("skills") or []) if s.get("id") != skill_id]
    save(d)


def remember(skill_id: str) -> str:
    """把一条命中的技能再保存（hits+1）。"""
    d = load()
    for s in d.get("skills") or []:
        if s.get("id") == skill_id:
            s["hits"] = int(s.get("hits", 0)) + 1
            s["last"] = time.strftime("%Y-%m-%d %H:%M:%S")
    save(d)
    return skill_id


def fill_reply(skill: dict, fill: dict) -> str:
    """把技能里记的结果话换词（{k0} → 实际词）。"""
    r = (skill.get("reply") or "").strip()
    for k, v in (fill or {}).items():
        r = r.replace("{%s}" % k, str(v))
    return r


def _fill_steps(steps: list, fill: dict) -> list:
    """把槽位值替换进步骤参数（{k0} 占位 → 实际词）。"""
    out = []
    for st in steps or []:
        args = dict(st.get("args") or {})
        for k, v in (fill or {}).items():
            ph = "{%s}" % k
            for ak, av in list(args.items()):
                if isinstance(av, str) and ph in av:
                    args[ak] = av.replace(ph, str(v))
        out.append({"tool": st.get("tool"), "args": args})
    return out


def run(skill: dict, fill: dict, cfg: dict | None) -> list:
    """执行已学技能：本地步骤逐个跑（不调模型），返回结果列表。"""
    import fastcore
    res = []
    for st in _fill_steps(skill.get("steps") or [], fill):
        nm = st.get("tool")
        if not nm:
            continue
        try:
            r = fastcore.run_tool(_migrate_tool(nm), st.get("args") or {}, cfg)
        except Exception as e:
            r = {"ok": False, "tool": nm, "error": str(e)[:120]}
        res.append(r)
        if not r.get("ok"):
            break
    return res


def clear() -> None:
    save(_empty())


def count() -> int:
    return len(load().get("skills") or [])


def list_skills() -> list:
    return [{"id": s.get("id"), "name": s.get("example") or s.get("skel"), "hits": s.get("hits", 0),
             "last": s.get("last"), "steps": [st.get("tool") for st in s.get("steps") or []]}
            for s in (load().get("skills") or [])]


if __name__ == "__main__":
    import sys
    if len(sys.argv) > 1 and sys.argv[1] == "list":
        print(json.dumps(list_skills(), ensure_ascii=False, indent=1))
    elif len(sys.argv) > 1 and sys.argv[1] == "clear":
        clear()
        print("cleared")
    else:
        # 小自检
        print(json.dumps(_extract_slots("打开网易云音乐搜周杰伦的歌"), ensure_ascii=False))
