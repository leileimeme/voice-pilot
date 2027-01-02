---
name: voicepilot
description: 用一句话让 Windows 电脑自己动手。通过 VoicePilot 的 MCP 服务看控件清单、点按钮、敲键盘、滚页面、管窗口；本地实时语音（live.py）里还有「看→做→再看→done」的工具循环。当你说"帮我打开…""点一下那个…""在…里输入…""看看屏幕上有什么""把这个窗口切过来"等需要操作桌面时使用。
---

# VoicePilot · 让电脑自己动手

两套入口，工具名不同，别混：

| 入口 | 谁在用 | 工具从哪来 |
|---|---|---|
| **MCP 服务**（`mcp/server.py`） | WorkBuddy / Claude 等 Agent 直接调 | `screenshot`/`look_window`/`click`/…（下表） |
| **本地实时语音**（`live.py`） | 用户喊 Hey Buddy 后说话 | `fastcore.TOOL_SCHEMA`：`look`/`click`/`type_text`/`press_key`/`hotkey`/`scroll`/`scroll_n`/`input_and_send`/`list_windows`/`done` + `open_app`/`open_url`/`search`/`desktop_apps`/`volume`/`screenshot` |

## 什么时候用

用户的请求需要**操作 Windows 桌面**才用：打开软件、点击按钮、填表单、输入文字、拖拽、滚动、切窗口、看当前屏幕、找不到界面上的元素在哪。

**不要用**的情况（有更快的路，直接走）：
- 改文件、读写文档、跑脚本 → 直接文件/命令工具
- 查资料、搜网页、调 API → 直接网络/API 工具
- 用户只是想问个问题 → 直接回答

## MCP 工具速查（Agent 用）

| 想干什么 | 用哪个 | 备注 |
|---|---|---|
| 看当前屏幕 | `screenshot` | 返回 PNG(base64) + 屏幕尺寸；默认缩到 1280 长边 |
| 看某个区域 | `screenshot_region` | 传 x,y,w,h，省 token |
| 屏幕多大、鼠标在哪 | `get_screen_info` | 分辨率 + 光标 + 急停状态 |
| 找按钮/输入框 | `find_elements` | 先毫秒级查前台窗口控件；找不到再截图看 |
| **看窗口控件清单** | `look_window` | **优先用它**：UIA 枚举窗口里的按钮/输入框/文字，返回编号 + 名字 + 坐标；不截图、不调视觉模型 |
| 移动鼠标 | `move_mouse` | 平滑带缓动，像真人，不要一步跳过去 |
| 点击 | `click` | 传 `ref=编号` 点 `look_window` 里的控件（最准）；也可传 x,y；支持 left/right/middle、单击/双击 |
| 拖拽 | `drag` | 起点→终点，带中间帧 |
| 滚动 | `scroll` | 正数向上、负数向下 |
| 输入文字 | `type_text` | 中文自动走剪贴板粘贴，英文逐键输入 |
| 按键 | `press_key` | enter/tab/esc/f1-f12/up/down/... |
| 组合键 | `hotkey` | 如 `["ctrl","c"]`、`["alt","tab"]`、`["win","r"]` |
| 有哪些窗口 | `list_windows` | 标题 + 坐标 + 大小 |
| 切窗口 | `activate_window` | 用 list_windows 拿到的 hwnd |
| 说话（喇叭） | `speak` | 离线中文语音播报；默认立即返回不阻塞 |

## 本地实时语音的工具循环（live.py 内置，供参考）

- 入口：`live.handle()` 里 `use_tools=True` 时把 `fastcore.TOOL_SCHEMA` 的 16 个工具交给大模型（glm-5.3-flash 主 + deepseek-v4.1-flash 备）。
- 白名单（只认这 16 个，其余直接拒）：`open_app` `open_url` `search` `desktop_apps` `volume` `look` `click` `type_text` `press_key` `hotkey` `scroll` `scroll_n` `input_and_send` `list_windows` `screenshot` `done`。**没有** powershell/registry/文件系统/进程类工具。
- 循环：`look`（当前窗口控件清单，标「输入框/按钮/菜单/列表项」）→ `click(ref=编号)` / `type_text` / `press_key` / `hotkey` / `scroll_n` / `input_and_send` → 再做 → `done(reply=…)` 收工。
- 硬上限：10 轮 / 22 秒 / 视觉兜底（`screenshot`）每任务 ≤3 次；连续 2 次 `look` 清单没变化算卡住，会推一把动手。
- 发送前硬校验（防误发真人）：`input_and_send` / 发消息任务的回车 / 「发送」按钮点击前，核对前台窗口或焦点输入框里出现用户说的目标名；不匹配返回 `blocked=send_target`，模型要重新 look 确认会话。
- 危险控件拒点：名字含 删除/卸载/格式化/关机/重启/注销/支付/付款/转账/同意/确定/确认/覆盖/清空/退出登录 等的控件，用户原话没点名就直接拒绝（返回 `error`）。
- 收尾校验：用户要动手（`_user_wants_action`）但只调了只读工具 → 不播「弄好了」；发消息没真的 input_and_send/回车 → 如实说没发出去。
- 技能学习：成功且真动手（含非只读工具）才存 `data/skills.json`；含 `screenshot`/`click ref`/只读工具的组合不学；旧技能里下线工具/find 已自动作废。

## 标准工作流

1. **先看**：`look_window`（或语音里的 `look`）拿控件清单（编号+名字+坐标）；读不到再用 `get_screen_info` → `screenshot`
2. **再定位**：用清单里的编号（`click(ref=编号)`）最准；没有编号才用 x,y
3. **动手**：`click` / `type_text` / `hotkey`
4. **验证**：动作后等 0.3–1s，再 `look_window` 或 `screenshot` 确认结果，别盲点下一步
5. **收尾**：回报做了什么、结果如何

## 坐标与 DPI 注意

- 服务启动时已声明 DPI 感知：屏幕按物理像素算（这台机器 1920×1080），`screenshot` / `look_window` / `click` 用同一套坐标。
- `screenshot` 返回的 `width/height` 是**原始像素**；如果图片被缩小过，坐标要按比例换回原始像素再传给 `click`。
- 越界坐标（不在屏幕范围内）会直接报错，不会被静默夹到边缘。
- 多屏时 `ImageGrab(all_screens=True)` 的坐标系可能含负值；优先用 `get_screen_info` 的宽高与 `list_windows` 的 rect 校准。

## 安全规则（必须遵守）

- **急停**：鼠标甩到屏幕左上角 (0,0) 8×8 像素内会触发急停，之后所有动作报错；把鼠标移开再调一次工具自动恢复。
- **高危动作先问**：删除文件、提交订单、发送消息、转账、改系统设置——先向用户确认再做。
- **不确定就停**：连续两次定位失败或界面和预期不符，停下来描述现状、问用户，不要乱点。
- **不乱按**：不要按 `win`+随机键、不要碰注册表/磁盘管理类界面，除非用户明确要求。
- 一次只做用户授权的那件事，做完就停，不"顺手"继续操作。

## 排错

| 现象 | 处理 |
|---|---|
| `fail-safe 已触发` | 鼠标在左上角；先 `move_mouse` 到屏幕中间，再重试动作 |
| `find_elements` 返回空 | 该应用是画布/Chromium 渲染；改用 `screenshot` 视觉找，或显式 `backend="uia"`（较慢） |
| 点击没反应 | 可能窗口没在前台 → `activate_window`；或坐标被缩放 → 按比例换算后重试 |
| 中文输入乱码 | 确认走的是 `type_text`（自动剪贴板路径），别自己组合按键 |
| 控件清单里没有要点的东西 | 先确认 `look` 的 `window` 参数是目标窗口标题关键词；微信这类列表很长时清单按「输入框 → 入口按钮 → 列表项 → 窗口按钮/任务栏」排序，窗口按钮在最后 |

## 示例对话

> 用户："帮我打开计算器算一下 128 × 36"
> 1. `hotkey(["win","r"])` → `type_text("calc")` → `press_key("enter")`
> 2. `screenshot` 确认计算器窗口出现
> 3. `type_text("128*36")` → `press_key("enter")`
> 4. `screenshot` 读出结果 → 回报用户


## 实时播报（贾维斯式交互）

用户偏好「边做边说」，但**不要**一收到指令就抢一句「好的，收到。」（他觉得刻意）。先做，做的时候/做完用自然的短句说一声结果；真要耗时的事才说一句「稍等，我弄一下」。

| 时机 | 说什么 | 示例 |
|---|---|---|
| 收到指令 | 不喊口号；先动手 | （快路径直接执行，不 `speak`） |
| 做之前（步骤多时） | 说下一步要干嘛 | `speak("我先打开记事本。")` |
| 关键节点 | 进度一句 | `speak("打开好了，现在开始写。")` |
| 完成后 | 结果一句（说人话，不说术语） | `speak("打开了。")` / `speak("完成了，待办已经写好。")` |

规则：
- `speak` 默认立即返回（队列播报），**不要**加 `wait=true`，除非你是最后一句并且马上要结束回合
- 一轮任务最多 4 句，每句 ≤ 20 字，别念步骤流水账
- 播报和工具调用可以连着来：先 `speak` 再 `screenshot`

---

## 实时语音（live.py）

用户说「打开语音助手 / 实时语音 / Hey Buddy」时，指的就是这套：

| 要做的事 | 怎么做 |
|---|---|
| 启动实时语音 | `python live.py --live`（或双击 `start-voice.bat`） |
| 只测一句文本 | `python live.py --once "打开记事本"` |
| 基准 | `python live.py --bench` |
| 离线回放自测 | `python live.py --simulate asr/test/sim/*.wav` |
| 实时节奏注入（验打断） | `python live.py --replay wav1 wav2` |
| 硬件桥自测 | `python vp_esp32.py` |

要点：

- 唤醒词「Hey Buddy」（宽松匹配各种误听写法）；静默词「安静 / 别说了 / 不需要」；唤醒一次常醒，下线由用户口头说（「你先下线 / 休息 / 待命 / 晚安」）或按 FLASH 键决定；上线自动读 `data/memory.json` 记忆（用户说「记住…」写入）。
- 常用指令走本地快路径（开应用/开网页/搜索/音量/锁屏/问时间），界面操作和聊天走大模型工具循环（看→做→done）。
- 下载类（中风险）会先问一句，用户说「确认」才下；也支持同一句「…，确认」。
- 第 6 轮守卫（`guards.py`，单测 `tests/test_guards.py`）：① 发消息只在「一次性明确发送意图」才成立，「值守 / 只要…就 / 来消息就」不算（B）；② 发送错的内容先口头确认「要给X发『…』吗？」（E）；③ 没证据不说「弄好了」（C）；④ 回复里的事实数字必须有本轮证据（D）；⑤ 空回复自动用备用模型重试一次（F）；⑥ 进工具循环先说「我看一下。」、轮数 8 / 预算 15s（G）；⑦ 送模型前洗脏话（I）。
- 值守微信（H，**只提醒不自动回**）：说「值守微信 / 盯着许丹 / 许丹发消息你就…」→ 起后台线程每 `[watch] interval_s`(10s) 读微信会话列表，新消息播报，`max_min`(30 分钟) 到点自动停；说「停止值守 / 别盯了」停。绝不自动给真人发消息。
- 配置在 `config/default.toml`，本机覆盖写 `config/local.toml`；`python vp_config.py` 查看生效值。
- 硬件（可选）：ESP8266 → 急停键 FLASH、状态灯、唤醒键；见 `esp32/README.md`。
