#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""跨会话的轻量记忆（上线读一遍，不用重复说）。

存两样东西，统一放 data/memory.json（本机运行产物，不进 git）：
  facts  —— 用户明确让「记住…」的事（偏好、称呼、习惯、常说的地址等），最多 20 条；
  recent —— 最近几轮对话摘要（用户说 → 回复），最多 10 条，供唤醒后接上下文。

对外：
    load() / save()
    add_fact(text)              记一条长期事实（去重）
    note_exchange(user, reply)  记一轮对话
    summary(max_chars=500)      拼成给系统提示用的一小段话（空 = 没记忆）
    clear()                     清空
"""
from __future__ import annotations

import json
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent
STORE = ROOT / "data" / "memory.json"

MAX_FACTS = 20
MAX_RECENT = 10


def _store_path() -> Path:
    return STORE


def _empty() -> dict:
    return {"facts": [], "recent": [], "updated": ""}


def load() -> dict:
    p = _store_path()
    if not p.exists():
        return _empty()
    try:
        d = json.loads(p.read_text(encoding="utf-8"))
        if not isinstance(d, dict):
            return _empty()
        d.setdefault("facts", [])
        d.setdefault("recent", [])
        return d
    except Exception:
        return _empty()


def save(d: dict) -> None:
    p = _store_path()
    try:
        p.parent.mkdir(parents=True, exist_ok=True)
        d["updated"] = time.strftime("%Y-%m-%d %H:%M:%S")
        p.write_text(json.dumps(d, ensure_ascii=False, indent=1), encoding="utf-8")
    except Exception:
        pass


def _now() -> str:
    return time.strftime("%H:%M")


def add_fact(text: str) -> bool:
    """记一条长期事实；空/重复不记。返回是否真的新增。"""
    t = (text or "").strip(" ，。,.!！?？")
    if not t or len(t) > 120:
        return False
    d = load()
    facts = [str(x) for x in (d.get("facts") or [])]
    if t in facts:
        return False
    facts.append(t)
    d["facts"] = facts[-MAX_FACTS:]
    save(d)
    return True


def forget_fact(key: str) -> int:
    """删掉包含 key 的长期事实，返回删掉几条。"""
    k = (key or "").strip()
    if not k:
        return 0
    d = load()
    old = [str(x) for x in (d.get("facts") or [])]
    new = [x for x in old if k not in x]
    if len(new) != len(old):
        d["facts"] = new
        save(d)
    return len(old) - len(new)


def note_exchange(user: str, reply: str) -> None:
    """记一轮对话（用户说了什么、我回了什么），只留最近 MAX_RECENT 条。"""
    u = (user or "").strip()[:80]
    r = (reply or "").strip()[:80]
    if not u and not r:
        return
    d = load()
    rec = [x for x in (d.get("recent") or []) if isinstance(x, dict)]
    rec.append({"ts": _now(), "user": u, "reply": r})
    d["recent"] = rec[-MAX_RECENT:]
    save(d)


def summary(max_chars: int = 500) -> str:
    """给系统提示用的记忆摘要；没内容返回空串。"""
    d = load()
    facts = [str(x) for x in (d.get("facts") or []) if str(x).strip()]
    recent = [x for x in (d.get("recent") or []) if isinstance(x, dict)]
    lines: list[str] = []
    if facts:
        lines.append("用户让我记住的事：" + "；".join(facts))
    if recent:
        lines.append("最近聊过（按时间从旧到新）：")
        for x in recent[-6:]:
            u = str(x.get("user") or "").strip()
            r = str(x.get("reply") or "").strip()
            if u:
                lines.append(f"- 用户说「{u}」→ 我回「{r}」" if r else f"- 用户说「{u}」")
            elif r:
                lines.append(f"- 我回「{r}」")
    s = "\n".join(lines).strip()
    if len(s) > max_chars:
        s = s[:max_chars].rstrip("；;，, ") + "…"
    return s


def clear() -> None:
    save(_empty())


if __name__ == "__main__":
    print(summary() or "(无记忆)")
