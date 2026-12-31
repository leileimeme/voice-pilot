#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""流式切句状态机测试（评审要求：每个句子最多播一次、不播残句、超时/取消/异常安全）。

不联网：用假的 SSE 响应喂 llm_stream。
"""
from __future__ import annotations

import io
import json
import sys
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import live  # noqa: E402


class FakeResp(io.BytesIO):
    status = 200

    def __init__(self, pieces):
        payload = b"".join(
            b"data: " + json.dumps({"choices": [{"delta": {"content": p}}]}).encode() + b"\n\n"
            for p in pieces) + b"data: [DONE]\n\n"
        super().__init__(payload)


class FakeConn:
    def __init__(self, pieces, delay=0.0):
        self._pieces = pieces
        self._delay = delay
        self.sock = io.BytesIO()

    def request(self, *a, **k):
        pass

    def getresponse(self):
        return FakeResp(self._pieces)

    def close(self):
        pass


def run(pieces, budget=3.0, cancel=None, delay=0.0):
    spoken = []
    orig = live.http.client.HTTPSConnection
    live.http.client.HTTPSConnection = lambda *a, **k: FakeConn(pieces, delay)
    try:
        st = {"cancel": cancel or threading.Event(), "first": False, "meta": None, "buf": ""}
        full, meta = live.llm_stream({"llm": {"model": "x", "base_url": "https://h/v1", "api_key": "k",
                                             "timeout_s": 5, "max_tokens": 60, "temperature": 0.5}},
                                     "hi", lambda s: spoken.append(s),
                                     deadline=time.time() + budget, cancel=st["cancel"],
                                     model="x", state=st)
    finally:
        live.http.client.HTTPSConnection = orig
    return spoken, full, meta


def check(name, spoken, cond, detail=""):
    print(("PASS " if cond else "FAIL ") + name + ("  " + detail if detail else ""))
    return bool(cond)


def main() -> int:
    ok = True
    # 1) 正常两整句，不重复、不残
    s, full, meta = run(["你好。", "我是助手。", "今天不错"])
    ok &= check("正常切句", s == ["你好。", "我是助手。", "今天不错"], f"spoken={s}")
    # 2) 半句被预算截断：只播完整标点句，不播残句
    orig = live.http.client.HTTPSConnection

    class Slow(FakeConn):
        def getresponse(self):
            class R(io.BytesIO):
                status = 200
                def __init__(self):
                    super().__init__(b"")
                def readline(self, *a):
                    time.sleep(0.05)
                    return ("data: " + json.dumps({"choices": [{"delta": {"content": "我认为你"}}]}) + "\n").encode()
            return R()

    live.http.client.HTTPSConnection = lambda *a, **k: Slow([])
    try:
        st = {"cancel": threading.Event(), "first": False, "meta": None, "buf": ""}
        spoken = []
        full, meta = live.llm_stream({"llm": {"model": "x", "base_url": "https://h/v1", "api_key": "k",
                                             "timeout_s": 5, "max_tokens": 60, "temperature": 0.5}},
                                     "hi", spoken.append, deadline=time.time() + 0.45,
                                     cancel=st["cancel"], model="x", state=st)
        ok &= check("预算到点不播残句", spoken == [] and meta.get("aborted") in ("budget", "timeout"),
                    f"spoken={spoken} aborted={meta.get('aborted')}")
    finally:
        live.http.client.HTTPSConnection = orig
    # 3) 取消：立刻停，之后不再播任何句
    ev = threading.Event()

    class CancelConn(FakeConn):
        def getresponse(self):
            class R(io.BytesIO):
                status = 200
                def __init__(self):
                    super().__init__(b"")
                def readline(self, *a):
                    time.sleep(0.05)
                    ev.set()  # 读到第一块前用户就取消
                    return ("data: " + json.dumps({"choices": [{"delta": {"content": "好的呀。"}}]}) + "\n").encode()
            return R()

    live.http.client.HTTPSConnection = lambda *a, **k: CancelConn([])
    try:
        st = {"cancel": ev, "first": False, "meta": None, "buf": ""}
        spoken = []
        full, meta = live.llm_stream({"llm": {"model": "x", "base_url": "https://h/v1", "api_key": "k",
                                             "timeout_s": 5, "max_tokens": 60, "temperature": 0.5}},
                                     "hi", spoken.append, deadline=time.time() + 3,
                                     cancel=ev, model="x", state=st)
        ok &= check("取消后不播", spoken == [] and meta.get("aborted") == "cancel",
                    f"spoken={spoken} aborted={meta.get('aborted')}")
    finally:
        live.http.client.HTTPSConnection = orig
    # 4) 异常：不抛出、不播半句、meta 有 error
    class Boom:
        class sock:
            @staticmethod
            def settimeout(*a):
                pass

        def __init__(self, *a, **k):
            pass

        def request(self, *a, **k):
            raise OSError("network down")

        def close(self):
            pass

    live.http.client.HTTPSConnection = Boom
    try:
        st = {"cancel": threading.Event(), "first": False, "meta": None, "buf": ""}
        spoken = []
        full, meta = live.llm_stream({"llm": {"model": "x", "base_url": "https://h/v1", "api_key": "k",
                                             "timeout_s": 5, "max_tokens": 60, "temperature": 0.5}},
                                     "hi", spoken.append, deadline=time.time() + 2,
                                     cancel=st["cancel"], model="x", state=st)
        ok &= check("异常安全", spoken == [] and bool(meta.get("error")),
                    f"spoken={spoken} err={meta.get('error')}")
    finally:
        live.http.client.HTTPSConnection = orig
    # 5) 每个句子最多播一次（重复 token 回归）
    s, full, meta = run(["好的。", "好的。", "我知道了。"])
    ok &= check("每句最多一次", len(s) == len(set(s)) and all(x.strip() for x in s), f"spoken={s}")
    print("ALL PASS" if ok else "SOME FAILED")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
