# 怎么启动、怎么一直用

## 先分清三种用法

| 用法 | 是什么 | 要不要一直开 |
|---|---|---|
| **实时语音对话**（主用法） | 双击 `start-voice.bat`（= `python live.py --live`）：喊 Hey Buddy → 说一句 → 它边说边做 | 想「张嘴就能用」时开着；关掉只影响语音 |
| **MCP 服务**（给 Agent 用） | 让 WorkBuddy 等 Agent 会截图、点鼠标、敲键盘、说话 | 不用管：你在对话里一提操作电脑，Agent 会自动调用它 |
| **本地模型**（SenseVoice 240MB） | 离线识别中文 | 一次性下好，之后不用管 |

## 实时语音怎么用

1. 双击 `start-voice.bat`（或终端 `python live.py --live`）。窗口留着，可最小化。
   启动后会打印 `[esp32] connected COM9 @ 115200`（接板子时），并说「语音助手准备好了，喊我 Hey Buddy。」
2. 喊 **「Hey Buddy」**（听到「我在。」就是唤醒了）。中文同音也行：黑巴迪 / 嘿巴迪 / 嗨巴迪 / 黑八弟 / 黑8D（=ASR 最常听到的写法）；唤醒后可 25 秒内连续说，不用每句都喊。
3. 直接说你要什么，比如：
   - 「打开记事本」「谷歌浏览器」（只说名字也行）「打开QQ」「帮我开一下网易云音乐」「打开哔哩哔哩」「搜索人工智能」「把音量调到 50」「锁屏」
   - 「按下回车」「在记事本里输入你好」「看看现在屏幕上开了哪些窗口」「帮我点一下屏幕中间」「把记事本窗口最大化」「把记事本关掉」「给文件传输助手发消息说晚安」「打开朋友圈」「刷一会儿朋友圈」（大模型工具循环：看→做→done，白名单 16 个工具）
   - 「现在几点了」「今天星期几」（本地秒答，不调模型）
   - 「看一下桌面上有哪些软件」（它会念出桌面上的软件）
   - 「打开何同学的最新视频」
   - 「下载何同学的最新视频」→ 它问「要下载何同学的最新视频吗？说确认我就下。」→ 你说「确认」→ 下载到 `下载\VoicePilot`
   - 「今天天气怎么样」「人工智能会改变教育吗」（走大模型：先安静想，1.3 秒没出字才说「让我想一下，请稍等」，出第一句就播）
4. 想停：说「安静」「别说了」「不需要」，或按板子上的 FLASH 键 → 立刻闭嘴并静默。
   （说完一句只回音「好的」的「抢话」已去掉：它现在听完会安静想一下再开口。）
   **要恢复：再按一下同一颗 FLASH 键**（听到「我在」就重新在听了），或者说「Hey Buddy」。
5. 它在说话时你想打断：直接说「安静 / 停下 / 不用了」。

唤醒后 25 秒内可以连续说，不用每句都喊 Hey Buddy。

## 想开机自动启动

1. 按 `Win + R`，输入 `shell:startup`，回车。
2. 把 `start-voice.bat` 的**快捷方式**拖进去。
3. 下次开机它会自己开窗运行（窗口会出现在任务栏，最小化即可）。

## 不想听语音的时候

- 关掉 `start-voice.bat` 的黑窗口（或 Ctrl+C）。
- MCP 的 `speak` 工具仍可单独用（只在被调用时说一句），不开语音循环也正常。

## 改配置（不用改代码）

把 `config/local.toml.example` 复制成 `config/local.toml`，只写要覆盖的项（这个文件不进 git）：

| 想改什么 | 写在哪 | 例子 |
|---|---|---|
| 换模型/换服务商/预算 | `[llm]` | `model = "glm-5.3-flash"`、`budget_s = 3.5`、`think_after_s = 1.3`、`think_max_s = 2.2`、`tools = true`（关掉就纯聊天不动手） |
| 等你说完的静音时长 | `[audio]` | `silence_s = 0.9`（停顿多就调到 1.0–1.2） |
| 换音色/语速 | `[voice]` + 重跑 `tts_prerender.py --force` | `fixed_voice = "zh-CN-YunxiNeural"` |
| 麦克风灵敏度 | `[audio]` | 环境吵就 `threshold = 0.02`、`noise_mult = 3.0`、`vad_mode = 3`（0 宽松/3 严格） |
| 一句最长多久必须收 | `[audio]` | `max_utt_s = 20.0`（背景音乐一直响时，超过就强制收句去识别，不会卡死） |
| 下载目录/大小上限/是否二次确认 | `[ops]` | `download_dir = "D:/Downloads/VoicePilot"` |
| 硬件端口/关掉硬件 | `[esp32]` | `port = "COM9"`、`enabled = false` |

生效检查：`python vp_config.py` 会打印最终配置并校验（不合法会直接报错退出）。

## 常见问题

| 现象 | 处理 |
|---|---|
| 满屏 `[ignored·未唤醒]`（或 `[没唤醒·听见了]`） | 说明麦克风/ASR 正常，只是唤醒词没匹配上。① 已修中文同音：`黑巴迪/嘿巴迪/嗨巴迪/黑八弟/黑8D` 都能唤醒，需要 `pip install pypinyin`（缺了启动会黄字提示，只认英文）；② 再喊清楚一点「Hey Buddy」；③ 或按一下板子 FLASH 键（=唤醒键） |
| 第一句话特别慢（1~2 秒才动） | 已修：启动时后台预热 ASR（冷启动 1.8s → 热态 60ms），播完「准备好了」即可用；若仍慢看 `logs/metrics.jsonl` 的 `t_first_audio` 与 `t_actionable` |
| 问一句天气/闲聊它却开浏览器10多秒 | 已修：闲聊/纯查询不再被学成「技能」重放；仍慢是模型自己调了搜索+读屏工具，改说「直接回答，别搜」或用「打开浏览器搜天气」 |
| 喊 Hey Buddy 没反应 | 看窗口有没有 `[ignored·未唤醒]`/`[没唤醒·听见了]`：有说明识别到了但没匹配唤醒词；没有说明麦克风没声音，检查系统默认输入设备 / `threshold` |
| 说「安静」后再喊 Hey Buddy 仍不回话 | 已修：现在安静时会同时清掉 awake，喊 Hey Buddy 或按 FLASH 键即可恢复；跑 `python tests/test_wake_flow.py` 验证 |
| 环境吵（放音乐/风扇）时它老是把噪声当人说话 | 已内置自适应门限 + WebRTC VAD 二次确认（`pip install webrtcvad-wheels`，没装也能跑）；仍误触发就把 `[audio] threshold` 或 `noise_mult` 调大 |
| 它说话时把自己当成用户 | 播报时门控会自动丢帧；仍误触发时把 `[audio] gate_tail_s` 调到 0.5 |
| 回复很慢（>2 秒才出声） | 先跑 `python tests/bench_llm.py -n 6` 看是模型服务端慢还是本机慢；服务端抖动时保留 `[llm] budget_s = 3.5`、考虑换 `model` |
| 话说到一半被截断 | `[audio] silence_s` 从 0.9 调到 1.0–1.2；或说话中间别停太久 |
| 它总在我想完之前就开口 | `[llm] think_after_s` 从 1.3 调到 1.6–1.8；`[audio] silence_s` 调到 1.0 |
| 说了「打开XX」它只答不动手 | 检查 `[llm] tools = true`；跑 `python tests/test_fastcore.py` 看匹配；新软件可加到 `fastcore.APPS` 或放桌面快捷方式（自动认） |
| 说了「点击进入微信」「把微信登录上去」它只回「弄好了」却没点 | 已修：① 本地快路径以前把带软件名的界面动作句抢成「打开软件」（只又拉一次登录界面）→ 现在含点击/按钮/进入/登录等界面动作词一律交给大模型；② 大模型只看了窗口没动手时会被推一把调动作工具，推不动就如实说「我看了窗口，但还没动手点到」，不再假报「弄好了」。跑 `python tests/test_action_guard.py` 验证 |
| 打开了微信，接着说「看看有没有未读消息」不灵 | 已修：改为工具循环（`look` 看窗口控件清单 → 需要时才 `screenshot` 视觉兜底，每任务 ≤3 次）+ 工具结果回传模型多轮；跑 `python tests/test_followup.py` 验证；视觉模型用 `[llm] vision_model = "glm-5.3-flash"`（默认，看图 ~2s） |
| 让它「给谁发个消息，告诉他今天天气」只回「弄好了」却没发出去 | 已修：① 控件清单以前只读得到 90 来个（输入框/发送按钮被截掉）→ 放宽后清单里直接标「输入框」「发送按钮」；② 大模型只点开会话就被推着点输入框→打字→回车，推不动本地兜底补发（天气会先查真实气温再发）；③ 没真发出去一律不说「弄好了」。跑 `python tests/test_action_guard.py` 验证 |
| 它自己念完「我在。」又把「我在」当成用户指令去调模型 | 已修：加了自声回声过滤——刚播报过的文字（含残片）被 ASR 听回来直接丢弃，日志 `[ignored·自声回声]` |
| 说「搜一下今天天气，给谁发个消息」只开了浏览器没发消息 | 已修：带「给/发消息/告诉」的整句不再被本地快路径当成单纯搜索或单纯打开，整句交大模型多步做 |
| 下载没成 | 看 `logs/ops.jsonl` 的 `error`；网络类错误自动重试 1 次 |
| 新指令（如「打开网易云搜晴天」）第一次能做，之后就变快了 | 正常：第一次由大模型拆步骤并动手，成功后存成技能（`data/skills.json`）；第二次同类指令（换歌名/换措辞）本地直接跑、不调模型。想删学过的技能就删 `data/skills.json` 或把 `[llm] learn_skills = false` |
| 学到的技能跑失败 | 自动作废该技能并落回大模型重试一次；`logs/voice.jsonl` 里 `path: skill-retry` 可查。跑 `python tests/test_skills.py` 验证技能记忆 |
| 双击 bat 一闪而过 | 右键 → 编辑，确认 `PY` 路径存在；或在终端里 `python live.py --live` 看报错 |
| 喇叭不出声 | `python mcp/tts.py "测试"` 单独测；仍没声查系统音量与默认输出设备 |
| 板子灯不亮/按键没反应 | 看 `esp32/README.md` 的「串口打不开 / 找不着端口」；按着 FLASH 键再复位会让板子进刷机模式，松手复位即可正常 |

## 把 voice-pilot 接进 WorkBuddy（一次性的）

WorkBuddy 里：设置 → MCP → 添加自定义 MCP 服务 → 粘贴（路径换成你电脑上的实际路径）：

```json
{
  "mcpServers": {
    "voice-pilot": {
      "command": "C:/Users/你的用户名/.workbuddy/binaries/python/envs/default/Scripts/python.exe",
      "args": ["C:/Users/你的用户名/voice-pilot/mcp/server.py"]
    }
  }
}
```

再把 `voice-pilot/skill/SKILL.md` 复制到 `~/.workbuddy/skills/voicepilot/SKILL.md`（技能说明书，教 Agent 什么时候用哪个工具、怎么边做边说）。
Claude Code：`~/.claude/mcp.json`，同样内容；技能放 `~/.claude/skills/voicepilot/SKILL.md`。

> 本机当前：MCP 服务在 WorkBuddy 的会话里按需拉起，不用手动开；只要保证能在对话里用 `screenshot`/`speak` 这些工具，就说明接好了。
