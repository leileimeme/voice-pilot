# 安装与接入

## 1. 准备

- Windows 10 / 11（x64）
- Python 3.10+（`python --version` 能输出版本号即可）
- 一个能连 MCP 的 Agent：WorkBuddy、Claude Code、Cursor 等
- 麦克风和喇叭（语音对话要；只跑 `--bench` / 测试则不用）

## 0. 装语音主程序（实时语音 + 快路径 + B 站链路）

```bash
pip install -r requirements.txt
python live.py --bench        # 不接麦克风，先确认能跑
python live.py --live         # 接麦克风实时对话（先喊 Hey Buddy）
```

可选：

- ffmpeg（B 站下载高画质）：放到 `.cache/ffmpeg/bin/ffmpeg.exe`，或装到 PATH
- 硬件桥：`pip install pyserial`，板子步骤见 `esp32/README.md`
- 配置覆盖：把 `config/local.toml.example` 复制成 `config/local.toml` 改（不进 git）

依赖说明：

| 包 | 用途 | 缺了会怎样 |
|---|---|---|
| comtypes / pycaw | SAPI 兜底合成 / 系统音量 | 断网时不能兜底说话/调音量 |
| sounddevice / soundfile / numpy | 麦克风、wav | 不能实时听 |
| sherpa-onnx | 本地 ASR（SenseVoiceSmall） | 不能识别；模型在 `asr/` 下（首次用需下载） |
| requests | B 站 API | B 站链路不可用 |
| yt-dlp / edge-tts | 下载 / 晓晓合成与预渲染 | 退回直链下载 / 玩家退回 SAPI 兜底（音色变粗） |
| pyserial / esptool | ESP8266 硬件桥 / 烧固件 | 跳过硬件，语音不受影响 |

## 2. 拉代码 + 装依赖

```bash
git clone https://github.com/<你>/voice-pilot.git
cd voice-pilot
pip install -r mcp/requirements.txt
```

## 3. 选 Python 解释器（重要）

如果机器上装了多个 Python，**用能 `import PIL` 的那个**：

```bash
python -c "import PIL; print(PIL.__version__)"
```

打印出版本号即可。把它的完整路径记下来，填进下一步的 `command`。

## 4. 接入 MCP 客户端

### WorkBuddy

设置 → MCP（或连接器管理）→ 添加自定义 MCP 服务 → 粘贴：

```json
{
  "mcpServers": {
    "voice-pilot": {
      "command": "C:/path/to/python.exe",
      "args": ["C:/path/to/voice-pilot/mcp/server.py"]
    }
  }
}
```

### Claude Code / Cursor 等

- Claude Code：`~/.claude/mcp.json`
- Cursor：Settings → MCP → Add Server
- 通用格式同上

保存后重启客户端，工具列表里应出现 `screenshot`、`click`、`type_text`、`speak` 等 14 个工具。

## 5. 装 Skill 说明书

把 `skill/SKILL.md` 放到你的技能目录（例如 WorkBuddy 的 `~/.workbuddy/skills/voicepilot/SKILL.md`），Agent 才会知道什么时候、按什么顺序用这些工具。

## 6. 冒烟测试

在对话里说：「截个屏看看现在屏幕上有什么」。
Agent 应调用 `screenshot` 并描述画面。不通就按 `docs/SECURITY.md` 里的排错表查。

## 7. 本地离线语音 + 喇叭（v0.3）

```bash
cd asr && pip install sherpa-onnx numpy sounddevice && cd ..
pip install comtypes          # 喇叭用（Windows 自带中文语音，不联网）
# 模型（一次）：见 asr/README.md 的魔搭下载命令
python voice_assistant.py --list     # 看麦克风
python voice_assistant.py            # 启动：听 + 说
```

日常使用：**双击 `start-voice.bat`**。它会用 WorkBuddy 自带的 Python 启动；想开机自启，把这个 bat 的快捷方式放进 `shell:startup` 文件夹即可。
