#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""VoicePilot 统一音色：晓晓（Edge 神经语音）实时合成，所有播报都是同一个声音。

为什么手写协议：edge-tts 库每句新建 websocket（握手 ~700ms），实时对话等不起；
这里复用一条常驻 websocket，每句发一个 SSML 请求，首字音频 ~200-350ms 到，
soundfile（内置 mpg123）解码只要 1-5ms。

可靠性（任何异常都不抛出，调用方永远能拿到 (b"", 0) 回退 SAPI）：
  - 一句一收，直到服务端回 turn.end；超时 4.5s
  - 握手 403（时钟偏差）按 edge-tts 的方式校正后重试；断线自动重连重发 1 次
  - 连续失败 >= 2 次进入 30s 冷却，期间直接返回失败，不让调用方干等

用法：
    e = EdgeVoice().start()
    e.warmup()                      # 后台先握手（启动时调用，第一句不付握手钱）
    pcm, sr = e.synth_sync("今天天气不错。")   # 阻塞到拿到 PCM（~0.3s）
    e.close()
"""
from __future__ import annotations

import asyncio
import io
import threading
import time

DEFAULT_VOICE = "zh-CN-XiaoxiaoNeural"
DEFAULT_RATE = "+22%"
TURN_TIMEOUT_S = 4.5
OPEN_TIMEOUT_S = 4.0
COOLDOWN_S = 30.0


def _decode_mp3(data: bytes):
    try:
        import numpy as np
        import soundfile as sf
        x, sr = sf.read(io.BytesIO(data), dtype="float32")
        if x.ndim > 1:
            x = x.mean(axis=1)
        pcm = (np.clip(x, -1, 1) * 32767).astype("<i2").tobytes()
        return pcm, int(sr)
    except Exception:
        return b"", 0


def _wav_pcm(data: bytes):
    """备用解码：ffmpeg 输出的 WAV。"""
    if data[:4] == b"RIFF" and len(data) > 44:
        return data[44:], 24000
    return b"", 0


class EdgeVoice:
    def __init__(self, voice: str = DEFAULT_VOICE, rate: str = DEFAULT_RATE,
                 proxy: str | None = None):
        self.voice = voice or DEFAULT_VOICE
        self.rate = rate or DEFAULT_RATE
        self.proxy = proxy
        self._loop = None
        self._thread = None
        self._ws = None
        self._session = None
        self._fails = 0
        self._cooldown_until = 0.0
        self._last_used = 0.0
        self._ready = threading.Event()
        self._closed = False
        self.error: str | None = None

    # -- 生命周期 -------------------------------------------------------------
    def start(self, wait: bool = False) -> "EdgeVoice":
        if self._thread is None:
            self._thread = threading.Thread(target=self._run_loop, name="vp-edge", daemon=True)
            self._thread.start()
        if wait:
            self._ready.wait(timeout=3.0)
        return self

    def _run_loop(self) -> None:
        try:
            self._loop = asyncio.new_event_loop()
            asyncio.set_event_loop(self._loop)
            self._ready.set()
            self._loop.run_forever()
        except Exception as e:  # pragma: no cover
            self.error = str(e)
            self._ready.set()

    def warmup(self) -> None:
        """后台先握手 + 跑一句热身（不播），把首句握手成本提前付掉。"""
        if self._closed or self._loop is None:
            return

        def _go():
            try:
                fut = asyncio.run_coroutine_threadsafe(self._open(), self._loop)
                fut.result(timeout=OPEN_TIMEOUT_S + 1.0)
                self._last_used = time.time()
            except Exception:
                pass

        threading.Thread(target=_go, daemon=True, name="vp-edge-warm").start()

    def close(self) -> None:
        self._closed = True
        try:
            if self._loop is not None:
                fut = asyncio.run_coroutine_threadsafe(self._close(), self._loop)
                fut.result(timeout=2.0)
                self._loop.call_soon_threadsafe(self._loop.stop)
        except Exception:
            pass

    def available(self) -> bool:
        return (not self._closed and self._thread is not None
                and time.time() >= self._cooldown_until)

    # -- 对外：同步拿 PCM（由调用方的发声线程串行调用） ----------------------
    def synth_sync(self, text: str, timeout: float = TURN_TIMEOUT_S + 1.5) -> tuple[bytes, int]:
        """合成一句，返回 (16-bit PCM, 采样率)；失败返回 (b"", 0)，绝不抛异常。"""
        if not text or not text.strip():
            return b"", 0
        if not self.available() or self._loop is None:
            return b"", 0
        try:
            fut = asyncio.run_coroutine_threadsafe(self._synth(text), self._loop)
            pcm, sr = fut.result(timeout=timeout)
            if pcm:
                self._fails = 0
                self._last_used = time.time()
                return pcm, sr
        except Exception:
            pass
        self._fails += 1
        if self._fails >= 2:
            self._cooldown_until = time.time() + COOLDOWN_S
        return b"", 0

    # -- 协议 ----------------------------------------------------------------
    async def _open(self):
        if self._ws is not None and not self._ws.closed:
            return self._ws
        import aiohttp
        from edge_tts import communicate as mc, drm
        from edge_tts.constants import WSS_URL, SEC_MS_GEC_VERSION, WSS_HEADERS
        await self._close()
        url = (f"{WSS_URL}&ConnectionId={mc.connect_id()}"
               f"&Sec-MS-GEC={drm.DRM.generate_sec_ms_gec()}"
               f"&Sec-MS-GEC-Version={SEC_MS_GEC_VERSION}")
        headers = drm.DRM.headers_with_muid(WSS_HEADERS)
        self._session = aiohttp.ClientSession(
            trust_env=True,
            timeout=aiohttp.ClientTimeout(total=None, sock_connect=OPEN_TIMEOUT_S,
                                          sock_read=TURN_TIMEOUT_S))
        try:
            self._ws = await self._session.ws_connect(
                url, compress=15, proxy=self.proxy, headers=headers,
                ssl=mc.SSL_CTX, max_msg_size=0)
        except aiohttp.ClientResponseError as e:
            # 403 = Sec-MS-GEC 时钟偏差：用服务端 Date 校正后重试一次
            if e.status == 403:
                try:
                    drm.DRM.handle_client_response_error(e)
                except Exception:
                    pass
                await self._session.close()
                self._session = None
                url2 = (f"{WSS_URL}&ConnectionId={mc.connect_id()}"
                        f"&Sec-MS-GEC={drm.DRM.generate_sec_ms_gec()}"
                        f"&Sec-MS-GEC-Version={SEC_MS_GEC_VERSION}")
                self._session = aiohttp.ClientSession(
                    trust_env=True,
                    timeout=aiohttp.ClientTimeout(total=None, sock_connect=OPEN_TIMEOUT_S,
                                                  sock_read=TURN_TIMEOUT_S))
                self._ws = await self._session.ws_connect(
                    url2, compress=15, proxy=self.proxy, headers=headers,
                    ssl=mc.SSL_CTX, max_msg_size=0)
            else:
                await self._session.close()
                self._session = None
                raise
        return self._ws

    async def _close(self):
        ws, self._ws = self._ws, None
        if ws is not None:
            try:
                await ws.close()
            except Exception:
                pass
        s, self._session = self._session, None
        if s is not None:
            try:
                await s.close()
            except Exception:
                pass

    async def _one(self, ws, text: str) -> bytes:
        import aiohttp
        from edge_tts import communicate as mc
        cfg = mc.TTSConfig(self.voice, self.rate, "+0%", "+0Hz", "SentenceBoundary")
        safe = mc.escape(mc.remove_incompatible_characters(text))[:1500]
        ssml = mc.mkssml(cfg, safe)
        await ws.send_str(
            f"X-Timestamp:{mc.date_to_string()}\r\n"
            "Content-Type:application/json; charset=utf-8\r\n"
            "Path:speech.config\r\n\r\n"
            '{"context":{"synthesis":{"audio":{"metadataoptions":'
            '{"sentenceBoundaryEnabled":"true","wordBoundaryEnabled":"false"},'
            '"outputFormat":"audio-24khz-48kbitrate-mono-mp3"}}}}\r\n')
        await ws.send_str(mc.ssml_headers_plus_data(mc.connect_id(), mc.date_to_string(), ssml))
        buf = bytearray()

        async def _recv():
            while True:
                msg = await ws.receive()
                if msg.type == aiohttp.WSMsgType.TEXT:
                    if "Path:turn.end" in msg.data or "turn.end" in msg.data:
                        return
                elif msg.type == aiohttp.WSMsgType.BINARY:
                    if len(msg.data) > 2:
                        hlen = int.from_bytes(msg.data[:2], "big")
                        buf.extend(msg.data[2 + hlen:])
                else:
                    raise ConnectionError(f"ws closed type={msg.type}")

        await asyncio.wait_for(_recv(), timeout=TURN_TIMEOUT_S)
        return bytes(buf)

    async def _synth(self, text: str) -> tuple[bytes, int]:
        last: Exception | None = None
        for attempt in range(2):
            try:
                ws = await self._open()
                raw = await self._one(ws, text)
                if not raw:
                    raise RuntimeError("empty audio")
                pcm, sr = _decode_mp3(raw)
                if not pcm:
                    pcm, sr = _wav_pcm(raw)
                if not pcm:
                    raise RuntimeError("decode failed")
                return pcm, sr
            except asyncio.CancelledError:
                raise
            except Exception as e:
                last = e
                await self._close()
                await asyncio.sleep(0.05)
        raise last or RuntimeError("edge tts failed")


# ---------------------------------------------------------------------------
# 自测：python tts_edge.py ["文本1" "文本2"]
# ---------------------------------------------------------------------------
if __name__ == "__main__":
    import sys
    import audio_out
    out = audio_out.AudioOut()
    e = EdgeVoice().start(wait=True)
    e.warmup()
    time.sleep(1.2)
    texts = sys.argv[1:] or ["打开了。", "今天天气不错，适合出门走走。", "我叫小晓，是你的语音助手。"]
    for t in texts:
        t0 = time.time()
        pcm, sr = e.synth_sync(t)
        ms = (time.time() - t0) * 1000
        print(f"{'OK ' if pcm else 'FAIL'} {ms:.0f}ms  sr={sr}  {t}")
        if pcm:
            out.play_pcm(pcm, sr, 1)
            out.wait()
    e.close()
