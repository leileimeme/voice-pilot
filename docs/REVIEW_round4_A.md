# VoicePilot 第四轮评审：是否采用 A 方案（借现成轮子 Windows-MCP 替换自研执行层）

请按前几轮同样标准审：这个方案对不对、还漏了什么、P0/P1/P2 各给「改/不改 + 一句怎么做」。不客套。

## 背景（用户原话）

> 那你现在提出来的这个方案是有现有的可以直接使用的吗？就是我们可以借鉴，直接去不要自己造车轮嘛，对吧？……然后你现在只是解决了这一个软件的问题，那我其他的软件，我希望它可以在大模型的帮助下去进行操作。现在只是解决了一个单一的微信操作跟发消息的一个问题，对吧？那我其他的指令呢？让它打开朋友圈，让它自己刷视频，让它自己看视频，可以吗？
> A 方案的话，大概按照我们现在的这个 API 调用的算力，需要执行多长时间的？然后你跟这个方案跟 GPT 再讨论一下。再确认一版，是不是这一版 A 方案是比较好的？我们不要自己造车轮，知道吧？

## 现状（实测证据）

- 自研执行层 `mcp/server.py` 925 行：基于 `uiautomation` 包做窗口控件树枚举 + 鼠标键盘。
- 暴露给模型的白名单只有 13 个工具（`fastcore.TOOL_SCHEMA`）：open_app / open_url / search / desktop_apps / press_key / hotkey / type_text / look_window / click / list_windows / volume / read_screen / read_window_text。
- server 里已有但**没放进白名单**：screenshot / screenshot_region / get_screen_info / move_mouse / drag / scroll / activate_window / find_elements / speak。
- 结果：模型调不到 scroll/drag → 「刷视频/滚动/看朋友圈」做不了（实测：`打开朋友圈`→match None 交模型，模型没 scroll；`打开抖音刷会儿视频`→被快路径抢成 open_url 抖音网页；`滚动一下页面`→match None）。
- 工具轮上限：`tool_rounds=3`（msg_mode 才 +2）；没有「循环到完成/够了就停」的退出条件；每条指令无多轮上下文。
- 快路径正则（`fastcore.match`）有一堆微信/场景特判（`_MSG_HINT`、`_FOLLOW_HINT`、`_UI_ACTION_HINT`、`_COMPOUND_RE`），`live.py` 2016 行里微信出现 9 次、fastcore 36 次（多为注释/词表）。
- 实测延迟（logs/metrics.jsonl 458 条，glm-5.3-flash 主 + deepseek-v4.1-flash 备）：
  - 快路径 open_app p50 23ms；纯 llm 聊天 p50 1402ms；llm-tool p50 5032ms / p90 11867ms / max 19748ms。
  - 单次模型往返（带 13 工具）：glm-5.3-flash 0.95~1.28s；deepseek-v4.1-flash 2.4~3.6s。
  - look_window 一次 ~1.9s（700 节点/16 层）；read_screen 一次 ~7.5s（截图+视觉模型）。
  - 模型每轮只返回 1 个 tool_call（实测 glm/deepseek 并行调用能力未用上）。
  - 「给喳喳喳发个消息，告诉他今天的天气如何」实测 8.5~10.6s（模型 4~5 轮往返 + look_window 1.9s + search 0.3s）。
  - 工具步骤统计：look_window 67 次、click 29、read_screen 16、type_text 12、press_key 6、search 6、list_windows 1。

## 候选轮子（2027-01-02 查证）

| 项目 | 星 | 许可 | 机制 | 备注 |
|---|---|---|---|---|
| CursorTouch/Windows-MCP | ~8.5k | MIT | UIA 无障碍树快照（interactive labels→坐标）+ 截图/OCR/DOM；工具：Snapshot / Click / Type / Scroll / Move(drag) / Shortcut / App / WaitFor / Screenshot / Clipboard / PowerShell / FileSystem / Scrape / Process / Registry / Notification 等 21 个 | v0.8.5（2026-09/10 活跃），MCP 直连，有 UIA CacheRequest 优化、TreeElementBudget(默认 500 节点)、按 label 点击。README 写 Python 3.14+，但 wheel metadata 是 Requires-Python >=3.12（本机 3.13.14）。依赖：fastmcp、comtypes、dxcam、fuzzywuzzy、thefuzz、markdownify、platformdirs、posthog、pywin32、uuid7、python-levenshtein 等。本机 pip 解析依赖图失败（13 分钟未解出），需用 uv 或 --no-deps + 手动装依赖。 |
| trycua/cua | ~31k | MIT | 后台投递不抢焦点；树+截图双通道；Node/Rust | 驱动层，需 Node/Rust，编排自己写 |
| bytedance/UI-TARS-desktop | ~39k | Apache-2.0 | 视觉截图→猜像素 | 3-8s/步；桌面部 2025 起基本停更 |
| OpenAdapt | - | - | 录制演示→重放 | 固定流程 |
| PyAutoGUI/robotgo | - | - | 纯键鼠 | 积木 |

## A 方案（待审）

1. **执行层换成 Windows-MCP**（`uvx windows-mcp serve` 或 `windows-mcp install` 后台常驻，stdio/streamable-http 接入）。我们的 `live.py` 只当 MCP client：把 Windows-MCP 的工具名/描述转成给 LLM 的 tools 列表，tool_call 直接转发。
2. **保留判断层**：本地正快路径保留（毫秒级、不花钱）；命中不了再给模型走 function calling。不再新增任何微信/发消息特判；把 `fastcore.match` 里场景特判逐步删掉。
3. **新增循环退出条件**：任务型指令（刷视频/看朋友圈）允许更多轮（如 12 轮 / 20s 预算），并给模型一个「做完了就停」的 stop 约定 + 本地硬顶；每轮结果回传。
4. **多轮上下文**：保留最近 1~2 条指令+结果，支持「再发一条」「下一个」这类指代。
5. **不再自写 tool schema**：直接映射 Windows-MCP 的工具（21 个）→ 只需维护一份「允许清单/中文描述补丁」。

## 待评审问题（重点）

1. A 方案（Windows-MCP 当执行层 + 我们只做判断层与循环）是不是当前最优？还是应该直接用 UI-TARS Desktop / cua / 混合？理由。
2. Windows-MCP 的 `Snapshot` 是整桌面 UIA 树（默认 500 元素、label→坐标）——对「刷视频/看朋友圈」这种内嵌网页内容（UIA 读不到）它靠 `use_dom=True`（仅 Chrome/Edge 等浏览器）或 `use_vision=True`（截图）吗？微信朋友圈/视频号/抖音客户端这种内嵌 webview 场景该怎么办？
3. 按实测算力（glm-5.3-flash 单轮 0.9~1.3s、look_window 1.9s、read_screen 7.5s、每轮 1 个 tool_call），估算 A 方案下单条指令耗时：「发消息（含天气）」/「打开朋友圈」/「刷 10 条视频」分别大概多少秒？够不够达到 2 秒目标？达不到的话瓶颈在哪，砍哪一刀最划算？
4. 若采用 Windows-MCP 带来的风险：Python 版本/依赖安装（本机 pip 解析失败）、与现有 `uiautomation` 的 DPI 设定冲突、21 个工具的 schema token 膨胀、安全（PowerShell/Registry/FileSystem 这类工具要不要禁）、无头/最小化窗口行为。给「P0 必须处理 / P1 建议 / P2 可不做」。
5. 「不要自己造车轮」的边界：我们自研的 `fastcore.match` 正则快路径、`skills_mem` 技能记忆、`voice_ops` 固定多步，这三块在 A 方案下留还是删？留哪块、删哪块？
