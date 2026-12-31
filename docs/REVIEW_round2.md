# VoicePilot 第二轮架构评审 · 审阅材料

这是第一轮之后的改动与实测，请按第一轮同样的标准审：哪些已到位、哪些还有坑、下一步优先级（P0/P1/P2）。

## 第一轮意见的落实情况

| 第一轮意见 | 现状 | 证据 |
|---|---|---|
| ① 默认模型换 glm-5.3-flash | 已做 | `config/default.toml` `[llm] model="glm-5.3-flash"` |
| ② 0.7–0.8s 无首 token 说「让我想一下」；1.8–2.0s 硬预算兜底 | 已做，后微调 | `think_after_s=0.7`，`budget_s=2.4`（1.8s 时 2 条问答整句没到点，被截成半句/兜底，见下「数据冲突」） |
| ③ 不要播半句，按标点切句 | 已做 | `llm_stream` 只在 `。！？，,；;\n` 或 16 字处切；3 字以下不单独播 |
| ④ LLM 短句、禁 Markdown | 已做 | `SYSTEM_PROMPT` 最多两句/30 字/第一句有标点/禁 md/代码/列表/括号/反问 |
| ⑤ 主备竞速 + 超时切换 + 只对连接失败/5xx 重试一次 | 已做 | 两模型同时发、先出整句者胜并取消另一条；`retry_connect=1`；每轮新建 TLS（实测 110–136ms） |
| ⑥ 操作风险分级 + 中高风险二次确认 | 已做 | `voice_ops.RISK`：bili_open/search/search_user/latest=low，bili_download=medium；`needs_confirm/confirm_prompt/is_affirmative`（严格锚定正则）；`LiveEngine._pending_confirm` 窗口 `confirm_window_s=12` |
| ⑥ 下载安全：固定目录、清洗文件名、禁覆盖、限大小/扩展名、校验链接与响应类型 | 已做 | `_safe_name/_unique_path/_check_file/_BVID_RE`、Content-Type 校验、https 校验、超限删文件、`_dl_lock_wait` 处理文件占用 |
| ⑦ 播报中两级监听不丢帧，打断词/唤醒词有效 | 已做（逻辑），**真实麦克风未实机验证** | `MicLoop` 播放中高阈值 `interrupt_threshold=0.02`、150ms 静音切段、只认 `_INTERRUPT_WORDS` |
| ⑧ 多步每步超时/重试/失败播报 | 部分 | requests timeout + 重试、yt-dlp `socket_timeout/retries`、失败播报「没下成，出了点问题」；**断点续传、结构化 step 字段未做** |
| ⑨ 保留 SenseVoiceSmall / 快路径 / 唤醒 / 预渲染 wav / waveOut | 保留 | 未替换 |
| ⑩ 不迁 YAML，Python 路由 + 易变数据 TOML | 已做 | `config/default.toml` + `config/local.toml` 覆盖 + `vp_config.py`（校验/兼容旧 config.json/自动从 models.json 取 key） |
| ⑪ TTS 抽象 `speak_fixed/speak_dynamic/is_busy`，音色配置化 | 接口已加；**音色配置未接线**（`tts_prerender.py` 仍硬编码 xiaoxiao/+22%） | `voice_core.Voice.speak_fixed/speak_dynamic/is_busy` |
| ⑫ ESP32：P0 急停、P1 状态灯、P2 唤醒键；CH340 可选模块 | 已做并打通 | 见下「硬件」 |
| ⑬ 仓库结构 `voicepilot/{asr,...}` | **未做**（仍平铺） | 暂缓，等定稿再拆 |

## 硬件：板子其实是 ESP8266EX（NodeMCU 风格），不是 ESP32

- USB 串口 CH340（VID_1A86 PID_7523），驱动 `CM_PROB_FAILED_ADD(31)` 后改注册表 PortName→COM9 + restart-device 修复，Status OK。
- 芯片实测：ESP8266EX、4MB flash、MAC 50:02:91:d1:83:4a、26MHz ROM 74880。
- 擦除后刷 MicroPython v1.23.0（`erase_flash` → `write_flash --flash_size=detect 0`，否则 115200 乱码）。
- 坑：MicroPython ESP8266 的 REPL 占着 UART0，`sys.stdin` 无 `in_waiting`、`select.poll` 恒就绪导致 `read` 阻塞、`UART(0).read()` 恒 None。**解法**：`boot.py` 里 `os.dupterm(None, 1)` 把 REPL 从 UART0 脱开，`main.py` 直接用 `UART(0,115200)` 收发；维护时串口发 `repl\n`，固件写标记文件 `vp_repl` 并 `reset()`，`boot.py` 见到标记就保留 REPL 并删标记，下次复位回到固件。`esp32/boot.py` + `esp32/voicepilot_esp32.py`（纯 ASCII，中文会 UnicodeError）+ `esp32/flash_firmware.py`（raw REPL + base64 128 字节分块 + f.close）。
- 协议：PC→板 `S idle|listen|think|act|mute|err` / `ping` / `state?`；板→PC `vp ready` / `pong` / `stop` / `wake`；板载 LED=GPIO2（低亮）按状态闪（idle 慢闪、listen 常亮、think 0.42s 闪、act 快闪、mute 灭、err 快闪）；FLASH 键=GPIO0 低→`stop`；可选唤醒键 GPIO14 低→`wake`。
- 实测（`LiveEngine` 真实联调）：`[esp32] connected COM9 @ 115200`；`ping→pong`；`set_state("think")` 后 `state?` 回 `S think`；板发 `stop` → `hard_stop`（停播+`quiet=True`，不回 runway）；发 `wake` → `_hw_wake=True` → MicLoop 主循环置 `awake/awake_until`。**未做**：真实手指按 FLASH 键（靠 `simstop` 回环验证）、快速连按/抖动实测、外置麦克风（第一轮已说 P3 不做）。

## 本轮实测数据（2026-12-31 深夜～2026-01-01 凌晨，同一时段服务端抖动大）

`live.py --bench`（budget 2.4s / think 0.7s）：
- 快路径（5 条）：t_ack 0–319ms，t_actionable 0–319ms
- LLM 路径 2 条：「帮我写一段自我介绍」t_ack 17ms / t_first_audio 568ms / t_actionable 2004ms；「今天天气怎么样」t_ack 0ms / t_first_audio 551ms / t_actionable 1582ms
- 总：t_ack p50 17ms p95 72ms max 319ms；t_first_audio p50 72ms p95 551ms max 568ms；t_actionable p50 72ms p95 1582ms **max 2004ms**
- 同一时段直连测 TTFT：glm-5.3-flash 991–1211ms；deepseek-v4.1-flash 1212–1394ms；整段完成为 1.3–2.1s。新建 TLS 连接 110–136ms。
- 对比：budget 1.8s 时 2 条 LLM 问答落 `llm-empty`（到点没整句，播半句「我不知道」或兜底「这个我还没想好」）；调到 2.4s+think 0.7s 后两条都出整句（第一句在 1.4–1.6s 开播），但 t_actionable 有一次 2004ms。
- 修了一个播报 bug：前一轮 window 里「句子×2（半句+整句）」和「兜底重复播最后一句」，原因是流式切句后 `state["buf"]` 没同步剩余、finally 尾句与主循环补播双触发；已修（`buf` 只存未播剩余、`_tail_done`/`spoken` 去重、winner 出整句即返回不阻塞）。
- `--simulate` 5 段回归通过：`[wake] Heyバdy` → `[heard] 打开记事本` → `[heard] 今天天气怎么样` → `[heard] 安静` → `05` 被 `[ignored·静默]` 忽略。
- `--once` 回归：「打开记事本」fast:open_app 8ms；「确认」在无 pending 时走 llm（不误触发下载）；「下载何同学的最新视频」→ `ops:confirm` risk=medium t_ack 43ms。
- B 站链路端到端（本轮复核）：`下载何同学的最新视频` → 确认 → 后台 yt-dlp+ffmpeg 下完 2.3MB mp4 用时 2356–2745ms（`ops_done ok=True confirmed=True`）。

## 待评审问题

1. **2 秒红线怎么守**：现在 `t_first_audio`（用户听到的第一个字）LLM 路径 551–568ms，稳稳 <2s；但「模型整段说完」`t_actionable` 偶发 2004ms。用户感知是「第一句 0.6–1.6s 就有声」，还是「整段话说完才算反馈」？预算应该按哪个指标定（budget 2.4s vs 1.8s 的取舍）？
2. **竞速是否真的划算**：两条流并发对服务端压力翻倍、可能反而拉高首字（抖动时段两模型首字都在 1.2s 左右）。有没有更稳的做法（如单流 + 更激进超时 + 缓存常见问答）？
3. **llm-empty 兜底话术**：「这个我还没想好，你等会儿再问我。」是否合适？是否应该在 0.7s 时播「让我想一下」之后、2.4s 到点前再补一句「稍等，还在想」（分层提示）？
4. **`ops` 二次确认的体验**：现在说「下载何同学的最新视频」→ 播「要下载何同学的最新视频吗？说确认我就下。」→ 用户说「确认/下载吧/嗯嗯」才下。要不要支持「下载何同学的最新视频，确认」（一句里带确认词直接下）？
5. **ESP8266 的下一步**：现在 P0 急停 / P1 状态灯 / P2 唤醒键已通。接下来性价比最高的是：A) 把 `wake` 键做成真正的「无 PC 麦克风时也能一键唤醒」（外置麦克风 P3 不做）；B) 加蜂鸣器/震动反馈；C) 只保持现状、把精力放回语音链路与文档？请排序。
6. **真实麦克风未实机验证**：今晚只跑了 `--simulate` 和文本链路；`--live`（Hey Buddy 唤醒、播放中断、Echo 门控）留给白天用户现场验。有没有「不开麦克风也能自动化验证」的办法（比如回放 wav 到虚拟麦克风/把 `--simulate` 扩成含打断用例）？
7. **文档/开源还差**：README/QUICKSTART/INSTALL/STARTUP/SECURITY/skill 仍是旧版；`LICENSE`、`docs/VOICE.md`、`esp32/README.md`、`config/local.toml.example` 未写；`requirements.txt` 要补 pyserial（可选）。仓库结构拆 `voicepilot/` 是否现在就做？
8. **换 Harness**：用户问过 WorkBuddy 的 Harness 是否限制响应速度、是否换更轻的（DeepSeek CLI）。从延迟数据看瓶颈在模型服务端 TTFT（0.55–1.4s），不是本机或 WorkBuddy；你的意见：换不换？

（正文完；回答请按 P0/P1/P2 排序，给「改/不改 + 一句怎么做」，不用客套。）
