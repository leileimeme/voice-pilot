#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""下载安全边界自动化测试（不联网）：文件名清洗 / 防覆盖 / 大小与扩展名 / BV 号 / 文件名碰撞。"""
from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import voice_ops as vo  # noqa: E402


def check(name, cond, detail=""):
    print(("PASS " if cond else "FAIL ") + name + ("  " + detail if detail else ""))
    return bool(cond)


def main() -> int:
    ok = True
    with tempfile.TemporaryDirectory() as td:
        # 1) 文件名清洗：去掉路径分隔符/控制字符/超长
        n = vo._safe_name('a/b\\c:d*e?f"g<h>i|j\x00\x1fk  空  格' + "x" * 200, "BV1xx411c7mD")
        ok &= check("文件名清洗", not any(ch in n for ch in '\\/:*?"<>|\x00\x1f') and len(n) <= 90, repr(n))
        ok &= check("空标题回退BV号", vo._safe_name("", "BV1xx411c7mD") == "BV1xx411c7mD")
        ok &= check("纯空白标题回退", vo._safe_name("   ", "BV1xx411c7mD") == "BV1xx411c7mD")
        # 2) 防覆盖：重名自动加 _1/_2
        p1 = vo._unique_path(td, "同名", ".mp4")
        open(p1, "wb").write(b"x")
        p2 = vo._unique_path(td, "同名", ".mp4")
        ok &= check("重名不覆盖", p2 != p1 and p2.endswith("_1.mp4"), str(Path(p2).name))
        open(p2, "wb").write(b"x")
        p3 = vo._unique_path(td, "同名", ".mp4")
        ok &= check("多次重名", p3.endswith("_2.mp4"), str(Path(p3).name))
        # 3) 扩展名 / 大小限制
        bad = Path(td) / "bad.exe"
        bad.write_bytes(b"x")
        r = vo._check_file(str(bad), {"allowed_ext": (".mp4", ".mkv"), "max_download_mb": 1})
        ok &= check("非法扩展名被拒且删除", (not r["ok"]) and (not bad.exists()), str(r.get("error")))
        big = Path(td) / "big.mp4"
        big.write_bytes(b"x" * (2 * 1024 * 1024))
        r = vo._check_file(str(big), {"allowed_ext": (".mp4",), "max_download_mb": 1})
        ok &= check("超限被拒且删除", (not r["ok"]) and (not big.exists()), str(r.get("error")))
        good = Path(td) / "good.mp4"
        good.write_bytes(b"x" * 100)
        r = vo._check_file(str(good), {"allowed_ext": (".mp4",), "max_download_mb": 1})
        ok &= check("正常文件通过", r["ok"] and r["size"] == 100)
    # 4) BV 号严格校验
    for b in ["BV1xx411c7mD", "BV1Ew2uzdE9i"]:
        ok &= check(f"BV合法 {b}", bool(vo._BVID_RE.match(b)))
    for b in ["BV1", "bv1xx411c7mD", "BV../../etc", "BV1xx411c7mD&x=1", ""]:
        ok &= check(f"BV非法 {b!r}", not vo._BVID_RE.match(b))
    # 5) 下载入口拒绝非法 BV（不发请求）
    r = vo.download_video("not-a-bv")
    ok &= check("download_video 拒绝非法 BV", (not r["ok"]) and "编号" in (r.get("error") or ""), str(r))
    # 6) 确认词：防误触
    for t in ["确认", "下载吧", "嗯嗯", "OK", "好的"]:
        ok &= check(f"确认词真 {t}", vo.is_affirmative(t))
    for t in ["你好", "不用了", "好呀下载吧", "下载这个视频", "OK可以", "不要"]:
        ok &= check(f"确认词假 {t}", not vo.is_affirmative(t))
    # 7) 同句确认
    b, f = vo.strip_inline_confirm("下载何同学的最新视频，确认")
    ok &= check("同句确认", f and b == "下载何同学的最新视频", f"{b!r} {f}")
    b, f = vo.strip_inline_confirm("下载何同学的最新视频")
    ok &= check("无确认词不触发", (not f) and b == "下载何同学的最新视频")
    print("ALL PASS" if ok else "SOME FAILED")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
