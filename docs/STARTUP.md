# 怎么启动、怎么一直用

## 先分清三件东西

| 部件 | 是什么 | 要不要一直开 |
|---|---|---|
| **Skill + MCP 服务** | 让 Agent 会看屏幕、动键鼠、会说话 | 不用管：你在 WorkBuddy 里一聊到操作电脑，Agent 会自动调用它（MCP 服务由 WorkBuddy 按需拉起） |
| **语音助手**（`start-voice.bat`） | 麦克风听你说话 + 喇叭念状态 | 想「张嘴就能干活」时开着；关掉只影响语音，不影响打字聊天 |
| **本地模型**（SenseVoice 240MB） | 离线识别中文 | 一次性下好，之后不用管 |

## 日常怎么用（推荐顺序）

1. 双击 `start-voice.bat`（窗口留着，最小化即可）。它说「语音助手已启动」。
2. 对着电脑说一句话，0.65 秒停顿后自动识别，写进 `ear/command.json`。
3. 在 WorkBuddy 里（同一个会话）说一句：「读一下 `ear/command.json` 的最新指令并执行」——或者让 Agent 轮询这个文件。
4. Agent 每做一步往 `ear/status.json` 写一行状态，喇叭就会念出来；做完念结果。

> 想更省事：直接跟 WorkBuddy 说「开启语音助手模式，每分钟看一次 ear/command.json，有指令就执行并回报」。
> 这个「常驻会话」可以放在 WorkBuddy 的自动化里（每天/每小时），也能一直开着窗口。

## 想开机自动启动

1. 按 `Win + R`，输入 `shell:startup`，回车。
2. 把 `start-voice.bat` 的**快捷方式**拖进去。
3. 下次开机它会自己开窗运行（窗口会出现在任务栏，最小化即可）。

## 不想听语音的时候

- 关掉 `start-voice.bat` 的黑窗口（或 Ctrl+C）。
- Agent 的 `speak` 工具仍可单独用（它只在被调用时说一句），不启动语音助手也不会受影响。

## 常见问题

| 现象 | 处理 |
|---|---|
| 双击 bat 一闪而过 | 右键 → 编辑，确认 `PY` 路径存在；或在终端里 `python voice_assistant.py` 看报错 |
| 没反应 / 听不到 | `python voice_assistant.py --list` 看设备号，加 `--device 1` 指定麦克风；环境吵就把 `--threshold` 调到 0.02 |
| 喇叭不出声 | `python mcp/tts.py "测试"` 单独测；仍没声查系统音量与默认输出设备 |
| 只想看文件队列状态 | `python voice_assistant.py --status` |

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
