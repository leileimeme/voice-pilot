# VoicePilot

说一句话，让 Windows 电脑自己动手。

仓库：https://github.com/leileimeme/voice-pilot

把「语音 → 看屏幕 → 操作鼠标键盘」做成一套可安装、可修改、可分享的开源组件：
一个 Windows 上的电脑操控服务（MCP 服务）+ 一个给 Agent 用的技能包（Skill）。

> 目标不是替代你，而是让你动嘴、电脑动手：打开软件、点按钮、填表、打字、滚动、截屏指路。

## 组成

| 目录 | 是什么 | 给谁用 |
|---|---|---|
| `mcp/` | Windows 电脑操控 MCP 服务（Python，单文件） | 任意支持 MCP 的 Agent：WorkBuddy、Claude Code、Cursor 等 |
| `skill/` | Skill 说明书（SKILL.md） | WorkBuddy / Codex 等能读技能的 Agent |
| `asr/` | 本地离线语音识别（SenseVoiceSmall） | 想张嘴控电脑的人 |
| `tts.py` / `voice_assistant.py` / `start-voice.bat` | 喇叭播报 + 语音助手启动器 | 想「边做边说」的人 |
| `docs/` | 安装、接入、安全说明 | 人 |

## 快速开始

```bash
git clone https://github.com/leileimeme/voice-pilot.git && cd voice-pilot
pip install -r mcp/requirements.txt
python mcp/server.py          # 启动 MCP 服务（stdio）
```

把下面这段加入你的 MCP 客户端配置（WorkBuddy：设置 → MCP；Claude Code：`~/.claude/mcp.json`）：

```json
{
  "mcpServers": {
    "voice-pilot": {
      "command": "python",
      "args": ["C:/path/to/voice-pilot/mcp/server.py"]
    }
  }
}
```

更详细的步骤见 [docs/INSTALL.md](docs/INSTALL.md)，安全边界见 [docs/SECURITY.md](docs/SECURITY.md)。

## 能做什么

| 能力 | 说明 |
|---|---|
| 看屏幕 | 全屏 / 区域截图，返回屏幕尺寸与光标位置 |
| 找元素 | 通过 Windows UI Automation 读控件树，拿到按钮/输入框的名字与坐标，不用猜像素 |
| 动鼠标 | 平滑移动（带缓动曲线，像人）、点击、双击、右键、拖拽、滚动 |
| 敲键盘 | 输入中文/英文（剪贴板粘贴，保留原剪贴板）、单键、组合键 |
| 管窗口 | 列出窗口、激活窗口、最大化/最小化 |
| 会说话 | `speak` 工具：离线中文 TTS，收到/进行中/完成都能念出来 |
| 安全 | 鼠标甩到屏幕左上角急停；支持禁止高危动作；每个动作有超时和审计日志 |

## 设计原则

- **确定性优先**：能用 UIA 读控件就不截图，能用命令行就不点界面；截图只在必要时用。
- **能听会说**：本地识别（SenseVoice）+ 本地播报（Windows SAPI 中文），全程离线、不花钱；说一句→做→说结果，像一个干活的助手。
- **Windows 原生**：只用 Win32 / UI Automation / 标准库，不依赖重量级框架。
- **最小实现**：单文件服务，改一处就能跑；不引入无人维护的依赖。
- **安全不让步**：急停、超时、审计、危险操作确认，一个不少。

## 状态

- [x] v0.1 MCP 服务：截图、鼠标、键盘、窗口、UIA 找元素
- [x] v0.1 Skill 说明书
- [x] v0.2 本地离线语音（SenseVoiceSmall + sherpa-onnx）实时转写
- [x] v0.3 会说话 + 语音助手：`speak` 工具（SAPI 中文离线播报）、`voice_assistant.py`（麦克风→`ear/command.json`；Agent 写 `ear/status.json`→喇叭念）、`start-voice.bat` 一键启动
- [ ] v0.4 端到端演示录像与发布

启动与长期使用见 [docs/STARTUP.md](docs/STARTUP.md)。

## License

MIT

## 语音助手（能听会说）

| 想做什么 | 怎么做 |
|---|---|
| 一键启动（麦克风 + 喇叭） | 双击 `start-voice.bat`（或终端里 `python voice_assistant.py`） |
| 只测喇叭 | `python mcp/tts.py "你好，我是 VoicePilot"` |
| 只测耳朵 | `python voice_assistant.py --once` |
| 不用麦克风、只听 Agent 状态播报 | `python voice_assistant.py --relay` |
| 列麦克风 | `python voice_assistant.py --list` |

数据走 `ear/` 文件队列：`command.json`（你说的话）→ Agent 干活 → `status.json`（`{"ts":"…","state":"working","note":"正在打开记事本"}`）→ 喇叭念出来。

## 延迟说明

每一轮「看一眼 + 动一下」里，本地动作都在 **5–300ms** 内（`get_screen_info` ~0ms、`list_windows` ~1ms、`move_mouse` ~200ms、`screenshot` ~250ms），**主要等待来自大模型 API 的往返**（实测单次 1.5–4 秒，突发时 10 秒）。这是模型服务的速度，不是本机配置的问题。想更快：用 `find_elements` 代替截图、别一次看全屏、能合并的步骤合并。
