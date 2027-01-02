# VoicePilot

说一句话，让 Windows 电脑自己动手 —— 并且边做边说。

仓库：https://github.com/leileimeme/voice-pilot

一套跑在 Windows 上的「语音 ↔ 实时操控」组件：

- **耳朵**：本地离线语音识别（sherpa-onnx SenseVoiceSmall，不联网、不花钱）
- **嘴**：全部是同一个声音——晓晓（Edge 神经语音）。固定短语预渲染 wav（0ms 起播），动态句子走常驻 websocket 实时合成（首字 ~0.2-0.35s，和上一句播放并行），断网才退回 SAPI 兜底
- **脑子**：常用指令走本地快路径（毫秒级，做完直接用自然短句汇报）；需要大模型时**带工具调用**——模型对操作电脑的请求（开软件/搜索/按键/输入/点击/列窗口）直接调工具真做，不是只嘴上答应；聊天才流式回复（「自然节奏」：不抢「好的，收到」，1.3s 还没出字才说「让我想一下」，硬预算 3.5 秒）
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
| `fastcore.py` | 本地快路径（<10ms）：开应用（含注册表解析 exe、打开 Chrome）/ 列桌面软件 / 开网页 / 搜索 / 音量 / 锁屏 / 问时间；大模型工具循环的入口（`run_tool`）与发送目标解析 |
| `wmcp_exec.py` | 执行层：隔离环境里的 Windows-MCP（UIA 控件清单 `look`、点击、输入、滚动、切前台）+ 发送前硬校验（防误发真人）+ 危险控件拒点 |
| `voice_ops.py` | 多步操作：B 站搜博主 → 最新视频 → 下载（风险分级 + 二次确认 + 安全下载） |
| `voice_core.py` / `tts_edge.py` / `tts_fast.py` / `audio_out.py` | 喇叭：预渲染 wav + 晓晓实时合成（常驻连接、缓存）+ SAPI 兜底 + winmm 低延迟播放（可打断） |
| `tts_prerender.py` | 用 edge-tts 离线把 27 条固定短语渲染成晓晓 wav（音色/语速从配置读） |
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
| 「Hey Buddy」+「打开记事本」 | 打开记事本 | 做完即播 <10ms |
| 「谷歌浏览器」（只说名字也算）或「打开谷歌浏览器」 | 启动 Chrome（不是打开谷歌网站）；「打开谷歌」才是开网站 | 动作 ~1s（进程启动），播报 ~10ms |
| 「打开QQ」「帮我开一下腾讯会议」 | 桌面快捷方式兜底启动（APPS 表没收录的软件也能开） | ~20ms |
| 「按下回车」「输入你好」「点击屏幕中间」「看看现在屏幕上开了哪些窗口」「把记事本窗口最大化」「把记事本关掉」 | 大模型工具循环（看→做→done）。16 个白名单工具：open_app/open_url/search/desktop_apps/volume + look/click/type_text/press_key/hotkey/scroll/scroll_n/input_and_send/list_windows/screenshot + done。无 powershell/registry/文件/进程工具 | 2–15s（含模型与多轮工具） |
| 「看一下桌面上有哪些软件」 | 数用户桌面 + 公共桌面的软件快捷方式，自然汇报「桌面上有：Chrome、微信…」 | <10ms |
| 「打开哔哩哔哩」 | 浏览器打开 B 站 | 网页后台弹出 |
| 「搜索人工智能」 | 百度 / B 站搜 | ~0–80ms |
| 「把音量调到 50」「静音」「锁屏」 | 系统设置 | 0–80ms |
| 「打开何同学的最新视频」 | 查 B 站接口 → 浏览器打开 | 1–2s |
| 「下载何同学的最新视频」 | 先问「说确认我就下」→ 下载到 `~/Downloads/VoicePilot` | 确认后 2–4s |
| 「今天天气怎么样」「人工智能会改变教育吗」 | 大模型流式回复：安静想，1.3s 没出字才说「让我想一下，请稍等。」；出第一句立刻播 | 首句 1.0–1.5s，兜底 3.5s |
| 「现在几点了」「今天星期几」 | 本地直接答（不调模型、不开浏览器） | <10ms |
| 「安静 / 别说了 / 不需要」 | 立刻停播并静默（再说 Hey Buddy 恢复） | <10ms |

## 对话节奏（自然节奏，2026-01-01 改）

1. **先听你说完**：连续静音 0.9s 才判定一句说完；你说话中停顿过、句尾语气没收住、句子较长、句末是「然后/就是/那个」这类连接词时，自动多等 0.3–0.9s（上限 2.2s）。
2. **不抢话**：识别完不再播「好的，收到。」，安静等模型。模型 1.3s 内出第一句就直接答；超过 1.3s 才说「让我想一下，请稍等。」。
3. **先做再说**：快路径（开应用/桌面软件/锁屏/音量/搜索）直接做完，用自然短句汇报（「打开了。」「桌面上有：…」「这个没做成，等会儿再试一次吧。」），不先喊口号。
4. **按句流式播报**：只在标点处切句（不播半句），第一句到了就播。
5. **条件竞速**：主模型（glm-5.3-flash）先发，350ms 没首字才拉备用（deepseek-v4.1-flash）；主模型近期不稳时同时发。空回复/报错也算失败，不再静默。
6. **硬预算 3.5s**：到点还没整句 → 播完整兜底句「这个问题我暂时没想好。」，绝不播半句。
7. **防误打断**：播放中只认「安静/静默/别说了/闭嘴/不需要/不用了」，且门槛调高（0.035）、只看 1.2s 内短片段，用户自己说话不会被当打断。
8. **实测**（本机，2026-01-01）：快路径 3–5ms；大模型路径首句出声 1.0–1.4s（`t_first_audio`），超时才说「让我想一下」。模型 TTFT 基准见 `tests/bench_llm.py`。
9. **说了就做（工具调用 + 三道兜底）**：① 快路径：不要求动词，「谷歌浏览器」「QQ」或带「帮我/请/麻烦」的短句直接开，桌面快捷方式兜底；② 大模型带 tools：要操作电脑就调白名单工具真做，回结果；③ 兜底：模型嘴上说「我来帮你打开X」却没调工具（或模型/网络没给出回答）时，本地把这句话解析成动作真的执行（`fastcore.promise_action`），杜绝「只答应不动手」。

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
python tests/test_fastcore.py     # 快路径匹配/无动词/桌面快捷方式/工具调用解析/嘴炮兜底
python tests/test_wake_flow.py    # 唤醒/静默/播放门控/自适应门限（不依赖麦克风）
python tests/test_followup.py     # 会话式追问：不误开软件/复合命令/看屏幕工具
python tests/test_skills.py       # 技能记忆：新指令学会一次，换词/换措辞本地跑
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
- [x] 自然节奏：0.9s 判停 + 语境自适应、去「好的收到」、先做再报、空回复兜底、打断词收紧
- [x] 快路径修：打开谷歌浏览器 = Chrome；列桌面软件；注册表解析 exe
- [x] 说了就做：无动词/口头词/桌面快捷方式兜底 + 大模型工具调用（tools 白名单真执行）+ 嘴炮/空回复本地兜底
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
