---
name: voicepilot
description: 用一句话让 Windows 电脑自己动手。通过 VoicePilot MCP 服务看屏幕、找元素、动鼠标、敲键盘、管窗口。当你说"帮我打开…""点一下那个…""在…里输入…""看看屏幕上有什么""把这个窗口切过来"等需要操作桌面时使用。
---

# VoicePilot · 让电脑自己动手

## 什么时候用

用户的请求需要**操作 Windows 桌面**才用：打开软件、点击按钮、填表单、输入文字、拖拽、滚动、切窗口、看当前屏幕、找不到界面上的元素在哪。

**不要用**的情况（有更快的路，直接走）：
- 改文件、读写文档、跑脚本 → 直接文件/命令工具
- 查资料、搜网页、调 API → 直接网络/API 工具
- 用户只是想问个问题 → 直接回答

## 工具速查

| 想干什么 | 用哪个 | 备注 |
|---|---|---|
| 看当前屏幕 | `screenshot` | 返回 PNG(base64) + 屏幕尺寸；默认缩到 1280 长边 |
| 看某个区域 | `screenshot_region` | 传 x,y,w,h，省 token |
| 屏幕多大、鼠标在哪 | `get_screen_info` | 分辨率 + 光标 + 急停状态 |
| 找按钮/输入框 | `find_elements` | 先毫秒级查前台窗口控件；找不到再截图看 |
| 移动鼠标 | `move_mouse` | **平滑带缓动**，像真人，不要一步跳过去 |
| 点击 | `click` | 支持 left/right/middle、单击/双击；会先平滑移过去 |
| 拖拽 | `drag` | 起点→终点，带中间帧 |
| 滚动 | `scroll` | 正数向上、负数向下 |
| 输入文字 | `type_text` | **中文自动走剪贴板粘贴**，英文逐键输入 |
| 按键 | `press_key` | enter/tab/esc/f1-f12/up/down/... |
| 组合键 | `hotkey` | 如 `["ctrl","c"]`、`["alt","tab"]`、`["win","r"]` |
| 有哪些窗口 | `list_windows` | 标题 + 坐标 + 大小 |
| 切窗口 | `activate_window` | 用 list_windows 拿到的 hwnd |

## 标准工作流

1. **先看**：`get_screen_info` → `screenshot`（或 `find_elements` 直接拿坐标）
2. **再定位**：坐标优先来自 `find_elements` 的 rect；拿不到才用视觉读图估坐标
3. **动手**：`click` / `type_text` / `hotkey`
4. **验证**：动作后等 0.3–1s，再 `screenshot` 或 `find_elements` 确认结果，别盲点下一步
5. **收尾**：回报做了什么、结果如何

## 坐标与 DPI 注意

- `screenshot` 返回的 `width/height` 是**原始像素**；如果图片被缩小过，坐标要按比例换回原始像素再传给 `click`。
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

## 示例对话

> 用户："帮我打开计算器算一下 128 × 36"
> 1. `hotkey(["win","r"])` → `type_text("calc")` → `press_key("enter")`
> 2. `screenshot` 确认计算器窗口出现
> 3. `type_text("128*36")` → `press_key("enter")`
> 4. `screenshot` 读出结果 → 回报用户
