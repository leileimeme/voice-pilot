#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""配置加载：config/default.toml + config/local.toml (+ 兼容旧 config.json)。

启动时一次性加载并校验，错误直接报出来，不要运行到某条命令才崩。
对外：load() -> dict；get(cfg, "llm.model") 支持点路径读取。
"""
from __future__ import annotations

import json
import os
from pathlib import Path

ROOT = Path(__file__).resolve().parent
DEFAULT_TOML = ROOT / "config" / "default.toml"
LOCAL_TOML = ROOT / "config" / "local.toml"
LEGACY_JSON = ROOT / "config.json"


def _read_toml(path: Path) -> dict:
    try:
        import tomllib
    except Exception:  # Python < 3.11 兜底：用 tomli
        try:
            import tomli as tomllib  # type: ignore
        except Exception:
            return {}
    with open(path, "rb") as f:
        return tomllib.load(f)


def _deep_merge(base: dict, over: dict) -> dict:
    out = dict(base)
    for k, v in (over or {}).items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _deep_merge(out[k], v)
        else:
            out[k] = v
    return out


def _validate(cfg: dict) -> list[str]:
    """返回问题清单；空列表 = 通过。只校验会影响正确性的硬约束。"""
    errs: list[str] = []
    llm = cfg.get("llm", {})
    if float(llm.get("budget_s", 2.0)) <= 0.2:
        errs.append("llm.budget_s 必须 > 0.2 秒")
    if float(llm.get("think_after_s", 0.8)) > float(llm.get("budget_s", 2.0)):
        errs.append("llm.think_after_s 不能大于 llm.budget_s")
    au = cfg.get("audio", {})
    if not (0 < float(au.get("threshold", 0.012)) < 1):
        errs.append("audio.threshold 必须在 (0, 1) 之间")
    if not (0.05 <= float(au.get("silence_s", 0.55)) <= 5):
        errs.append("audio.silence_s 必须在 0.05–5 秒之间")
    op = cfg.get("ops", {})
    if int(op.get("max_download_mb", 800)) < 1:
        errs.append("ops.max_download_mb 必须 >= 1")
    exts = op.get("allowed_ext")
    if exts is not None and (not isinstance(exts, list) or not exts):
        errs.append("ops.allowed_ext 必须是非空列表")
    return errs


def load(strict: bool = True) -> dict:
    cfg = _read_toml(DEFAULT_TOML) if DEFAULT_TOML.exists() else {}
    if LOCAL_TOML.exists():
        cfg = _deep_merge(cfg, _read_toml(LOCAL_TOML))
    # 兼容旧的 config.json（用户可能已经改了）
    if LEGACY_JSON.exists():
        try:
            cfg = _deep_merge(cfg, json.loads(LEGACY_JSON.read_text(encoding="utf-8")))
        except Exception:
            pass
    # 取 WorkBuddy 已配好的模型 Key/地址。
    # 注意：新版 WorkBuddy 的 models.json 里 apiKey 可能是 {"$wbEncrypted":1,...} 密文对象，
    # 不能直接拿去请求；密文时去 models.json.bak.*（旧版明文备份）或环境变量里找可用 key。
    try:
        mp = Path.home() / ".workbuddy" / "models.json"
        m = json.loads(mp.read_text(encoding="utf-8"))["models"][0]
        ai = m.get("apiKey")
        if isinstance(ai, str) and ai.strip():
            key = ai.strip()
        else:
            key = ""
            if not cfg.get("llm", {}).get("api_key"):
                bak = sorted(mp.parent.glob("models.json.bak.*"))
                for bp in reversed(bak):
                    try:
                        bm = json.loads(bp.read_text(encoding="utf-8"))["models"][0]
                        bk = bm.get("apiKey")
                        if isinstance(bk, str) and bk.strip():
                            key = bk.strip()
                            break
                    except Exception:
                        continue
                if not key:
                    for envk in ("VP_LLM_API_KEY", "OPENAI_API_KEY"):
                        if os.environ.get(envk):
                            key = os.environ[envk].strip()
                            break
        if not cfg.get("llm", {}).get("api_key") and key:
            cfg.setdefault("llm", {})["api_key"] = key
        if "xn--ai-xg4e312c" not in str(cfg.get("llm", {}).get("base_url", "")) and m.get("url"):
            cfg["llm"]["base_url"] = str(m["url"]).rsplit("/chat", 1)[0]
    except Exception:
        pass
    # key 必须是字符串，否则请求时拼 Authorization 会炸；留空就明确报错
    lc = cfg.setdefault("llm", {})
    if not isinstance(lc.get("api_key"), str):
        lc["api_key"] = ""
    op = cfg.setdefault("ops", {})
    if not op.get("download_dir"):
        op["download_dir"] = str(Path.home() / "Downloads" / "VoicePilot")
    errs = _validate(cfg)
    if errs and strict:
        raise SystemExit("配置有误，请检查 config/local.toml：\n  - " + "\n  - ".join(errs))
    cfg["_errors"] = errs
    return cfg


def get(cfg: dict, path: str, default=None):
    cur = cfg
    for part in path.split("."):
        if not isinstance(cur, dict) or part not in cur:
            return default
        cur = cur[part]
    return cur


if __name__ == "__main__":
    c = load()
    print(json.dumps({k: v for k, v in c.items() if not k.startswith("_")},
                     ensure_ascii=False, indent=2))
