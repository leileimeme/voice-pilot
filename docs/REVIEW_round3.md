# VoicePilot 第三轮评审 · 审阅材料（用户现场反馈：启动了但很慢 + 一直显示未唤醒）

请按前两轮同样的标准审：哪些是真根因、改法对不对、还漏了什么、下一步 P0/P1/P2 排序（给「改/不改 + 一句怎么做」，不客套）。

## 用户原话

> 我现在已经把它启动了，但是它反应很慢。哎，然后它前面还都是一个未唤醒的图，那个文字框的一个提示，嗯，不知道为什么。你可以试一下，你看得到没有？它这个不知道为什么有这种情况。如果你能排查出问题啊，你最好能排查出问题，把这个问题给它修复一下，然后跟 GPT 再讨论一下如何修改更新这个问题。

现象：
1. 启动 `start-voice.bat`（= `python -u live.py --live`）后，终端窗口里刷出一堆 `[ignored·未唤醒] 你好`、`[ignored·未唤醒] 我现在已经把它启动了`、`[ignored·未唤醒] 一个提示`、`[ignored·未唤醒] 嗯，不知道为什么` —— 即用户说的话被 ASR 认出来了，但全部被当成「没唤醒」丢掉。
2. 用户体感「反应很慢」。

## 本轮排查证据

- 进程在跑（python.exe -u live.py --live，~480MB 内存，窗口 `C:\Windows\system32\cmd.exe`）。
- `logs/metrics.jsonl` 最后一条是 15:32:53（离他启动已经 15 分钟），实时进程一条新记录都没写——因为全在 `[ignored·未唤醒]` 分支就被 return 掉了，没进 handle()。
- 终端窗口文字（用 UIA TextPattern 读的）里全是 `[ignored·未唤醒] <用户的话>`。
- **实测复现唤醒词漏判**：用 edge-tts 合成中文同音唤醒词 → SenseVoiceSmall 识别结果：
  - 「嘿巴迪」→ ASR `黑巴迪。` → `find_wake` = **(False, '')** ❌
  - 「黑巴迪」→ ASR `黑巴迪。` → False ❌
  - 「海巴迪」→ ASR `海巴迪。` → False ❌
  - 「黑八弟」→ ASR `黑8D。` → False ❌
  - 「Hey Buddy」→ ASR `Hey buddy.` → True ✅（英文写法没问题）
  旧的 `_WAKE_COMPACT` 正则只收英文写法（hey/hei/hai/he/嘿/嗨/黑 + buddy/buddy/body/budd/baddy/badi…），**一个中文同音写法都没收** → 用户说中文版「嘿巴迪」或 ASR 把英文听成中文同音，永远醒不过来。
- 用中文同音唤醒音频走完整麦克风逻辑（`_on_audio` + 真 VAD + 真门限）复测：修后 `[wake] 黑巴迪` → `awake=True`。
- **第二条慢的原因**：`data/skills.json` 里被学进了一条「技能」：`今天天气怎么样` → 步骤 = `search{今天天气} + read_screen{搜索结果天气} + open_url{百度搜索}`。每次问这一句，本地直接重放：`t_ack=7777ms`（单个 `read_screen` 用视觉模型 7.3 秒），`t_actionable=14 秒`。原因是闲聊被 `skills_mem.learn` 当成操作技能学下来了，此后本地模板命中优先于模型（技能路径比 LLM 路径快，但这条技能本身就 14 秒）。
- **第三条慢的原因**：ASR 首次调用冷启动 1.78 秒（模型加载），之后 54ms。用户第一句话（ALWAYS 是唤醒词那句）要多等约 1.7 秒，体感「第一下特别慢」。
- 另外：`--simulate` 自测入口在音频末尾没补静音帧时永远识别不到（`feed()` 要连续 0.9s 静音才收句；wav 结尾常是语音尾音），所以之前的「--simulate 5 段回归通过」是靠 wav 自带的尾部静音碰巧过的，换了 TTS 短的 wav 就静默失效——这也是为什么这轮才发现。

## 本轮已做的修改（待审）

文件 1：`live.py`

1. `find_wake` 加**拼音通道**：汉字 → 无声调拼音（pypinyin，`lazy_pinyin(ch, style=Style.NORMAL)`），按三音节匹配：
   头音 ∈ {hei, hai, he, wei, ei, ai}；中间 ∈ {ba, bo, bu, bai, bei}；尾 ∈ {di, ti, de, d, dy, bi, dyi} 或拉丁 buddy 类。
   只认整组三音节；`_KEEP_CH` 保留字母数字；拉丁串也支持 `a buddy` / `ai buddy` / `黑8D` / `黑 8D`。
   验证：应命中 28 条（黑巴迪/嘿巴迪/嗨巴迪/海巴迪/黑八弟/黑巴蒂/黑8D/黑8d/嘿 buddy/Ai buddy/a buddy/喂巴迪/威巴迪/ハイバディ + 带命令的 `黑8D打开记事本` 等）全中；不应命中 18 条（黑屏了/海底捞/黑八/嘿吧/黑吧/那个黑色的/还不对/还不懂/黑名单/把那个黑的东西关掉/黑豹/海边的风/黑不溜秋/孩子/黑色/嘿，你好/飞吧/肥吧）全不中。
   `pypinyin` 是这轮新装的依赖（0.56.0）。没有它时代码路径 `_pinyin_tokens` 捕获 ImportError 返回 []，退回原英文正则（不会炸，但中文同音识别就没了）。**要不要把它写成硬依赖 / 纯靠 english 广播？**
2. `MicLoop.prewarm_asr()`：启动时后台线程先 load+跑一遍静音（实测 1917ms，之后 66ms）。`MicLoop.run()` 在 `say(「语音助手准备好了…」)` 之前起线程。
3. `simulate()` 给每段 wav 尾补 `sil_needed+4` 帧静音（修上面那个 `--simulate` 自测假绿）。

文件 2：`skills_mem.py`

4. `learn()` 加两道闸：
   - 句子里必须有操作意图词（打开/启动/搜索/看看/输入/下载/点击/关闭/设置…）；没有 → 不学（闲聊不学成技能）。
   - 全部步骤都是只读工具（read_screen / read_window_text / look_window / list_windows / get_screen_info / search）→ 不学。
   验证：`今天天气怎么样`(search+read_screen+open_url) → skip；`打开记事本然后点一下文件菜单` → 学；`打开微信然后看一下有没有未读的消息` → 学；`看看有哪些按钮`(look_window only) → skip；`帮我写一段自我介绍`(search) → skip。
5. 删掉被污染那条技能（`sk_1798790243513`，今天天气）。

## 实测（修后）

- `python live.py --simulate tts_cache/cn_heibadi.wav` → `[wake] 黑巴迪` ✅
- `--simulate heybuddy.wav open_notepad.wav quiet_cmd.wav` → `[wake] Heyバdy` → `[heard] 打开记事本` → `[heard] 安静` ✅
- 全测：test_wake_flow / test_fastcore / test_followup / test_ops_safety / test_skills / test_stream → 全 ALL PASS。
- 实时模型首字实测（llm_stream，单测，无工具）：glm-5.3-flash `first_ms=1117`（首回调 1421ms、总 1766ms）；deepseek-v4.1-flash `first_ms=1253`（首回调 1311ms、总 1316ms）。
- 闲聊「今天天气怎么样」修后走模型：t_ack 12ms，但模型自己选工具 `search` + `read_screen`（视觉模型 7.0 秒）+ 复述 → `t_actionable=13683ms`。这条路仍然「慢」——是模型把闲聊也绕去搜网页+读屏了（与用户「直接答就行，别乱开浏览器」的期待冲突）。
- 修前 ASR 冷启动：首句 1782ms → 热态 54-66ms；预热后首句 66ms。

## 本轮待评审问题（请给 P0/P1/P2）

1. **唤醒词方案**：拼音三音节通道够不够稳？会不会误唤醒（比如「黑吧」「海底」实测不中，但方言/连读呢？）？要不要同时把「开机问候语」从「喊我 Hey Buddy」改成容易听懂的提示？要不要给他一个「不用喊，直接说也算」的免唤醒模式（配置项，默认关）？
2. **中文同音依赖 pypinyin**：加进 requirements 当硬依赖，还是保留 fallback？有没有更轻/无依赖的做法（如内置几十个常见错听字表 + 正则）更合适？
3. **闲聊被学成技能**：现在的两道闸（意图词 + 只读工具排除）够不够？还有哪些「问答型」请求会被误学（比如「今天几号」「给我讲个笑话」「明天要开会吗」）？要不要直接把 `learn_skills` 限制为「步骤里必须有写操作/打开动作」？
4. **慢的第二层**：`llm_stream` 实测 first_ms ~1.1-1.3s，用户体感「反应很慢」是不是主要在**每次都要等模型 1.3 秒**？有没有本地方案（缓存常见问句 / 短句直答 / 更快模型）可以压到 0.5s？还是说 1.3s 已经是这家服务商的下限、只能靠「让我想一下」兜底话术让体感不干等？
5. **`read_screen` 视觉模型 7 秒**：这次「今天天气」走工具链时，`read_screen` 单步 7.0s。要不要做成「异步读屏 + 先回一句'我看一眼'，读完再报」？还是给 read_screen 加 3 秒硬超时，超时直接说「没看清」？或者干脆不从闲聊里调它？
6. **「前面还都是一个未唤醒的图/文字框提示」**：用户说的「图/文字框」可能就是 cmd 窗口里一行行 `[ignored·未唤醒]`。要不要把这类日志改成更有指导性的提示（如 `[未唤醒] 听到「黑巴迪」但没匹配到唤醒词，请再喊一次 Hey Buddy`），并在启动时打印一次「先喊 Hey Buddy 再说话」的大字提示？ESP8266 的状态灯目前 idle 慢闪，要不要把「听到话但没唤醒」也闪一下（让用户知道'它在听，只是不认'）？
7. **回归测试缺口**：`find_wake` 的中文同音/误唤醒用例要不要进 `tests/test_wake_flow.py`？`skills_mem.learn` 的闲聊闸要不要进 `tests/test_skills.py`？pypinyin 缺失时的降级要不要测？
8. **还有没有其他会让用户觉得「启动了但不好使」的坑**（从上述代码路径/状态机看）？

（正文完）

---

## 第三轮评审回复与落实（2026-01-01，评审模型：kimi-k3.1-pro / qwen3.7-plus，正文见 logs/review_round3.txt）

评审要点（P0）：
1. 拼音通道必须在句首/短句边界内匹配，不能长句中任意三音节放行（`爱摆地摊`=ai-bai-di、`海北堤`=hai-bei-di、`黑白帝` 会误中）→ **已做**：`_wake_end_pinyin` 只匹配第 0 个音节，且收窄韵母（ba/bo/bu、di/ti/de/d…）；正 32 条全中、负 25 条零误中。
2. pypinyin 列硬依赖，缺了要显式报错不要静默退回英文 → **已做**：写进 `requirements.txt`；`run()` 启动时缺依赖打印「⚠ 缺 pypinyin…只认 Hey Buddy」，并在「准备好了」播报前 `warm.join(8s)` 等预热完成。
3. 未唤醒日志要给指导 + 板子快闪 → **已做**：`[没唤醒·听见了] xxx —— 先喊一声「Hey Buddy」（或按板子 FLASH 键）再说话`（8 秒内同一句只提示一次，其余仍 `[ignored·未唤醒]`）；`LiveEngine.flash_unwake()` 让空闲态灯闪 0.25s；启动打印大字提示。
4. 闲聊/只读技能不能学 + 存量清理 → **已做**：`skills_mem.learn` 要意图词 + 排除只读步骤组合；已删 `sk_1798790243513`（今天天气）；`tests/test_skills.py` 新增 4 条断言（闲聊不学/纯搜索不学/只读不学/多步仍可学）。
5. 补单测 → **已做**：`tests/test_wake_flow.py` 新增 26 正 + 13 负 + 2 同句命令 + 1 完整麦克风逻辑 + 1 未唤醒分支。

评审 P1（本轮暂不做，记入待办）：
- 端到端分段 SLA（VAD 收句 0.9s + LLM 首字 1.1–1.3s + 工具耗时）拆成指标；`read_screen` 异步 + 超时；TTS 首次冷启动预热。
- 免唤醒模式（默认关，需热键或配置开启）；跨方言/真麦对抗样本。
- UI 状态机（初始化/待机/聆听/思考/执行/错误）替代纯终端滚动日志。
