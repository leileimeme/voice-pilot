# VoicePilot 第一轮架构评审 · 审阅材料

你是评审。下面是当前已经在本机（Windows 10/11，Python 3.13）跑通的「语音↔实时操控电脑」系统
VoicePilot（仓库 github.com/leileimeme/voice-pilot）的实现现状和实测数据。请指出：
1) 哪些设计会拖慢体感、或在不稳定网络下不可靠；
2) 哪些必须马上改、哪些可以不改；
3) 有没有更简单的替代方案。

## 用户目标（原话要点）
- 说话 → 即时反馈，回复不超过 2 秒；思考时加语音前缀（「让我想一下，请稍等」）。
- 行动中/完成后用大白话简短播报，不要术语。
- 说「不需要/安静」→ 立即静默。
- 喊「Hey Buddy」唤醒。
- 能流畅打开/点击电脑上各种软件；示例链路：打开哔哩哔哩 → 搜某博主 → 打开最新视频 → 下载。
- 要真人感更强的音色（可挑选）。
- 有 ESP32 开发板（CH340，驱动还没装上）可用作硬件辅助。
- 要能持续改、上传 GitHub 给别的 Windows 电脑用。
- 每天晚上自己验收 + 请便宜的 GPT 模型审核 + 按意见迭代（这个循环就是你现在参与的）。

## 当前架构（全部本地，7 个文件）
| 文件 | 职责 | 关键实测数字 |
|---|---|---|
| `asr/voice_loop.py` | sherpa-onnx SenseVoiceSmall int8 本地 ASR | 加载 1.47s；暖机后 5.6s 音频转写 0.17s |
| `live.py` | 主循环：MicLoop(VAD 30ms 帧/阈值 0.012/静音 0.55s) → ASR → 唤醒 → LiveEngine.handle | 见下基准 |
| `fastcore.py` | 本地快路径：开应用/开网页/搜一下/设置/音量(pycaw)/锁屏/记事本听写 | 匹配+执行 6–80ms |
| `voice_ops.py` | 多步操作：B 站搜博主→最新视频→下载（公开 API，requests 先拿 buvid Cookie 躲 412；搜不到空间接口就退到搜索接口按时间排序） | 最新视频 1.1–1.4s；下载 5.3s（官方 html5 直链 5.9MB）；yt-dlp 需 ffmpeg（正下） |
| `voice_core.py` | 统一喇叭：固定短语播预渲染 wav（0ms），动态句走 SAPI 内存合成 | 预渲染 0–1ms；SAPI 合成 5–21ms |
| `tts_fast.py` | SAPI 内存流合成（每次新建 SpMemoryStream，否则串音） | 5–16ms |
| `audio_out.py` | winmm waveOut 低延迟播放，50ms 双 buffer，可打断、可查 busy | 起播 <5ms；1.8s wav 比 winsound 准 1s |
| `tts_prerender.py` | edge-tts（zh-CN-XiaoxiaoNeural +8%）提前渲染 24 条固定短语到 `tts_cache/natural/`（md5 索引） | 在线首块 2.1s → 只离线用 |
| `tts_kokoro.py` | Kokoro 多语言离线 TTS（sherpa-onnx），54 个 speaker，sid=50 中文可懂 | 加载 2.4s；合成 0.5–1.3s/句（慢，未启用） |

## 关键决策
1. **本地快路径优先**（借 Freedive 的确定性路由）：高频指令不进大模型。
2. **立即回声**：识别出文字就先说「好的，收到」（预渲染 wav，~7ms）；模型 0.6s 还没出字就补「让我想一下，请稍等」。
3. **流式**：`stream=True` + `reasoning_effort:"none"`（关深度思考；默认开思考链会让首字 2.4s 且 content 为空）。
4. **唤醒词宽松匹配**：ASR 会把 Hey Buddy 听成「嘿y buddy / ハいバディ / heybody / Hey, bud」等，先压成紧凑串再正则，实测 20 用例全过。
5. **门控**：喇叭在播时麦克风丢帧 + 播完再等 0.2s，避免自听。
6. **静默**：说安静/别说了/不需要 → `quiet=True`，此后唤醒词之外全部忽略。
7. **屏幕操作**：不走截图识图，直接公开 API + Win32（webbrowser/Popen/pycaw）。

## 实测基准（live.py --bench / --simulate）
- 音频：`--simulate 01_wake…05_bili` → `[wake] Heyバdy` → `[heard] 打开记事本` → `[heard] 今天天气怎么样` → `[heard] 安静` → 05 被 `[ignored·静默]` 正确忽略。
- 快路径 t_ack（识别完→首字音频入队）：**8–70ms**；LLM 路径 t_ack **8–12ms**（预渲染 wav）。
- LLM 路径 t_actionable（完整回复结束）：**1567 / 1839 / 2365ms**（最后一次波动 >2s）。
- 模型 TTFT（reasoning_effort none，5 句常识问答）：`glm-5.3-flash` p50 983ms / max 1012ms（最快最稳）；`deepseek-v4.1-flash` p50 1340ms / max 2167ms（当前默认）；`kimi-k3.1-pro` 1711ms。直连 `xn--ai-xg4e312c.com:443` 稳定，走本地 7890 代理不稳。
- 连接复用：http.client keep-alive 隔次报 ResponseNotReady → 每次新建 TLS 连接（建连 70–105ms）。

## 待评审问题
1. LLM 路径偶尔 >2s（网络波动），要不要加「1.8s 硬预算：到点没说就把已到的半句先播」？还是直接换 `glm-5.3-flash`？
2. 整体架构要不要把「快路径 + ops 路由」做成可配置规则文件（JSON/YAML），还是继续写 Python？
3. 真人感音色：预渲染固定短语用 edge-tts（在线免费但仅离线渲染）还是 Kokoro 离线（0.5–1.3s/句，慢到只能预渲染）？动态回复用什么音色？
4. 麦克风门控：现在丢弃播放期间的帧，用户在这期间插话会丢。要不要改成「播放中仍监听但只抓唤醒词」？
5. ESP32（CH340）能带来的最大价值是什么：物理唤醒键/急停键？外置麦克风采集+本地唤醒（省掉 PC 常驻监听）？还是只做状态灯？请给优先级。
6. 有没有更简单/更稳的方案替代「WAV 预渲染 + SAPI 双轨」？
7. 代码/仓库结构是否适合开源给别人 Windows 用：要补哪些文件（config 示例、依赖清单、安装文档）？
