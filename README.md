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
| 安全 | 鼠标甩到屏幕左上角急停；支持禁止高危动作；每个动作有超时和审计日志 |

## 设计原则

- **确定性优先**：能用 UIA 读控件就不截图，能用命令行就不点界面；截图只在必要时用。
- **Windows 原生**：只用 Win32 / UI Automation / 标准库，不依赖重量级框架。
- **最小实现**：单文件服务，改一处就能跑；不引入无人维护的依赖。
- **安全不让步**：急停、超时、审计、危险操作确认，一个不少。

## 状态

- [x] v0.1 MCP 服务：截图、鼠标、键盘、窗口、UIA 找元素
- [x] v0.1 Skill 说明书
- [x] v0.2 本地离线语音（SenseVoiceSmall + sherpa-onnx）实时转写
- [ ] v0.3 语音→操作的闭环脚本（实时监听 → Agent 读 transcripts.jsonl → 动手）
- [ ] v0.4 端到端演示录像与发布

## License

MIT
