#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""把 voicepilot_esp32.py 写进 ESP8266/ESP32 的 MicroPython（raw REPL + base64 分块）。

用法：
    python esp32/flash_firmware.py COM9              # 写到 main.py 并软复位（重启自动跑）
    python esp32/flash_firmware.py COM9 --name boot.py
    python esp32/flash_firmware.py COM9 --keep       # 写完不软复位

原理：raw REPL 里一行一条命令，用 ubinascii.a2b_base64 把文件按 1KB 一块追加写进
临时文件，再 rename 成目标名。比粘贴模式更稳（ESP8266 粘贴窗口只有 256 字节）。
前提：板子已刷好 MicroPython 固件（见 esp32/README.md）。
"""
from __future__ import annotations

import argparse
import base64
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
SRC = HERE / "voicepilot_esp32.py"
CHUNK = 128  # raw REPL 单行上限约 256 字节，base64 分块必须小于它


def _raw_repl(ser) -> None:
    ser.write(b"\r\x03\r")
    time.sleep(0.25)
    ser.read(8192)
    ser.write(b"\x01")
    t0 = time.time()
    buf = b""
    while time.time() - t0 < 3:
        buf += ser.read(64) or b""
        if b"raw REPL" in buf:
            break


def _exec(ser, code: str, timeout: float = 6.0) -> str:
    """在 raw REPL 执行一行代码，返回 stdout（出错返回 stderr）。"""
    ser.write(code.encode("utf-8"))
    ser.write(b"\x04")
    t0 = time.time()
    buf = b""
    while time.time() - t0 < timeout:
        buf += ser.read(512) or b""
        if buf.endswith(b"\x04>") or b"\x04>" in buf[1:]:
            break
    i = buf.find(b"\x04")
    if i < 0:
        return buf.decode("utf-8", "replace").strip()
    out = buf[:i].decode("utf-8", "replace")
    err = buf[i + 1:].replace(b"\x04>", b"").replace(b"\x04", b"").decode("utf-8", "replace")
    out = out.strip()
    if out.startswith("OK"):
        out = out[2:].strip()
    return out + ("\nERR: " + err.strip() if err.strip() else "")


def upload(port: str, name: str, data: bytes, soft_reset: bool = True) -> int:
    import serial
    tmp = "_vp.tmp"
    s = serial.Serial(port, 115200, timeout=0.05, write_timeout=3.0)
    try:
        _raw_repl(s)
        # 清掉旧临时文件
        _exec(s, f"import os\ntry:\n os.remove('{tmp}')\nexcept: pass\nprint('ok')\n")
        b64 = base64.b64encode(data).decode()
        parts = [b64[i:i + CHUNK] for i in range(0, len(b64), CHUNK)]
        for i, part in enumerate(parts):
            mode = "wb" if i == 0 else "ab"
            out = _exec(
                s,
                f"import ubinascii\n"
                f"f=open('{tmp}','{mode}'); n=f.write(ubinascii.a2b_base64(b'{part}')); f.close()\n"
                f"print('ok', n)\n",
                timeout=8.0)
            if "ok" not in out:
                print(f"[upload] chunk {i} FAILED: {out[:200]}", flush=True)
                return 1
        out = _exec(
            s,
            f"import os\ntry:\n os.remove('{name}')\nexcept: pass\nos.rename('{tmp}','{name}')\n"
            f"print('size', os.stat('{name}')[6])\n",
            timeout=6.0)
        print("[upload]", out.replace("\r", "").splitlines()[-1] if out else "?", flush=True)
        if soft_reset:
            _exec(s, "import machine\nmachine.reset()\n", timeout=1.0)
            print("[upload] reset sent", flush=True)
        return 0
    finally:
        s.close()


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("port", help="串口号，例如 COM9")
    ap.add_argument("--name", default="main.py", help="写到板子上的文件名（默认 main.py）")
    ap.add_argument("--src", default=str(SRC))
    ap.add_argument("--keep", action="store_true", help="写完不重启板子")
    a = ap.parse_args()
    data = Path(a.src).read_bytes()
    print(f"[upload] {Path(a.src).name} -> {a.name} ({len(data)} bytes)", flush=True)
    sys.exit(upload(a.port, a.name, data, soft_reset=not a.keep))


if __name__ == "__main__":
    main()
