#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""VoicePilot 低延迟播放器（winmm waveOut，Windows 原生，毫秒级起播）。

为什么不用 winsound.PlaySound：整段交给系统，起播慢、不能中途停；也无法判断「还在说」。
这里：
  - 声卡句柄长期保持（构造时预热打开），第一次播放也不等设备初始化
  - 50ms 小块双缓冲喂给声卡，起播快
  - stop() 立即静音（waveOutReset），用于打断
  - busy() 判断是否还在播（麦克风门控用，避免自己听到自己）

用法：
    out = AudioOut()                 # 预热打开默认输出设备（16k 单声道）
    out.play_pcm(pcm_bytes, 16000, 1)
    out.play_wav("a.wav")
    out.stop(); out.busy(); out.wait()
"""
from __future__ import annotations

import ctypes
import sys
import threading
import time
import wave
from ctypes import wintypes
from pathlib import Path

winmm = ctypes.WinDLL("winmm")

WAVE_MAPPER = 0xFFFFFFFF
WAVE_FORMAT_PCM = 1
WHDR_DONE = 0x00000001
CALLBACK_NULL = 0


class WAVEFORMATEX(ctypes.Structure):
    _fields_ = [
        ("wFormatTag", wintypes.WORD),
        ("nChannels", wintypes.WORD),
        ("nSamplesPerSec", wintypes.DWORD),
        ("nAvgBytesPerSec", wintypes.DWORD),
        ("nBlockAlign", wintypes.WORD),
        ("wBitsPerSample", wintypes.WORD),
        ("cbSize", wintypes.WORD),
    ]


class WAVEHDR(ctypes.Structure):
    _fields_ = [
        ("lpData", ctypes.c_char_p),
        ("dwBufferLength", wintypes.DWORD),
        ("dwBytesRecorded", wintypes.DWORD),
        ("dwUser", ctypes.c_void_p),
        ("dwFlags", wintypes.DWORD),
        ("dwLoops", wintypes.DWORD),
        ("lpNext", ctypes.c_void_p),
        ("reserved", ctypes.c_void_p),
    ]


winmm.waveOutOpen.argtypes = [ctypes.POINTER(wintypes.HANDLE), wintypes.UINT,
                              ctypes.POINTER(WAVEFORMATEX), ctypes.c_void_p,
                              ctypes.c_void_p, wintypes.DWORD]
winmm.waveOutPrepareHeader.argtypes = [wintypes.HANDLE, ctypes.POINTER(WAVEHDR), wintypes.UINT]
winmm.waveOutWrite.argtypes = [wintypes.HANDLE, ctypes.POINTER(WAVEHDR), wintypes.UINT]
winmm.waveOutUnprepareHeader.argtypes = [wintypes.HANDLE, ctypes.POINTER(WAVEHDR), wintypes.UINT]
winmm.waveOutReset.argtypes = [wintypes.HANDLE]
winmm.waveOutClose.argtypes = [wintypes.HANDLE]


class AudioOut:
    def __init__(self, chunk_ms: int = 50, prewarm: bool = True):
        self.chunk_ms = chunk_ms
        self._lock = threading.Lock()
        self._h = None
        self._fmt = None          # (rate, channels)
        self._gen = 0
        self._busy = False
        self._done = threading.Event()
        self._done.set()
        if prewarm:
            try:
                with self._lock:
                    self._ensure_device(16000, 1)
            except Exception as e:
                print(f"[audio_out] 预热失败: {e}", file=sys.stderr)

    # -- 内部 -----------------------------------------------------------------
    def _ensure_device(self, rate: int, channels: int) -> None:
        if self._h is not None and self._fmt == (rate, channels):
            return
        self._close_locked()
        fmt = WAVEFORMATEX()
        fmt.wFormatTag = WAVE_FORMAT_PCM
        fmt.nChannels = channels
        fmt.nSamplesPerSec = rate
        fmt.wBitsPerSample = 16
        fmt.nBlockAlign = channels * 2
        fmt.nAvgBytesPerSec = rate * fmt.nBlockAlign
        fmt.cbSize = 0
        h = wintypes.HANDLE()
        rc = winmm.waveOutOpen(ctypes.byref(h), WAVE_MAPPER, ctypes.byref(fmt), None, None, CALLBACK_NULL)
        if rc != 0:
            raise RuntimeError(f"waveOutOpen 失败 rc={rc}")
        self._h = h
        self._fmt = (rate, channels)

    def _close_locked(self) -> None:
        if self._h is not None:
            try:
                winmm.waveOutReset(self._h)
                winmm.waveOutClose(self._h)
            except Exception:
                pass
            self._h = None
            self._fmt = None

    # -- 对外 -----------------------------------------------------------------
    def busy(self) -> bool:
        return self._busy

    def wait(self, timeout: float | None = None) -> bool:
        return self._done.wait(timeout)

    def stop(self) -> None:
        with self._lock:
            self._gen += 1
            self._busy = False
            self._done.set()
            h = self._h
        if h is not None:
            try:
                winmm.waveOutReset(h)
            except Exception:
                pass

    def play_wav(self, path: str | Path) -> None:
        with wave.open(str(path), "rb") as w:
            if w.getsampwidth() != 2:
                raise ValueError("只支持 16-bit PCM wav")
            rate, ch = w.getframerate(), w.getnchannels()
            pcm = w.readframes(w.getnframes())
        self.play_pcm(pcm, rate, ch)

    def play_pcm(self, pcm: bytes, rate: int = 16000, channels: int = 1) -> None:
        self.stop()
        with self._lock:
            self._gen += 1
            gen = self._gen
            self._busy = True
            self._done.clear()
        threading.Thread(target=self._run, args=(gen, pcm, rate, channels), daemon=True).start()

    # -- 播放线程 -------------------------------------------------------------
    def _run(self, gen: int, pcm: bytes, rate: int, channels: int) -> None:
        live: list[list] = []   # [[WAVEHDR, buf]]
        h = None
        try:
            with self._lock:
                if gen != self._gen:
                    return
                self._ensure_device(rate, channels)
                h = self._h
            step = max(160, int(rate * self.chunk_ms / 1000)) * channels * 2
            chunks = [pcm[i:i + step] for i in range(0, len(pcm), step)] or [b""]

            def submit(data: bytes) -> None:
                buf = ctypes.create_string_buffer(data, len(data))
                hdr = WAVEHDR()
                hdr.lpData = ctypes.cast(buf, ctypes.c_char_p)
                hdr.dwBufferLength = len(data)
                winmm.waveOutPrepareHeader(h, ctypes.byref(hdr), ctypes.sizeof(hdr))
                winmm.waveOutWrite(h, ctypes.byref(hdr), ctypes.sizeof(hdr))
                live.append([hdr, buf])

            idx = 0
            while len(live) < 2 and idx < len(chunks):
                submit(chunks[idx]); idx += 1
            while live:
                if gen != self._gen:
                    break
                progressed = False
                for item in list(live):
                    if item[0].dwFlags & WHDR_DONE:
                        winmm.waveOutUnprepareHeader(h, ctypes.byref(item[0]), ctypes.sizeof(item[0]))
                        live.remove(item)
                        progressed = True
                        if idx < len(chunks):
                            submit(chunks[idx]); idx += 1
                if not progressed:
                    time.sleep(0.005)
        except Exception as e:
            print(f"[audio_out] {e}", file=sys.stderr)
        finally:
            for item in live:
                try:
                    winmm.waveOutUnprepareHeader(h, ctypes.byref(item[0]), ctypes.sizeof(item[0]))
                except Exception:
                    pass
            with self._lock:
                if gen == self._gen:
                    self._busy = False
                    self._done.set()


if __name__ == "__main__":
    # 小测试：python audio_out.py tts_cache/ack.wav [--bench]
    out = AudioOut()
    for p in [a for a in sys.argv[1:] if not a.startswith("--")]:
        t0 = time.time()
        out.play_wav(p)
        out.wait()
        print(f"{p}: {round((time.time() - t0) * 1000)}ms")
