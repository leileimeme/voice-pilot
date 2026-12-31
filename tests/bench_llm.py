#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""独立 LLM 延迟基准（评审：把模型耗时和本机耗时分开统计）。

对配置里的主/备模型各跑 N 次（默认 6），记录：
  ttft_ms        首个非空 token
  first_sent_ms  首个完整句（含标点或 >=12 字）
  total_ms       整段结束
  ok             是否拿到完整回复（无 error、非空）
输出 p50 / p95 / max 与「首句 <=1.8s」「整段 <=2.4s」达标率。

用法：
    python tests/bench_llm.py            # 每模型 6 次
    python tests/bench_llm.py -n 10      # 每模型 10 次
"""
from __future__ import annotations

import argparse
import json
import re
import statistics
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import http.client  # noqa: E402

PROMPTS = [
    "今天天气怎么样",
    "帮我写一段自我介绍",
    "电脑卡了怎么办",
    "给我讲个笑话",
    "晚饭吃什么好",
    "怎么快速入睡",
]
SENT_RE = re.compile(r"[。！？!?，,；;\n]")


def one(cfg: dict, model: str, text: str, budget: float = 4.0) -> dict:
    lc = cfg["llm"]
    body = {"model": model,
            "messages": [{"role": "system", "content": "你是语音助手，用大白话回答，最多两句、不超过30字。"},
                         {"role": "user", "content": text}],
            "max_tokens": lc.get("max_tokens", 60), "stream": True,
            "temperature": lc.get("temperature", 0.5)}
    if lc.get("reasoning_effort"):
        body["reasoning_effort"] = lc["reasoning_effort"]
    host = lc["base_url"].split("//", 1)[1].split("/", 1)[0]
    path = "/" + lc["base_url"].split("//", 1)[1].split("/", 1)[1] + "/chat/completions"
    t0 = time.time()
    out = {"ttft_ms": None, "first_sent_ms": None, "total_ms": None, "ok": False, "err": None, "text": ""}
    conn = http.client.HTTPSConnection(host, 443, timeout=10)
    try:
        conn.request("POST", path, json.dumps(body).encode(), {
            "Authorization": "Bearer " + lc["api_key"],
            "Content-Type": "application/json", "Accept": "text/event-stream"})
        r = conn.getresponse()
        if r.status != 200:
            out["err"] = f"HTTP {r.status}"
            return out
        buf = ""
        while time.time() - t0 < budget:
            conn.sock.settimeout(max(0.05, budget - (time.time() - t0)))
            raw = r.readline()
            if not raw:
                break
            line = raw.decode("utf-8", "ignore").strip()
            if not line.startswith("data:"):
                continue
            p = line[5:].strip()
            if p == "[DONE]":
                break
            try:
                d = (json.loads(p).get("choices") or [{}])[0].get("delta") or {}
            except Exception:
                continue
            piece = d.get("content") or ""
            if not piece:
                continue
            if out["ttft_ms"] is None:
                out["ttft_ms"] = round((time.time() - t0) * 1000)
            buf += piece
            out["text"] += piece
            if out["first_sent_ms"] is None:
                m = SENT_RE.search(buf)
                if m and m.end() >= 3:
                    out["first_sent_ms"] = round((time.time() - t0) * 1000)
        out["total_ms"] = round((time.time() - t0) * 1000)
        out["ok"] = bool(out["text"].strip())
    except Exception as e:
        out["err"] = str(e)[:80]
    finally:
        try:
            conn.close()
        except Exception:
            pass
    return out


def pct(vals: list, p: float):
    if not vals:
        return None
    v = sorted(vals)
    i = min(len(v) - 1, max(0, int(round((len(v) - 1) * p))))
    return v[i]


def main() -> None:
    import vp_config
    ap = argparse.ArgumentParser()
    ap.add_argument("-n", type=int, default=6)
    a = ap.parse_args()
    cfg = vp_config.load()
    lc = cfg["llm"]
    models = [lc["model"]] + ([lc["fallback_model"]] if lc.get("fallback_model") else [])
    summary = {}
    for m in models:
        rows = []
        for i in range(a.n):
            r = one(cfg, m, PROMPTS[i % len(PROMPTS)])
            rows.append(r)
            print(f"{m:20s} {PROMPTS[i % len(PROMPTS)]:10s} ttft={r['ttft_ms']} first_sent={r['first_sent_ms']} "
                  f"total={r['total_ms']} ok={r['ok']} {r['err'] or ''}", flush=True)
        ok = [r for r in rows if r["ok"]]
        s = {
            "n": a.n, "ok": len(ok),
            "ttft_p50": pct([r["ttft_ms"] for r in ok], .5), "ttft_p95": pct([r["ttft_ms"] for r in ok], .95),
            "first_sent_p50": pct([r["first_sent_ms"] for r in ok], .5),
            "first_sent_p95": pct([r["first_sent_ms"] for r in ok], .95),
            "total_p50": pct([r["total_ms"] for r in ok], .5), "total_p95": pct([r["total_ms"] for r in ok], .95),
            "hit_1800": round(sum(1 for r in ok if (r["first_sent_ms"] or 9999) <= 1800) / max(1, a.n), 2),
            "hit_2400": round(sum(1 for r in ok if (r["total_ms"] or 9999) <= 2400) / max(1, a.n), 2),
        }
        summary[m] = s
        print(f"== {m}: {json.dumps(s, ensure_ascii=False)}", flush=True)
    (ROOT / "logs").mkdir(exist_ok=True)
    with open(ROOT / "logs" / "bench_llm.jsonl", "a", encoding="utf-8") as f:
        f.write(json.dumps({"ts": time.strftime("%F %T"), **summary}, ensure_ascii=False) + "\n")


if __name__ == "__main__":
    main()
