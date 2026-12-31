# VoicePilot

说一句话，让 Windows 电脑自己动手 —— 并且边做边说。

仓库：https://github.com/leileimeme/voice-pilot

一套跑在 Windows 上的「语音 ↔ 实时操控」组件：

- **耳朵**：本地离线语音识别（sherpa-onnx SenseVoiceSmall，不联网、不花钱）
- **嘴**：全部是同一个声音——晓晓（Edge 神经语音）。固定短语预渲染 wav（0ms 起播），动态句子走常驻 websocket 实时合成（首字 ~0.2-0.35s，和上一句播放并行），断网才退回 SAPI 兜底
- **脑子**：常用指令走本地快路径（毫秒级）；需要大模型时流式回复、按句播报，硬预算 1.95 秒
- **手**：开应用 / 开网页 / 搜索 / 调音量 / 锁屏，以及 B 站「搜博主 → 打开最新视频 → 下载」
- **可选硬件**：ESP8266 开发板（CH340 串口）做物理急停键、状态灯、唤醒键
- **给 Agent 用**：`mcp/` 的 Windows 操控 MCP 服务 + `skill/` 技能说明

> 目标：喊一声「Hey Buddy」，说一句人话，电脑 2 秒内有回应、有动作。

## 组成

| 目录 / 文件 | 是什么 |
|---|---|
| `live.py` | 实时语音主循环：麦克风 VAD → ASR → 唤醒 → 路由（快路径 / 多步操作 / 大模型） |
| `config/default.toml` | 全部可调参数（模型、音色、唤醒词、音量阈值、下载安全、硬件端口…）；`config/local.toml` 覆盖 |
| `vp_config.py` | 读配置 + 启动校验 + 从 `~/.workbuddy/models.json` 自动取 key |
| `fastcore.py` | 本地快路径（<10ms）：开应用 / 开网页 / 搜索 / 音量 / 锁屏 |
| `voice_ops.py` | 多步操作：B 站搜博主 → 最新视频 → 下载（风险分级 + 二次确认 + 安全下载） |
| `voice_core.py` / `tts_edge.py` / `tts_fast.py` / `audio_out.py` | 喇叭：预渲染 wav + 晓晓实时合成（常驻连接、缓存）+ SAPI 兜底 + winmm 低延迟播放（可打断） |
| `tts_prerender.py` | 用 edge-tts 离线把 24 条固定短语渲染成晓晓 wav（音色/语速从配置读） |
| `vp_esp32.py` / `esp32/` | 硬件桥（COM9，115200）+ ESP8266 MicroPython 固件 + 上传器 |
| `asr/voice_loop.py` | 本地 ASR（SenseVoiceSmall int8） |
| `mcp/` | Windows 电脑操控 MCP 服务（截图 / 鼠标 / 键盘 / 窗口 / UIA 找元素 / speak） |
| `skill/` | 给 Agent 看的技能说明（SKILL.md） |
| `tests/` | 自动化测试：流式切句状态机、下载安全边界、LLM 延迟基准 |
| `docs/` | 安装、启动、安全、音色、评审记录 |

## 快速开始（Windows）

```bash
git clone https://github.com/leileimeme/voice-pilot.git
cd voice-pilot
pip install -r requirements.txt

# 1) 配模型（可选）：在 config/local.toml 里覆盖 [llm] 的 model / base_url / api_key
#    不配 api_key 时会尝试从 ~/.workbuddy/models.json 里找

# 2) 先跑不依赖麦克风的基准
python live.py --bench

# 3) 接麦克风实时对话（先喊 Hey Buddy）
python live.py --live
# 或双击 start-voice.bat
```

只试一句文本：

```bash
python live.py --once "打开记事本"
python live.py --once "下载何同学的最新视频"        # 会先问一句，说「确认」才下
python live.py --once "下载何同学的最新视频，确认"  # 同句确认，直接下
```

## 能做什么

| 你说 | 它做什么 | 典型耗时 |
|---|---|---|
| 「Hey Buddy」+「打开记事本」 | 打开记事本 | 回话 <10ms，动作 ~10ms |
| 「打开哔哩哔哩」 | 浏览器打开 B 站 | 回话 <10ms，网页后台弹出 |
| 「搜索人工智能」 | 百度 / B 站搜 | ~0–80ms |
| 「把音量调到 50」「静音」「锁屏」 | 系统设置 | 0–80ms |
| 「打开何同学的最新视频」 | 查 B 站接口 → 浏览器打开 | 1–2s |
| 「下载何同学的最新视频」 | 先问「说确认我就下」→ 下载到 `~/Downloads/VoicePilot` | 确认后 2–4s |
| 「今天天气怎么样」 | 大模型流式回复（先「好的，收到」→ 0.7s 没字补「让我想一下」） | 首句 0.55–1.6s |
| 「安静 / 别说了 / 不需要」 | 立刻停播并静默（再说 Hey Buddy 恢复） | <10ms |

## 延迟设计（为什么能 <2 秒）

1. **快路径优先**：常见指令不进大模型，本地毫秒级完成。
2. **立即回声**：识别完立刻播预渲染 wav「好的，收到」（0ms 合成、0ms 起播）。
3. **思考前缀**：0.7s 还没出字 → 「让我想一下，请稍等」。
4. **按句流式播报**：只在标点处切句（不播半句），第一句到了就播。
5. **条件竞速**：主模型（glm-5.3-flash）先发，350ms 没首字才拉备用（deepseek-v4.1-flash）；主模型近期不稳时同时发。
6. **硬预算 1.95s**：到点还没整句 → 播完整兜底句「这个问题我暂时没想好。」，绝不播半句。
7. **实测**（2026-01-01 凌晨，服务端抖动时段）：t_ack（回声）0–26ms；t_first_audio（第一句出声）p95 566ms；t_actionable（完整第一句）p95 1313ms、max 1574ms。模型 TTFT 独立基准见 `tests/bench_llm.py`。

## 安全边界

- 下载固定到 `ops.download_dir`（默认 `~/Downloads/VoicePilot`），语音 / 模型改不了路径
- 下载属中风险：先问一句，严格确认词（确认/下载吧/嗯嗯…），12 秒内有效；也支持同一句里带确认（「下载何同学的最新视频，确认」）
- 文件名清洗、不覆盖、限制扩展名与大小、校验 BV 号、校验返回类型、失败/取消清理半成品
- 急停：说「停下 / 取消」、或按板子 FLASH 键 → 立刻停播、静默、取消下载；再按一下同一颗键就恢复监听
- 详见 [docs/SECURITY.md](docs/SECURITY.md)

## 硬件（可选）：ESP8266 开发板

板子是 ESP8266EX（NodeMCU 风格，CH340 USB 串口），刷 MicroPython 固件后当物理外设：

| 功能 | 引脚 | 效果 |
|---|---|---|
| 急停/启动键（同一颗） | FLASH 键（GPIO0，低有效） | 干活时按：停播 + 静默 + 取消下载；静音时再按一下：重新开始听 |
| 唤醒键（可选外接） | GPIO14（低有效，外接按钮） | 进入监听窗口（免喊 Hey Buddy） |
| 状态灯 | 板载 LED（GPIO2，低电平亮） | 待机慢闪 / 监听常亮 / 思考慢闪 / 执行快闪 / 静音灭 / 出错闪 |

接线、烧固件、恢复 REPL 的完整步骤见 [esp32/README.md](esp32/README.md)。

## 给 Agent 用（MCP + Skill）

- `mcp/server.py`：Windows 电脑操控 MCP 服务（截图、鼠标、键盘、窗口、UIA 找元素、说话）
- `skill/SKILL.md`：技能说明（安装、调用、边界）

## 测试

```bash
python tests/test_stream.py       # 流式切句：不重复、不播残句、取消/异常安全
python tests/test_ops_safety.py   # 下载安全边界：文件名/重名/大小/扩展名/BV/确认词
python tests/bench_llm.py -n 6    # 主备模型 TTFT / 首句 / 整段 独立基准
python live.py --simulate asr/test/sim/*.wav   # 离线回放唤醒 → 指令 → 静默
python live.py --replay  wav1 wav2              # 实时节奏注入（验证播放中打断/门控，需喇叭）
```

## 状态

- [x] 快路径 / 回声 / 流式按句播报 / 思考前缀 / 硬预算
- [x] 唤醒词宽松匹配（Hey Buddy 的几十种误听写法）、静默词、播放中打断
- [x] B 站链路：搜博主 → 最新视频 → 下载（yt-dlp + ffmpeg，失败退 html5 直链）
- [x] TOML 配置 + 启动校验 + 本地覆盖
- [x] 风险分级、二次确认、同句确认、下载安全边界与取消清理
- [x] ESP8266 硬件桥：急停键 / 状态灯 / 唤醒键（协议闭环已验证）
- [x] 自动化测试：流式状态机、下载安全、独立 LLM 基准
- [ ] 真实麦克风长时间现场测试（留给用户验收）
- [x] 真人感音色定稿：`zh-CN-XiaoxiaoNeural` + `+22%`；固定短语与动态回复统一晓晓（见 docs/VOICE.md）
- [ ] 仓库结构拆分 `voicepilot/`（接口冻结后再迁）

## 更多文档

- [docs/INSTALL.md](docs/INSTALL.md) 安装与依赖
- [docs/STARTUP.md](docs/STARTUP.md) 日常启动与长期使用
- [docs/SECURITY.md](docs/SECURITY.md) 安全边界
- [docs/VOICE.md](docs/VOICE.md) 音色挑选
- [esp32/README.md](esp32/README.md) 硬件
- [docs/REVIEW_round1.md](docs/REVIEW_round1.md) / [docs/REVIEW_round2.md](docs/REVIEW_round2.md) 外部评审记录

## License

MIT
