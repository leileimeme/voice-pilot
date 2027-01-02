# 第五轮评审：A 修订版（Windows-MCP 执行层 + 本地工具循环）交付前送审

日期：2027-01-02（本轮抽查/修复当天）
送审人：WorkBuddy（VoicePilot 项目）

## 0. 送审方式与可用模型

用户要求「交付之前记得给 GPT 审核」。实际执行：

- **GPT 系列不可用**：用项目 key（`config/default.toml` 的 `[llm]`）调 OpenAI GPT 系列 `/v1/chat/completions` 返回 `404 model_not_allowed`（复核 2 次）。不是没试，是网关不放行。
- 改用同一网关可用的 4 个模型并行评审（同一份 3902 字评审提示，见 `.cache/tmp/review_round5_prompt.txt`，结果存 `.cache/tmp/review_round5_<model>.txt`）：
  - `qwen3.7-plus`（1000 字意见）
  - `kimi-k3.1-pro`（1098 字意见，最严厉）
  - `glm-5.3`（2066 字意见）
  - `deepseek-v4.1-flash`（3599 字意见）
- GPT 的「参谋」角色由这 4 个模型分担；其中 **qwen3.7-plus + kimi-k3.1-pro 的共识 P0 全部照单落地**。

## 1. 评审结论摘要（4 模型共识）

| 优先级 | 问题 | 结论 | 本轮处理 |
|---|---|---|---|
| P0 | **误发消息给真人**（模型点错会话，消息不可撤回） | 修：发送前校验「当前会话/焦点输入框」必须出现用户说的目标名 | ✅ 已落地（`check_send_target` + `_guard_send` + `_send_target` + 3 处拦截点） |
| P0 | **点到危险控件**（删除/支付/确认/格式化…） | 修：危险控件名单 + 用户原话未点名则拒点 | ✅ 已落地（`_DANGER_WORDS` + `click_ref/click_at guard_text`） |
| P0 | **没做成说成做成**（done 自述即成功） | 修：收尾校验 must_act / 发消息未齐不播成功；不许「弄好了」 | ✅ 已有 + 强化（done 补推、本地兜底如实说） |
| P0 | **循环失控**（空转磨满预算） | 保留 10 轮 / 22s / 视觉 ≤3 次 / 卡住检测 | ✅ 已有（本轮验证未超限） |
| P0 | 同一任务重复发送（超时/重试/模型打转） | 修：按「目标+内容」去重，一任务只发一次 | ✅ 本轮新增 `_take_send_once`（测试 `test_send_guard` 覆盖） |
| P1 | 旧 `mcp/server.py` 双轨维护 | 建议内联进 `wmcp_exec.py` 后删除 | ⏳ 未做（评估中：`_settle_after_open`/`list_windows` 仍依赖它） |
| P1 | 搜索框与输入框状态混淆 | 修：点真正的输入框要退出搜索态 | ✅ 本轮新增（click 到输入框 → `in_search=False`） |
| P1 | 高频场景缺口：关闭窗口/最小化/最大化 | 修：加确定性处理 | ✅ 本轮补：`_UI_VERB_RE` 加关闭类、`_ACTION_WORDS` 加「关掉」、`_user_wants_action` 补时间类豁免 |
| P1 | 问时间/日期走浏览器要 10s+ | 修：本地秒答 | ✅ 本轮新增 `fast:clock`（<10ms） |
| P2 | 视屏/刷抖音内容未验证 | 如实报「已滚动，内容未验证」 | ⏳ 话术层面接受，未做像素级断言 |
| P2 | p90 延迟高（14s） | 压 UIA 结果缓存、减少 look | ⏳ 未做（当前 p90 约 15–20s，用户可接受下限另行确认） |

## 2. 本轮按评审落地的改动（P0/P1）

### 2.1 发送前硬校验（四模型一致 P0）
- `wmcp_exec.foreground_info()`：读前台窗口标题 + 焦点控件（`GetForegroundWindow` / `GetFocusedControl` 的 Name/ControlType）。
- `wmcp_exec.check_send_target(target, allow_any)`：必须满足 ①焦点是输入框 ②焦点名不含「搜索」③目标名出现在前台窗口标题或焦点控件名里（**文件传输助手也不豁免**）④目标为空且非 allow_any 拒绝。
- `wmcp_exec.input_and_send(text, target, allow_any)` 先过校验，不过返回 `blocked=send_target`。
- `fastcore._send_target(text)` 从用户原话抠目标名；`_send_allowed_any()` 处理「回复/回他」这类无名字场景。
- 拦截点三处：`input_and_send`、发消息任务的 `press_key enter`（live.py 执行前）、点击「发送」按钮（`fastcore.run_tool` click 分支）。
- `_finish_message_local` 兜底也先过 `_guard_send` 再发。

### 2.2 危险控件拒点（P0）
- `wmcp_exec._DANGER_WORDS` = 删除/卸载/格式化/关机/重启/注销/支付/付款/转账/同意/确定/确认/覆盖/清空/退出登录 等。
- `click_ref(ref, guard_text=用户原话)`：控件名含危险词且原话没点名 → 拒绝。
- `click_at(x, y)`：坐标 ±12px 内有危险控件 → 拒绝。

### 2.3 其它本轮修根因
| 问题 | 根因 | 修法 |
|---|---|---|
| 「把记事本关掉」被快路径抢成 `fast:open_app`（又打开一个记事本） | `fastcore.match` 里 `APPS` 命中了「记事本」，`_UI_VERB_RE` 没有关闭类动词 | `_UI_VERB_RE` 加 `关掉/关闭/关一下/退出/最小化/最大化/还原/全屏` |
| 「把记事本关掉」模型只调 list_windows 不动手，不被守卫推 | `_ACTION_WORDS` 没有「关掉」 | 加 `关掉/关一下/关了/暂停` |
| 「现在几点了」被当操作调 search+screenshot（10–17s） | 快路径没时间/日期分支；`_user_wants_action` 把「点」当作动作 | 新增 `fast:clock` 本地秒答；`_user_wants_action` 加时间类豁免 |
| `wmcp_exec.activate` 返回 ok 但前台没切（连续切窗口只有第一次成功） | `SetForegroundWindow` 被系统拒绝仍返回 ok | `AttachThreadInput` 强制前台 + Alt 键兜底，返回 `foreground` 布尔 |
| 点击搜索框后进入的搜索态不会退出（后续 type_text 不算，误判没打字） | `in_search` 只在 enter/input_and_send 后清 | 点真正的输入框（类型含 编辑/Edit/输入框）→ `in_search=False` |
| open_url/search 后截图还是旧窗口 | 新浏览器窗口未激活 | `_focus_after_nav(before)` 等新窗口并 activate；`screenshot` 前先 activate 目标窗口 |
| look 清单把「朋友圈/视频号/输入框」挤出 25 条 | 会话列表/窗口按钮占满 | 按「输入框→入口按钮→列表项→窗口按钮/任务栏」排序、去重、列表项 ≤8 |
| 模型只回文字不收工 / 刷类任务只 look | 没有 done 补推、滚动无定向推 | `_NUDGE_DONE` / `_NUDGE_STROLL` |
| 纯查询被学成技能（下次念旧答案） | 学习条件把 done 当动作 | `did_act` 排除 done/只读；含 screenshot/ref 的不学；旧技能已清理 |
| 同一任务重复发送（本轮新增） | 无去重 | `_take_send_once(target, body)`，按目标+内容登记 |

### 2.4 测试覆盖（全部通过）
```
test_action_guard.py   ALL PASS
test_fastcore.py       ALL PASS（新增：时间快路径 3 条、关闭/窗口类不抢 5 条）
test_followup.py       ALL PASS
test_ops_safety.py     ALL PASS
test_send_guard.py     ALL PASS（新增：目标解析 7、焦点校验 9、危险控件 3、去重 4）
test_skills.py         ALL PASS
test_stream.py         ALL PASS
test_wake_flow.py      ALL PASS
```

## 3. 真实抽查结果（本机，1920×1080，glm-5.3-flash 主 + deepseek-v4.1-flash 备）

### 3.1 快路径（毫秒级）
| 指令 | 路径 | 耗时 |
|---|---|---|
| 打开记事本 | fast:open_app | ~100ms |
| 看看桌面上有哪些软件 | fast:desktop_apps | 76ms |
| 把音量调到 30 | fast:volume | 287ms |
| 打开哔哩哔哩 | fast:open_url | 145ms |
| 现在几点了 / 今天星期几 / 今天几号 | fast:clock | 2–7ms（答「现在是 14 点 56 分」「今天 1 月 2 日，星期六」） |

### 3.2 工具循环（大模型看→做→done）
| 指令 | 耗时 | 轨迹 | 结果 |
|---|---|---|---|
| 把微信切到前面来 | 2.3–4.4s | open_app→done | ✅ |
| 把记事本窗口最大化 | 8.2–9.8s | list_windows→look→click→done | ✅「记事本已最大化」 |
| 把记事本关掉（记事本开着） | 5.2s | list_windows→look→click 关闭→done | ✅「记事本已关闭」 |
| 把记事本关掉（没开记事本） | 14.3s | list_windows→look→look→screenshot→done | ✅「没找到打开的记事本，可能已经关了」 |
| 打开记事本然后把它关掉 | 8.8s | open_app→list_windows→look→click→done | ✅ |
| 在记事本里输入你好然后全选 | 2.1s（技能命中）/ 6.4s（首次） | open_app→type_text→hotkey ctrl+a→done | ✅ 且学成技能 |
| 再输入世界（连续对话） | 5.7–7.7s | look→type_text→done | ✅ |
| 在记事本里写一段话然后全选 | 11.9s | open_app→look→click→type_text→hotkey→done | ✅ |
| 按一下回车 | 3.4–4.2s | press_key→done | ✅ |
| 往下滚动三下 / 向下滚动一下 | 3.5–4.4s | scroll_n→done | ✅ |
| 看看现在屏幕上开了哪些窗口 | 2.2–4.4s | list_windows→done | ✅ |
| 看看现在屏幕上是什么界面 | 15s | look→screenshot→done | ✅ |
| 在浏览器里搜一下今天天气 | 13.8s | search→screenshot→done | ✅ 答「今天晴，0~6 度，挺冷注意保暖」 |
| 在微信里发消息给文件传输助手说晚安 | 9.6s | open_app→look→click 输入框→input_and_send→done | ✅ 微信里出现「晚安」 |
| 给文件传输助手发消息说早安 | 9.2s | open_app→look→input_and_send→done | ✅ 微信里出现「早安」（look 复核到） |
| 给文件传输助手发消息说测试一下 | 15.5s | open_app→look→click 输入框→input_and_send→done | ✅ 出现「测试一下」 |
| 给文件传输助手发消息说测试早安一下 | 8.6s | open_app→look→input_and_send→done | ✅ 出现「测试早安」 |
| 打开朋友圈 | 8–15s | open_app→look→click→done | ✅ |
| 刷一会儿朋友圈 | 9.4–18.2s | open_app→look→click→scroll_n→done | ✅「朋友圈已刷了…」 |
| 刷会儿抖音 | 18.3s | open_app?→open_url 抖音网页版→screenshot→scroll_n→done | ⚠️ 网页版打开并滚动，内容未验证 |
| 按 ctrl+c 复制一下 | 5.3s | hotkey→done | ✅ |

### 3.3 防误发（真实窗口）
| 场景 | 结果 |
|---|---|
| 会话=文件传输助手，目标「嗡嗡嗡」 | blocked（不发送），如实回「话还没打进去」 |
| 会话=文件传输助手，目标「文件传输助手」 | 放行，「晚安」成功 |
| 会话=喳喳喳，目标「喳喳喳」 | 模型点错会话后校验拦下，未误发 |
| 发送按钮点击但原话没点名目标 | 拒绝 |

## 4. 遗留问题（如实列出）

1. **刷视频/网页内容未验证**：`scroll_n` 成功 = 滚了，但没断言画面上真有内容；回复只能说「已滚动」。
2. **p90 延迟 ~15–20s**：多轮工具循环的上限是 22s；高频简单操作建议走快路径或技能（已学技能 2s 内）。
3. **`mcp/server.py` 未删**：评审建议删（P1），但 `_settle_after_open` / `list_windows` / 窗口激活仍从它取，需要先迁进 `wmcp_exec.py` 再删。
4. **残留对话框/残留记事本**：多轮测试会留下一堆记事本和「打开文件」对话框，抢前台；本轮已用 `taskkill` + `WM_CLOSE` 清理，但未做「测试前自动清理」。
5. **答案里偶发「弄好了。」旧话术**：`_tools_reply` 兜底句还在，模型没给 done.reply 时会用旧词（本轮把操作类 llm-empty 改成「刚才卡了一下…你再说一遍我来做」）。
6. **真实麦克风/硬件 FLASH 急停未在本轮实测**（脚本验收都用 NullVoice + 文本指令）。
7. **踩坑记录**：`check_send_target` 返回 `{**info, "ok": ...}` 曾被 info 里的 `ok: True` 覆盖 → 改成 `base = {title, focus_name, focus_type}`；`click_ref` 曾为 safe 目标（文件传输助手）开免校验后门 → 测试暴露「会话是喳喳喳却放行发文件传输助手」→ 删除豁免。
