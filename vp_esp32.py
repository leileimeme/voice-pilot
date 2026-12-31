#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""VoicePilot × ESP32 可选硬件桥（串口 115200）。

设计目标（按评审 P0/P1/P2）：
  P0 急停/静音键：板子按下 → 串口发 `stop` → 主程序立刻停播 + 静默（不依赖 ASR）
  P1 状态灯：主程序把当前状态发给板子（idle/listen/think/act/mute/err），板子点灯
  P2 唤醒键：板子按下 → 串口发 `wake` → 主程序进入监听窗口

板子不在 / 驱动没装 / 端口打不开 → 静默降级，主程序照常运行（绝不阻塞启动）。

协议（纯文本行，\n 结尾，简单到 ESP32 上 20 行就能解析）：
  PC → 板子:  `S <state>\n`      state: idle|listen|think|act|mute|err
  板子 → PC:  `stop\n` | `wake\n` | `ping\n`
  PC → 板子:  `pong\n` / `ok\n`
"""
from __future__ import annotations

import threading
import time

VALID_STATES = ("idle", "listen", "think", "act", "mute", "err")


class Esp32Bridge:
    """串口桥：后台线程读板子事件，状态变化时往板子发一行。"""

    def __init__(self, cfg: dict | None = None,
                 on_stop=None, on_wake=None, on_status=None):
        c = (cfg or {}).get("esp32") or {}
        self.enabled = bool(c.get("enabled", True))
        self.port = c.get("port") or ""
        # 没配端口就自动找 CH340（VID_1A86 PID_7523）对应的 COM 口
        self.baud = int(c.get("baud", 115200))
        self.reconnect = bool(c.get("reconnect", True))
        self.on_stop = on_stop
        self.on_wake = on_wake
        self.on_status = on_status      # on_status(state: str) 回调（可选）
        self.connected = False
        self.port_name = None
        self.last_state = None
        self.board_state = None      # 板子回读的当前状态（state? 查询）
        self.board_ready = False
        self._ser = None
        self._stop = threading.Event()
        self._th = None
        self._lock = threading.Lock()
        self._last_state_ts = 0.0

    # -- 找口 -----------------------------------------------------------------
    def find_port(self) -> str | None:
        if self.port:
            return self.port
        try:
            from serial.tools import list_ports
            cands = []
            for p in list_ports.comports():
                desc = (p.description or "") + " " + (p.hwid or "")
                if "CH340" in desc.upper() or "1A86" in desc.upper() or "USB-SERIAL" in desc.upper():
                    cands.append(p.device)
            return cands[0] if cands else None
        except Exception:
            return None

    # -- 生命周期 -------------------------------------------------------------
    def start(self) -> bool:
        if not self.enabled:
            return False
        port = self.find_port()
        if not port:
            print("[esp32] 没找到 CH340 串口，跳过（不影响语音主程序）", flush=True)
            return False
        try:
            import serial  # noqa: F401
        except Exception:
            print("[esp32] 没装 pyserial（pip install pyserial），硬件功能跳过，语音不受影响", flush=True)
            return False
        self._th = threading.Thread(target=self._loop, name="vp-esp32", daemon=True)
        self._th.start()
        return True

    def _open(self, port: str):
        import serial
        s = serial.Serial(port, self.baud, timeout=0.2, write_timeout=0.5)
        # DTR/RTS 拉低避免触发 ESP32 复位（CH340 的 DTR/RTS 接 EN/IO0）
        try:
            s.dtr = False
            s.rts = False
        except Exception:
            pass
        return s

    def _loop(self) -> None:
        while not self._stop.is_set():
            port = self.find_port()
            if not port:
                self._stop.wait(2.0)
                continue
            try:
                self._ser = self._open(port)
                self.port_name = port
                self.connected = True
                print(f"[esp32] connected {port} @ {self.baud}", flush=True)
                self._send_state("idle", force=True)
            except Exception as e:
                self.connected = False
                if not self.reconnect:
                    print(f"[esp32] open {port} failed: {e}", flush=True)
                    return
                self._stop.wait(1.5)
                continue
            # 读循环
            buf = b""
            while not self._stop.is_set():
                try:
                    data = self._ser.read(64)
                except Exception:
                    break
                if not data:
                    continue
                buf += data
                while b"\n" in buf:
                    line, buf = buf.split(b"\n", 1)
                    self._handle_line(line.decode("utf-8", "ignore").strip())
            try:
                self._ser.close()
            except Exception:
                pass
            self.connected = False
            if not self.reconnect:
                return
            self._stop.wait(0.8)

    def _handle_line(self, line: str) -> None:
        if not line:
            return
        low = line.lower()
        if low.endswith("vp ready"):
            self.board_ready = True
            self.state(self.last_state or "idle", force=True)   # 板子重启后补发一次状态
            return
        if low.startswith("s "):
            self.board_state = low[2:].strip()
            return
        if low == "pong":
            return
        if low.startswith("stop") or low == "mute":
            print("[esp32] 急停键 → 停播+静默", flush=True)
            if self.on_stop:
                try:
                    self.on_stop()
                except Exception:
                    pass
            self.send("ok")
        elif low.startswith("wake"):
            print("[esp32] 唤醒键", flush=True)
            if self.on_wake:
                try:
                    self.on_wake()
                except Exception:
                    pass
            self.send("ok")
        elif low == "ping":
            self.send("pong")

    # -- 发数据 ---------------------------------------------------------------
    def send(self, line: str) -> bool:
        with self._lock:
            s = self._ser
            if not self.connected or s is None:
                return False
            try:
                s.write((line.rstrip("\n") + "\n").encode("utf-8"))
                return True
            except Exception:
                return False

    def ping(self, timeout: float = 0.6) -> bool:
        """给板子发 ping，问状态：回 pong 且 board_state 在 timeout 内刷新即视为通。"""
        self.board_state = None
        if not self.send("state?"):
            return False
        t0 = time.time()
        while time.time() - t0 < timeout:
            if self.board_state is not None:
                return True
            time.sleep(0.02)
        return False

    def state(self, name: str, force: bool = False) -> None:
        """主程序调：报告当前状态（太快重复的自动跳过，串口不刷屏）。"""
        name = name if name in VALID_STATES else "idle"
        if not force and self.last_state == name:
            return
        self.last_state = name
        self.send(f"S {name}")
        if self.on_status:
            try:
                self.on_status(name)
            except Exception:
                pass

    def _send_state(self, name: str, force: bool = False) -> None:
        self.state(name, force=force)

    def close(self) -> None:
        self._stop.set()
        try:
            if self._ser:
                self._ser.close()
        except Exception:
            pass
        self.connected = False


if __name__ == "__main__":
    # 独立自测：连板子，打印收到的事件，并每 1 秒切一个状态灯
    import sys
    b = Esp32Bridge(on_stop=lambda: print("<< stop event"), on_wake=lambda: print("<< wake event"))
    if not b.start():
        sys.exit(0)
    t0 = time.time()
    states = ["idle", "listen", "think", "act", "mute"]
    try:
        while time.time() - t0 < 12:
            time.sleep(1.5)
            b.state(states[int((time.time() - t0) / 1.5) % len(states)])
    finally:
        b.close()
