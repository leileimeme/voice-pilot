# 音色选择（真人感）

> **已定稿（2026-01-01）：用默认的 `zh-CN-XiaoxiaoNeural`（晓晓）+ 语速 `+22%`。** 24 条固定短语已按这个音色渲染好（`tts_cache/natural/`，24/24 命中，启动时全部预载）。下面的备选只留作以后想换时参考。

两套声音：

| 用途 | 引擎 | 延迟 | 说明 |
|---|---|---|---|
| 固定短语（收到/想一下/我在/打开了/下载好了…共 24 条） | **edge-tts 离线预渲染 wav**（`tts_cache/natural/`） | **0ms 起播** | 真人感强；只在改短语/换音色时联网渲染一次 |
| 动态句（大模型回复、带博主名的句子） | Windows **SAPI 中文语音**（内存合成） | ~10–20ms | 机器感略重，但快且离线 |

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

   脚本会按新的音色+语速把 24 条短语覆盖写进 `tts_cache/natural/`（文件名是文本 md5，与音色无关，覆盖即生效）。

3. 重启 `live.py --live` 即可。

> 动态句（大模型回复）目前走 SAPI。想让它也换音色，可在 Windows「设置 → 时间和语言 → 语音 → 语音包」里装其它中文语音，SAPI 会自动挑第一个中文语音。
