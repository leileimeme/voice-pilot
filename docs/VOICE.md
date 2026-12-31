# 音色选择（真人感）

> **已定稿（2026-01-01）：用默认的 `zh-CN-XiaoxiaoNeural`（晓晓）+ 语速 `+22%`，并且全部播报统一这个声音。**

统一后只有一个声音：

| 用途 | 引擎 | 延迟 | 说明 |
|---|---|---|---|
| 固定短语（想一下/我在/打开了/下载好了/这个问题我暂时没想好…共 27 条） | **预渲染晓晓 wav**（`tts_cache/natural/`） | **0ms 起播** | 启动时全部预载进内存 |
| 动态句（大模型回复、带博主名的句子） | **晓晓实时合成**（`tts_edge.py`，常驻 websocket） | 首字 ~0.2–0.35s；在后台合成，和上一句播放并行 | 合成过的句子缓存复用；单条合成完才播 |
| 断网 / 合成失败 | Windows **SAPI** 兜底 | ~10ms | 唯一会换声音的情况（连续失败 2 次冷却 30s 内直接走兜底），保证不哑火 |

为什么手写 websocket：edge-tts 库每句新建连接要 ~700ms 握手；常驻连接后每句只要发一个 SSML 请求，首字 0.2–0.35s，且 `soundfile` 解码入库只要 1–5ms。

配置：`config/default.toml` 的 `[voice] dynamic_engine = "edge"`（改 `sapi` 则动态句全走本地 SAPI）、`fixed_voice`、`fixed_rate`。

## 试听（6 个备选）

`tts_cache/voices_demo/` 里是同一句「好的，收到。让我想一下，请稍等。」用 6 个 Edge 音色渲染的 mp3，双击就能听：

| 文件 | 音色 | 特点 | 适合 |
|---|---|---|---|
| `zh-CN-XiaoxiaoNeural.mp3` | 晓晓（女，默认） | 温和、清晰、最稳 | 全能默认 |
| `zh-CN-XiaoyiNeural.mp3` | 晓伊（女） | 年轻活泼 | 轻松聊天 |
| `zh-CN-YunxiNeural.mp3` | 云希（男） | 年轻男声，像视频解说 | 想要「助手是男生」 |
| `zh-CN-YunyangNeural.mp3` | 云扬（男） | 播音腔、沉稳 | 正式、听起来可靠 |
| `zh-CN-YunjianNeural.mp3` | 云健（男） | 低沉有力 | 想要「贾维斯」感 |
| `zh-CN-liaoning-XiaobeiNeural.mp3` | 晓北（东北话） | 接地气、有梗 | 想笑一下/个性化 |

另外：`tts_kokoro.py` 是离线多语种 Kokoro（54 个音色，实测合成 0.5–1.3 秒/句，只适合预渲染，未启用）、Xiaoxiao +22% 的现用版本。

## 怎么换音色

1. 在 `config/local.toml`（没有就新建，参考 `config/local.toml.example`）写：

   ```toml
   [voice]
   fixed_voice = "zh-CN-YunxiNeural"
   fixed_rate = "+18%"
   ```

2. 重新渲染固定短语（需要代理，默认 `http://127.0.0.1:7890`）：

   ```bash
   set HTTPS_PROXY=http://127.0.0.1:7890
   python tts_prerender.py --force
   ```

   脚本会按新的音色+语速把 27 条短语覆盖写进 `tts_cache/natural/`（文件名是文本 md5，与音色无关，覆盖即生效）。

3. 重启 `live.py --live` 即可。

> 动态句也走晓晓（`dynamic_engine = "edge"`）；想临时退回本地 SAPI 把 `dynamic_engine` 改成 `"sapi"` 即可，不用重新渲染固定短语。
